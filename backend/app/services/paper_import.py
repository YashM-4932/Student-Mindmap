"""Paper import orchestration (Phase 1): upload → pages → AI extraction → drafts → review → publish.

Drafts are rebuilt from the stored page extractions whenever extraction runs, so a re-uploaded
or re-extracted page updates them. Any field a teacher edited (``field_meta[f].source ==
"teacher"``) is kept as the teacher left it.

Publishing goes through the existing paper tables: a new paper is created with
``crud.create_assessment``; an already-published paper has its questions updated in place, and if
students have already sat it and the key changed, every sitting is re-graded and re-processed
(only with ``confirm_regrade``).
"""

from __future__ import annotations

import hashlib
import logging
import re
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional, Tuple

from pydantic import ValidationError
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app import crud
from app import models as m
from app import schemas as s
from app.ai.claude import Claude
from app.core.config import Settings
from app.data.concepts import find_subtopic
from app.models.types import utcnow
from app.schemas.assessment import _normalize_answer
from app.services import grading, paper_extraction, paper_pages
from app.services.paper_text import UNREADABLE, clean_model_text, normalize_units, scrub_placeholders
from app.storage import Storage, object_size

log = logging.getLogger(__name__)


class PaperImportSettings(BaseSettings):
    """Own settings (env prefix PAPER_IMPORT_) so core/config.py stays untouched."""

    model_config = SettingsConfigDict(env_prefix="PAPER_IMPORT_", extra="ignore")

    max_upload_bytes: int = 60 * 1024 * 1024
    max_pages_per_file: int = 120
    low_confidence: float = 0.7  # fields below this are flagged for review


def import_settings() -> PaperImportSettings:
    return PaperImportSettings()


# Fields a draft carries (v1 Question contract + extras).
QUESTION_FIELDS = (
    "question_type", "chapter", "topic", "subtopic", "difficulty", "correct_answer",
    "numerical_tolerance", "expected_time_seconds", "question_text",
)
EXTRA_FIELDS = ("subject", "options", "has_diagram", "key_status", "accepted_answers")
EDITABLE_FIELDS = QUESTION_FIELDS + ("options", "key_status", "accepted_answers")
GRADING_FIELDS = ("correct_answer", "numerical_tolerance", "key_status", "accepted_answers")


def _issue(code: str, message: str, blocker: bool = False, field_name: Optional[str] = None) -> dict:
    return {"code": code, "severity": "blocker" if blocker else "warning", "field": field_name, "message": message}


# ------------------------------------------------------------------------------ create / upload


def create_import(db: Session, assessment_id: str, title: Optional[str], blueprint: s.Blueprint,
                  mode: str = "fixed") -> m.PaperImport:
    active = db.scalar(
        select(m.PaperImport).where(
            m.PaperImport.assessment_id == assessment_id, m.PaperImport.status != m.ImportStatus.PUBLISHED
        )
    )
    if active is not None:
        raise crud.Conflict(f"an unpublished import for {assessment_id} already exists (id {active.id})")
    paper = db.get(m.Assessment, assessment_id)
    if paper is not None:
        if mode == "from_paper":  # a correction import for a published paper keeps its sections
            blueprint, mode = s.Blueprint.model_validate(paper.blueprint), "fixed"
        elif paper.blueprint != blueprint.model_dump(mode="json"):
            raise crud.Conflict(f"{assessment_id} already exists with a different blueprint")
    imp = m.PaperImport(
        assessment_id=assessment_id, title=title, blueprint=blueprint.model_dump(mode="json"),
        blueprint_mode=mode, status=m.ImportStatus.DRAFT, issues=[], progress={},
    )
    db.add(imp)
    db.flush()
    return imp


def set_blueprint_mode(db: Session, imp: m.PaperImport, mode: str, blueprint: Optional[s.Blueprint] = None) -> None:
    """Switch between the paper's own sections ("from_paper") and a fixed blueprint, then
    re-lay the drafts. Teacher edits follow their printed question."""
    if imp.status == m.ImportStatus.EXTRACTING:
        raise crud.Conflict("pages are still being read; change the layout when that finishes")
    if imp.status == m.ImportStatus.PUBLISHED or db.get(m.Assessment, imp.assessment_id) is not None:
        raise crud.Conflict("this paper is already published; its sections can no longer change")
    if mode not in ("fixed", "from_paper"):
        raise crud.Conflict(f"unknown blueprint mode {mode!r}")
    imp.blueprint_mode = mode
    if blueprint is not None:
        imp.blueprint = blueprint.model_dump(mode="json")
    rebuild_drafts(db, imp)


def get_import(db: Session, import_id: int) -> m.PaperImport:
    imp = db.get(m.PaperImport, import_id)
    if imp is None:
        raise crud.NotFound(f"paper import {import_id} not found")
    return imp


@dataclass
class AddDocumentResult:
    document: m.SourceDocument
    created: bool


def add_document(
    db: Session, storage: Storage, imp: m.PaperImport, kind: m.DocumentKind, filename: Optional[str],
    data: bytes, settings: PaperImportSettings, order: Optional[int] = None,
) -> AddDocumentResult:
    if len(data) > settings.max_upload_bytes:
        raise paper_pages.UnsupportedDocument(413, f"file larger than {settings.max_upload_bytes // (1024 * 1024)} MB")
    digest = hashlib.sha256(data).hexdigest()
    same = next((d for d in imp.documents if d.sha256 == digest), None)
    if same is not None:
        if same.kind != kind:
            raise crud.Conflict(f"this file was already uploaded as {same.kind.value}")
        return AddDocumentResult(same, False)

    ctype, pages = paper_pages.render(
        data, keep_colour=kind == m.DocumentKind.QUESTION_PAPER, max_pages=settings.max_pages_per_file
    )
    if order is None:
        order = 1 + max((d.order for d in imp.documents if d.kind == kind), default=0)
    base = f"papers/{imp.id}/{kind.value}/{order}_{digest[:16]}"
    ext = {"application/pdf": "pdf", "image/jpeg": "jpg", "image/png": "png"}[ctype]
    doc = m.SourceDocument(
        kind=kind, order=order, original_filename=filename, content_type=ctype,
        uri=storage.put(f"{base}/original.{ext}", data), sha256=digest, page_count=len(pages),
        status=m.DocumentStatus.UPLOADED,
    )
    imp.documents.append(doc)
    for p in pages:
        doc.pages.append(
            m.SourcePage(
                page_no=p.page_no, image_uri=storage.put(f"{base}/p{p.page_no:03d}.png", p.png),
                width=p.width, height=p.height, quality=m.PageQuality(p.quality), quality_notes=p.notes,
            )
        )
    if imp.status == m.ImportStatus.PUBLISHED:
        imp.status = m.ImportStatus.NEEDS_REVIEW  # a correction upload reopens review
    db.flush()
    return AddDocumentResult(doc, True)


def delete_document(db: Session, storage: Storage, imp: m.PaperImport, document_id: int) -> List[str]:
    doc = next((d for d in imp.documents if d.id == document_id), None)
    if doc is None:
        raise crud.NotFound(f"document {document_id} not found in import {imp.id}")
    uris = [doc.uri] + [p.image_uri for p in doc.pages]
    imp.documents.remove(doc)
    db.flush()
    rebuild_drafts(db, imp)
    return uris


# ---------------------------------------------------------------------------------- deletion


@dataclass
class DeletionPlan:
    """What deleting an import removes. Students' results are never removed here: a paper that
    anyone has sat stays published (its questions back their attempts); only the scans go."""

    uris: List[str]
    bytes: int
    assessment_id: str
    published: bool  # the paper exists in the paper tables
    sittings: int  # results recorded against the paper
    students: int
    removes_paper: bool  # nobody has sat it and it came only from this import, so it goes too


