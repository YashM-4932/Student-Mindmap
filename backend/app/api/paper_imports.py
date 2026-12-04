"""Paper import (question paper + answer key scans) and responses-only sitting upload."""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Callable, List, Optional

from fastapi import APIRouter, BackgroundTasks, Depends, File, Form, HTTPException, Response, UploadFile, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import crud
from app import models as m
from app.ai.claude import Claude, get_claude
from app.ai.ledger import month_tokens
from app.core.config import Settings, get_settings
from app.db import SessionLocal, get_db
from app.schemas.api import IngestOut
from app.schemas.blueprints import BLUEPRINTS
from app.schemas.paper_import import (
    BlueprintIn,
    BulkIn,
    DeletionOut,
    DocumentOut,
    MarkingIn,
    DraftOut,
    DraftPatchIn,
    ExtractIn,
    ImportOut,
    ImportSummaryOut,
    KeyRowOut,
    PaperImportIn,
    PublishIn,
    PublishOut,
    ResponsesIn,
    ReviewerIn,
)
from app.services import extraction_progress, paper_extraction, paper_import as pi, responses
from app.services.paper_pages import UnsupportedDocument
from app.storage import Storage, delete_prefix_quietly, delete_quietly, get_storage

log = logging.getLogger(__name__)
router = APIRouter(tags=["paper-import"])

BASE = "/paper-imports"
MAX_CSV_BYTES = 2 * 1024 * 1024


def get_session_factory() -> Callable[[], Session]:
    """Background extraction opens its own session (tests override this)."""
    return SessionLocal


INTERRUPTED = "reading stopped part-way (the server stopped or restarted); press Try again to read the pages again"


def _settle_abandoned(db: Session, imp: m.PaperImport) -> m.PaperImport:
    """An import left "extracting" with no reading run in this process was cut off (the server
    stopped mid-run, so its background job died): mark it failed so the page offers a retry
    instead of spinning forever."""
    if imp.status == m.ImportStatus.EXTRACTING and not extraction_progress.running(imp.id):
        imp.status = m.ImportStatus.FAILED
        imp.issues = [i for i in (imp.issues or []) if i.get("code") != "extraction_interrupted"] + [
            pi._issue("extraction_interrupted", INTERRUPTED)]
        db.commit()
        log.warning("paper import %s was left extracting with no run behind it; marked failed", imp.id)
    return imp


def _imp(db: Session, import_id: int) -> m.PaperImport:
    return pi.get_import(db, import_id)


def _full(imp: m.PaperImport) -> ImportOut:
    out = ImportOut.full(imp, pi.blockers(imp))
    out.live = extraction_progress.get(imp.id)
    return out


def _rejected(exc: UnsupportedDocument) -> HTTPException:
    return HTTPException(exc.status_code, exc.detail)


# ------------------------------------------------------------------------------- imports


@router.get(BASE + "/taxonomy")
def taxonomy() -> dict:
    """Subtopic → subject / chapter / topic, for the review dropdowns."""
    return {
        sub: {"subject": subj, "chapter": ch, "topic": tp}
        for sub, (subj, ch, tp) in sorted(paper_extraction.subtopic_index().items())
    }


FROM_PAPER = "FROM_PAPER"


def _blueprint(blueprint_id: str):
    """(blueprint, mode) for a blueprint id; FROM_PAPER starts from JEE Main's marking and
    duration and takes its sections from the printed paper."""
    if blueprint_id == FROM_PAPER:
        return BLUEPRINTS["JEE_MAIN_2025"](), "from_paper"
    if blueprint_id in BLUEPRINTS:
        return BLUEPRINTS[blueprint_id](), "fixed"
    raise HTTPException(422, f"unknown blueprint_id {blueprint_id!r}; known: {sorted(BLUEPRINTS) + [FROM_PAPER]}")


@router.post(BASE, response_model=ImportOut, status_code=status.HTTP_201_CREATED)
def create_import(body: PaperImportIn, db: Session = Depends(get_db)) -> ImportOut:
    if body.blueprint is not None:
        bp, mode = body.blueprint, "fixed"
    else:
        bp, mode = _blueprint(body.blueprint_id)
    imp = pi.create_import(db, body.assessment_id, body.title, bp, mode)
    db.commit()
    return _full(imp)


@router.put(BASE + "/{import_id}/blueprint", response_model=ImportOut)
def set_blueprint(import_id: int, body: BlueprintIn, db: Session = Depends(get_db)) -> ImportOut:
    """Use the paper's own printed sections (FROM_PAPER) or a built-in blueprint, before publishing."""
    bp, mode = _blueprint(body.blueprint_id)
    imp = _imp(db, import_id)
    pi.set_blueprint_mode(db, imp, mode, bp if mode == "fixed" else None)
    db.commit()
    return _full(imp)


