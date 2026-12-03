"""Rough-work images: per-question upload/retrieval and per-sitting bulk upload (Step 5).

Paths carry the student as well as the paper because a paper (assessment) is shared by
every student who sits it; an image belongs to one student's attempt at one question.
"""

from collections import Counter
from typing import List, Literal

from fastapi import APIRouter, Depends, File, HTTPException, Query, Response, UploadFile, status
from fastapi.responses import FileResponse
from sqlalchemy.orm import Session

from app import crud
from app import models as m
from app.core.config import Settings, get_settings
from app.db import get_db
from app.schemas.api import BulkFailure, RoughWorkBulkOut, RoughWorkOut, RoughWorkSummaryOut, RoughWorkUploadOut
from app.services import rough_work as rw
from app.services.image_preprocessing import ImageRejected
from app.storage import Storage, StorageError, delete_quietly, get_storage

router = APIRouter(tags=["rough-work"])

QUESTION_PATH = "/students/{student_id}/sittings/{assessment_id}/questions/{question_id}/rough-work"
SITTING_PATH = "/students/{student_id}/sittings/{assessment_id}/rough-work"

_ERRORS = {
    404: {"description": "Student, sitting or question not found"},
    413: {"description": "File or pixel count too large"},
    415: {"description": "Not a JPG or PNG"},
    422: {"description": "Corrupt image, too small, or page out of range"},
    503: {"description": "Storage unavailable; the image is marked failed, telemetry is unaffected"},
}


def _out(row: m.RoughWork, attempt: m.QuestionAttempt) -> RoughWorkOut:
    s = attempt.sitting
    return RoughWorkOut.of(row, s.student_id, s.assessment_id, attempt.question.question_id)


def _upload_out(result: rw.StoreResult, attempt: m.QuestionAttempt) -> RoughWorkUploadOut:
    return RoughWorkUploadOut(**_out(result.row, attempt).model_dump(), outcome=result.outcome)


def _sitting(db: Session, student_id: str, assessment_id: str) -> m.Sitting:
    found = crud.find_sitting(db, student_id, assessment_id)
    if found is None:
        raise crud.NotFound(f"no sitting for {student_id} on {assessment_id}")
    return crud.get_sitting(db, found.id)


# --------------------------------------------------------------------- per question


@router.post(QUESTION_PATH, response_model=RoughWorkUploadOut, status_code=status.HTTP_201_CREATED, responses={
    200: {"description": "Same image already stored (unchanged) or a different one replaced"}, **_ERRORS})
def upload_rough_work(
    student_id: str,
    assessment_id: str,
    question_id: str,
    response: Response,
    file: UploadFile = File(..., description="JPG or PNG photo/scan of the rough work"),
    page: int = Query(1, ge=1, description="Page number when a question has several sheets"),
    db: Session = Depends(get_db),
    storage: Storage = Depends(get_storage),
    settings: Settings = Depends(get_settings),
) -> RoughWorkUploadOut:
    attempt = crud.find_question_attempt(db, student_id, assessment_id, question_id)
    data = file.file.read(settings.rough_work_max_bytes + 1)
    try:
        result = rw.store_rough_work(db, storage, settings, attempt, page, data, file.filename)
    except StorageError:
        db.commit()  # keep the 'failed' marker so the gap is visible
        raise
    db.commit()
    delete_quietly(storage, result.stale_uris)
    response.status_code = status.HTTP_201_CREATED if result.outcome == "created" else status.HTTP_200_OK
    return _upload_out(result, attempt)


@router.get(QUESTION_PATH, response_model=List[RoughWorkOut])
def list_rough_work(student_id: str, assessment_id: str, question_id: str, db: Session = Depends(get_db)):
    """All pages for one question, with storage URIs and download URLs."""
    attempt = crud.find_question_attempt(db, student_id, assessment_id, question_id)
    return [_out(r, attempt) for r in sorted(attempt.rough_work, key=lambda r: r.page)]