def storage_prefix(imp: m.PaperImport) -> str:
    return f"papers/{imp.id}"


def _file_size(storage: Storage, uri: str) -> int:
    return object_size(storage, uri)  # local file or Supabase object; 0 if unknown


def deletion_plan(db: Session, storage: Storage, imp: m.PaperImport) -> DeletionPlan:
    uris = [u for d in imp.documents for u in [d.uri] + [p.image_uri for p in d.pages]]
    paper = db.get(m.Assessment, imp.assessment_id)
    sittings = students = 0
    removes = False
    if paper is not None:
        sittings, students = db.execute(
            select(func.count(), func.count(func.distinct(m.Sitting.student_id)))
            .where(m.Sitting.assessment_id == paper.id)
        ).one()
        events = db.scalar(select(func.count()).select_from(m.ExamEvent)
                           .where(m.ExamEvent.assessment_id == paper.id))
        other_imports = db.scalar(select(func.count()).select_from(m.PaperImport).where(
            m.PaperImport.assessment_id == paper.id, m.PaperImport.id != imp.id))
        q_ids = [q.id for q in paper.questions]
        metas = grading.metas_for(db, q_ids)
        from_this_import = bool(q_ids) and all(
            metas.get(i) is not None and metas[i].import_id == imp.id for i in q_ids)
        removes = not sittings and not events and not other_imports and from_this_import
    return DeletionPlan(uris, sum(_file_size(storage, u) for u in uris), imp.assessment_id,
                        paper is not None, sittings, students, removes)


def delete_import(db: Session, storage: Storage, imp: m.PaperImport) -> DeletionPlan:
    """Deletes the import rows (and the published paper when ``removes_paper``). The caller
    commits, then deletes ``plan.uris`` and the import's storage folder."""
    if imp.status == m.ImportStatus.EXTRACTING:
        raise crud.Conflict("pages are still being read; delete the paper when that finishes")
    plan = deletion_plan(db, storage, imp)
    db.delete(imp)
    if plan.removes_paper:
        db.delete(db.get(m.Assessment, plan.assessment_id))
    db.flush()
    return plan


# --------------------------------------------------------------------------------- extraction


def run_extraction(
    db: Session, storage: Storage, claude: Optional[Claude], imp: m.PaperImport,
    kinds: Optional[List[m.DocumentKind]] = None, force: bool = False,
    on_page: Optional[Callable[[m.SourcePage], None]] = None,
    on_part: Optional[Callable[[m.SourcePage, int], None]] = None,
    commit: Optional[Callable[[], None]] = None,
    only_pages: Optional[List[int]] = None,
) -> dict:
    """Reads the pages, then rebuilds the drafts. ``commit`` (the background run passes
    ``db.commit``) is called after every page so the database is never locked while the AI
    works; ``only_pages`` limits the run to those page ids (retrying failed pages)."""
    save = commit or db.flush
    imp.status = m.ImportStatus.EXTRACTING
    save()
    summary: Dict[str, dict] = {}
    for doc in imp.documents:
        if kinds and doc.kind not in kinds:
            continue
        if only_pages is not None and not any(p.id in only_pages for p in doc.pages):
            continue
        doc.status = m.DocumentStatus.EXTRACTING
        r = paper_extraction.extract_document(db, storage, claude, doc, force=force, on_page=on_page,
                                              on_part=on_part, commit=commit, only_pages=only_pages)
        failed = [p for p in doc.pages if p.error]
        if r.pages_done or not r.waiting:
            doc.status = m.DocumentStatus.EXTRACTED if not failed else m.DocumentStatus.FAILED
        else:
            doc.status = m.DocumentStatus.UPLOADED
        notes = list(r.errors)
        if failed:
            notes.insert(0, f"{len(failed)} of {len(doc.pages)} page(s) not fully read: pages "
                            + ", ".join(str(p.page_no) for p in failed))
        doc.error = "; ".join(notes) or None
        summary[str(doc.id)] = r.as_dict()
    rebuild_drafts(db, imp)
    imp.status = m.ImportStatus.NEEDS_REVIEW
    imp.progress = {"last_run": summary, "at": utcnow().isoformat()}
    db.flush()
    return summary


# ------------------------------------------------------------------------------ draft building


@dataclass
class _Item:
    """One question stitched across pages."""

    printed_number: Optional[str]
    subject: Optional[str]
    qtype: Optional[str]
    stem: str
    options: Dict[str, Optional[str]]
    has_diagram: bool
    printed_difficulty: Optional[str]
    subtopic: Optional[str]
    confidence: float
    unclear: List[str]
    provenance: List[dict] = field(default_factory=list)
    diagrams: List[dict] = field(default_factory=list)
    section_label: Optional[str] = None  # the section heading printed above it, e.g. "PHY_B"
    group: int = 0  # index of its printed section (a run of questions under one heading/numbering)


_NUM = re.compile(r"\d+")


def _num(x: Optional[str]) -> Optional[int]:
    if not x:
        return None
    mt = _NUM.search(str(x))
    return int(mt.group()) if mt else None


# "PHY_B (5 questions)", "Section A - 20 Questions", "MATH_A: 20 Qs" → the heading without its count.
_LABEL_COUNT = re.compile(r"\s*[(\[\-\u2013\u2014:,]*\s*\d+\s*(?:questions?|qs?\.?|marks?)\b.*$", re.I)


def clean_label(x: Optional[str]) -> Optional[str]:
    """A printed section heading without the question/mark count printed after it."""
    if not x:
        return None
    out = _LABEL_COUNT.sub("", str(x))
    if out.count("(") > out.count(")"):  # "Part II (Numerical, 5 questions)" → "Part II"
        out = out[: out.rfind("(")]
    out = out.strip(" -:()[],\u2013\u2014")
    return out or str(x).strip() or None


def _norm_label(x: Optional[str]) -> str:
    return re.sub(r"[^a-z0-9]", "", (x or "").lower())


_SUBJECT_HINTS = (("phy", "Physics"), ("chem", "Chemistry"), ("math", "Mathematics"), ("maths", "Mathematics"))


def subject_from_label(label: Optional[str]) -> Optional[str]:
    """'PHY_B' / 'Chemistry Part II' / 'MATH_A' → the subject it names, if any."""
    low = (label or "").lower()
    for hint, subject in _SUBJECT_HINTS:
        if hint in low:
            return subject
    return None


class _Grouper:
    """Splits a stream of printed items into sections: a new section starts at a new printed
    heading, a change of subject, or when the numbering goes back (restarts at 1)."""

    def __init__(self) -> None:
        self.group = -1
        self.label: Optional[str] = None
        self.subject: Optional[str] = None
        self.qtype: Optional[str] = None
        self.prev_num: Optional[int] = None

    def place(self, label: Optional[str], subject: Optional[str], number: Optional[int],
              qtype: Optional[str] = None) -> Tuple[int, Optional[str], Optional[str]]:
        new_label = bool(label) and _norm_label(label) != _norm_label(self.label)
        new_subject = bool(subject) and bool(self.subject) and subject != self.subject
        restart = number is not None and self.prev_num is not None and number <= self.prev_num
        # Unlabelled papers: MCQs then numericals of one subject are two sections (JEE A / B).
        new_type = not label and not self.label and bool(qtype) and bool(self.qtype) and qtype != self.qtype
        if self.group < 0 or new_label or new_subject or restart or new_type:
            self.group += 1
            self.label = label or None
            self.subject = subject or subject_from_label(self.label)
            self.qtype = qtype
        else:
            self.subject = self.subject or subject
            self.qtype = self.qtype or qtype
        if number is not None:
            self.prev_num = number
        return self.group, self.label, self.subject


