"""Persistent student memory (L2 digests, L3 student model).

These tables are *updated in place* as new evidence arrives (Steps 9–11); they do
not grow as an append-only text history. Every summary keeps references back to
the supporting assessment / question IDs.
"""

from __future__ import annotations

from datetime import datetime
from enum import Enum
from typing import Optional

from sqlalchemy import DateTime, Float, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db import Base
from app.models.core import Sitting
from app.models.types import JSONType, TimestampMixin, str_enum


class SkillLevel(str, Enum):
    SUBJECT = "subject"
    CHAPTER = "chapter"
    TOPIC = "topic"
    SUBTOPIC = "subtopic"


class InsightStatus(str, Enum):
    CANDIDATE = "candidate"  # seen, not yet supported enough to surface
    OPEN = "open"
    IMPROVING = "improving"
    RESOLVED = "resolved"


class SessionDigest(TimestampMixin, Base):
    """L2: one assessment-level summary per sitting (computed in Python, Step 8)."""

    __tablename__ = "session_digests"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    sitting_id: Mapped[int] = mapped_column(
        ForeignKey("sittings.id", ondelete="CASCADE"), unique=True, nullable=False
    )
    student_id: Mapped[str] = mapped_column(
        ForeignKey("students.id", ondelete="CASCADE"), index=True, nullable=False
    )
    digest_version: Mapped[str] = mapped_column(String(16), default="1", nullable=False)
    total_marks: Mapped[Optional[float]] = mapped_column(Float)
    max_marks: Mapped[Optional[float]] = mapped_column(Float)
    accuracy: Mapped[Optional[float]] = mapped_column(Float)
    metrics: Mapped[dict] = mapped_column(JSONType, default=dict, nullable=False)  # section/topic stats, time sinks
    skill_deltas: Mapped[dict] = mapped_column(JSONType, default=dict, nullable=False)

    sitting: Mapped[Sitting] = relationship()


class SkillState(TimestampMixin, Base):
    """L3: per-student mastery for one node of the taxonomy."""

    __tablename__ = "skill_states"
    __table_args__ = (UniqueConstraint("student_id", "skill_key", name="uq_skill_per_student"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    student_id: Mapped[str] = mapped_column(
        ForeignKey("students.id", ondelete="CASCADE"), index=True, nullable=False
    )
    # Path like "Mathematics/Integral Calculus/Integration/Integration by Parts"
    skill_key: Mapped[str] = mapped_column(String(400), nullable=False)
    level: Mapped[SkillLevel] = mapped_column(str_enum(SkillLevel, "skill_level"), nullable=False)

    attempts: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    correct: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    conceptual_errors: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    computational_errors: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    mastery: Mapped[float] = mapped_column(Float, default=0.5, nullable=False)  # (correct+1)/(attempts+2)
    avg_time_ratio: Mapped[Optional[float]] = mapped_column(Float)  # time / expected; speed kept separate
    confidence: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    trend: Mapped[Optional[float]] = mapped_column(Float)  # mastery change at last update
    last_attempt_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))


class BehaviorProfile(TimestampMixin, Base):
    """L3: fixed set of behavioural traits, one row per student."""

    __tablename__ = "behavior_profiles"

    student_id: Mapped[str] = mapped_column(ForeignKey("students.id", ondelete="CASCADE"), primary_key=True)
    sittings_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    # {"overinvestment": {"score": 0.4, "n": 2}, "premature_skipping": ..., "repeated_revisiting": ...,
    #  "negative_review": ..., "fatigue": ...}
    traits: Mapped[dict] = mapped_column(JSONType, default=dict, nullable=False)


class InsightCard(TimestampMixin, Base):
    """L3: recurring, evidence-backed pattern, deduplicated by (pattern_id, scope)."""

    __tablename__ = "insight_cards"
    __table_args__ = (UniqueConstraint("student_id", "pattern_id", "scope", name="uq_insight_pattern_scope"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    student_id: Mapped[str] = mapped_column(
        ForeignKey("students.id", ondelete="CASCADE"), index=True, nullable=False
    )
    pattern_id: Mapped[str] = mapped_column(String(64), nullable=False)  # e.g. "overinvestment"
    scope: Mapped[str] = mapped_column(String(400), default="global", nullable=False)  # or a skill_key
    status: Mapped[InsightStatus] = mapped_column(
        str_enum(InsightStatus, "insight_status"), default=InsightStatus.CANDIDATE, nullable=False, index=True
    )
    frequency: Mapped[int] = mapped_column(Integer, default=1, nullable=False)  # sittings showing the pattern
    # Later tests that could have shown the pattern but did not, while the card is still a candidate.
    misses: Mapped[int] = mapped_column(Integer, default=0, server_default="0", nullable=False)
    confidence: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    severity: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)  # used for retrieval ranking
    summary: Mapped[str] = mapped_column(Text, default="", nullable=False)
    # [{"assessment_id": "MOCK_01", "question_id": "Q14"}, ...] — bounded list, most recent kept
    evidence_refs: Mapped[list] = mapped_column(JSONType, default=list, nullable=False)
    first_seen_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    last_seen_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
