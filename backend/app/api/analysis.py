"""Processing, reports and the student model (Steps 6-12)."""

from typing import List, Optional

from fastapi import APIRouter, Depends, Query
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import crud
from app import models as m
from app.ai import ledger
from app.ai.claude import Claude, get_claude
from app.core.config import Settings, get_settings
from app.data import concepts
from app.db import get_db
from app.schemas.blueprints import BLUEPRINTS
from app.services import feedback, fusion, memory, pipeline, privacy, strategy
from app.storage import Storage, get_storage

router = APIRouter(tags=["analysis"])
SITTING = "/students/{student_id}/sittings/{assessment_id}"


@router.post(SITTING + "/process")
def process_sitting(
    student_id: str,
    assessment_id: str,
    force_vision: bool = Query(False, description="Re-analyse rough work that was already analysed"),
    db: Session = Depends(get_db),
    storage: Storage = Depends(get_storage),
    claude: Optional[Claude] = Depends(get_claude),
    settings: Settings = Depends(get_settings),
) -> dict:
    """Run the pipeline: rough-work analysis → diagnoses → analytics → memory update."""
    sitting = crud.get_sitting_for(db, student_id, assessment_id)
    claude, blocked = privacy.claude_for(db, student_id, claude)
    summary = pipeline.process_sitting(db, storage, claude, settings, sitting, force_vision=force_vision,
                                       ai_blocked=blocked)
    summary["ai_blocked"] = blocked
    # Kept with the sitting, so the report can say why rough work was not read.
    sitting.processing = {**(sitting.processing or {}), "ai_blocked": blocked}
    db.commit()
    return summary


def _diagnosis_list(db: Session, sitting: m.Sitting) -> List[dict]:
    records = fusion.diagnoses_for(db, sitting)
    ordered = [records[a.id] for a in sorted(sitting.attempts, key=lambda a: a.question_pk) if a.id in records]
    return fusion.as_list(ordered)


@router.get(SITTING + "/diagnoses")
def sitting_diagnoses(student_id: str, assessment_id: str, db: Session = Depends(get_db)) -> List[dict]:
    return _diagnosis_list(db, crud.get_sitting_for(db, student_id, assessment_id))


@router.get(SITTING + "/report")
def sitting_report(student_id: str, assessment_id: str, db: Session = Depends(get_db)) -> dict:
    """Digest (scores, sections, topics, time sinks...), per-question diagnoses and feedback."""
    sitting = crud.get_sitting_for(db, student_id, assessment_id)
    digest = db.scalar(select(m.SessionDigest).where(m.SessionDigest.sitting_id == sitting.id))
    if digest is None:
        raise crud.NotFound(f"{assessment_id} has not been processed yet; POST {SITTING}/process first")
    feedback = db.scalar(select(m.FeedbackReport).where(m.FeedbackReport.sitting_id == sitting.id))
    return {
        "student_id": student_id,
        "assessment_id": assessment_id,
        "title": sitting.assessment.title,
        "processed_at": sitting.processed_at.isoformat() if sitting.processed_at else None,
        "processing": sitting.processing,
        "digest": digest.metrics,
        "skill_deltas": digest.skill_deltas,
        "diagnoses": _diagnosis_list(db, sitting),
        "feedback": {"source": feedback.source, "model": feedback.model, "report": feedback.report,
                     "created_at": feedback.updated_at.isoformat()} if feedback else None,
    }


@router.get("/students/{student_id}/profile")
def student_profile(student_id: str, db: Session = Depends(get_db)) -> dict:
    crud.get_student(db, student_id)
    return memory.profile(db, student_id)


@router.get("/students/{student_id}/mindmap")
def student_mindmap(student_id: str, db: Session = Depends(get_db)) -> dict:
    crud.get_student(db, student_id)
    return memory.mindmap(db, student_id, concepts.tree())


@router.get("/students/{student_id}/progress")
def student_progress(student_id: str, db: Session = Depends(get_db)) -> List[dict]:
    """One row per processed sitting, oldest first (from L2 digests only)."""
    crud.get_student(db, student_id)
    rows = db.execute(
        select(m.Sitting, m.SessionDigest)
        .join(m.SessionDigest, m.SessionDigest.sitting_id == m.Sitting.id)
        .where(m.Sitting.student_id == student_id)
        .order_by(m.Sitting.taken_at)
    ).all()
    out = []
    for sitting, digest in rows:
        metrics = digest.metrics
        out.append({
            "assessment_id": sitting.assessment_id,
            "title": sitting.assessment.title,
            "taken_at": sitting.taken_at.isoformat(),
            "score": metrics["score"],
            "subjects": {k: {"accuracy": v["accuracy"], "marks": v["marks"]} for k, v in metrics["subjects"].items()},
            "diagnoses": metrics["diagnoses"],
            "time": {"avg_time_ratio": metrics["time"]["avg_time_ratio"], "not_visited": metrics["final_segment"]["not_visited"]},
        })
    return out


@router.post("/students/{student_id}/memory/rebuild")
def rebuild_memory(student_id: str, db: Session = Depends(get_db), settings: Settings = Depends(get_settings)) -> dict:
    """Recompute the student model by replaying processed sittings in date order."""
    crud.get_student(db, student_id)
    result = memory.rebuild_student(db, student_id, settings)
    db.commit()
    return result


@router.get(SITTING + "/context/feedback")
def feedback_context(student_id: str, assessment_id: str, db: Session = Depends(get_db),
                     settings: Settings = Depends(get_settings)) -> dict:
    """The exact bounded context the feedback prompt would get (for inspection / evaluation)."""
    ctx = feedback.build_context(db, crud.get_sitting_for(db, student_id, assessment_id), settings)
    return {"blocks": ctx.blocks, "stats": ctx.stats}


@router.get("/students/{student_id}/context/strategy")
def strategy_context(student_id: str, blueprint_id: str = "JEE_MAIN_2025", db: Session = Depends(get_db),
                     settings: Settings = Depends(get_settings)) -> dict:
    crud.get_student(db, student_id)
    if blueprint_id not in BLUEPRINTS:
        raise crud.NotFound(f"unknown blueprint {blueprint_id}")
    blueprint = BLUEPRINTS[blueprint_id]()
    ctx = strategy.build_context(db, settings, student_id, blueprint, strategy.build_plan(db, student_id, blueprint))
    return {"blocks": ctx.blocks, "stats": ctx.stats}


@router.get("/usage")
def token_usage(student_id: Optional[str] = None, db: Session = Depends(get_db)) -> dict:
    """Token ledger summary: Claude calls per task and status."""
    return ledger.summary(db, student_id)
