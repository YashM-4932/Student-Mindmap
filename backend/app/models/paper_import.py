"""Paper import: question paper + answer key scans → reviewed questions (Phase 1).

Flow: a teacher creates a ``PaperImport``, uploads ``SourceDocument``s (question paper, answer
key; PDFs or images), each rendered into ``SourcePage``s. AI extraction fills ``QuestionDraft``
rows, which a teacher reviews and edits. Publishing copies approved drafts into the existing
``Assessment`` / ``Question`` tables, plus one ``QuestionMeta`` row per question for the fields
the original ``questions`` table does not have (options, key status, difficulty source...).

Nothing here is read by fusion, analytics or memory directly: they keep reading ``Question``.
"""

from __future__ import annotations

from datetime import datetime
from enum import Enum
from typing import List, Optional

from sqlalchemy import DateTime, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db import Base
from app.models.types import JSONType, TimestampMixin, str_enum


class ImportStatus(str, Enum):
    DRAFT = "draft"  # created, waiting for documents
    EXTRACTING = "extracting"
    NEEDS_REVIEW = "needs_review"
    PUBLISHED = "published"
    FAILED = "failed"


class DocumentKind(str, Enum):
    QUESTION_PAPER = "question_paper"
    ANSWER_KEY = "answer_key"
    SOLUTION_KEY = "solution_key"  # stored now, extracted in Phase 2


class DocumentStatus(str, Enum):
    UPLOADED = "uploaded"  # pages rendered, not yet extracted
    EXTRACTING = "extracting"
    EXTRACTED = "extracted"
    FAILED = "failed"


class PageQuality(str, Enum):
    OK = "ok"
    WARN = "warn"  # usable, but extraction may suffer (slightly blurry, low contrast)
    REJECTED = "rejected"  # too small / too blurry: rescan; never sent to AI


class ReviewStatus(str, Enum):
    PENDING = "pending"
    EDITED = "edited"
    APPROVED = "approved"


class KeyStatus(str, Enum):
    NORMAL = "normal"
    MULTIPLE_CORRECT = "multiple_correct"  # any of accepted_answers is correct
    BONUS = "bonus"  # every attempted answer gets full marks
    DROPPED = "dropped"  # removed from scoring


class DifficultySource(str, Enum):
    PRINTED = "printed"  # printed on the paper or key
    BANK = "bank"  # institute question bank
    TEACHER = "teacher"  # set in review
    LEGACY = "legacy"  # came in through the old JSON/CSV path


class PaperImport(TimestampMixin, Base):
    __tablename__ = "paper_imports"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    assessment_id: Mapped[str] = mapped_column(String(64), index=True, nullable=False)  # planned paper id
    title: Mapped[Optional[str]] = mapped_column(String(200))
    blueprint: Mapped[dict] = mapped_column(JSONType, nullable=False)
    # "fixed": use ``blueprint`` as given. "from_paper": rebuild it from the printed sections.
    blueprint_mode: Mapped[str] = mapped_column(String(20), default="fixed", server_default="fixed",
                                                nullable=False)
    # Marking a teacher set ({correct, incorrect, unattempted}); None = printed on the paper, else blueprint.
    marking: Mapped[Optional[dict]] = mapped_column(JSONType, nullable=True)
    status: Mapped[ImportStatus] = mapped_column(
        str_enum(ImportStatus, "import_status"), default=ImportStatus.DRAFT, nullable=False
    )
    issues: Mapped[list] = mapped_column(JSONType, default=list, nullable=False)  # import-level issues
    progress: Mapped[dict] = mapped_column(JSONType, default=dict, nullable=False)  # per-kind page counts
    key_approved_by: Mapped[Optional[str]] = mapped_column(String(200))
    key_approved_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    published_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    published_by: Mapped[Optional[str]] = mapped_column(String(200))

    documents: Mapped[List["SourceDocument"]] = relationship(
        back_populates="paper_import", cascade="all, delete-orphan", order_by="SourceDocument.order"
    )
    drafts: Mapped[List["QuestionDraft"]] = relationship(
        back_populates="paper_import", cascade="all, delete-orphan", order_by="QuestionDraft.position"
    )