@router.get(
    QUESTION_PATH + "/{page}/file",
    response_class=FileResponse,
    responses={200: {"content": {"image/png": {}, "image/jpeg": {}}}, 404: {"description": "No stored file"}},
)
def get_rough_work_file(
    student_id: str,
    assessment_id: str,
    question_id: str,
    page: int,
    variant: Literal["processed", "original"] = "processed",
    db: Session = Depends(get_db),
    storage: Storage = Depends(get_storage),
):
    """The preprocessed image (default) or the untouched original upload."""
    attempt = crud.find_question_attempt(db, student_id, assessment_id, question_id)
    row = rw.find_page(db, attempt.id, page)
    if row is None:
        raise crud.NotFound(f"no rough work page {page} for {question_id}")
    uri = row.uri if variant == "processed" else row.original_uri
    if not uri:
        raise crud.NotFound(f"no {variant} image stored for page {page} (status: {row.status.value})")
    if not storage.owns(uri):
        raise crud.NotFound(f"image is not stored on this server: {uri}")
    if variant == "processed":
        media_type = row.content_type or "image/png"
    else:
        media_type = ((row.preprocessing or {}).get("original") or {}).get("content_type") or "application/octet-stream"
    path = storage.local_path(uri)
    if path is not None:
        return FileResponse(path, media_type=media_type)
    try:  # object storage (Supabase): no file on this server, so send the bytes
        data = storage.get(uri)
    except FileNotFoundError:
        raise crud.NotFound(f"no {variant} image stored for page {page}")
    return Response(data, media_type=media_type)


@router.delete(QUESTION_PATH + "/{page}", status_code=status.HTTP_204_NO_CONTENT)
def delete_rough_work(
    student_id: str,
    assessment_id: str,
    question_id: str,
    page: int,
    db: Session = Depends(get_db),
    storage: Storage = Depends(get_storage),
) -> Response:
    attempt = crud.find_question_attempt(db, student_id, assessment_id, question_id)
    uris = rw.delete_page(db, attempt, page)
    db.commit()
    delete_quietly(storage, uris)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# ---------------------------------------------------------------------- per sitting


@router.get(SITTING_PATH, response_model=RoughWorkSummaryOut)
def sitting_rough_work(student_id: str, assessment_id: str, db: Session = Depends(get_db)) -> RoughWorkSummaryOut:
    """Every rough-work record in a sitting, with counts per status (e.g. still pending_upload)."""
    sitting = _sitting(db, student_id, assessment_id)
    items = [
        _out(r, a)
        for a in sorted(sitting.attempts, key=lambda a: a.question_pk)
        for r in sorted(a.rough_work, key=lambda r: r.page)
    ]
    counts = Counter(i.status.value for i in items)
    return RoughWorkSummaryOut(student_id=student_id, assessment_id=assessment_id, counts=dict(counts), items=items)


@router.post(SITTING_PATH, response_model=RoughWorkBulkOut)
def bulk_upload_rough_work(
    student_id: str,
    assessment_id: str,
    files: List[UploadFile] = File(..., description="Images named as referenced in the payload, or Q14.jpg / Q14_p2.jpg"),
    db: Session = Depends(get_db),
    storage: Storage = Depends(get_storage),
    settings: Settings = Depends(get_settings),
) -> RoughWorkBulkOut:
    """Upload many images at once. Each file is stored independently: one bad file never blocks the rest."""
    if len(files) > settings.rough_work_max_bulk_files:
        raise HTTPException(422, f"at most {settings.rough_work_max_bulk_files} files per request")
    sitting = _sitting(db, student_id, assessment_id)
    match = rw.build_matcher(sitting.attempts)

    stored: List[RoughWorkUploadOut] = []
    unmatched: List[str] = []
    failed: List[BulkFailure] = []
    for f in files:
        target = match(f.filename)
        if target is None:
            unmatched.append(f.filename)
            continue
        attempt, page = target
        data = f.file.read(settings.rough_work_max_bytes + 1)
        try:
            result = rw.store_rough_work(db, storage, settings, attempt, page, data, f.filename)
        except ImageRejected as exc:
            db.rollback()
            failed.append(BulkFailure(filename=f.filename, status_code=exc.status_code, detail=exc.detail))
            continue
        except StorageError as exc:
            db.commit()  # keep the 'failed' marker
            failed.append(BulkFailure(filename=f.filename, status_code=503, detail=str(exc)))
            continue
        db.commit()
        delete_quietly(storage, result.stale_uris)
        stored.append(_upload_out(result, attempt))
    return RoughWorkBulkOut(stored=stored, unmatched=unmatched, failed=failed)
