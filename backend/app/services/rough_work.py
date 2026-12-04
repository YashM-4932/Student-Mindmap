"""Rough-work image ingestion (roadmap Step 5).

Every image belongs to exactly one (student, paper, question, page). Uploading:

* validates type, size and decodability (``ImageRejected`` → 413/415/422, nothing stored);
* is idempotent: the same bytes again for the same page are a no-op, unless the
  preprocessing pipeline has changed since, in which case the image is reprocessed;
* replaces a different earlier image for that page and resets its analysis;
* stores the untouched original (L0) plus a preprocessed copy for analysis;
* never blocks telemetry: rows referenced by the payload stay ``pending_upload`` until a
  file arrives, and a storage failure only marks that one image ``failed``.

Files that are replaced or deleted are removed only *after* the DB transaction commits
(callers pass ``stale_uris`` to ``app.storage.delete_quietly``), so the database never
points at a missing file.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from typing import Callable, Dict, Iterable, List, Optional, Tuple

from sqlalchemy import select
from sqlalchemy.orm import Session

from app import crud
from app import models as m
from app.core.config import Settings
from app.services.image_preprocessing import PIPELINE_VERSION, ImageRejected, inspect_upload, preprocess
from app.storage import Storage, StorageError, delete_quietly

_PAGE_SUFFIX = re.compile(r"^(?P<qid>.+?)_p(?P<page>\d{1,2})$")


@dataclass
class StoreResult:
    row: m.RoughWork
    outcome: str  # "created" | "replaced" | "reprocessed" | "unchanged"
    stale_uris: List[str] = field(default_factory=list)


def clean_filename(name: Optional[str]) -> Optional[str]:
    """Drop any client-side directories and cap the length."""
    if not name:
        return None
    base = re.split(r"[\\/]", name)[-1].strip()
    return base[:255] or None


def find_page(db: Session, attempt_id: int, page: int) -> Optional[m.RoughWork]:
    return db.scalar(
        select(m.RoughWork).where(m.RoughWork.attempt_id == attempt_id, m.RoughWork.page == page)
    )


def store_rough_work(
    db: Session,
    storage: Storage,
    settings: Settings,
    attempt: m.QuestionAttempt,
    page: int,
    data: bytes,
    upload_name: Optional[str],
) -> StoreResult:
    if not 1 <= page <= settings.rough_work_max_pages:
        raise ImageRejected(422, f"page must be between 1 and {settings.rough_work_max_pages}")
    info = inspect_upload(
        data,
        max_bytes=settings.rough_work_max_bytes,
        max_pixels=settings.rough_work_max_upload_pixels,
        min_side=settings.rough_work_min_side,
    )
    digest = hashlib.sha256(data).hexdigest()

    row = find_page(db, attempt.id, page)
    same_image = row is not None and bool(row.uri) and row.sha256 == digest
    if same_image and (row.preprocessing or {}).get("pipeline_version") == PIPELINE_VERSION:
        return StoreResult(row, "unchanged")

    processed = preprocess(data, max_edge=settings.rough_work_max_edge, max_pixels=settings.rough_work_max_pixels)

    name = clean_filename(upload_name)
    if row is None:
        row = m.RoughWork(attempt_id=attempt.id, page=page, filename=name)
        db.add(row)
    had_image = bool(row.uri)

    sitting = attempt.sitting
    key = f"rough_work/{sitting.student_id}/{sitting.assessment_id}/{attempt.question.question_id}/p{page}_{digest[:16]}"
    try:
        original_uri = storage.put(f"{key}_original.{info.extension}", data)
        try:
            # Versioned name: reprocessing writes a new file instead of overwriting the one in use.
            processed_uri = storage.put(f"{key}_v{PIPELINE_VERSION}.png", processed.data)
        except StorageError:
            delete_quietly(storage, [original_uri])
            raise
    except StorageError as exc:
        if had_image:  # keep serving the previous good image
            row.error = f"replacement upload failed: {exc}"
        else:
            row.status = m.RoughWorkStatus.FAILED
            row.error = f"upload failed: {exc}"
        db.flush()
        raise

    stale = [u for u in (row.uri, row.original_uri) if u and u not in (original_uri, processed_uri)]
    row.uri = processed_uri
    row.original_uri = original_uri
    row.filename = row.filename or name
    row.content_type = processed.content_type
    row.size_bytes = len(processed.data)
    row.width, row.height = processed.width, processed.height
    row.sha256 = digest
    row.preprocessing = {
        **processed.meta,
        "original": {
            "filename": name,
            "content_type": info.content_type,
            "bytes": info.size_bytes,
            "width": info.width,
            "height": info.height,
            "sha256": digest,
        },
    }
    row.status = m.RoughWorkStatus.UPLOADED
    # New pixels → any earlier analysis no longer applies.
    row.analysis = row.legibility = row.confidence = row.model = row.error = None
    db.flush()
    outcome = "reprocessed" if same_image else "replaced" if had_image else "created"
    return StoreResult(row, outcome, stale)


def reprocess_outdated(db: Session, storage: Storage, settings: Settings) -> Dict[str, int]:
    """Re-derive analysis images from stored originals made by an older pipeline version.

    Commits per image, so one failure doesn't undo the rest. Returns counts per outcome.
    """
    counts: Dict[str, int] = {}
    rows = db.scalars(select(m.RoughWork).where(m.RoughWork.original_uri.is_not(None))).all()
    for row in rows:
        if (row.preprocessing or {}).get("pipeline_version") == PIPELINE_VERSION:
            counts["current"] = counts.get("current", 0) + 1
            continue
        try:
            data = storage.get(row.original_uri)
            name = ((row.preprocessing or {}).get("original") or {}).get("filename") or row.filename
            result = store_rough_work(db, storage, settings, row.attempt, row.page, data, name)
            db.commit()
        except (StorageError, ImageRejected, FileNotFoundError, ValueError) as exc:
            db.rollback()
            counts["failed"] = counts.get("failed", 0) + 1
            row.error = f"reprocessing failed: {exc}"
            db.commit()
            continue
        delete_quietly(storage, result.stale_uris)
        counts[result.outcome] = counts.get(result.outcome, 0) + 1
    return counts


def delete_page(db: Session, attempt: m.QuestionAttempt, page: int) -> List[str]:
    """Remove one page's record; returns the file URIs to delete after commit."""
    row = find_page(db, attempt.id, page)
    if row is None:
        raise crud.NotFound(f"no rough work page {page} for {attempt.question.question_id}")
    uris = [u for u in (row.uri, row.original_uri) if u]
    db.delete(row)
    db.flush()
    return uris


