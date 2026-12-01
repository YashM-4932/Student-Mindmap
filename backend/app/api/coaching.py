"""Post-exam feedback (Step 13) and pre-exam strategy (Steps 14-15)."""

from typing import List, Optional

from fastapi import APIRouter, Body, Depends
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import crud
from app import models as m
from app.ai.claude import Claude, get_claude
from app.core.config import Settings, get_settings
from app.db import get_db
from app.schemas.blueprints import BLUEPRINTS
from app.services import feedback, pipeline, privacy, strategy
from app.storage import Storage, get_storage

router = APIRouter(tags=["coaching"])
SITTING = "/students/{student_id}/sittings/{assessment_id}"


def _feedback_out(row: m.FeedbackReport) -> dict:
    return {"source": row.source, "model": row.model, "report": row.report, "context_stats": row.context_stats,
            "validation": row.validation, "created_at": row.updated_at.isoformat()}


@router.post(SITTING + "/feedback")
def generate_feedback(
    student_id: str,
    assessment_id: str,
    db: Session = Depends(get_db),
    storage: Storage = Depends(get_storage),
    claude: Optional[Claude] = Depends(get_claude),
    settings: Settings = Depends(get_settings),
) -> dict:
    """Generate (or regenerate) the post-exam report. Processes the sitting first if needed."""
    sitting = crud.get_sitting_for(db, student_id, assessment_id)
    claude, blocked = privacy.claude_for(db, student_id, claude)
    if sitting.processed_at is None:
        pipeline.process_sitting(db, storage, claude, settings, sitting)
    row = feedback.generate(db, claude, settings, sitting)
    if blocked:
        row.validation = {**row.validation, "reason": blocked}
    db.commit()
    return _feedback_out(row)


class StrategyRequest(BaseModel):
    blueprint_id: str = Field("JEE_MAIN_2025", description="Format of the upcoming exam")
    exam_label: Optional[str] = Field(None, max_length=200, examples=["JEE Main Mock 03 (Sunday)"])


@router.post("/students/{student_id}/strategy")
def create_strategy(
    student_id: str,
    body: StrategyRequest = Body(default_factory=StrategyRequest),
    db: Session = Depends(get_db),
    claude: Optional[Claude] = Depends(get_claude),
    settings: Settings = Depends(get_settings),
) -> dict:
    """Personalised plan for the next exam. Replaces any plan still waiting to be evaluated."""
    if body.blueprint_id not in BLUEPRINTS:
        raise crud.NotFound(f"unknown blueprint {body.blueprint_id}; known: {sorted(BLUEPRINTS)}")
    claude, _ = privacy.claude_for(db, student_id, claude)
    row = strategy.generate(db, claude, settings, student_id, BLUEPRINTS[body.blueprint_id](), body.exam_label)
    db.commit()
    return strategy.strategy_dict(row)


@router.get("/students/{student_id}/strategies")
def list_strategies(student_id: str, db: Session = Depends(get_db)) -> List[dict]:
    """All plans, newest first, each with its evaluation once the next sitting is processed."""
    crud.get_student(db, student_id)
    rows = db.scalars(select(m.Strategy).where(m.Strategy.student_id == student_id)
                      .order_by(m.Strategy.created_at.desc(), m.Strategy.id.desc()))
    return [strategy.strategy_dict(s) for s in rows]


@router.get(SITTING + "/feedback")
def get_feedback(student_id: str, assessment_id: str, db: Session = Depends(get_db)) -> dict:
    sitting = crud.get_sitting_for(db, student_id, assessment_id)
    row = db.scalar(select(m.FeedbackReport).where(m.FeedbackReport.sitting_id == sitting.id))
    if row is None:
        raise crud.NotFound(f"no feedback yet for {assessment_id}; POST {SITTING}/feedback")
    return _feedback_out(row)
