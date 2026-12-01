"""Processing pipeline for one sitting (Steps 6-11, 15).

    vision (Claude, optional) → fusion (rules) → analytics (L2 digest)
        → learning-loop check of the previous strategy (uses memory *before* this sitting)
        → memory update (L3, applied once)

Safe to re-run: vision only analyses new images, fusion/analytics are recomputed, memory is
applied once — and rebuilt by replay only if new evidence changed this sitting's diagnoses.
"""

from __future__ import annotations

from typing import Optional

from sqlalchemy.orm import Session

from app import models as m
from app.ai.claude import Claude
from app.core.config import Settings
from app.models.types import utcnow
from app.services import analytics, fusion, learning_loop, memory, vision
from app.services.common import is_timed
from app.storage import Storage


def process_sitting(
    db: Session,
    storage: Storage,
    claude: Optional[Claude],
    settings: Settings,
    sitting: m.Sitting,
    *,
    force_vision: bool = False,
) -> dict:
    vision_result = vision.analyse_sitting(db, storage, claude, settings, sitting, force=force_vision)
    fusion_result = fusion.run(db, sitting, settings)
    diagnoses = fusion.diagnoses_for(db, sitting)
    digest = analytics.compute_digest(sitting, diagnoses)
    analytics.store_digest(db, sitting, digest)

    loop_result = None
    if sitting.memory_applied_at is None:
        # A plan is for the next timed test; homework neither scores nor retires it.
        loop_result = learning_loop.evaluate_pending(db, sitting, settings) if is_timed(sitting) else None
        memory_result = memory.apply_sitting(db, sitting, settings)
    elif fusion_result["changed"]:
        memory_result = memory.rebuild_student(db, sitting.student_id, settings)
    else:
        memory_result = {"applied": False, "reason": "already applied; no diagnosis changed"}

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
    }
    sitting.processed_at = utcnow()
    sitting.processing = summary
    db.flush()
    return summary
