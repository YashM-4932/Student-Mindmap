"""Derived records produced by the processing pipeline (Steps 7, 12-15).

Raw evidence (attempts, rough work) stays in ``core``; everything here is derived and can
be recomputed or audited against it.
"""

from __future__ import annotations

from datetime import datetime
from typing import Optional

from sqlalchemy import Boolean, DateTime, Float, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db import Base
from app.models.core import QuestionAttempt
from app.models.types import JSONType, TimestampMixin, str_enum, utcnow
from app.schemas.analysis import Diagnosis


class QuestionDiagnosisRecord(TimestampMixin, Base):
    """Step 7: one fused, rule-based diagnosis per attempt (L1 derived fact)."""

    __tablename__ = "question_diagnoses"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    attempt_id: Mapped[int] = mapped_column(
        ForeignKey("question_attempts.id", ondelete="CASCADE"), unique=True, nullable=False
    )
    diagnosis: Mapped[Diagnosis] = mapped_column(str_enum(Diagnosis, "diagnosis"), nullable=False, index=True)
    secondary: Mapped[list] = mapped_column(JSONType, default=list, nullable=False)
    rule_id: Mapped[str] = mapped_column(String(64), nullable=False)
    evidence_sources: Mapped[list] = mapped_column(JSONType, default=list, nullable=False)
    confidence: Mapped[float] = mapped_column(Float, nullable=False)
    eligible_for_memory: Mapped[bool] = mapped_column(Boolean, nullable=False)
    rationale: Mapped[str] = mapped_column(Text, nullable=False)
    inputs: Mapped[dict] = mapped_column(JSONType, default=dict, nullable=False)  # evidence values used

    attempt: Mapped[QuestionAttempt] = relationship()


class TokenUsage(Base):
    """Step 12: one row per Claude call (the token ledger)."""

    __tablename__ = "token_usage"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False, index=True)
    task: Mapped[str] = mapped_column(String(40), nullable=False, index=True)  # vision | feedback | strategy
    model: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False)  # ok | error | refused | invalid
    # SET NULL keeps aggregate usage after a student's data is deleted, without identifying them.
    student_id: Mapped[Optional[str]] = mapped_column(ForeignKey("students.id", ondelete="SET NULL"), index=True)
    assessment_id: Mapped[Optional[str]] = mapped_column(String(64))
    input_tokens: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    output_tokens: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    cache_read_tokens: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    cache_write_tokens: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    context_tokens_estimate: Mapped[Optional[int]] = mapped_column(Integer)
    latency_ms: Mapped[Optional[int]] = mapped_column(Integer)
    detail: Mapped[Optional[str]] = mapped_column(Text)


class FeedbackReport(TimestampMixin, Base):
    """Step 13: the current post-exam report for a sitting (regenerating replaces it)."""

    __tablename__ = "feedback_reports"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    sitting_id: Mapped[int] = mapped_column(ForeignKey("sittings.id", ondelete="CASCADE"), unique=True, nullable=False)
    student_id: Mapped[str] = mapped_column(ForeignKey("students.id", ondelete="CASCADE"), index=True, nullable=False)
    source: Mapped[str] = mapped_column(String(20), nullable=False)  # ai (LLM-written) | template
    model: Mapped[Optional[str]] = mapped_column(String(64))
    report: Mapped[dict] = mapped_column(JSONType, nullable=False)
    context_stats: Mapped[dict] = mapped_column(JSONType, default=dict, nullable=False)
    validation: Mapped[dict] = mapped_column(JSONType, default=dict, nullable=False)


class Strategy(TimestampMixin, Base):
    """Steps 14-15: a pre-exam plan and, after the next sitting, how it went."""

    __tablename__ = "strategies"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    student_id: Mapped[str] = mapped_column(ForeignKey("students.id", ondelete="CASCADE"), index=True, nullable=False)
    exam_label: Mapped[Optional[str]] = mapped_column(String(200))
    blueprint: Mapped[dict] = mapped_column(JSONType, nullable=False)
    plan: Mapped[dict] = mapped_column(JSONType, nullable=False)  # all numbers computed in Python
    rationale: Mapped[list] = mapped_column(JSONType, default=list, nullable=False)
    predicted: Mapped[dict] = mapped_column(JSONType, default=dict, nullable=False)
    explanation: Mapped[dict] = mapped_column(JSONType, default=dict, nullable=False)
    confidence: Mapped[str] = mapped_column(String(10), nullable=False)  # low | medium | high
    source: Mapped[str] = mapped_column(String(20), nullable=False)  # ai (LLM-written) | template
    status: Mapped[str] = mapped_column(String(20), default="pending", nullable=False, index=True)
    based_on_sittings: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    evaluated_sitting_id: Mapped[Optional[int]] = mapped_column(ForeignKey("sittings.id", ondelete="SET NULL"))
    evaluation: Mapped[Optional[dict]] = mapped_column(JSONType)
