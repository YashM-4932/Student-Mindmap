"""Retry rough-work pages that are still waiting for AI analysis.

A page stays ``uploaded`` when its analysis failed (provider error, rate limit, daily quota spent)
or AI was off. ``retry_pending`` re-runs the normal pipeline for every sitting that still has
such pages, oldest test first, so the usual rules apply: only waiting pages are sent, fusion and
analytics are recomputed, and memory is rebuilt if the new evidence changed a diagnosis.

It stops early when the provider says the daily quota is spent (the AI client raises a fatal
error), leaving the remaining pages for a later run, and pauses between sittings so a burst of
image calls stays under per-minute limits.
"""

from __future__ import annotations

import time
from typing import Callable, List, Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from app import crud
from app import models as m
from app.ai.claude import Claude
from app.core.config import Settings
from app.services import pipeline, privacy
from app.storage import Storage


def pending_sittings(db: Session, student_id: Optional[str] = None) -> List[m.Sitting]:
    """Processed sittings that still have rough-work pages waiting, oldest test first."""
    q = (select(m.Sitting).join(m.QuestionAttempt, m.QuestionAttempt.sitting_id == m.Sitting.id)
         .join(m.RoughWork, m.RoughWork.attempt_id == m.QuestionAttempt.id)
         .where(m.RoughWork.status == m.RoughWorkStatus.UPLOADED, m.RoughWork.uri.is_not(None),
                m.Sitting.processed_at.is_not(None))
         .distinct().order_by(m.Sitting.taken_at, m.Sitting.id))
    if student_id:
        q = q.where(m.Sitting.student_id == student_id)
    return list(db.scalars(q))


def waiting_pages(db: Session, sitting: m.Sitting) -> int:
    return len(db.scalars(
        select(m.RoughWork.id).join(m.QuestionAttempt, m.RoughWork.attempt_id == m.QuestionAttempt.id)
        .where(m.QuestionAttempt.sitting_id == sitting.id, m.RoughWork.status == m.RoughWorkStatus.UPLOADED,
               m.RoughWork.uri.is_not(None))).all())


def retry_pending(db: Session, storage: Storage, claude: Optional[Claude], settings: Settings, *,
                  student_id: Optional[str] = None, pause_seconds: float = 20.0,
                  sleep: Callable[[float], None] = time.sleep, commit: bool = True) -> dict:
    """Re-run the pipeline for each sitting with waiting pages. Returns per-sitting results."""
    results, stopped = [], None
    sittings = pending_sittings(db, student_id)
    for i, s in enumerate(sittings):
        sitting = crud.get_sitting(db, s.id)
        before = waiting_pages(db, sitting)
        llm, blocked = privacy.claude_for(db, sitting.student_id, claude)
        summary = pipeline.process_sitting(db, storage, llm, settings, sitting)
        if commit:
            db.commit()
        v = summary["vision"]
        results.append({"student_id": sitting.student_id, "assessment_id": sitting.assessment_id,
                        "waiting_before": before, "waiting_after": waiting_pages(db, sitting),
                        "analysed": v["analysed"], "unreadable": v["unreadable"], "failed": v["failed"],
                        "errors": v["errors"], "ai_blocked": blocked,
                        "memory_rebuilt": bool(summary["memory"].get("rebuilt"))})
        stop = next((e for e in v["errors"] if e.startswith("stopped:")), None)
        if stop or llm is None and not blocked:
            stopped = stop or "AI not configured"
            break
        if i < len(sittings) - 1 and pause_seconds:
            sleep(pause_seconds)
    remaining = sum(waiting_pages(db, s) for s in pending_sittings(db, student_id))
    return {"sittings": results, "stopped": stopped, "pages_still_waiting": remaining}