@router.get(BASE, response_model=List[ImportSummaryOut])
def list_imports(db: Session = Depends(get_db)) -> List[ImportSummaryOut]:
    rows = db.scalars(select(m.PaperImport).order_by(m.PaperImport.created_at.desc())).all()
    for row in rows:
        _settle_abandoned(db, row)
    return [ImportSummaryOut.of(i, pi.blockers(i)) for i in rows]


@router.get(BASE + "/{import_id}", response_model=ImportOut)
def get_import(import_id: int, db: Session = Depends(get_db)) -> ImportOut:
    return _full(_settle_abandoned(db, _imp(db, import_id)))


@router.get(BASE + "/{import_id}/deletion", response_model=DeletionOut)
def deletion_preview(import_id: int, db: Session = Depends(get_db),
                     storage: Storage = Depends(get_storage)) -> DeletionOut:
    """What DELETE would remove, for the confirm dialog."""
    return DeletionOut.of(pi.deletion_plan(db, storage, _imp(db, import_id)))


@router.delete(BASE + "/{import_id}", status_code=status.HTTP_204_NO_CONTENT,
               responses={409: {"description": "Pages are still being read"}})
def delete_import(import_id: int, db: Session = Depends(get_db), storage: Storage = Depends(get_storage)):
    """Deletes an import and its stored scans and page images, freeing their disk space.

    Students' results are kept: a published paper that anyone has sat stays, with its sittings,
    so no memory needs rebuilding. A published paper nobody has sat that came only from this
    import is deleted too."""
    imp = _imp(db, import_id)
    prefix = pi.storage_prefix(imp)
    plan = pi.delete_import(db, storage, imp)
    db.commit()
    delete_quietly(storage, plan.uris)
    delete_prefix_quietly(storage, prefix)


# ----------------------------------------------------------------------------- documents


@router.post(BASE + "/{import_id}/documents", response_model=List[DocumentOut], status_code=status.HTTP_201_CREATED)
def upload_documents(
    import_id: int,
    kind: m.DocumentKind = Form(...),
    files: List[UploadFile] = File(..., description="PDF, JPG or PNG; several files are kept in the order sent"),
    db: Session = Depends(get_db),
    storage: Storage = Depends(get_storage),
) -> List[DocumentOut]:
    imp = _imp(db, import_id)
    settings = pi.import_settings()
    out = []
    for f in files:
        data = f.file.read(settings.max_upload_bytes + 1)
        try:
            r = pi.add_document(db, storage, imp, kind, f.filename, data, settings)
        except UnsupportedDocument as exc:
            db.rollback()
            raise HTTPException(exc.status_code, f"{f.filename}: {exc.detail}")
        out.append(DocumentOut.of(r.document, created=r.created))
    if imp.drafts:  # pages added after a reading: say at once that they still need reading
        pi.rebuild_drafts(db, imp)
    db.commit()
    return out


@router.put(BASE + "/{import_id}/marking", response_model=ImportOut)
def set_marking(import_id: int, body: MarkingIn, db: Session = Depends(get_db)) -> ImportOut:
    """Marks for a correct, wrong and blank answer, for every question of this paper."""
    imp = _imp(db, import_id)
    pi.set_marking(db, imp, body.model_dump())
    db.commit()
    return _full(imp)


@router.delete(BASE + "/{import_id}/marking", response_model=ImportOut)
def clear_marking(import_id: int, db: Session = Depends(get_db)) -> ImportOut:
    """Back to the marking printed on the paper (or the blueprint's)."""
    imp = _imp(db, import_id)
    pi.set_marking(db, imp, None)
    db.commit()
    return _full(imp)


@router.post(BASE + "/{import_id}/rematch", response_model=ImportOut)
def rematch(import_id: int, db: Session = Depends(get_db)) -> ImportOut:
    """Lay out the questions and match the answer key again from what was already read (no AI)."""
    imp = _imp(db, import_id)
    if imp.status == m.ImportStatus.EXTRACTING:
        raise HTTPException(409, "pages are still being read; match the key when that finishes")
    pi.rebuild_drafts(db, imp)
    db.commit()
    return _full(imp)


@router.delete(BASE + "/{import_id}/documents/{document_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_document(import_id: int, document_id: int, db: Session = Depends(get_db),
                    storage: Storage = Depends(get_storage)):
    uris = pi.delete_document(db, storage, _imp(db, import_id), document_id)
    db.commit()
    delete_quietly(storage, uris)


@router.get(BASE + "/{import_id}/pages/{page_id}/image",
            responses={200: {"content": {"image/png": {}}}, 404: {"description": "No such page"}})
