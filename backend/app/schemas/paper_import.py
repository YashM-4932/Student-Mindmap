"""Request / response models for paper import and responses-only upload."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, ConfigDict, Field

from app import models as m
from app.schemas.assessment import ID_PATTERN, Blueprint
from app.services.responses import ResponseRow


class _In(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class PaperImportIn(_In):
    assessment_id: str = Field(..., pattern=ID_PATTERN, examples=["MOCK_03"])
    title: Optional[str] = Field(None, max_length=200)
    blueprint_id: str = Field("JEE_MAIN_2025", description="A built-in blueprint, or FROM_PAPER to take the "
                                                           "sections, sizes and numbering printed on the paper")
    blueprint: Optional[Blueprint] = Field(None, description="Overrides blueprint_id when given")


class BlueprintIn(_In):
    blueprint_id: str = Field(..., examples=["FROM_PAPER", "JEE_MAIN_2025"])


class MarkingIn(_In):
    """Marks for every question of the paper (DELETE the marking to go back to the printed one)."""
    correct: float = Field(..., gt=0, examples=[1, 4])
    incorrect: float = Field(0, le=0, examples=[0, -1])
    unattempted: float = 0


class ExtractIn(_In):
    kinds: Optional[List[m.DocumentKind]] = None
    force: bool = False
    failed_only: bool = Field(False, description="Read again only pages that failed or were read in part")


class DraftPatchIn(_In):
    changes: Dict[str, Any] = Field(default_factory=dict)
    approve: Optional[bool] = None
    reviewer: Optional[str] = Field(None, max_length=200)


class BulkIn(_In):
    question_ids: List[str] = Field(..., min_length=1)
    changes: Dict[str, Any]
    reviewer: Optional[str] = Field(None, max_length=200)


class ReviewerIn(_In):
    reviewer: Optional[str] = Field(None, max_length=200)


class PublishIn(ReviewerIn):
    confirm_regrade: bool = False


class ResponsesIn(_In):
    student_id: str = Field(..., pattern=ID_PATTERN)
    taken_at: datetime
    responses: List[ResponseRow] = Field(..., min_length=1)


class PageOut(BaseModel):
    id: int
    page_no: int
    width: int
    height: int
    quality: str
    quality_notes: List[str]
    extracted: bool
    error: Optional[str]

    @classmethod
    def of(cls, p: m.SourcePage) -> "PageOut":
        return cls(id=p.id, page_no=p.page_no, width=p.width, height=p.height, quality=p.quality.value,
                   quality_notes=p.quality_notes or [], extracted=p.extraction is not None, error=p.error)


class DocumentOut(BaseModel):
    id: int
    kind: str
    order: int
    original_filename: Optional[str]
    page_count: int
    status: str
    error: Optional[str]
    pages: List[PageOut]
    created: Optional[bool] = None  # only on upload: False = same file was already there

    @classmethod
    def of(cls, d: m.SourceDocument, created: Optional[bool] = None) -> "DocumentOut":
        return cls(id=d.id, kind=d.kind.value, order=d.order, original_filename=d.original_filename,
                   page_count=d.page_count, status=d.status.value, error=d.error,
                   pages=[PageOut.of(p) for p in d.pages], created=created)


class DraftOut(BaseModel):
    question_id: str
    position: int
    printed_number: Optional[str]
    section_id: Optional[str]
    fields: dict
    field_meta: dict
    issues: List[dict]
    review_status: str
    reviewed_by: Optional[str]

    @classmethod
    def of(cls, d: m.QuestionDraft) -> "DraftOut":
        return cls(question_id=d.question_id, position=d.position, printed_number=d.printed_number,
                   section_id=d.section_id, fields=d.fields, field_meta=d.field_meta, issues=d.issues,
                   review_status=d.review_status.value, reviewed_by=d.reviewed_by)


def reading_summary(imp: m.PaperImport) -> dict:
    """Page-by-page reading state: how many pages were read, which failed or were read in part,
    and which gave nothing, so the page says "3 of 9 pages failed" instead of hiding it."""
    total = read = 0
    failed, partial, empty, unread = [], [], [], []
    for d in imp.documents:
        if d.kind == m.DocumentKind.SOLUTION_KEY:
            continue
        list_key = "entries" if d.kind == m.DocumentKind.ANSWER_KEY else "questions"
        for p in d.pages:
            total += 1
            ex = p.extraction or {}
            row = {"document_id": d.id, "kind": d.kind.value, "page_id": p.id, "page_no": p.page_no,
                   "error": p.error, "found": len(ex.get(list_key) or [])}
            if p.quality == m.PageQuality.REJECTED:
                failed.append({**row, "error": "page rejected: rescan it"})
            elif p.extraction is None:
                (failed if p.error else unread).append(row)
            elif ex.get("incomplete"):
                partial.append(row)
            else:
                read += 1
                if not row["found"]:
                    empty.append(row)
    return {"pages": total, "read": read, "failed": failed, "partial": partial, "empty": empty, "unread": unread}


class ImportSummaryOut(BaseModel):
    id: int
    assessment_id: str
    title: Optional[str]
    status: str
    questions: int
    approved: int
    needs_attention: int
    blocker_count: int
    key_approved: bool
    published_at: Optional[datetime]
    created_at: datetime
    blueprint_mode: str = "fixed"
    pages: int = 0
    pages_read: int = 0
    pages_failed: int = 0  # failed, rejected or read only in part

    @classmethod
    def of(cls, imp: m.PaperImport, blockers: List[str]) -> "ImportSummaryOut":
        drafts = imp.drafts
        r = reading_summary(imp)
        return cls(
            id=imp.id, assessment_id=imp.assessment_id, title=imp.title, status=imp.status.value,
            questions=len(drafts), approved=sum(d.review_status == m.ReviewStatus.APPROVED for d in drafts),
            needs_attention=0 if imp.status == m.ImportStatus.PUBLISHED else
            sum(bool(d.issues) and d.review_status != m.ReviewStatus.APPROVED for d in drafts),
            blocker_count=len(blockers),
            key_approved=imp.key_approved_at is not None, published_at=imp.published_at, created_at=imp.created_at,
            blueprint_mode=imp.blueprint_mode or "fixed", pages=r["pages"], pages_read=r["read"],
            pages_failed=len(r["failed"]) + len(r["partial"]),
        )


class ImportOut(ImportSummaryOut):
    blueprint: dict
    issues: List[dict]
    blockers: List[str]
    progress: dict
    key_approved_by: Optional[str]
    documents: List[DocumentOut]
    # Live progress of a reading run in progress (pages total/done, current step); None otherwise.
    live: Optional[dict] = None
    reading: dict = Field(default_factory=dict)
    # The printed sections as read: [{label, subject, questions, first, last, type}]
    layout: List[dict] = Field(default_factory=list)
    # Marking: what the teacher set (None if not), and what the paper's instructions print.
    marking: Optional[dict] = None
    printed_marking: Optional[dict] = None

    @classmethod
    def full(cls, imp: m.PaperImport, blockers: List[str]) -> "ImportOut":
        from app.services import paper_import as pi  # local: the service imports these schemas

        base = ImportSummaryOut.of(imp, blockers).model_dump()
        return cls(**base, blueprint=imp.blueprint, issues=imp.issues, blockers=blockers, progress=imp.progress,
                   key_approved_by=imp.key_approved_by, documents=[DocumentOut.of(d) for d in imp.documents],
                   reading=reading_summary(imp), layout=pi.layout_summary(pi._stitch(imp)),
                   marking=imp.marking, printed_marking=pi.printed_marking(imp))


class KeyRowOut(BaseModel):
    question_id: str
    printed_number: Optional[str]
    question_type: Optional[str]
    correct_answer: Optional[str]
    numerical_tolerance: Optional[float]
    key_status: Optional[str]
    accepted_answers: List[str]
    source: Optional[str]
    confidence: Optional[float]
    page_id: Optional[int]


class DeletionOut(BaseModel):
    """What deleting a paper import removes (see ``paper_import.DeletionPlan``)."""

    assessment_id: str
    files: int
    bytes: int
    published: bool
    sittings: int
    students: int
    removes_paper: bool

    @classmethod
    def of(cls, plan) -> "DeletionOut":
        return cls(assessment_id=plan.assessment_id, files=len(plan.uris), bytes=plan.bytes,
                   published=plan.published, sittings=plan.sittings, students=plan.students,
                   removes_paper=plan.removes_paper)


class PublishOut(BaseModel):
    assessment_id: str
    created: bool
    questions: int
    regraded_sittings: List[int]
    reprocessed: List[int]
    changed_questions: List[str]
