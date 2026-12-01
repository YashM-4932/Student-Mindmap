"""Exam-player event contract (online tests).

The test player sends these in small batches while the exam is running (and once more on
submit). Answers are free strings here; they are normalised against the question type when the
analytics read them, because the paper may not have been uploaded yet.
"""

from __future__ import annotations

from typing import List, Optional

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.models.events import ExamEventType
from app.schemas.assessment import ID_PATTERN

QUESTION_EVENTS = {
    ExamEventType.QUESTION_VIEW, ExamEventType.ANSWER_SAVE, ExamEventType.ANSWER_CLEAR,
    ExamEventType.MARK_REVIEW, ExamEventType.UNMARK_REVIEW,
}

MAX_EVENTS_PER_BATCH = 2000


class ExamEventIn(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    seq: int = Field(..., ge=0, description="Client sequence number, strictly increasing within one exam")
    at_ms: int = Field(..., ge=0, description="Milliseconds since exam start (client monotonic clock)")
    type: ExamEventType
    question_id: Optional[str] = Field(None, pattern=ID_PATTERN)
    previous_answer: Optional[str] = Field(None, max_length=32)
    new_answer: Optional[str] = Field(None, max_length=32)
    payload: Optional[dict] = None

    @model_validator(mode="after")
    def _question_events_name_a_question(self) -> "ExamEventIn":
        if self.type in QUESTION_EVENTS and not self.question_id:
            raise ValueError(f"{self.type.value} events need a question_id")
        if self.type == ExamEventType.ANSWER_SAVE and not self.new_answer:
            raise ValueError("answer_save events need new_answer (use answer_clear to remove an answer)")
        return self


class ExamEventBatchIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    events: List[ExamEventIn] = Field(..., min_length=1, max_length=MAX_EVENTS_PER_BATCH)


class ExamEventBatchOut(BaseModel):
    student_id: str
    assessment_id: str
    received: int
    stored: int = Field(..., description="New events; already-stored sequence numbers are skipped")
    total: int = Field(..., description="Events stored for this exam so far")
