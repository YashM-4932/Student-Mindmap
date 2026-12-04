"""Processing pipeline for one sitting (Steps 6-11, 15).

    vision (Claude, optional) → fusion (rules) → analytics (L2 digest)
        → learning-loop check of the previous strategy (uses memory *before* this sitting)
        → memory update (L3, applied once)

Safe to re-run: vision only analyses new images, fusion/analytics are recomputed, memory is
applied once — and rebuilt by replay (in date order) when new evidence changed this sitting's
diagnoses, a regrade changed its marks, or it is older than a test already in memory.
"""

from __future__ import annotations

import hashlib
import json
from typing import Dict, Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from app import models as m
from app.ai.claude import Claude
from app.core.config import Settings
from app.models.types import utcnow
from app.services import analytics, fusion, learning_loop, memory, vision
from app.services.common import is_timed
from app.storage import Storage


def memory_fingerprint(sitting: m.Sitting, diagnoses: Dict[int, m.QuestionDiagnosisRecord]) -> str:
    """Hash of every fact memory reads from this sitting (answers, marks, diagnoses). If it
    differs from the fingerprint stored at the last run, memory is stale and is rebuilt."""
    facts = []
    for a in sorted(sitting.attempts, key=lambda a: a.id):
        d = diagnoses.get(a.id)
        facts.append([a.id, a.student_answer, a.is_correct, a.time_spent_seconds,
                      d.diagnosis.value if d else None, bool(d and d.eligible_for_memory)])
    return hashlib.sha256(json.dumps(facts, default=str).encode()).hexdigest()[:16]


def _newer_sitting_in_memory(db: Session, sitting: m.Sitting) -> bool:
    return db.scalar(
        select(m.Sitting.id).where(m.Sitting.student_id == sitting.student_id, m.Sitting.id != sitting.id,
                                   m.Sitting.memory_applied_at.is_not(None),
                                   m.Sitting.taken_at > sitting.taken_at).limit(1)
    ) is not None


def process_sitting(
    db: Session,
    storage: Storage,
    claude: Optional[Claude],
    settings: Settings,
    sitting: m.Sitting,
    *,
    force_vision: bool = False,
    rebuild: bool = False,
    ai_blocked: Optional[str] = None,
) -> dict:
    """``rebuild`` forces a memory replay for a sitting already in memory (e.g. after a regrade)."""
    vision_result = vision.analyse_sitting(db, storage, claude, settings, sitting, force=force_vision,
                                            ai_blocked=ai_blocked)
    fusion_result = fusion.run(db, sitting, settings)
    diagnoses = fusion.diagnoses_for(db, sitting)
    digest = analytics.compute_digest(sitting, diagnoses)
    analytics.store_digest(db, sitting, digest)

    loop_result = None
    fingerprint = memory_fingerprint(sitting, diagnoses)
    previous = (sitting.processing or {}).get("memory_fingerprint")
    if sitting.memory_applied_at is None:
        if _newer_sitting_in_memory(db, sitting):
            # Uploaded out of date order: memory already holds a later test, and incremental
            # updates (trend, EMA traits, insight lifecycle) assume date order. Replay by date.
            memory_result = memory.rebuild_student(db, sitting.student_id, settings)
            memory_result["reason"] = "older test uploaded after a newer one"
        else:
            # A plan is for the next timed test; homework neither scores nor retires it.
            loop_result = learning_loop.evaluate_pending(db, sitting, settings) if is_timed(sitting) else None
            memory_result = memory.apply_sitting(db, sitting, settings)
    elif fusion_result["changed"] or rebuild or (previous is not None and previous != fingerprint):
        # New evidence changed a diagnosis, or a regrade changed a mark: memory was built on the
        # old facts, so replay the student's history.
        memory_result = memory.rebuild_student(db, sitting.student_id, settings)
        memory_result["reason"] = "diagnoses or marks changed"
    else:
        memory_result = {"applied": False, "reason": "already applied; no diagnosis or mark changed"}

    summary = {
        "sitting_id": sitting.id,
        "student_id": sitting.student_id,
        "assessment_id": sitting.assessment_id,
        "vision": vision_result.as_dict(),
        "diagnoses": fusion_result,
        "score": digest["score"],
        "memory": memory_result,
        "learning_loop": loop_result,
        "ai_available": claude is not None,
        "memory_fingerprint": fingerprint,
    }
    sitting.processed_at = utcnow()
    sitting.processing = summary
    db.flush()
    return summary