def _stitch(imp: m.PaperImport) -> List[_Item]:
    items: List[_Item] = []
    last_subject: Optional[str] = None
    grouper = _Grouper()
    for doc in imp.documents:
        if doc.kind != m.DocumentKind.QUESTION_PAPER:
            continue
        for page in doc.pages:
            ex = page.extraction
            if not ex:
                continue
            if ex.get("section_header"):
                last_subject = ex["section_header"]
            for q in ex.get("questions", []):
                prov = {"page_id": page.id, "bbox": q.get("bbox")}
                diag = [{"page_id": page.id, "bbox": q["diagram_bbox"]}] if q.get("diagram_bbox") else []
                prev = items[-1] if items else None
                if (
                    q.get("continues_from_previous_page") and prev is not None
                    and (q.get("printed_number") in (None, prev.printed_number))
                ):
                    prev.stem = (prev.stem + "\n" + (q.get("stem") or "")).strip()
                    for k, v in (q.get("options") or {}).items():
                        if v and not prev.options.get(k):
                            prev.options[k] = v
                    prev.has_diagram = prev.has_diagram or q.get("has_diagram", False)
                    prev.confidence = min(prev.confidence, q.get("confidence", 0))
                    prev.unclear += q.get("unclear") or []
                    prev.provenance.append(prov)
                    prev.diagrams += diag
                    prev.qtype = prev.qtype or q.get("question_type")
                    continue
                label = clean_label(q.get("section"))
                subject = q.get("subject") or subject_from_label(label)
                group, glabel, gsubject = grouper.place(label, subject, _num(q.get("printed_number")),
                                                        q.get("question_type"))
                subject = subject or gsubject or last_subject
                if subject:
                    last_subject = subject
                items.append(
                    _Item(
                        printed_number=q.get("printed_number"), subject=subject, qtype=q.get("question_type"),
                        stem=q.get("stem") or "", options=dict(q.get("options") or {}),
                        has_diagram=bool(q.get("has_diagram")), printed_difficulty=q.get("printed_difficulty"),
                        subtopic=q.get("subtopic"), confidence=float(q.get("confidence", 0)),
                        unclear=list(q.get("unclear") or []), provenance=[prov], diagrams=diag,
                        section_label=glabel, group=group,
                    )
                )
    return items


@dataclass
class _Group:
    index: int
    label: Optional[str]
    subject: Optional[str]
    items: List[_Item]

    @property
    def numbers(self) -> List[int]:
        return [n for n in (_num(i.printed_number) for i in self.items) if n is not None]

    @property
    def qtype(self) -> Optional[str]:
        types = [i.qtype for i in self.items if i.qtype]
        return max(set(types), key=types.count) if types else None

    def describe(self) -> str:
        name = self.label or self.subject or f"section {self.index + 1}"
        return f"{name} ({len(self.items)})"


def _groups(items: List[_Item]) -> List[_Group]:
    out: List[_Group] = []
    for it in items:
        if not out or out[-1].index != it.group:
            out.append(_Group(it.group, it.section_label, it.subject, []))
        g = out[-1]
        g.items.append(it)
        if not g.subject and it.subject:
            g.subject = it.subject
    return out


def _base_number(first: Optional[int], start: int, size: int) -> int:
    """The printed number of a section's first slot: 1 when numbering restarts per section,
    start+1 when it runs on through the whole paper, else the first number printed."""
    if first is None:
        return 1
    for base in (1, start + 1):
        if 0 <= first - base < size:
            return base
    return first


def _section_for(g: _Group, bp: s.Blueprint, taken: set) -> Optional[s.Section]:
    """Blueprint section for one printed section: its printed heading if that is a section id,
    else the next free section of the same subject (and type, when known)."""
    if g.label:
        hit = next((sec for sec in bp.sections if _norm_label(sec.section_id) == _norm_label(g.label)), None)
        if hit is not None:
            return hit
    free = [sec for sec in bp.sections if sec.section_id not in taken]
    for want_type in (True, False):
        for sec in free:
            if g.subject and sec.subject.value != g.subject:
                continue
            if want_type and g.qtype and sec.question_type.value != g.qtype:
                continue
            return sec
    return None


def _assign_slots(items: List[_Item], bp: s.Blueprint) -> Tuple[List[Tuple[_Item, Optional[s.Section], Optional[int]]], List[dict]]:
    """Map stitched questions onto blueprint slots. Slot n → question id Qnn.

    Each printed section (heading / numbering run) goes to one blueprint section, and each
    question to the slot of its printed number, so a paper numbered 1-5, 1-20, 1-5 ... lands in
    the right places, numbers are never shifted to fill a gap, and two questions never share a
    slot. Anything that does not fit is reported, never dropped."""
    starts: Dict[str, int] = {}
    total = 0
    for sec in bp.sections:
        starts[sec.section_id] = total
        total += sec.num_questions
    placed: Dict[str, Dict[int, _Item]] = {sec.section_id: {} for sec in bp.sections}
    where: Dict[int, Tuple[Optional[s.Section], Optional[int]]] = {}
    issues: List[dict] = []
    taken: set = set()
    for g in _groups(items):
        sec = _section_for(g, bp, taken)
        if sec is None:
            for it in g.items:
                where[id(it)] = (None, None)
            issues.append(_issue("extra_question", f"{g.describe()} questions: no section of the blueprint is "
                                 "left for them; use the paper's own sections", True))
            continue
        taken.add(sec.section_id)
        slots = placed[sec.section_id]
        nums = g.numbers
        base = _base_number(nums[0] if nums else None, starts[sec.section_id], sec.num_questions)
        cursor = -1
        for it in g.items:
            n = _num(it.printed_number)
            idx = n - base if n is not None else None
            if idx is None or not (0 <= idx < sec.num_questions) or idx in slots:
                why = ("has no printed number" if n is None else
                       f"printed number {n} is already used in {sec.section_id}" if idx is not None and idx in slots else
                       f"printed number {n} is outside {sec.section_id} (1-{sec.num_questions})")
                idx = next((i for i in range(cursor + 1, sec.num_questions) if i not in slots),
                           next((i for i in range(sec.num_questions) if i not in slots), None))
                if idx is None:
                    where[id(it)] = (None, None)
                    issues.append(_issue("extra_question", f"{g.describe()}: question {it.printed_number or '?'} "
                                         f"does not fit; {sec.section_id} is full", True))
                    continue
                issues.append(_issue("number_clash", f"{g.describe()}: question {it.printed_number or '?'} {why}; "
                                     f"placed as {sec.section_id} question {idx + 1}, check it"))
            slots[idx] = it
            cursor = idx
            where[id(it)] = (sec, starts[sec.section_id] + idx + 1)
        if g.qtype and g.qtype != sec.question_type.value:
            issues.append(_issue("type_mismatch_section", f"{g.describe()}: the paper has {g.qtype} questions "
                                 f"but blueprint section {sec.section_id} is {sec.question_type.value}"))
    for sec in bp.sections:
        slots = placed[sec.section_id]
        if not slots:
            if sec.section_id in taken or any(placed[x.section_id] for x in bp.sections):
                issues.append(_issue("section_short", f"section {sec.section_id} has 0 of {sec.num_questions} questions"))
            continue
        top = max(slots)
        missing = [i + 1 for i in range(top) if i not in slots]
        if missing:
            issues.append(_issue("missing_numbers", f"section {sec.section_id}: question(s) "
                                 f"{', '.join(map(str, missing))} were not found on any page; read the pages "
                                 "again or check the scan"))
        if len(slots) < sec.num_questions:
            issues.append(_issue("section_short", f"section {sec.section_id} has {len(slots)} of {sec.num_questions} questions"))
    out = [(it, *where.get(id(it), (None, None))) for it in items]
    return out, issues


