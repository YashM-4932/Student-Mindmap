"""Assessment data: students, papers, questions, sittings, attempts, rough work.

Identity model
--------------
* ``Assessment`` is a *paper* (e.g. MOCK_01). Many students can sit the same paper.
* ``Question`` belongs to a paper and is shared by everyone who sits it.
* ``Sitting`` is one student × one paper (the unit that gets uploaded in Step 4).
* ``QuestionAttempt`` is one student's answer + telemetry for one question in a sitting.
* ``RoughWork`` is an image pointer (never a blob) attached to an attempt.
"""

from __future__ import annotations

from datetime import datetime
from enum import Enum
from typing import List, Optional

from sqlalchemy import (
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db import Base
from app.models.types import JSONType, TimestampMixin, str_enum
from app.schemas.assessment import AttemptStatus, Difficulty, ExamType, QuestionType, Subject


class RoughWorkStatus(str, Enum):
    PENDING_UPLOAD = "pending_upload"  # referenced by filename in the payload, file not yet received
    UPLOADED = "uploaded"  # stored in object storage, not yet analysed
    PROCESSING = "processing"
    ANALYZED = "analyzed"
    UNREADABLE = "unreadable"  # analysed but legibility/confidence too low to use
    FAILED = "failed"


class Student(TimestampMixin, Base):
    __tablename__ = "students"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)  # external student_id, e.g. S101
    display_name: Mapped[Optional[str]] = mapped_column(String(120))
    target_exam: Mapped[Optional[ExamType]] = mapped_column(str_enum(ExamType, "exam_type"))
    profile: Mapped[dict] = mapped_column(JSONType, default=dict, nullable=False)
    # Step 18: data leaves the system (to the Claude API) only with recorded consent.
    consent_ai_processing: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    consent_given_by: Mapped[Optional[str]] = mapped_column(String(200))  # e.g. "self" or "parent: <name>"
    consent_recorded_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))

    sittings: Mapped[List["Sitting"]] = relationship(
        back_populates="student", cascade="all, delete-orphan", passive_deletes=True
    )


class Assessment(TimestampMixin, Base):
    """A paper / blueprint. Shared across students."""

    __tablename__ = "assessments"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)  # external assessment_id, e.g. MOCK_01
    title: Mapped[Optional[str]] = mapped_column(String(200))
    exam_type: Mapped[ExamType] = mapped_column(str_enum(ExamType, "exam_type"), nullable=False)
    duration_minutes: Mapped[int] = mapped_column(Integer, nullable=False)
    blueprint: Mapped[dict] = mapped_column(JSONType, nullable=False)  # sections + marking scheme
    schema_version: Mapped[str] = mapped_column(String(16), nullable=False)

    questions: Mapped[List["Question"]] = relationship(
        back_populates="assessment", cascade="all, delete-orphan", order_by="Question.id"
    )
    sittings: Mapped[List["Sitting"]] = relationship(back_populates="assessment")


