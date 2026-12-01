"""Request / response models for the HTTP API (separate from the ingestion data contract)."""

from __future__ import annotations

from datetime import datetime
from typing import Dict, List, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field

from app import models as m
from app.storage import LOCAL_SCHEME
from app.schemas.assessment import (
    ID_PATTERN,
    Blueprint,
    Difficulty,
    ExamType,
    Question,
    QuestionType,
    Subject,
)


class _In(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


# ---------------------------------------------------------------- requests


class StudentIn(_In):
    student_id: str = Field(..., pattern=ID_PATTERN, examples=["S101"])
    display_name: Optional[str] = Field(None, max_length=120)
    target_exam: Optional[ExamType] = ExamType.JEE_MAIN


class PaperIn(_In):
    assessment_id: str = Field(..., pattern=ID_PATTERN, examples=["MOCK_01"])
    title: Optional[str] = Field(None, max_length=200)
    blueprint: Blueprint
    questions: List[Question] = Field(default_factory=list)


class QuestionsIn(_In):
    questions: List[Question] = Field(..., min_length=1)


# --------------------------------------------------------------- responses


class StudentOut(BaseModel):
    student_id: str
    display_name: Optional[str]
    target_exam: Optional[ExamType]
    created_at: datetime
    sittings: int
    consent_ai_processing: bool = False
    consent_given_by: Optional[str] = None
    consent_recorded_at: Optional[datetime] = None
    strategy_feedback: Optional[dict] = None  # how the last evaluated plan went (Step 15)

    @classmethod
    def of(cls, st: m.Student) -> "StudentOut":
        return cls(
            student_id=st.id, display_name=st.display_name, target_exam=st.target_exam,
            created_at=st.created_at, sittings=len(st.sittings),
            consent_ai_processing=st.consent_ai_processing, consent_given_by=st.consent_given_by,
            consent_recorded_at=st.consent_recorded_at,
            strategy_feedback=(st.profile or {}).get("strategy_feedback"),
        )


class QuestionOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    question_id: str
    section_id: str
    subject: Subject
    question_type: QuestionType
    chapter: str
    topic: str
    subtopic: str
    difficulty: Difficulty
    correct_answer: str
    numerical_tolerance: float
    expected_time_seconds: Optional[int]
    question_text: Optional[str]
    question_image_url: Optional[str]


class PaperOut(BaseModel):
    assessment_id: str
    title: Optional[str]
    exam_type: str
    duration_minutes: int
    max_marks: float
    blueprint: dict
    questions: List[QuestionOut]

    @classmethod
    def of(cls, p: m.Assessment) -> "PaperOut":
        return cls(
            assessment_id=p.id, title=p.title, exam_type=p.exam_type.value, duration_minutes=p.duration_minutes,
            max_marks=Blueprint.model_validate(p.blueprint).max_marks, blueprint=p.blueprint,
            questions=[QuestionOut.model_validate(q) for q in p.questions],
        )


class QuestionsAddedOut(BaseModel):
    added: int
    unchanged: int
    total: int


class IngestOut(BaseModel):
    sitting_id: int
    student_id: str
    assessment_id: str
    created: bool = Field(..., description="False when an identical payload had already been stored")
    paper_created: bool
    questions: int
    attempted: int
    correct: int
    rough_work_refs: int
    warnings: List[str] = Field(default_factory=list)


class RoughWorkOut(BaseModel):
    id: int
    question_id: str
    page: int
    status: m.RoughWorkStatus
    filename: Optional[str]
    uri: Optional[str] = Field(None, description="Preprocessed image used for analysis (storage URI)")
    original_uri: Optional[str] = Field(None, description="Untouched upload kept for audit (L0)")
    content_type: Optional[str]
    size_bytes: Optional[int]
    width: Optional[int]
    height: Optional[int]
    sha256: Optional[str]
    error: Optional[str]
    file_url: Optional[str] = Field(None, description="API path that serves the preprocessed image")
    original_file_url: Optional[str]
    preprocessing: Optional[dict]
    updated_at: datetime

    @classmethod
    def of(cls, r: m.RoughWork, student_id: str, assessment_id: str, question_id: str) -> "RoughWorkOut":
        base = f"/api/students/{student_id}/sittings/{assessment_id}/questions/{question_id}/rough-work/{r.page}/file"

        def served(uri: Optional[str]) -> bool:
            return bool(uri) and uri.startswith(f"{LOCAL_SCHEME}://")

        return cls(
            id=r.id, question_id=question_id, page=r.page, status=r.status, filename=r.filename,
            uri=r.uri, original_uri=r.original_uri, content_type=r.content_type, size_bytes=r.size_bytes,
            width=r.width, height=r.height, sha256=r.sha256, error=r.error,
            file_url=base if served(r.uri) else None,
            original_file_url=f"{base}?variant=original" if served(r.original_uri) else None,
            preprocessing=r.preprocessing, updated_at=r.updated_at,
        )


class RoughWorkUploadOut(RoughWorkOut):
    outcome: Literal["created", "replaced", "reprocessed", "unchanged"]


class RoughWorkSummaryOut(BaseModel):
    student_id: str
    assessment_id: str
    counts: Dict[str, int] = Field(..., description="Images per status, e.g. pending_upload / uploaded / failed")
    items: List[RoughWorkOut]


class BulkFailure(BaseModel):
    filename: Optional[str]
    status_code: int
    detail: str


class RoughWorkBulkOut(BaseModel):
    stored: List[RoughWorkUploadOut]
    unmatched: List[Optional[str]] = Field(..., description="Files whose names matched no question")
    failed: List[BulkFailure]


class AttemptOut(BaseModel):
    attempt_id: int
    student_answer: Optional[str]
    is_correct: Optional[bool]
    status: str
    time_spent_seconds: int
    first_seen_order: Optional[int]
    first_seen_at_seconds: Optional[int]
    visits: int
    revisits: int
    answer_changes: int
    answer_history: list


class SittingItemOut(BaseModel):
    question: QuestionOut
    attempt: AttemptOut
    rough_work: List[RoughWorkOut]


class SittingSummaryOut(BaseModel):
    sitting_id: int
    assessment_id: str
    title: Optional[str]
    taken_at: datetime
    questions: int
    attempted: int
    correct: int

    @classmethod
    def of(cls, st: m.Sitting) -> "SittingSummaryOut":
        return cls(
            sitting_id=st.id, assessment_id=st.assessment_id, title=st.assessment.title, taken_at=st.taken_at,
            questions=len(st.attempts),
            attempted=sum(1 for a in st.attempts if a.student_answer is not None),
            correct=sum(1 for a in st.attempts if a.is_correct),
        )


class SittingDetailOut(SittingSummaryOut):
    student_id: str
    schema_version: str
    blueprint: dict
    items: List[SittingItemOut]

    @classmethod
    def of(cls, st: m.Sitting) -> "SittingDetailOut":
        base = SittingSummaryOut.of(st).model_dump()
        ordered = sorted(st.attempts, key=lambda a: a.question_pk)
        items = [
            SittingItemOut(
                question=QuestionOut.model_validate(a.question),
                attempt=AttemptOut(
                    attempt_id=a.id, student_answer=a.student_answer, is_correct=a.is_correct,
                    status=a.status.value, time_spent_seconds=a.time_spent_seconds,
                    first_seen_order=a.first_seen_order, first_seen_at_seconds=a.first_seen_at_seconds,
                    visits=a.visits, revisits=a.revisits, answer_changes=a.answer_changes,
                    answer_history=a.answer_history,
                ),
                rough_work=[
                    RoughWorkOut.of(r, st.student_id, st.assessment_id, a.question.question_id)
                    for r in sorted(a.rough_work, key=lambda r: r.page)
                ],
            )
            for a in ordered
        ]
        return cls(
            **base, student_id=st.student_id, schema_version=st.schema_version,
            blueprint=st.assessment.blueprint, items=items,
        )