def paper_blueprint(items: List[_Item], base: s.Blueprint) -> Optional[s.Blueprint]:
    """A blueprint with the paper's own printed sections (heading, subject, type, size), for
    papers that do not follow the JEE Main layout. None when nothing has been read yet."""
    groups = _groups(items)
    if not groups:
        return None
    marking = base.sections[0].marking.model_dump()
    sections, used, last_subject = [], set(), None
    for g in groups:
        subject = g.subject or last_subject or "Physics"
        last_subject = subject
        qtype = g.qtype or "mcq_single"
        nums = g.numbers
        first = nums[0] if nums else None
        start = sum(x["num_questions"] for x in sections)
        # numbering runs on through the paper (CHEM 26-50) or restarts at 1 in each section
        b = start + 1 if (first and start and first >= start + 1) else 1
        size = max(len(g.items), (max(nums) - b + 1) if nums else 0)
        sid = re.sub(r"[^A-Za-z0-9_\-]", "_", (g.label or "").strip()).strip("_")[:40]
        if not sid or sid in used or len(sid) > 40:
            code = {"Physics": "PHY", "Chemistry": "CHEM", "Mathematics": "MATH"}[subject]
            k = 1
            while f"{code}_{k}" in used:
                k += 1
            sid = f"{code}_{k}"
        used.add(sid)
        sections.append({"section_id": sid, "subject": subject, "question_type": qtype,
                         "num_questions": max(1, size), "max_attempts": None, "marking": marking})
    data = base.model_dump(mode="json")
    data["sections"] = sections
    return s.Blueprint.model_validate(data)


def layout_summary(items: List[_Item]) -> List[dict]:
    """The printed sections as read: heading, subject, question count, first/last number."""
    return [{"label": g.label, "subject": g.subject, "questions": len(g.items),
             "first": (g.numbers or [None])[0], "last": (g.numbers or [None])[-1], "type": g.qtype}
            for g in _groups(items)]


def _key_entries(imp: m.PaperImport) -> List[Tuple[dict, int]]:
    """Answer-key entries in key order, each tagged with its printed section (``_group``)."""
    entries = []
    grouper = _Grouper()
    for doc in imp.documents:
        if doc.kind != m.DocumentKind.ANSWER_KEY:
            continue
        for page in doc.pages:
            for e in (page.extraction or {}).get("entries", []):
                section = clean_label(e.get("section"))
                subject = e.get("subject") or subject_from_label(section)
                group, label, gsubject = grouper.place(section, subject, _num(e.get("printed_number")))
                entries.append(({**e, "_group": group, "_label": label, "_subject": subject or gsubject}, page.id))
    return entries


def _segments_by_numbering(entries: List[Tuple[dict, int]], d_groups: Dict[int, List[m.QuestionDraft]],
                           d_order: List[int]) -> Optional[Dict[int, int]]:
    """Split the key where its numbering goes back (1-20, then 1-5, ...). When that gives as many
    sections as the paper has, and each one's numbers all exist in the paper section at the same
    position, return {id(entry): paper group}; otherwise None."""
    if len(d_order) < 2:
        return None
    segments: List[List[dict]] = [[]]
    prev: Optional[int] = None
    for e, _ in entries:
        n = _num(e.get("printed_number"))
        if n is None:
            return None
        if prev is not None and n <= prev:
            segments.append([])
        segments[-1].append(e)
        prev = n
    if len(segments) != len(d_order):
        return None
    out: Dict[int, int] = {}
    for seg, gi in zip(segments, d_order):
        have = {_num(d.printed_number) for d in d_groups[gi]}
        if not all(_num(e.get("printed_number")) in have for e in seg):
            return None
        out.update({id(e): gi for e in seg})
    return out


def _match_key(drafts: List[m.QuestionDraft], entries: List[Tuple[dict, int]]) -> Tuple[Dict[int, Tuple[dict, int]], List[dict]]:
    """Map key entries to drafts. Both sides are split into printed sections; a key section goes
    to the paper section with the same heading, else the one in the same position (same
    subject), and inside it each entry to the question with the same printed number."""
    issues: List[dict] = []
    d_groups: Dict[int, List[m.QuestionDraft]] = {}
    d_label: Dict[int, Optional[str]] = {}
    d_subject: Dict[int, Optional[str]] = {}
    for d in drafts:
        p = d.field_meta.get("_printed") or {}
        gi = p.get("group", 0)
        d_groups.setdefault(gi, []).append(d)
        d_label.setdefault(gi, p.get("label"))
        d_subject.setdefault(gi, d.fields.get("subject"))
    d_order = sorted(d_groups)
    k_order: List[int] = []
    k_label: Dict[int, Optional[str]] = {}
    k_subject: Dict[int, Optional[str]] = {}
    for e, _ in entries:
        if e["_group"] not in k_label:
            k_order.append(e["_group"])
            k_label[e["_group"]] = e.get("_label")
            k_subject[e["_group"]] = e.get("_subject")

    # key section → paper section
    target: Dict[int, int] = {}
    used: set = set()
    by_order = _segments_by_numbering(entries, d_groups, d_order)
    if by_order is not None:
        # The key's numbering restarts exactly where the paper's sections do, and every number
        # fits: that is the key's real layout, whatever headings the model wrote (a key section
        # running over a page break is often given the next heading on that page).
        for e, _ in entries:
            e["_group"] = by_order[id(e)]
        k_order = sorted(set(by_order.values()))
        k_label = {g: d_label[g] for g in k_order}
        k_subject = {g: d_subject[g] for g in k_order}
    for kg in k_order:
        lab = _norm_label(k_label[kg])
        hit = next((dg for dg in d_order if lab and _norm_label(d_label[dg]) == lab and dg not in used), None)
        if hit is None and len(k_order) == len(d_order):
            pos = d_order[k_order.index(kg)]
            if pos not in used and (not k_subject[kg] or not d_subject[pos] or k_subject[kg] == d_subject[pos]):
                hit = pos
        if hit is None and len(k_order) == 1 and len(d_order) > 1:
            hit = None  # one continuous key for a sectioned paper: matched by number below
        if hit is not None:
            target[kg] = hit
            used.add(hit)

    numbers = [_num(e.get("printed_number")) for e, _ in entries]
    unique = len([n for n in numbers if n is not None]) == len({n for n in numbers if n is not None})
    by_num = {_num(d.printed_number): d for d in drafts if d.printed_number}
    by_slot = {_num(d.question_id): d for d in drafts}
    by_subject_num = {(d.fields.get("subject"), _num(d.printed_number)): d for d in drafts}
    matched: Dict[int, Tuple[dict, int]] = {}
    for (e, page_id), n in zip(entries, numbers):
        d = None
        gi = target.get(e["_group"])
        if gi is not None:
            d = next((x for x in d_groups[gi] if _num(x.printed_number) == n), None)
        if d is None and unique:
            d = by_num.get(n) or by_slot.get(n)
        if d is None and e.get("_subject") and gi is None:
            d = by_subject_num.get((e["_subject"], n))
        where = f" ({e['_label']})" if e.get("_label") else ""
        if d is None:
            issues.append(_issue("key_unmatched", f"answer key entry {e.get('printed_number')!r}{where} matches no question"))
            continue
        if d.id in matched:
            issues.append(_issue("key_duplicate", f"{d.question_id} has more than one answer-key entry", True))
            continue
        matched[d.id] = (e, page_id)
    return matched, issues