def page_image(import_id: int, page_id: int, db: Session = Depends(get_db), storage: Storage = Depends(get_storage)):
    page = db.get(m.SourcePage, page_id)
    if page is None or page.document.import_id != import_id:
        raise crud.NotFound(f"page {page_id} not found in import {import_id}")
    return Response(storage.get(page.image_uri), media_type="image/png",
                    headers={"Cache-Control": "private, max-age=3600"})


# ---------------------------------------------------------------------------- extraction


def _run_extraction(factory: Callable[[], Session], storage: Storage, claude: Optional[Claude], import_id: int,
                    kinds: Optional[List[m.DocumentKind]], force: bool, failed_only: bool = False) -> None:
    db = factory()
    try:
        imp = pi.get_import(db, import_id)
        docs = [d for d in imp.documents if not kinds or d.kind in kinds]
        # Without force a run reads only pages never read, failed or read in part, which is
        # exactly a retry of the failed pages.
        force = force and not failed_only
        only = None
        if claude is not None:
            extraction_progress.set_total(import_id, sum(len(paper_extraction.pages_to_read(d, force, only)) for d in docs))
        kind_label = {m.DocumentKind.QUESTION_PAPER: "question paper", m.DocumentKind.ANSWER_KEY: "answer key"}

        def label(page: m.SourcePage) -> str:
            return f"{kind_label.get(page.document.kind, 'page')} page {page.page_no}"

        def on_page(page: m.SourcePage) -> None:
            extraction_progress.page(import_id, label(page))

        def on_part(page: m.SourcePage, n: int) -> None:
            extraction_progress.step(import_id, f"Reading {label(page)}, part {n}")

        # Commit after every page: no write transaction stays open while the AI works, so the
        # rest of the app can keep saving during a long read.
        pi.run_extraction(db, storage, claude, imp, kinds=kinds, force=force, on_page=on_page,
                          on_part=on_part, commit=db.commit, only_pages=only)
        imp.issues = [i for i in (imp.issues or []) if i.get("code") != "extraction_interrupted"]
        db.commit()
    except Exception as exc:  # keep the import visible as failed instead of stuck in "extracting"
        log.exception("paper extraction failed for import %s", import_id)
        db.rollback()
        imp = db.get(m.PaperImport, import_id)
        if imp is not None:
            imp.status = m.ImportStatus.FAILED
            imp.issues = (imp.issues or []) + [pi._issue("extraction_failed", f"extraction failed: {exc}")]
            db.commit()
    finally:
        db.close()
        extraction_progress.finish(import_id)


@router.post(BASE + "/{import_id}/extract", response_model=ImportOut, status_code=status.HTTP_202_ACCEPTED)
def extract(
    import_id: int,
    background: BackgroundTasks,
    body: ExtractIn = ExtractIn(),
    db: Session = Depends(get_db),
    storage: Storage = Depends(get_storage),
    claude: Optional[Claude] = Depends(get_claude),
    factory: Callable[[], Session] = Depends(get_session_factory),
) -> ImportOut:
    """Starts extraction in the background; poll GET /paper-imports/{id} for progress."""
    imp = _settle_abandoned(db, _imp(db, import_id))
    if imp.status == m.ImportStatus.EXTRACTING:
        raise crud.Conflict("extraction is already running")
    if not imp.documents:
        raise crud.Conflict("upload the question paper and answer key first")
    if claude is not None and get_settings().ai_monthly_token_cap > 0 and \
            month_tokens(db) >= get_settings().ai_monthly_token_cap:
        claude = None  # monthly AI cap reached: pages wait to be read, as with no key
    extraction_progress.start(import_id)  # before the commit, so no reader sees "extracting" without a run
    imp.status = m.ImportStatus.EXTRACTING
    try:
        db.commit()
    except Exception:
        extraction_progress.finish(import_id)
        raise
    background.add_task(_run_extraction, factory, storage, claude, import_id, body.kinds, body.force, body.failed_only)
    return _full(imp)


# -------------------------------------------------------------------------------- review


@router.get(BASE + "/{import_id}/questions", response_model=List[DraftOut])
def list_drafts(import_id: int, needs_review: bool = False, db: Session = Depends(get_db)) -> List[DraftOut]:
    drafts = sorted(_imp(db, import_id).drafts, key=lambda d: d.position)
    if needs_review:
        drafts = [d for d in drafts if d.issues or d.review_status != m.ReviewStatus.APPROVED]
    return [DraftOut.of(d) for d in drafts]


@router.patch(BASE + "/{import_id}/questions/{question_id}", response_model=DraftOut)
def patch_draft(import_id: int, question_id: str, body: DraftPatchIn, db: Session = Depends(get_db)) -> DraftOut:
    d = pi.update_draft(db, _imp(db, import_id), question_id, body.changes, body.approve, body.reviewer)
    db.commit()
    return DraftOut.of(d)


