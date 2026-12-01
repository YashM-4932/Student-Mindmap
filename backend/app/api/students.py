from typing import List

from fastapi import APIRouter, Depends, Response, status
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app import crud
from app.db import get_db
from app.schemas.api import StudentIn, StudentOut
from app.services import privacy
from app.storage import Storage, get_storage

router = APIRouter(prefix="/students", tags=["students"])


class ConsentIn(BaseModel):
    ai_processing: bool = Field(..., description="Allow sending this student's results and rough work to the Claude API")
    given_by: str = Field(..., min_length=1, max_length=200, examples=["self", "parent: R. Sharma"])


@router.post("", response_model=StudentOut, status_code=status.HTTP_201_CREATED)
def create_student(body: StudentIn, db: Session = Depends(get_db)) -> StudentOut:
    st = crud.create_student(db, body.student_id, body.display_name, body.target_exam)
    db.commit()
    return StudentOut.of(st)


@router.get("", response_model=List[StudentOut])
def list_students(db: Session = Depends(get_db)) -> List[StudentOut]:
    return [StudentOut.of(s) for s in crud.list_students(db)]


@router.get("/{student_id}", response_model=StudentOut)
def get_student(student_id: str, db: Session = Depends(get_db)) -> StudentOut:
    return StudentOut.of(crud.get_student(db, student_id))


@router.post("/{student_id}/consent", response_model=StudentOut)
def record_consent(student_id: str, body: ConsentIn, db: Session = Depends(get_db)) -> StudentOut:
    """Record (or withdraw) consent for AI processing. For minors, a parent or guardian gives it."""
    privacy.record_consent(db, student_id, body.ai_processing, body.given_by)
    db.commit()
    return StudentOut.of(crud.get_student(db, student_id))


@router.delete("/{student_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_student(student_id: str, db: Session = Depends(get_db), storage: Storage = Depends(get_storage)) -> Response:
    """Permanently delete the student, all derived data and their stored files."""
    privacy.delete_student(db, storage, student_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
