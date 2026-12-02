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
from app.services.paper_text import UNREADABLE, normalize_units, scrub_placeholders
from app.storage import Storage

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


def create_import(db: Session, assessment_id: str, title: Optional[str], blueprint: s.Blueprint) -> m.PaperImport:
    active = db.scalar(
        select(m.PaperImport).where(
            m.PaperImport.assessment_id == assessment_id, m.PaperImport.status != m.ImportStatus.PUBLISHED
        )
    )
    if active is not None:
        raise crud.Conflict(f"an unpublished import for {assessment_id} already exists (id {active.id})")
    paper = db.get(m.Assessment, assessment_id)
    if paper is not None and paper.blueprint != blueprint.model_dump(mode="json"):
        raise crud.Conflict(f"{assessment_id} already exists with a different blueprint")
    imp = m.PaperImport(
        assessment_id=assessment_id, title=title, blueprint=blueprint.model_dump(mode="json"),
        status=m.ImportStatus.DRAFT, issues=[], progress={},
    )
    db.add(imp)
    db.flush()
    return imp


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
    try:
        path = storage.local_path(uri)
        return path.stat().st_size if path else 0
    except (OSError, ValueError):
        return 0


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
) -> dict:
    imp.status = m.ImportStatus.EXTRACTING
    db.flush()
    summary: Dict[str, dict] = {}
    for doc in imp.documents:
        if kinds and doc.kind not in kinds:
            continue
        doc.status = m.DocumentStatus.EXTRACTING
        r = paper_extraction.extract_document(db, storage, claude, doc, force=force, on_page=on_page)
        if r.pages_done or not r.waiting:
            doc.status = m.DocumentStatus.EXTRACTED if not r.pages_failed else m.DocumentStatus.FAILED
        else:
            doc.status = m.DocumentStatus.UPLOADED
        doc.error = "; ".join(r.errors) or None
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


def _stitch(imp: m.PaperImport) -> List[_Item]:
    items: List[_Item] = []
    last_subject: Optional[str] = None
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
                subject = q.get("subject") or last_subject
                if q.get("subject"):
                    last_subject = q["subject"]
                items.append(
                    _Item(
                        printed_number=q.get("printed_number"), subject=subject, qtype=q.get("question_type"),
                        stem=q.get("stem") or "", options=dict(q.get("options") or {}),
                        has_diagram=bool(q.get("has_diagram")), printed_difficulty=q.get("printed_difficulty"),
                        subtopic=q.get("subtopic"), confidence=float(q.get("confidence", 0)),
                        unclear=list(q.get("unclear") or []), provenance=[prov], diagrams=diag,
                    )
                )
    return items


def _assign_slots(items: List[_Item], bp: s.Blueprint) -> Tuple[List[Tuple[_Item, Optional[s.Section], Optional[int]]], List[dict]]:
    """Map stitched questions, in paper order, onto blueprint slots. Slot n → question id Qnn."""
    sections = bp.sections
    starts, total = [], 0
    for sec in sections:
        starts.append(total)
        total += sec.num_questions
    used = [0] * len(sections)
    cur = 0
    out, issues = [], []
    for it in items:
        # Advance when the section is full, or the question clearly belongs to a later section.
        def fits(i: int) -> bool:
            sec = sections[i]
            if used[i] >= sec.num_questions:
                return False
            if it.subject and sec.subject.value != it.subject:
                return False
            if it.qtype and sec.question_type.value != it.qtype:
                return False
            return True

        target = next((i for i in range(cur, len(sections)) if fits(i)), None)
        if target is None:  # loosen: ignore the type hint, then the subject hint
            target = next(
                (i for i in range(cur, len(sections)) if used[i] < sections[i].num_questions
                 and (not it.subject or sections[i].subject.value == it.subject)), None)
        if target is None:
            target = next((i for i in range(cur, len(sections)) if used[i] < sections[i].num_questions), None)
        if target is None:
            out.append((it, None, None))
            issues.append(_issue("extra_question", f"question {it.printed_number or '?'} does not fit the blueprint", True))
            continue
        for skipped in range(cur, target):
            if used[skipped] < sections[skipped].num_questions:
                issues.append(_issue(
                    "section_short",
                    f"section {sections[skipped].section_id} has {used[skipped]} of "
                    f"{sections[skipped].num_questions} questions",
                ))
        cur = target
        used[target] += 1
        out.append((it, sections[target], starts[target] + used[target]))
    for i in range(cur, len(sections)):
        if used[i] < sections[i].num_questions and (used[i] or i > cur):
            issues.append(_issue(
                "section_short",
                f"section {sections[i].section_id} has {used[i]} of {sections[i].num_questions} questions",
            ))
    return out, issues