class Question(Base):
    __tablename__ = "questions"
    __table_args__ = (UniqueConstraint("assessment_id", "question_id", name="uq_question_per_paper"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    assessment_id: Mapped[str] = mapped_column(
        ForeignKey("assessments.id", ondelete="CASCADE"), index=True, nullable=False
    )
    question_id: Mapped[str] = mapped_column(String(64), nullable=False)  # external, e.g. Q14
    section_id: Mapped[str] = mapped_column(String(64), nullable=False)
    subject: Mapped[Subject] = mapped_column(str_enum(Subject, "subject"), nullable=False)
    question_type: Mapped[QuestionType] = mapped_column(str_enum(QuestionType, "question_type"), nullable=False)
    chapter: Mapped[str] = mapped_column(String(120), nullable=False)
    topic: Mapped[str] = mapped_column(String(120), nullable=False, index=True)
    subtopic: Mapped[str] = mapped_column(String(120), nullable=False)
    difficulty: Mapped[Difficulty] = mapped_column(str_enum(Difficulty, "difficulty"), nullable=False)
    correct_answer: Mapped[str] = mapped_column(String(32), nullable=False)
    numerical_tolerance: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    expected_time_seconds: Mapped[Optional[int]] = mapped_column(Integer)
    question_text: Mapped[Optional[str]] = mapped_column(Text)
    question_image_url: Mapped[Optional[str]] = mapped_column(String(500))

    assessment: Mapped[Assessment] = relationship(back_populates="questions")


class Sitting(TimestampMixin, Base):
    """One student taking one paper. Uniqueness here is the duplicate-submission guard."""

    __tablename__ = "sittings"
    __table_args__ = (UniqueConstraint("student_id", "assessment_id", name="uq_sitting_student_paper"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    student_id: Mapped[str] = mapped_column(
        ForeignKey("students.id", ondelete="CASCADE"), index=True, nullable=False
    )
    assessment_id: Mapped[str] = mapped_column(
        ForeignKey("assessments.id", ondelete="RESTRICT"), index=True, nullable=False
    )
    taken_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, index=True)
    schema_version: Mapped[str] = mapped_column(String(16), nullable=False)
    payload_sha256: Mapped[Optional[str]] = mapped_column(String(64))  # detects re-uploads of same payload
    raw_payload_uri: Mapped[Optional[str]] = mapped_column(String(500))  # L0: original payload in storage
    # Processing pipeline state (Steps 6-15).
    processed_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    memory_applied_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))  # L3 applied once
    processing: Mapped[Optional[dict]] = mapped_column(JSONType)  # summary of the last pipeline run

    student: Mapped[Student] = relationship(back_populates="sittings")
    assessment: Mapped[Assessment] = relationship(back_populates="sittings")
    attempts: Mapped[List["QuestionAttempt"]] = relationship(
        back_populates="sitting", cascade="all, delete-orphan", passive_deletes=True
    )


class QuestionAttempt(TimestampMixin, Base):
    """L1 attempt facts: answer + telemetry for one question in one sitting."""

    __tablename__ = "question_attempts"
    __table_args__ = (UniqueConstraint("sitting_id", "question_pk", name="uq_attempt_per_question"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    sitting_id: Mapped[int] = mapped_column(
        ForeignKey("sittings.id", ondelete="CASCADE"), index=True, nullable=False
    )
    question_pk: Mapped[int] = mapped_column(
        ForeignKey("questions.id", ondelete="RESTRICT"), index=True, nullable=False
    )

    student_answer: Mapped[Optional[str]] = mapped_column(String(32))
    is_correct: Mapped[Optional[bool]] = mapped_column(Boolean)  # null = unattempted
    status: Mapped[AttemptStatus] = mapped_column(str_enum(AttemptStatus, "attempt_status"), nullable=False)
    time_spent_seconds: Mapped[int] = mapped_column(Integer, nullable=False)
    first_seen_order: Mapped[Optional[int]] = mapped_column(Integer)
    first_seen_at_seconds: Mapped[Optional[int]] = mapped_column(Integer)
    visits: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    answer_changes: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    answer_history: Mapped[list] = mapped_column(JSONType, default=list, nullable=False)

    sitting: Mapped[Sitting] = relationship(back_populates="attempts")
    question: Mapped[Question] = relationship()
    rough_work: Mapped[List["RoughWork"]] = relationship(
        back_populates="attempt", cascade="all, delete-orphan", passive_deletes=True
    )

    @property
    def revisits(self) -> int:
        return max(self.visits - 1, 0)


class RoughWork(TimestampMixin, Base):
    __tablename__ = "rough_work"
    __table_args__ = (UniqueConstraint("attempt_id", "page", name="uq_rough_work_page"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    attempt_id: Mapped[int] = mapped_column(
        ForeignKey("question_attempts.id", ondelete="CASCADE"), index=True, nullable=False
    )
    page: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    # Storage URIs, never blobs. `uri` is the preprocessed image analysis reads;
    # `original_uri` is the untouched upload (L0) kept for audit / reprocessing.
    uri: Mapped[Optional[str]] = mapped_column(String(500))
    original_uri: Mapped[Optional[str]] = mapped_column(String(500))
    filename: Mapped[Optional[str]] = mapped_column(String(255))  # name referenced in the payload / uploaded
    # Describe the image at `uri`; details of the original live in `preprocessing["original"]`.
    content_type: Mapped[Optional[str]] = mapped_column(String(50))
    size_bytes: Mapped[Optional[int]] = mapped_column(Integer)
    width: Mapped[Optional[int]] = mapped_column(Integer)
    height: Mapped[Optional[int]] = mapped_column(Integer)
    sha256: Mapped[Optional[str]] = mapped_column(String(64))  # of the original upload; re-upload dedupe
    preprocessing: Mapped[Optional[dict]] = mapped_column(JSONType)  # steps applied, warnings, timings
    status: Mapped[RoughWorkStatus] = mapped_column(
        str_enum(RoughWorkStatus, "rough_work_status"),
        default=RoughWorkStatus.PENDING_UPLOAD,
        nullable=False,
        index=True,
    )
    # Filled in Step 6: validated RoughWorkAnalysis JSON + headline numbers for filtering.
    analysis: Mapped[Optional[dict]] = mapped_column(JSONType)
    legibility: Mapped[Optional[float]] = mapped_column(Float)
    confidence: Mapped[Optional[float]] = mapped_column(Float)
    model: Mapped[Optional[str]] = mapped_column(String(64))
    error: Mapped[Optional[str]] = mapped_column(Text)

    attempt: Mapped[QuestionAttempt] = relationship(back_populates="rough_work")
