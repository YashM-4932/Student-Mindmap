"""Student dashboard: exam-player event logging + the bento dashboard payload."""

from __future__ import annotations

from typing import List, Optional, Tuple

from fastapi import APIRouter, Depends, Response, status
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app import crud
from app import models as m
from app.db import get_db
from app.schemas.api import RoughWorkOut
from app.schemas.events import ExamEventBatchIn, ExamEventBatchOut
from app.services import exam_analytics, fusion, memory
from app.services.event_replay import attempt_fields, replay

router = APIRouter(tags=["dashboard"])
SITTING = "/students/{student_id}/sittings/{assessment_id}"


def _events(db: Session, student_id: str, assessment_id: str) -> List[m.ExamEvent]:
    return list(db.scalars(
        select(m.ExamEvent)
        .where(m.ExamEvent.student_id == student_id, m.ExamEvent.assessment_id == assessment_id)
        .order_by(m.ExamEvent.client_seq)
    ))


def _store_new(db: Session, student_id: str, assessment_id: str, batch: ExamEventBatchIn) -> int:
    """Add the batch's events whose sequence numbers are not stored yet; returns how many."""
    seqs = [e.seq for e in batch.events]
    existing = set(db.scalars(
        select(m.ExamEvent.client_seq).where(
            m.ExamEvent.student_id == student_id, m.ExamEvent.assessment_id == assessment_id,
            m.ExamEvent.client_seq.in_(seqs),
        )
    ))
    stored = 0
    for e in batch.events:
        if e.seq in existing:
            continue
        existing.add(e.seq)
        db.add(m.ExamEvent(
            student_id=student_id, assessment_id=assessment_id, client_seq=e.seq, at_ms=e.at_ms,
            event_type=e.type, question_id=e.question_id, previous_answer=e.previous_answer,
            new_answer=e.new_answer, payload=e.payload,
        ))
        stored += 1
    return stored


@router.post(SITTING + "/events", response_model=ExamEventBatchOut)
def post_events(student_id: str, assessment_id: str, batch: ExamEventBatchIn, response: Response,
                db: Session = Depends(get_db)) -> ExamEventBatchOut:
    """Append exam-player events. Safe to retry: sequence numbers already stored are skipped.

    Works before the sitting exists, so the player can stream events during the exam."""
    crud.get_student(db, student_id)
    stored = _store_new(db, student_id, assessment_id, batch)
    try:
        db.commit()
    except IntegrityError:
        # A concurrent retry of the same batch stored some of these sequence numbers first:
        # start again; the second pass skips what the other request stored.
        db.rollback()
        stored = _store_new(db, student_id, assessment_id, batch)
        db.commit()
    total = db.scalar(select(func.count()).select_from(m.ExamEvent).where(
        m.ExamEvent.student_id == student_id, m.ExamEvent.assessment_id == assessment_id))
    response.status_code = status.HTTP_201_CREATED if stored else status.HTTP_200_OK
    return ExamEventBatchOut(student_id=student_id, assessment_id=assessment_id, received=len(batch.events),
                             stored=stored, total=total or 0)


@router.get(SITTING + "/events/attempts")
def events_as_attempts(student_id: str, assessment_id: str, db: Session = Depends(get_db)) -> dict:
    """Per-question ``Attempt`` telemetry derived from the event log.

    The online player can use this to fill ``time_spent_seconds``, ``visits``, ``answer_history`` …
    in the v1 Assessment payload, so the upload and the event log always agree."""
    crud.get_student(db, student_id)
    events = _events(db, student_id, assessment_id)
    if not events:
        raise crud.NotFound(f"no exam events for {student_id} on {assessment_id}")
    tl = replay(events)
    return {
        "student_id": student_id, "assessment_id": assessment_id, "events": len(events),
        "submitted": tl.submitted, "exam_end_seconds": tl.exam_end_ms // 1000,
        "focus_lost_seconds": tl.focus_lost_ms // 1000, "idle_seconds": tl.idle_ms // 1000,
        "questions": {qid: attempt_fields(tl, qid) for qid in sorted(tl.questions)},
    }


def _easy_history(db: Session, sitting: m.Sitting) -> Optional[Tuple[int, int]]:
    """(correct, attempted) on Easy questions in this student's earlier processed sittings."""
    rows = db.execute(
        select(m.SessionDigest.metrics)
        .join(m.Sitting, m.Sitting.id == m.SessionDigest.sitting_id)
        .where(m.Sitting.student_id == sitting.student_id, m.Sitting.taken_at < sitting.taken_at)
    ).scalars()
    correct = attempted = 0
    for metrics in rows:
        easy = (metrics or {}).get("difficulty", {}).get("easy") or {}
        correct += int(easy.get("correct") or 0)
        attempted += int(easy.get("attempted") or 0)
    return (correct, attempted) if attempted else None


@router.get(SITTING + "/dashboard")
def sitting_dashboard(student_id: str, assessment_id: str, db: Session = Depends(get_db)) -> dict:
    """Everything the bento dashboard and its drill-down drawers show, computed in Python.

    Works before the AI pipeline has run (diagnosis-based parts are then empty and flagged)."""
    sitting = crud.get_sitting_for(db, student_id, assessment_id)
    diagnoses = fusion.diagnoses_for(db, sitting)
    analytics = exam_analytics.compute(
        sitting, diagnoses, events=_events(db, student_id, assessment_id), easy_history=_easy_history(db, sitting),
    )
    profile = memory.profile(db, student_id)
    recurring = [i for i in profile["insights"] if i["status"] in ("open", "improving")][:6]
    rough_work = {
        a.question.question_id: [
            url for r in sorted(a.rough_work, key=lambda r: r.page)
            if (url := RoughWorkOut.of(r, student_id, assessment_id, a.question.question_id).file_url)
        ]
        for a in sitting.attempts if a.rough_work
    }
    return {
        "student_id": student_id,
        "assessment_id": assessment_id,
        "title": sitting.assessment.title or assessment_id,
        "taken_at": sitting.taken_at.isoformat(),
        "processed": sitting.processed_at is not None,
        **analytics,
        "rough_work": {k: v for k, v in rough_work.items() if v},
        "recurring_patterns": recurring,
    }
