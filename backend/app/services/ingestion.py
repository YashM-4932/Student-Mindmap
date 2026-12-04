"""Assessment ingestion (roadmap Step 4).

``ingest_sitting`` stores one validated ``Assessment`` payload (one student × one paper):

1. The student must already exist (404 otherwise).
2. The paper is created on first upload. On later uploads every question in the payload
   must match the stored paper exactly, so two students can never disagree about the
   answer key (409 otherwise).
3. Duplicate protection on (student_id, assessment_id):
     * same payload again (same SHA-256)  → idempotent, returns the existing sitting
     * different payload for same pair     → 409 (delete the sitting first to replace it)
4. Everything happens in one transaction owned by the caller.
5. L0: the accepted payload (canonical JSON) is archived in file storage and its URI saved
   on the sitting. If archiving fails the data is still ingested and a warning returned.
"""

from __future__ import annotations

import hashlib
import json
import logging
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

from sqlalchemy.orm import Session

from app import crud
from app import models as m
from app import schemas as s
from app.data.concepts import resolve
from app.storage import Storage, StorageError

log = logging.getLogger(__name__)

# Question fields compared when a paper already exists.
_QUESTION_FIELDS = (
    "section_id", "question_type", "chapter", "topic", "subtopic", "difficulty",
    "correct_answer", "numerical_tolerance", "expected_time_seconds",
)


@dataclass
class IngestResult:
    sitting: m.Sitting
    created: bool  # False = identical payload was already stored
    paper_created: bool
    questions: int
    attempted: int
    correct: int
    rough_work_refs: int
    warnings: List[str] = field(default_factory=list)


def canonical_json(a: s.Assessment) -> bytes:
    return json.dumps(a.model_dump(mode="json"), sort_keys=True, separators=(",", ":")).encode("utf-8")


def payload_hash(a: s.Assessment) -> str:
    return hashlib.sha256(canonical_json(a)).hexdigest()


def _question_diffs(stored: m.Question, incoming: s.Question) -> List[str]:
    diffs = []
    for f in _QUESTION_FIELDS:
        a, b = getattr(stored, f), getattr(incoming, f)
        a = a.value if hasattr(a, "value") else a
        b = b.value if hasattr(b, "value") else b
        if a != b:
            diffs.append(f"{f}: stored={a!r} incoming={b!r}")
    return diffs


def _ensure_paper(db: Session, a: s.Assessment) -> bool:
    """Create the paper if new; otherwise verify the payload matches it. Returns True if created."""
    try:
        paper = crud.get_assessment(db, a.assessment_id)
    except crud.NotFound:
        crud.create_assessment(
            db, a.assessment_id, a.blueprint, [it.question for it in a.items],
            title=a.title, schema_version=a.schema_version,
        )
        return True

    problems: List[str] = []
    if paper.blueprint != a.blueprint.model_dump(mode="json"):
        problems.append("blueprint differs from the stored paper")
    stored: Dict[str, m.Question] = {q.question_id: q for q in paper.questions}
    for it in a.items:
        q = stored.get(it.question.question_id)
        if q is None:
            problems.append(f"{it.question.question_id}: not part of stored paper {a.assessment_id}")
            continue
        diffs = _question_diffs(q, it.question)
        if diffs:
            problems.append(f"{it.question.question_id}: " + "; ".join(diffs))
    if problems:
        raise crud.Conflict(f"payload does not match stored paper {a.assessment_id}: " + " | ".join(problems[:10]))
    return False


def original_uri(raw_uri: str, ext: str) -> str:
    """Where the uploaded file is kept, beside the canonical payload: <sha>.original.<ext>."""
    return raw_uri.rsplit(".", 1)[0] + f".original.{ext}"