def _key_entries(imp: m.PaperImport) -> List[Tuple[dict, int]]:
    entries = []
    for doc in imp.documents:
        if doc.kind != m.DocumentKind.ANSWER_KEY:
            continue
        for page in doc.pages:
            for e in (page.extraction or {}).get("entries", []):
                entries.append((e, page.id))
    return entries


_NUM = re.compile(r"\d+")


def _num(x: Optional[str]) -> Optional[int]:
    if not x:
        return None
    mt = _NUM.search(x)
    return int(mt.group()) if mt else None


def _match_key(drafts: List[m.QuestionDraft], entries: List[Tuple[dict, int]]) -> Tuple[Dict[int, Tuple[dict, int]], List[dict]]:
    """Map key entries to drafts: by (subject, printed number) when the key restarts numbering per
    subject, else by printed number, else by slot number."""
    issues: List[dict] = []
    numbers = [_num(e.get("printed_number")) for e, _ in entries]
    unique = len([n for n in numbers if n is not None]) == len({n for n in numbers if n is not None})
    by_subject_num = {(d.fields.get("subject"), _num(d.printed_number)): d for d in drafts}
    by_num = {_num(d.printed_number): d for d in drafts if d.printed_number}
    by_slot = {_num(d.question_id): d for d in drafts}
    matched: Dict[int, Tuple[dict, int]] = {}
    for (e, page_id), n in zip(entries, numbers):
        d = None
        if e.get("subject"):
            d = by_subject_num.get((e["subject"], n))
        if d is None and unique:
            d = by_num.get(n) or by_slot.get(n)
        if d is None:
            issues.append(_issue("key_unmatched", f"answer key entry {e.get('printed_number')!r} matches no question"))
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
        for a in e.get("answers") or []:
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
        txt, bad = scrub_placeholders(normalize_units(fields["question_text"]))
        fields["question_text"] = txt
        if bad:
            meta["question_text"]["confidence"] = min(meta["question_text"]["confidence"], 0.3)
    if fields.get("options"):
        opts, bad_any = {}, False
        for k, v in fields["options"].items():
            v, bad = scrub_placeholders(normalize_units(v) if v else v)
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
        issues.append(_issue("unclear", f"{name} was hard to read", False, name))
    return issues


def rebuild_drafts(db: Session, imp: m.PaperImport, low_conf: Optional[float] = None) -> None:
    low_conf = import_settings().low_confidence if low_conf is None else low_conf
    bp = s.Blueprint.model_validate(imp.blueprint)
    stitched, import_issues = _assign_slots(_stitch(imp), bp)
    existing = {d.question_id: d for d in imp.drafts}
    keep: set = set()

    for position, (it, sec, slot) in enumerate(stitched, start=1):
        qid = f"Q{slot:02d}" if slot else f"X{position:02d}"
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

        d = existing.get(qid)
        if d is None:
            d = m.QuestionDraft(question_id=qid, fields={}, field_meta={}, issues=[], review_status=m.ReviewStatus.PENDING)
            imp.drafts.append(d)
        _merge_into(d, fields, meta)
        d.position, d.printed_number, d.section_id = position, it.printed_number, sec.section_id if sec else None
        keep.add(qid)

    for qid, d in existing.items():
        if qid not in keep:
            imp.drafts.remove(d)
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
    imp.issues = import_issues + key_issues
    if imp.key_approved_at is not None and _key_signature(drafts) != key_before:
        imp.key_approved_at = imp.key_approved_by = None  # the key changed: approve it again
    db.flush()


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