def _fmt(x: float) -> str:
    return f"{x:.6f}".rstrip("0").rstrip(".")


def _key_fields(e: dict, qtype: Optional[str]) -> Tuple[dict, List[dict]]:
    """Answer-key entry → correct_answer / tolerance / key_status / accepted_answers."""
    issues: List[dict] = []
    out: dict = {"key_status": "normal", "accepted_answers": []}
    marker = e.get("marker")
    if e.get("range_low") is not None and e.get("range_high") is not None:
        lo, hi = sorted((float(e["range_low"]), float(e["range_high"])))
        out["correct_answer"] = _fmt((lo + hi) / 2)
        out["numerical_tolerance"] = round((hi - lo) / 2, 6)
    else:
        answers = []
        raw = [str(a) for a in (e.get("answers") or [])]
        if qtype and qtype.startswith("mcq"):
            # "C - 5" is read as ["C", "5"]: the letter is the answer, the option's value is noise.
            letters = [a for a in raw if re.fullmatch(r"\s*\(?[A-Da-d]\)?\s*", a)]
            if letters:
                raw = letters
        for a in raw:
            try:
                norm = _normalize_answer(a, s.QuestionType(qtype)) if qtype else a.strip().upper()
                answers.append(norm)
            except ValueError as exc:
                issues.append(_issue("bad_answer", str(exc), True, "correct_answer"))
        if answers:
            out["correct_answer"] = answers[0]
            out["accepted_answers"] = answers[1:]
            if len(answers) > 1:
                out["key_status"] = "multiple_correct"
    if marker in ("bonus", "dropped"):
        out["key_status"] = marker
    return out, issues


def _placeholder_answer(qtype: Optional[str]) -> str:
    return "0" if qtype == "numerical" else "A"


def _clean_text_fields(fields: dict, meta: dict) -> None:
    """Units into one LaTeX span, and any unreadable-glyph placeholder into [unreadable] with the
    field's confidence capped at 0.3 (check_draft then blocks publishing until it is typed in)."""
    if fields.get("question_text"):
        txt, bad = scrub_placeholders(normalize_units(clean_model_text(fields["question_text"])))
        fields["question_text"] = txt
        if bad:
            meta["question_text"]["confidence"] = min(meta["question_text"]["confidence"], 0.3)
    if fields.get("options"):
        opts, bad_any = {}, False
        for k, v in fields["options"].items():
            v, bad = scrub_placeholders(normalize_units(clean_model_text(v)) if v else v)
            opts[k], bad_any = v, bad_any or bad
        fields["options"] = opts
        if bad_any:
            meta["options"]["confidence"] = min(meta["options"]["confidence"], 0.3)


def _unreadable_fields(f: dict) -> List[str]:
    out = []
    if UNREADABLE in (f.get("question_text") or ""):
        out.append("question_text")
    if any(UNREADABLE in (v or "") for v in (f.get("options") or {}).values()):
        out.append("options")
    return out


def check_draft(d: m.QuestionDraft, low_conf: float) -> List[dict]:
    f, meta = d.fields, d.field_meta
    issues: List[dict] = []
    if d.section_id is None:
        issues.append(_issue("no_slot", "question does not fit the blueprint", True))
    if f.get("key_status") in ("bonus", "dropped"):
        pass  # graded without the answer (see services/grading.py)
    elif not f.get("correct_answer"):
        issues.append(_issue("missing_answer", "no answer from the answer key", True, "correct_answer"))
    else:
        try:
            if f.get("question_type"):
                _normalize_answer(str(f["correct_answer"]), s.QuestionType(f["question_type"]))
        except ValueError as exc:
            issues.append(_issue("bad_answer", str(exc), True, "correct_answer"))
    if not f.get("difficulty"):
        issues.append(_issue(
            "missing_difficulty", "difficulty is not printed; set it here or from the question bank", True, "difficulty"))
    if not f.get("subtopic") or not f.get("chapter") or not f.get("topic"):
        note = meta.get("_no_subtopic")
        if note is None:
            msg = "pick the chapter, topic and subtopic"
        elif note.get("proposed"):
            msg = (f"the AI suggested {note['proposed']!r}, which is not in the subject list; "
                   "pick the closest subtopic or add it to the list")
        else:
            msg = "no subtopic in the subject list fits this question; pick the closest one or add it to the list"
        issues.append(_issue("missing_topic", msg, True, "subtopic"))
    if not (f.get("question_text") or "").strip():
        issues.append(_issue("empty_stem", "no question text was read", False, "question_text"))
    for name in _unreadable_fields(f):
        issues.append(_issue(
            "unreadable", f"{name.replace('_', ' ')}: part of it could not be read from the paper and shows as "
            f"{UNREADABLE}; type it in from the page image", True, name))
    if f.get("question_type") == "mcq_single":
        opts = f.get("options") or {}
        n = sum(1 for k in "ABCD" if (opts.get(k) or "").strip())
        if n != 4 and not f.get("has_diagram"):
            issues.append(_issue("options", f"{n} of 4 options were read", False, "options"))
    if meta.get("question_type", {}).get("conflict"):
        issues.append(_issue("type_mismatch", meta["question_type"]["conflict"], False, "question_type"))
    if meta.get("subject", {}).get("conflict"):
        issues.append(_issue("subject_mismatch", meta["subject"]["conflict"], False))
    for name, fm in meta.items():
        if fm.get("source") == "extracted" and fm.get("confidence", 1) < low_conf:
            issues.append(_issue("low_confidence", f"{name} read with low confidence", False, name))
    for name in meta.get("_unclear", {}).get("fields", []):
        # The reader names parts loosely ("stem", "options.D"); once the teacher has retyped that
        # field, the warning about how hard it was to read no longer applies.
        field = _UNCLEAR_FIELD.get(name.split(".")[0], name.split(".")[0])
        if meta.get(field, {}).get("source") == "teacher":
            continue
        label = field.replace("_", " ") + (f" {name.split('.', 1)[1]}" if "." in name else "")
        issues.append(_issue("unclear", f"{label} was hard to read; check it against the page image", False, field))
    return issues


_UNCLEAR_FIELD = {"stem": "question_text", "question": "question_text", "text": "question_text"}


def _shape(bp: s.Blueprint) -> list:
    return [(x.subject.value, x.question_type.value, x.num_questions) for x in bp.sections]


def _page_issues(imp: m.PaperImport) -> List[dict]:
    """Pages that could not be read, were read only in part, or gave nothing: shown on the paper
    (never only in a tooltip), and a page that was not read blocks publishing."""
    out: List[dict] = []
    names = {m.DocumentKind.QUESTION_PAPER: "question paper", m.DocumentKind.ANSWER_KEY: "answer key"}
    for doc in imp.documents:
        name = names.get(doc.kind)
        if name is None:
            continue
        list_key = "entries" if doc.kind == m.DocumentKind.ANSWER_KEY else "questions"
        for p in doc.pages:
            ex = p.extraction or {}
            where = f"{name} page {p.page_no}"
            if p.quality == m.PageQuality.REJECTED:
                out.append(_issue("page_rejected", f"{where} is too blurry or small to read; rescan it", True))
            elif p.extraction is None and not p.error:
                out.append(_issue("page_unread", f"{where} has not been read yet (uploaded after the last "
                                  "reading?); press Read pages", True))
            elif p.error and not ex:
                out.append(_issue("page_failed", f"{where} could not be read ({p.error}); press Retry failed pages", True))
            elif ex.get("incomplete"):
                out.append(_issue("page_partial", f"{where} was read only in part ({len(ex.get(list_key) or [])} "
                                  "found); press Retry failed pages", True))
            elif p.extraction is not None and not ex.get(list_key):
                out.append(_issue("page_empty", f"{where}: nothing was found on it (read as {ex.get('page_kind', 'other')}); "
                                  "check the scan"))
    return out


