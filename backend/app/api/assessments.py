"""Papers (assessment blueprints + questions)."""

from fastapi import APIRouter, Depends, status
from sqlalchemy.orm import Session

from app import crud
from app.db import get_db
from app.schemas.api import PaperIn, PaperOut, QuestionsAddedOut, QuestionsIn
from app.services import ingestion

router = APIRouter(prefix="/assessments", tags=["assessments"])


@router.post("", response_model=PaperOut, status_code=status.HTTP_201_CREATED)
def create_paper(body: PaperIn, db: Session = Depends(get_db)) -> PaperOut:
    crud.create_assessment(db, body.assessment_id, body.blueprint, [], title=body.title)
    if body.questions:
        ingestion.add_questions(db, body.assessment_id, body.questions)  # validates against blueprint
    db.commit()
    return PaperOut.of(crud.get_assessment(db, body.assessment_id))


@router.get("/{assessment_id}", response_model=PaperOut)
def get_paper(assessment_id: str, db: Session = Depends(get_db)) -> PaperOut:
    return PaperOut.of(crud.get_assessment(db, assessment_id))


@router.post("/{assessment_id}/questions", response_model=QuestionsAddedOut)
def add_questions(assessment_id: str, body: QuestionsIn, db: Session = Depends(get_db)) -> QuestionsAddedOut:
    result = ingestion.add_questions(db, assessment_id, body.questions)
    db.commit()
    return QuestionsAddedOut(**result)
