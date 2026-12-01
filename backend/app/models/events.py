"""Raw exam-player events (online tests).

One row per thing the student did in the test player: opened a question, saved / cleared an
answer, marked for review, switched away from the tab, went idle. This is L0 evidence for the
time-based analytics in ``services/exam_analytics.py`` (active time per question, first look,
subject movement, 30-minute curve, negative review).

Events are keyed by (student, paper) rather than by sitting so the player can stream them
*during* the exam, before the final Assessment payload creates the sitting. ``client_seq`` makes
retried uploads idempotent: the same (student, paper, seq) is stored once.
"""

from __future__ import annotations

from enum import Enum
from typing import Optional

from sqlalchemy import ForeignKey, Integer, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base
from app.models.types import JSONType, TimestampMixin, str_enum


class ExamEventType(str, Enum):
    EXAM_START = "exam_start"
    QUESTION_VIEW = "question_view"  # the student navigated to a question (implicitly leaves the previous one)
    ANSWER_SAVE = "answer_save"  # "Save & Next" / "Save" with an answer
    ANSWER_CLEAR = "answer_clear"  # saved answer removed
    MARK_REVIEW = "mark_review"
    UNMARK_REVIEW = "unmark_review"
    FOCUS_LOST = "focus_lost"  # tab hidden / window blurred
    FOCUS_GAINED = "focus_gained"
    IDLE_START = "idle_start"  # no input for the configured idle window
    IDLE_END = "idle_end"
    EXAM_SUBMIT = "exam_submit"


class ExamEvent(TimestampMixin, Base):
    __tablename__ = "exam_events"
    __table_args__ = (
        UniqueConstraint("student_id", "assessment_id", "client_seq", name="uq_exam_event_seq"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    student_id: Mapped[str] = mapped_column(
        ForeignKey("students.id", ondelete="CASCADE"), index=True, nullable=False
    )
    # No FK: the paper may not exist yet while the exam is still being streamed.
    assessment_id: Mapped[str] = mapped_column(String(64), index=True, nullable=False)
    client_seq: Mapped[int] = mapped_column(Integer, nullable=False)  # monotonically increasing per exam
    at_ms: Mapped[int] = mapped_column(Integer, nullable=False)  # milliseconds since exam start
    event_type: Mapped[ExamEventType] = mapped_column(str_enum(ExamEventType, "exam_event_type"), nullable=False)
    question_id: Mapped[Optional[str]] = mapped_column(String(64))  # external id, e.g. Q14
    previous_answer: Mapped[Optional[str]] = mapped_column(String(32))
    new_answer: Mapped[Optional[str]] = mapped_column(String(32))
    payload: Mapped[Optional[dict]] = mapped_column(JSONType)  # anything extra the player wants to keep