class SourceDocument(TimestampMixin, Base):
    __tablename__ = "source_documents"
    __table_args__ = (UniqueConstraint("import_id", "sha256", name="uq_source_document_sha"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    import_id: Mapped[int] = mapped_column(
        ForeignKey("paper_imports.id", ondelete="CASCADE"), index=True, nullable=False
    )
    kind: Mapped[DocumentKind] = mapped_column(str_enum(DocumentKind, "document_kind"), nullable=False)
    order: Mapped[int] = mapped_column(Integer, default=0, nullable=False)  # order among same-kind files
    original_filename: Mapped[Optional[str]] = mapped_column(String(255))
    content_type: Mapped[Optional[str]] = mapped_column(String(50))
    uri: Mapped[str] = mapped_column(String(500), nullable=False)
    sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    page_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    status: Mapped[DocumentStatus] = mapped_column(
        str_enum(DocumentStatus, "document_status"), default=DocumentStatus.UPLOADED, nullable=False
    )
    error: Mapped[Optional[str]] = mapped_column(Text)

    paper_import: Mapped[PaperImport] = relationship(back_populates="documents")
    pages: Mapped[List["SourcePage"]] = relationship(
        back_populates="document", cascade="all, delete-orphan", order_by="SourcePage.page_no"
    )


class SourcePage(TimestampMixin, Base):
    __tablename__ = "source_pages"
    __table_args__ = (UniqueConstraint("document_id", "page_no", name="uq_source_page_no"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    document_id: Mapped[int] = mapped_column(
        ForeignKey("source_documents.id", ondelete="CASCADE"), index=True, nullable=False
    )
    page_no: Mapped[int] = mapped_column(Integer, nullable=False)  # 1-based within the document
    image_uri: Mapped[str] = mapped_column(String(500), nullable=False)
    width: Mapped[int] = mapped_column(Integer, nullable=False)
    height: Mapped[int] = mapped_column(Integer, nullable=False)
    quality: Mapped[PageQuality] = mapped_column(str_enum(PageQuality, "page_quality"), nullable=False)
    quality_notes: Mapped[list] = mapped_column(JSONType, default=list, nullable=False)
    extraction: Mapped[Optional[dict]] = mapped_column(JSONType)  # validated AI output for this page
    error: Mapped[Optional[str]] = mapped_column(Text)

    document: Mapped[SourceDocument] = relationship(back_populates="pages")


class QuestionDraft(TimestampMixin, Base):
    """One extracted, editable question. ``fields`` mirror the v1 ``Question`` contract plus
    options / key status; ``field_meta[name]`` = {source, confidence, provenance:[{page_id, bbox}]}."""

    __tablename__ = "question_drafts"
    __table_args__ = (UniqueConstraint("import_id", "question_id", name="uq_question_draft_qid"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    import_id: Mapped[int] = mapped_column(
        ForeignKey("paper_imports.id", ondelete="CASCADE"), index=True, nullable=False
    )
    position: Mapped[int] = mapped_column(Integer, nullable=False)  # 1-based order in the paper
    printed_number: Mapped[Optional[str]] = mapped_column(String(16))
    question_id: Mapped[str] = mapped_column(String(64), nullable=False)  # e.g. Q14
    section_id: Mapped[Optional[str]] = mapped_column(String(64))
    fields: Mapped[dict] = mapped_column(JSONType, default=dict, nullable=False)
    field_meta: Mapped[dict] = mapped_column(JSONType, default=dict, nullable=False)
    issues: Mapped[list] = mapped_column(JSONType, default=list, nullable=False)
    review_status: Mapped[ReviewStatus] = mapped_column(
        str_enum(ReviewStatus, "review_status"), default=ReviewStatus.PENDING, nullable=False
    )
    reviewed_by: Mapped[Optional[str]] = mapped_column(String(200))
    reviewed_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))

    paper_import: Mapped[PaperImport] = relationship(back_populates="drafts")


class QuestionMeta(TimestampMixin, Base):
    """Extra per-question data for published papers, 1:1 with ``questions`` (kept in its own table
    so the original ``questions`` table and every reader of it stay unchanged)."""

    __tablename__ = "question_meta"

    question_pk: Mapped[int] = mapped_column(ForeignKey("questions.id", ondelete="CASCADE"), primary_key=True)
    options: Mapped[Optional[dict]] = mapped_column(JSONType)  # {"A": "...", ...}
    assets: Mapped[list] = mapped_column(JSONType, default=list, nullable=False)  # [{page_id, bbox}]
    accepted_answers: Mapped[list] = mapped_column(JSONType, default=list, nullable=False)
    key_status: Mapped[KeyStatus] = mapped_column(
        str_enum(KeyStatus, "key_status"), default=KeyStatus.NORMAL, nullable=False
    )
    difficulty_source: Mapped[DifficultySource] = mapped_column(
        str_enum(DifficultySource, "difficulty_source"), nullable=False
    )
    import_id: Mapped[Optional[int]] = mapped_column(ForeignKey("paper_imports.id", ondelete="SET NULL"))