def printed_marking(imp: m.PaperImport) -> Optional[dict]:
    """The marking scheme printed in the paper's instructions, as read: {correct, incorrect}."""
    for doc in imp.documents:
        if doc.kind != m.DocumentKind.QUESTION_PAPER:
            continue
        for p in doc.pages:
            mk = (p.extraction or {}).get("marking") or {}
            if mk.get("correct") is not None and float(mk["correct"]) > 0:
                incorrect = float(mk.get("incorrect") or 0)
                return {"correct": float(mk["correct"]), "incorrect": -abs(incorrect) or 0.0, "unattempted": 0.0}
    return None


def _fmt_marking(mk: dict) -> str:
    return f"+{_fmt(mk['correct'])} correct, {_fmt(mk['incorrect']) if mk['incorrect'] else '0'} wrong"


def _apply_marking(imp: m.PaperImport, bp: s.Blueprint) -> Tuple[s.Blueprint, Optional[dict]]:
    """Marking for every section: the teacher's, else the one printed on the paper (for a paper
    laid out from its own sections), else the blueprint's. Returns a note saying which is used."""
    if imp.status == m.ImportStatus.PUBLISHED:
        return bp, None
    printed = printed_marking(imp)
    if imp.marking:
        mk = dict(imp.marking)
        note = _issue("marking_teacher", f"marking set by the teacher: {_fmt_marking(mk)} for every question")
    elif printed and imp.blueprint_mode == "from_paper":
        mk = printed
        note = _issue("marking_printed", f"marking read from the paper's instructions: {_fmt_marking(mk)}; "
                                         "change it under Marking if that is wrong")
    else:
        first = bp.sections[0].marking.model_dump() if bp.sections else None
        if first is None:
            return bp, None
        where = ("the paper prints " + _fmt_marking(printed) + ", but the fixed blueprint is used") if printed \
            else "no marking scheme was found on the paper"
        return bp, _issue("marking_default", f"{where}: questions are scored {_fmt_marking(first)}; "
                                             "set the marking under Marking if this paper is scored differently")
    data = bp.model_dump(mode="json")
    for sec in data["sections"]:
        sec["marking"] = {"correct": mk["correct"], "incorrect": mk["incorrect"],
                          "unattempted": mk.get("unattempted", 0.0)}
    out = s.Blueprint.model_validate(data)
    imp.blueprint = out.model_dump(mode="json")
    return out, note


def set_marking(db: Session, imp: m.PaperImport, marking: Optional[dict]) -> None:
    """Teacher's marking for every question (None: back to the printed or blueprint marking)."""
    if imp.status == m.ImportStatus.PUBLISHED or db.get(m.Assessment, imp.assessment_id) is not None:
        raise crud.Conflict("this paper is already published; its marking can no longer change here")
    if marking is not None:
        from app.schemas.assessment import MarkingScheme
        MarkingScheme.model_validate(marking)  # correct > 0, incorrect <= 0
    imp.marking = marking
    rebuild_drafts(db, imp)


def rebuild_drafts(db: Session, imp: m.PaperImport, low_conf: Optional[float] = None) -> None:
    low_conf = import_settings().low_confidence if low_conf is None else low_conf
    items = _stitch(imp)
    bp = s.Blueprint.model_validate(imp.blueprint)
    own = paper_blueprint(items, bp)
    if imp.blueprint_mode == "from_paper" and own is not None and imp.status != m.ImportStatus.PUBLISHED:
        bp = own
        imp.blueprint = own.model_dump(mode="json")
    bp, marking_note = _apply_marking(imp, bp)
    stitched, import_issues = _assign_slots(items, bp)
    import_issues = _page_issues(imp) + import_issues + ([marking_note] if marking_note else [])
    if imp.blueprint_mode != "from_paper" and own is not None and _shape(own) != _shape(bp):
        layout = ", ".join(f"{sec.section_id} {sec.num_questions}" for sec in own.sections)
        import_issues.insert(0, _issue(
            "blueprint_mismatch", f"the printed paper has sections {layout} "
            f"({sum(x.num_questions for x in own.sections)} questions), which differ from the blueprint "
            f"({sum(x.num_questions for x in bp.sections)} questions); use the paper's own sections to keep "
            "its numbering"))

    # A draft follows its printed question (section + number), so a teacher's edits stay with
    # the right question even when its slot changes (e.g. after switching the blueprint).
    by_printed = {(d.field_meta or {}).get("_printed", {}).get("key"): d for d in imp.drafts}
    by_qid = {d.question_id: d for d in imp.drafts}
    claimed: set = set()
    plan = []
    for position, (it, sec, slot) in enumerate(stitched, start=1):
        qid = f"Q{slot:02d}" if slot else f"X{position:02d}"
        pkey = f"{it.group}|{_norm_label(it.section_label)}|{it.printed_number or position}"
        d = by_printed.get(pkey)
        if d is None or d.id in claimed:
            legacy = by_qid.get(qid)
            d = legacy if (legacy is not None and legacy.id not in claimed
                           and not (legacy.field_meta or {}).get("_printed")) else None
        if d is not None:
            claimed.add(d.id)
        plan.append((position, it, sec, qid, pkey, d))
    for d in list(imp.drafts):
        if d.id not in claimed:
            imp.drafts.remove(d)
    renamed = [(d, qid) for _, _, _, qid, _, d in plan if d is not None and d.question_id != qid]
    if renamed:  # two steps, so the unique (import, question_id) never clashes mid-flush
        for d, _ in renamed:
            d.question_id = f"~{d.id}"
        db.flush()
        for d, qid in renamed:
            d.question_id = qid
    db.flush()

    for position, it, sec, qid, pkey, d in plan:
        conf = round(it.confidence, 3)
        prov = it.provenance
        fields: dict = {
            "subject": sec.subject.value if sec else it.subject,
            "question_type": sec.question_type.value if sec else it.qtype,
            "question_text": it.stem,
            "options": {k: it.options.get(k) for k in "ABCD"} if (sec and sec.question_type.value == "mcq_single") else None,
            "has_diagram": it.has_diagram,
            "numerical_tolerance": 0.0,
            "expected_time_seconds": None,
            "difficulty": it.printed_difficulty,
            "subtopic": None, "chapter": None, "topic": None,
            "correct_answer": None, "key_status": "normal", "accepted_answers": [],
        }
        meta: dict = {
            "question_text": {"source": "extracted", "confidence": conf, "provenance": prov},
            "options": {"source": "extracted", "confidence": conf, "provenance": prov},
            "question_type": {"source": "blueprint", "confidence": 1.0},
            "subject": {"source": "blueprint", "confidence": 1.0},
            "diagrams": {"source": "extracted", "confidence": conf, "provenance": it.diagrams},
            "_printed": {"key": pkey, "group": it.group, "label": it.section_label, "number": it.printed_number},
        }
        if it.qtype and sec and it.qtype != sec.question_type.value:
            meta["question_type"]["conflict"] = f"page looks {it.qtype}, blueprint slot is {sec.question_type.value}"
        if it.subject and sec and it.subject != sec.subject.value:
            meta["subject"]["conflict"] = f"page header says {it.subject}, blueprint slot is {sec.subject.value}"
        if it.printed_difficulty:
            meta["difficulty"] = {"source": "printed", "confidence": conf, "provenance": prov}
        found = find_subtopic(it.subtopic, sec.subject.value if sec else None) if it.subtopic else None
        if found:  # name or alias; stored under the canonical names
            _, chapter, topic, subtopic = found.names
            fields.update(subtopic=subtopic, chapter=chapter, topic=topic)
            meta["subtopic"] = {"source": "extracted", "confidence": conf, "provenance": prov}
        elif it.stem:
            meta["_no_subtopic"] = {"proposed": it.subtopic}  # shown in the form's missing-topic note
        if it.unclear:
            meta["_unclear"] = {"fields": sorted(set(it.unclear))}
        _clean_text_fields(fields, meta)

        if d is None:
            d = m.QuestionDraft(question_id=qid, fields={}, field_meta={}, issues=[], review_status=m.ReviewStatus.PENDING)
            imp.drafts.append(d)
        _merge_into(d, fields, meta)
        d.position, d.printed_number, d.section_id = position, it.printed_number, sec.section_id if sec else None
    db.flush()

    # Answer key: matched after drafts exist (needs printed numbers + slots).
    drafts = sorted(imp.drafts, key=lambda d: d.position)
    key_before = _key_signature(drafts)
    entries = _key_entries(imp)
    matched, key_issues = _match_key(drafts, entries)
    has_key = bool(entries)
    for d in drafts:
        f, meta = dict(d.fields), dict(d.field_meta)
        hit = matched.get(d.id)
        if hit is not None:
            e, page_id = hit
            kf, kissues = _key_fields(e, f.get("question_type"))
            prov = [{"page_id": page_id, "bbox": None}]
            for name, value in kf.items():
                if meta.get(name, {}).get("source") != "teacher":
                    f[name] = value
                    meta[name] = {"source": "extracted", "confidence": e.get("confidence", 0), "provenance": prov}
            if kf.get("key_status") in ("bonus", "dropped") and not f.get("correct_answer"):
                f["correct_answer"] = _placeholder_answer(f.get("question_type"))
                meta["correct_answer"] = {"source": "rule", "confidence": 1.0, "note": "placeholder; not used for grading"}
            if e.get("printed_difficulty") and meta.get("difficulty", {}).get("source") not in ("teacher", "printed"):
                f["difficulty"] = e["printed_difficulty"]
                meta["difficulty"] = {"source": "printed", "confidence": e.get("confidence", 0), "provenance": prov}
            d.fields, d.field_meta = f, meta
            d.issues = kissues
        else:
            d.issues = []
        d.issues = d.issues + check_draft(d, low_conf)

    if has_key:
        n_q, n_k = len(drafts), len(entries)
        if n_q != n_k:
            key_issues.append(_issue("key_count", f"answer key has {n_k} entries for {n_q} questions"))
        if drafts and not matched:
            key_issues.insert(0, _issue("key_none_matched", key_mismatch_reason(drafts, entries), True))
    imp.issues = import_issues + key_issues
    if imp.key_approved_at is not None and _key_signature(drafts) != key_before:
        imp.key_approved_at = imp.key_approved_by = None  # the key changed: approve it again
    db.flush()