def ingest_sitting(db: Session, a: s.Assessment, storage: Optional[Storage] = None,
                   original: Optional[Tuple[bytes, str]] = None) -> IngestResult:
    """``original``: the uploaded bytes and their type ("json" / "csv"), kept as received in L0
    beside the canonical payload (the canonical form is what the hash and re-imports use)."""
    crud.get_student(db, a.student_id)  # NotFound → 404
    canonical = canonical_json(a)
    digest = hashlib.sha256(canonical).hexdigest()

    existing = crud.find_sitting(db, a.student_id, a.assessment_id)
    if existing is not None:
        if existing.payload_sha256 == digest:
            return _summarise(db, existing, created=False, paper_created=False)
        raise crud.Conflict(
            f"{a.student_id} already has a different submission for {a.assessment_id}; "
            "delete it first to replace it"
        )

    paper_created = _ensure_paper(db, a)

    warnings: List[str] = []
    raw_uri = None
    if storage is not None:
        try:
            key = f"raw/sittings/{a.student_id}/{a.assessment_id}/{digest}.json"
            raw_uri = storage.put(key, canonical)
            if original is not None:
                storage.put(original_uri(key, original[1]), original[0])
        except StorageError as exc:
            log.warning("could not archive raw payload for %s/%s: %s", a.student_id, a.assessment_id, exc)
            warnings.append("raw payload could not be archived (L0); the assessment was still ingested")

    sitting = crud.create_sitting(
        db, a.student_id, a.assessment_id, a.taken_at, schema_version=a.schema_version, payload_sha256=digest
    )
    sitting.raw_payload_uri = raw_uri
    for it in a.items:
        att = crud.create_question_attempt(db, sitting, it.question.question_id, it.attempt, it.is_correct)
        if it.rough_work:
            crud.create_rough_work(
                db, att, uri=it.rough_work.uri, filename=it.rough_work.filename, page=it.rough_work.page or 1
            )
    result = _summarise(db, sitting, created=True, paper_created=paper_created)
    result.warnings = warnings + unmapped_concepts(a.blueprint, [it.question for it in a.items])
    return result


def unmapped_concepts(bp: s.Blueprint, questions: List[s.Question], limit: int = 10) -> List[str]:
    """Warnings for chapter/topic/subtopic names the taxonomy does not know.

    Such questions are still accepted and tracked in memory under provisional ids (one per
    distinct name, case-insensitive), so nothing is lost; adding the names to the taxonomy as
    nodes or aliases and rebuilding memory folds that history into the real concepts."""
    found: Dict[str, List[str]] = {}
    for q in questions:
        sec = bp.section(q.section_id)
        if sec is None:
            continue
        r = resolve(sec.subject.value, q.chapter, q.topic, q.subtopic)
        if r.unmapped:
            found.setdefault(f"{r.label('subtopic')} (not in taxonomy: {', '.join(r.unmapped)})", []).append(q.question_id)
        elif r.note:
            found.setdefault(f"{r.note}; filed under {r.label('subtopic')}", []).append(q.question_id)
    out = [f"concept {path}: {', '.join(qids)}" for path, qids in found.items()]
    return out[:limit] + ([f"...and {len(out) - limit} more concept warnings"] if len(out) > limit else [])


def _summarise(db: Session, sitting: m.Sitting, created: bool, paper_created: bool) -> IngestResult:
    sitting = crud.get_sitting(db, sitting.id)
    attempts = sitting.attempts
    return IngestResult(
        sitting=sitting,
        created=created,
        paper_created=paper_created,
        questions=len(attempts),
        attempted=sum(1 for x in attempts if x.student_answer is not None),
        correct=sum(1 for x in attempts if x.is_correct),
        rough_work_refs=sum(len(x.rough_work) for x in attempts),
    )


def add_questions(db: Session, assessment_id: str, questions: List[s.Question]) -> Dict[str, int]:
    """Attach questions to an existing paper. Identical re-sends are no-ops; changed ones → 409."""
    paper = crud.get_assessment(db, assessment_id)
    bp = s.Blueprint.model_validate(paper.blueprint)
    stored = {q.question_id: q for q in paper.questions}

    seen = set()
    added = unchanged = 0
    for q in questions:
        if q.question_id in seen:
            raise crud.Conflict(f"{q.question_id} appears twice in request")
        seen.add(q.question_id)
        sec = bp.section(q.section_id)
        if sec is None:
            raise crud.Conflict(f"{q.question_id}: unknown section_id {q.section_id}")
        if q.question_type != sec.question_type:
            raise crud.Conflict(f"{q.question_id}: question_type does not match section {sec.section_id}")
        if q.question_id in stored:
            diffs = _question_diffs(stored[q.question_id], q)
            if diffs:
                raise crud.Conflict(f"{q.question_id} already exists with different data: " + "; ".join(diffs))
            unchanged += 1
            continue
        in_section = sum(1 for x in paper.questions if x.section_id == sec.section_id)
        if in_section >= sec.num_questions:
            raise crud.Conflict(f"section {sec.section_id} is full ({sec.num_questions} questions)")
        paper.questions.append(
            m.Question(
                question_id=q.question_id, section_id=q.section_id, subject=sec.subject,
                question_type=q.question_type, chapter=q.chapter, topic=q.topic, subtopic=q.subtopic,
                difficulty=q.difficulty, correct_answer=q.correct_answer,
                numerical_tolerance=q.numerical_tolerance, expected_time_seconds=q.expected_time_seconds,
                question_text=q.question_text, question_image_url=q.question_image_url,
            )
        )
        added += 1
    db.flush()
    return {"added": added, "unchanged": unchanged, "total": len(paper.questions)}