def sitting_file_uris(sitting: m.Sitting) -> List[str]:
    """Every stored file belonging to a sitting (images + raw payload)."""
    uris = [u for a in sitting.attempts for r in a.rough_work for u in (r.uri, r.original_uri) if u]
    if sitting.raw_payload_uri:
        uris.append(sitting.raw_payload_uri)
        base = sitting.raw_payload_uri.rsplit(".", 1)[0]
        uris += [f"{base}.original.json", f"{base}.original.csv"]  # the upload as received (may not exist)
    return uris


def build_matcher(
    attempts: Iterable[m.QuestionAttempt],
) -> Callable[[Optional[str]], Optional[Tuple[m.QuestionAttempt, int]]]:
    """Map an uploaded file name to (attempt, page) for bulk uploads.

    1. exact (case-insensitive) match with a filename referenced in the payload;
    2. ``<question_id>.<ext>`` → page 1, or ``<question_id>_p<N>.<ext>`` → page N.
    """
    attempts = list(attempts)
    by_ref: Dict[str, Tuple[m.QuestionAttempt, int]] = {}
    for a in attempts:
        for r in a.rough_work:
            if r.filename:
                by_ref[r.filename.lower()] = (a, r.page)
    by_qid = {a.question.question_id.lower(): a for a in attempts}

    def match(filename: Optional[str]) -> Optional[Tuple[m.QuestionAttempt, int]]:
        name = clean_filename(filename)
        if not name:
            return None
        lower = name.lower()
        if lower in by_ref:
            return by_ref[lower]
        stem = lower.rsplit(".", 1)[0]
        if stem in by_qid:
            return by_qid[stem], 1
        suffix = _PAGE_SUFFIX.match(stem)
        if suffix and suffix["qid"] in by_qid:
            return by_qid[suffix["qid"]], int(suffix["page"])
        return None

    return match