def key_mismatch_reason(drafts: List[m.QuestionDraft], entries: List[Tuple[dict, int]]) -> str:
    """Why not one key entry found its question: the sections and numbers on both sides."""
    def ranges(pairs) -> str:
        out: Dict[str, List[int]] = {}
        for label, n in pairs:
            if n is not None:
                out.setdefault(label or "no heading", []).append(n)
        return ", ".join(f"{k} {min(v)}-{max(v)}" for k, v in out.items()) or "no numbers"
    key = ranges((e.get("_label"), _num(e.get("printed_number"))) for e, _ in entries)
    paper = ranges(((d.field_meta.get("_printed") or {}).get("label") or d.section_id, _num(d.printed_number))
                   for d in drafts)
    return (f"the answer key has {len(entries)} entries but none matched a question "
            f"(key: {key}; paper: {paper}); check the key's headings and numbers, then press Match key again")


def _key_signature(drafts: List[m.QuestionDraft]) -> list:
    return [(d.question_id, *(str(d.fields.get(k)) for k in GRADING_FIELDS)) for d in drafts]


def _merge_into(d: m.QuestionDraft, fields: dict, meta: dict) -> None:
    """Write freshly extracted values, keeping every field the teacher edited."""
    old_f, old_m = dict(d.fields or {}), dict(d.field_meta or {})
    new_f, new_m = dict(fields), dict(meta)
    for name, fm in old_m.items():
        if fm.get("source") in ("teacher", "bank"):
            new_f[name] = old_f.get(name)
            new_m[name] = fm
            if name == "subtopic":
                for dep in ("chapter", "topic"):
                    new_f[dep] = old_f.get(dep)
    # Answer-key fields are re-applied after matching; keep earlier key values until then.
    for name in ("correct_answer", "numerical_tolerance", "key_status", "accepted_answers"):
        if name in old_m and name not in new_m:
            new_f[name], new_m[name] = old_f.get(name), old_m[name]
    if new_f != old_f and d.review_status == m.ReviewStatus.APPROVED and old_f:
        changed = [k for k in new_f if new_f.get(k) != old_f.get(k) and old_m.get(k, {}).get("source") != "teacher"]
        if changed:
            d.review_status = m.ReviewStatus.PENDING  # re-extraction changed something: review again
    d.fields, d.field_meta = new_f, new_m


# ------------------------------------------------------------------------------------ review


def update_draft(db: Session, imp: m.PaperImport, question_id: str, changes: dict, approve: Optional[bool],
                 reviewer: Optional[str]) -> m.QuestionDraft:
    d = next((x for x in imp.drafts if x.question_id == question_id), None)
    if d is None:
        raise crud.NotFound(f"{question_id} not found in import {imp.id}")
    unknown = set(changes) - set(EDITABLE_FIELDS)
    if unknown:
        raise crud.Conflict(f"cannot edit {sorted(unknown)}")
    f, meta = dict(d.fields), dict(d.field_meta)
    for name, value in changes.items():
        if name == "subtopic" and value is not None:
            found = find_subtopic(value)  # name or alias, matched case-insensitively
            if found is None:
                raise crud.Conflict(f"unknown subtopic {value!r}")
            subj, chapter, topic, value = found.names
            if f.get("subject") and subj != f["subject"]:
                raise crud.Conflict(f"{value} is a {subj} subtopic, this question is {f['subject']}")
            f["chapter"], f["topic"] = chapter, topic
            meta["chapter"] = meta["topic"] = {"source": "teacher", "confidence": 1.0}
        f[name] = value
        meta[name] = {"source": "teacher", "confidence": 1.0, "by": reviewer, "at": utcnow().isoformat()}
    d.fields, d.field_meta = f, meta
    if set(changes) & set(GRADING_FIELDS):
        imp.key_approved_at = imp.key_approved_by = None  # a key edit needs the key approved again
    if changes:
        d.review_status = m.ReviewStatus.EDITED
    d.issues = [i for i in d.issues if i["code"] in ("key_duplicate",)] + check_draft(d, import_settings().low_confidence)
    if approve:
        blockers = [i for i in d.issues if i["severity"] == "blocker"]
        if blockers:
            raise crud.Conflict(f"{question_id} cannot be approved yet: " + "; ".join(i["message"] for i in blockers))
        d.review_status = m.ReviewStatus.APPROVED
        d.reviewed_by, d.reviewed_at = reviewer, utcnow()
    elif approve is False:
        d.review_status = m.ReviewStatus.EDITED if changes else m.ReviewStatus.PENDING
    db.flush()
    return d