@router.post(BASE + "/{import_id}/questions/bulk")
def bulk_edit(import_id: int, body: BulkIn, db: Session = Depends(get_db)) -> dict:
    n = pi.bulk_set(db, _imp(db, import_id), body.question_ids, body.changes, body.reviewer)
    db.commit()
    return {"updated": n}


@router.post(BASE + "/{import_id}/approve-clean")
def approve_clean(import_id: int, body: ReviewerIn = ReviewerIn(), db: Session = Depends(get_db)) -> dict:
    n = pi.approve_clean(db, _imp(db, import_id), body.reviewer)
    db.commit()
    return {"approved": n}


@router.get(BASE + "/{import_id}/key", response_model=List[KeyRowOut])
def answer_key(import_id: int, db: Session = Depends(get_db)) -> List[KeyRowOut]:
    """The whole key as one grid, for side-by-side approval against the scan."""
    rows = []
    for d in sorted(_imp(db, import_id).drafts, key=lambda d: d.position):
        f, fm = d.fields, d.field_meta.get("correct_answer", {})
        prov = fm.get("provenance") or [{}]
        rows.append(KeyRowOut(
            question_id=d.question_id, printed_number=d.printed_number, question_type=f.get("question_type"),
            correct_answer=f.get("correct_answer"), numerical_tolerance=f.get("numerical_tolerance"),
            key_status=f.get("key_status"), accepted_answers=f.get("accepted_answers") or [],
            source=fm.get("source"), confidence=fm.get("confidence"), page_id=prov[0].get("page_id"),
        ))
    return rows


@router.post(BASE + "/{import_id}/approve-key", response_model=ImportOut)
def approve_key(import_id: int, body: ReviewerIn = ReviewerIn(), db: Session = Depends(get_db)) -> ImportOut:
    imp = _imp(db, import_id)
    pi.approve_key(db, imp, body.reviewer)
    db.commit()
    return _full(imp)


@router.post(BASE + "/{import_id}/publish", response_model=PublishOut,
             responses={409: {"description": "Blockers remain, or the key changed for a paper students already sat"}})
def publish(
    import_id: int,
    body: PublishIn = PublishIn(),
    db: Session = Depends(get_db),
    storage: Storage = Depends(get_storage),
    claude: Optional[Claude] = Depends(get_claude),
    settings: Settings = Depends(get_settings),
) -> PublishOut:
    r = pi.publish(db, storage, claude, settings, _imp(db, import_id), body.reviewer, body.confirm_regrade)
    db.commit()
    return PublishOut(**r.__dict__)


# --------------------------------------------------------------------- responses upload


def _ingest_out(r) -> IngestOut:
    return IngestOut(
        sitting_id=r.sitting.id, student_id=r.sitting.student_id, assessment_id=r.sitting.assessment_id,
        created=r.created, paper_created=r.paper_created, questions=r.questions, attempted=r.attempted,
        correct=r.correct, rough_work_refs=r.rough_work_refs, warnings=r.warnings,
    )


@router.post("/assessments/{assessment_id}/responses", response_model=IngestOut, status_code=status.HTTP_201_CREATED)
def upload_responses(
    assessment_id: str,
    body: ResponsesIn,
    response: Response,
    db: Session = Depends(get_db),
    storage: Storage = Depends(get_storage),
    settings: Settings = Depends(get_settings),
) -> IngestOut:
    """One student's answers for a published paper; question data comes from the paper."""
    r = responses.ingest_responses(db, assessment_id, body.student_id, body.taken_at, body.responses,
                                   storage if settings.store_raw_payloads else None)
    db.commit()
    response.status_code = status.HTTP_201_CREATED if r.created else status.HTTP_200_OK
    return _ingest_out(r)


@router.post("/assessments/{assessment_id}/responses/csv", response_model=IngestOut,
             status_code=status.HTTP_201_CREATED)
def upload_responses_csv(
    assessment_id: str,
    response: Response,
    file: UploadFile = File(..., description="question_id,answer[,time_spent_seconds,...]"),
    student_id: str = Form(...),
    taken_at: datetime = Form(...),
    db: Session = Depends(get_db),
    storage: Storage = Depends(get_storage),
    settings: Settings = Depends(get_settings),
) -> IngestOut:
    raw = file.file.read(MAX_CSV_BYTES + 1)
    if len(raw) > MAX_CSV_BYTES:
        raise HTTPException(413, "CSV larger than 2 MB")
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise HTTPException(422, "CSV must be UTF-8 encoded")
    rows = responses.parse_csv(text)
    r = responses.ingest_responses(db, assessment_id, student_id, taken_at, rows,
                                   storage if settings.store_raw_payloads else None)
    db.commit()
    response.status_code = status.HTTP_201_CREATED if r.created else status.HTTP_200_OK
    return _ingest_out(r)
