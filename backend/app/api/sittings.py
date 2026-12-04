"""Sittings: one student's attempt at one paper, with per-question telemetry."""

from datetime import datetime
from typing import List, Optional

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, Response, UploadFile, status
from sqlalchemy import delete
from sqlalchemy.orm import Session

from app import crud
from app import models as m
from app.core.config import Settings, get_settings
from app.db import get_db
from app.schemas import Assessment
from app.schemas.api import IngestOut, SittingDetailOut, SittingSummaryOut
from app.schemas.blueprints import BLUEPRINTS
from app.services import grading, ingestion, learning_loop, memory
from app.services.csv_format import csv_to_assessment
from app.services.rough_work import sitting_file_uris
from app.storage import Storage, delete_quietly, get_storage

router = APIRouter(tags=["sittings"])

MAX_CSV_BYTES = 2 * 1024 * 1024


async def _raw_body(request: Request) -> bytes:
    return await request.body()  # cached by Starlette: the JSON payload is parsed from the same bytes


def _ingest(db: Session, payload: Assessment, response: Response, storage: Storage, settings: Settings,
            original=None) -> IngestOut:
    r = ingestion.ingest_sitting(db, payload, storage=storage if settings.store_raw_payloads else None,
                                 original=original)
    if r.created:
        # Papers published through paper import can carry extra accepted answers or a bonus /
        # dropped key status; grade the new sitting the same way the responses upload does.
        full = crud.get_sitting(db, r.sitting.id)
        if grading.apply_to_sitting(db, full):
            r.correct = sum(1 for a in full.attempts if a.is_correct)
    db.commit()
    response.status_code = status.HTTP_201_CREATED if r.created else status.HTTP_200_OK
    return IngestOut(
        sitting_id=r.sitting.id, student_id=r.sitting.student_id, assessment_id=r.sitting.assessment_id,
        created=r.created, paper_created=r.paper_created, questions=r.questions, attempted=r.attempted,
        correct=r.correct, rough_work_refs=r.rough_work_refs, warnings=r.warnings,
    )


@router.post(
    "/sittings",
    response_model=IngestOut,
    status_code=status.HTTP_201_CREATED,
    responses={200: {"description": "Identical payload already stored (idempotent re-upload)"},
               404: {"description": "Student not found"},
               409: {"description": "Different submission exists, or paper mismatch"}},
)
def upload_sitting_json(
    payload: Assessment,
    response: Response,
    db: Session = Depends(get_db),
    storage: Storage = Depends(get_storage),
    settings: Settings = Depends(get_settings),
    body: bytes = Depends(_raw_body),
) -> IngestOut:
    """Upload a full assessment payload (schema v1, see docs/data-contract.md)."""
    return _ingest(db, payload, response, storage, settings, original=(body, "json") if body else None)


@router.post("/sittings/csv", response_model=IngestOut, status_code=status.HTTP_201_CREATED)
def upload_sitting_csv(
    response: Response,
    file: UploadFile = File(..., description="One row per question; see docs/ingestion.md"),
    student_id: str = Form(...),
    assessment_id: str = Form(...),
    taken_at: datetime = Form(...),
    title: Optional[str] = Form(None),
    blueprint_id: str = Form("JEE_MAIN_2025"),
    db: Session = Depends(get_db),
    storage: Storage = Depends(get_storage),
    settings: Settings = Depends(get_settings),
) -> IngestOut:
    if blueprint_id not in BLUEPRINTS:
        raise HTTPException(422, f"unknown blueprint_id {blueprint_id!r}; known: {sorted(BLUEPRINTS)}")
    raw = file.file.read(MAX_CSV_BYTES + 1)
    if len(raw) > MAX_CSV_BYTES:
        raise HTTPException(413, "CSV larger than 2 MB")
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise HTTPException(422, "CSV must be UTF-8 encoded")
    payload = csv_to_assessment(
        text, student_id=student_id, assessment_id=assessment_id, taken_at=taken_at,
        blueprint=BLUEPRINTS[blueprint_id](), title=title,
    )
    return _ingest(db, payload, response, storage, settings, original=(raw, "csv"))


@router.get("/students/{student_id}/sittings", response_model=List[SittingSummaryOut])
def list_sittings(student_id: str, db: Session = Depends(get_db)) -> List[SittingSummaryOut]:
    crud.get_student(db, student_id)
    return [SittingSummaryOut.of(s) for s in crud.list_sittings_for_student(db, student_id)]


def _sitting_or_404(db: Session, student_id: str, assessment_id: str):
    found = crud.find_sitting(db, student_id, assessment_id)
    if found is None:
        raise crud.NotFound(f"no sitting for {student_id} on {assessment_id}")
    return found


@router.get("/students/{student_id}/sittings/{assessment_id}", response_model=SittingDetailOut)
def get_sitting(student_id: str, assessment_id: str, db: Session = Depends(get_db)) -> SittingDetailOut:
    """All question-level data (question, answer, telemetry, rough-work refs) for one sitting."""
    sitting = _sitting_or_404(db, student_id, assessment_id)
    return SittingDetailOut.of(crud.get_sitting(db, sitting.id))


@router.delete("/students/{student_id}/sittings/{assessment_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_sitting(
    student_id: str,
    assessment_id: str,
    db: Session = Depends(get_db),
    storage: Storage = Depends(get_storage),
    settings: Settings = Depends(get_settings),
) -> Response:
    """Remove a submission, its rough-work images, its archived payload and its exam-player events.

    The student's memory (skills, behaviour, insights) is rebuilt from the remaining sittings,
    and study plans that depended on the deleted sitting are marked ``outdated``.
    The paper itself is kept."""
    sitting = crud.get_sitting(db, _sitting_or_404(db, student_id, assessment_id).id)
    uris = sitting_file_uris(sitting)
    was_in_memory = sitting.memory_applied_at is not None
    learning_loop.forget_sitting(db, sitting)
    db.delete(sitting)
    db.execute(delete(m.ExamEvent).where(
        m.ExamEvent.student_id == student_id, m.ExamEvent.assessment_id == assessment_id))
    db.flush()
    if was_in_memory:
        memory.rebuild_student(db, student_id, settings)
    db.commit()
    delete_quietly(storage, uris)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