def approve_key(db: Session, imp: m.PaperImport, reviewer: Optional[str]) -> None:
    if not _key_entries(imp) and not any(
        d.field_meta.get("correct_answer", {}).get("source") == "teacher" for d in imp.drafts
    ):
        raise crud.Conflict("no answer key has been extracted or entered yet")
    imp.key_approved_by, imp.key_approved_at = reviewer, utcnow()
    db.flush()


def bulk_set(db: Session, imp: m.PaperImport, question_ids: List[str], changes: dict, reviewer: Optional[str]) -> int:
    allowed = {"difficulty", "expected_time_seconds"}
    if set(changes) - allowed:
        raise crud.Conflict(f"bulk edit supports only {sorted(allowed)}")
    n = 0
    for qid in question_ids:
        update_draft(db, imp, qid, changes, None, reviewer)
        n += 1
    return n


def approve_clean(db: Session, imp: m.PaperImport, reviewer: Optional[str], min_confidence: float = 0.9) -> int:
    """Approve every draft with no issues at all whose extracted fields are all ≥ min_confidence."""
    n = 0
    for d in imp.drafts:
        if d.review_status == m.ReviewStatus.APPROVED or d.issues:
            continue
        confs = [fm.get("confidence", 1) for fm in d.field_meta.values() if fm.get("source") == "extracted"]
        if all(c >= min_confidence for c in confs):
            d.review_status, d.reviewed_by, d.reviewed_at = m.ReviewStatus.APPROVED, reviewer, utcnow()
            n += 1
    db.flush()
    return n


# ------------------------------------------------------------------------------------ publish


def blockers(imp: m.PaperImport) -> List[str]:
    out = [i["message"] for i in imp.issues if i["severity"] == "blocker"]
    if not imp.drafts:
        out.append("no questions extracted yet")
    if imp.key_approved_at is None:
        out.append("the answer key has not been approved as a whole")
    for d in imp.drafts:
        for i in d.issues:
            if i["severity"] == "blocker":
                out.append(f"{d.question_id}: {i['message']}")
        if d.review_status != m.ReviewStatus.APPROVED:
            out.append(f"{d.question_id}: not approved")
    return out


def _to_question(d: m.QuestionDraft) -> s.Question:
    f = d.fields
    answer = f.get("correct_answer")
    if answer in (None, "") and f.get("key_status") in ("bonus", "dropped"):
        answer = _placeholder_answer(f.get("question_type"))  # stored, never used for grading
    return s.Question.model_validate({
        "question_id": d.question_id, "section_id": d.section_id, "question_type": f["question_type"],
        "chapter": f["chapter"], "topic": f["topic"], "subtopic": f["subtopic"], "difficulty": f["difficulty"],
        "correct_answer": str(answer) if answer is not None else None, "numerical_tolerance": float(f.get("numerical_tolerance") or 0),
        "expected_time_seconds": f.get("expected_time_seconds"), "question_text": f.get("question_text"),
    })


def _difficulty_source(d: m.QuestionDraft) -> m.DifficultySource:
    src = d.field_meta.get("difficulty", {}).get("source")
    return {"printed": m.DifficultySource.PRINTED, "bank": m.DifficultySource.BANK}.get(src, m.DifficultySource.TEACHER)


@dataclass
class PublishResult:
    assessment_id: str
    created: bool
    questions: int
    regraded_sittings: List[int]
    reprocessed: List[int]
    changed_questions: List[str]


def publish(
    db: Session, storage: Storage, claude: Optional[Claude], settings: Settings, imp: m.PaperImport,
    publisher: Optional[str], confirm_regrade: bool = False,
) -> PublishResult:
    problems = blockers(imp)
    if problems:
        raise crud.Conflict("cannot publish yet: " + " | ".join(problems[:15]))
    bp = s.Blueprint.model_validate(imp.blueprint)
    drafts = sorted(imp.drafts, key=lambda d: d.position)
    try:
        questions = [_to_question(d) for d in drafts]
    except ValidationError as exc:
        raise crud.Conflict(f"a question failed validation: {exc}") from exc

    paper = db.get(m.Assessment, imp.assessment_id)
    created = paper is None
    changed: List[str] = []
    if created:
        paper = crud.create_assessment(db, imp.assessment_id, bp, questions, title=imp.title)
    else:
        if paper.blueprint != bp.model_dump(mode="json"):
            raise crud.Conflict(f"{imp.assessment_id} exists with a different blueprint")
        stored = {q.question_id: q for q in paper.questions}
        metas = grading.metas_for(db, [q.id for q in paper.questions])
        n_sittings = db.scalar(select(func.count()).select_from(m.Sitting).where(m.Sitting.assessment_id == paper.id))
        grading_changes = []
        for d, q in zip(drafts, questions):
            row = stored.get(q.question_id)
            if row is None:
                continue
            meta = metas.get(row.id)
            before = (row.correct_answer, row.numerical_tolerance,
                      meta.key_status.value if meta else "normal", list(meta.accepted_answers) if meta else [])
            after = (q.correct_answer, q.numerical_tolerance, d.fields.get("key_status") or "normal",
                     list(d.fields.get("accepted_answers") or []))
            if before != after:
                grading_changes.append(q.question_id)
        if grading_changes and n_sittings and not confirm_regrade:
            raise crud.Conflict(
                f"{n_sittings} sitting(s) already exist and the key changed for {', '.join(grading_changes)}; "
                "publish again with confirm_regrade to re-grade them"
            )
        changed = grading_changes
        for q in questions:
            row = stored.get(q.question_id)
            sec = bp.section(q.section_id)
            if row is None:
                row = m.Question(question_id=q.question_id, assessment_id=paper.id)
                paper.questions.append(row)
            row.section_id, row.subject, row.question_type = q.section_id, sec.subject, q.question_type
            row.chapter, row.topic, row.subtopic, row.difficulty = q.chapter, q.topic, q.subtopic, q.difficulty
            row.correct_answer, row.numerical_tolerance = q.correct_answer, q.numerical_tolerance
            row.expected_time_seconds, row.question_text = q.expected_time_seconds, q.question_text
        if imp.title:
            paper.title = imp.title
        db.flush()

    rows = {q.question_id: q for q in paper.questions}
    metas = grading.metas_for(db, [q.id for q in rows.values()])
    for d in drafts:
        row = rows[d.question_id]
        meta = metas.get(row.id) or m.QuestionMeta(question_pk=row.id)
        meta.options = d.fields.get("options")
        meta.assets = d.field_meta.get("diagrams", {}).get("provenance") or []
        meta.accepted_answers = list(d.fields.get("accepted_answers") or [])
        meta.key_status = m.KeyStatus(d.fields.get("key_status") or "normal")
        meta.difficulty_source = _difficulty_source(d)
        meta.import_id = imp.id
        db.add(meta)
    db.flush()

    regraded = grading.regrade_paper(db, paper.id)
    reprocessed: List[int] = []
    if regraded:
        from app.services import pipeline  # local import: pipeline pulls in the whole analysis stack

        for sitting in regraded:
            if sitting.processed_at is not None:
                pipeline.process_sitting(db, storage, claude, settings, crud.get_sitting(db, sitting.id), rebuild=True)
                reprocessed.append(sitting.id)

    imp.status = m.ImportStatus.PUBLISHED
    imp.published_at, imp.published_by = utcnow(), publisher
    db.flush()
    return PublishResult(paper.id, created, len(drafts), [x.id for x in regraded], reprocessed, changed)
