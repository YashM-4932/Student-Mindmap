"""Assessment input contract (roadmap Step 1).

This is the *raw input* schema: what enters the system for one student's
attempt at one assessment. AI-derived output lives in ``analysis.py`` and is
deliberately kept separate.

Shape (v1):

    Assessment
      ├─ blueprint            exam format + per-section marking scheme
      └─ items[]              one per question
           ├─ question        static metadata (shared by every student)
           ├─ attempt         this student's answer + telemetry
           └─ rough_work      optional pointer to a handwritten image
"""

from __future__ import annotations

import re
from datetime import datetime
from enum import Enum
from typing import List, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_serializer, model_validator

SCHEMA_VERSION = "1.0.0"

ID_PATTERN = r"^[A-Za-z0-9_\-]{1,64}$"
MCQ_OPTIONS = ("A", "B", "C", "D")
_NUMERIC_RE = re.compile(r"^-?\d+(\.\d+)?$")


class _Strict(BaseModel):
    """Base model: reject unknown fields so no ad hoc fields creep in."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


# --------------------------------------------------------------------------
# Enums
# --------------------------------------------------------------------------


class ExamType(str, Enum):
    JEE_MAIN = "JEE_MAIN"


class AssessmentKind(str, Enum):
    """What kind of work the paper is. Mock tests and exams are timed; homework is not.

    Homework still updates topic mastery and diagnoses, but its timing is not treated as exam
    behaviour: it never moves pace, behaviour traits, time-based insight cards or plan scoring."""

    MOCK = "mock"
    EXAM = "exam"
    HOMEWORK = "homework"


class Subject(str, Enum):
    PHYSICS = "Physics"
    CHEMISTRY = "Chemistry"
    MATHEMATICS = "Mathematics"


class QuestionType(str, Enum):
    MCQ_SINGLE = "mcq_single"  # one of A/B/C/D
    NUMERICAL = "numerical"  # numeric value entered by the student


class Difficulty(str, Enum):
    EASY = "easy"
    MEDIUM = "medium"
    HARD = "hard"


class AttemptStatus(str, Enum):
    """Final state of the question when the exam ended (JEE Main CBT palette)."""

    ANSWERED = "answered"
    ANSWERED_MARKED_FOR_REVIEW = "answered_marked_for_review"  # evaluated in JEE Main
    MARKED_FOR_REVIEW = "marked_for_review"  # no answer saved
    NOT_ANSWERED = "not_answered"  # seen, left blank
    NOT_VISITED = "not_visited"  # never opened


ANSWERED_STATUSES = {AttemptStatus.ANSWERED, AttemptStatus.ANSWERED_MARKED_FOR_REVIEW}


# --------------------------------------------------------------------------
# Blueprint (exam format + marking scheme)
# --------------------------------------------------------------------------


class MarkingScheme(_Strict):
    correct: float = Field(..., gt=0, description="Marks for a correct answer")
    incorrect: float = Field(..., le=0, description="Marks for a wrong answer (0 or negative)")
    unattempted: float = Field(0, description="Marks for a blank answer")


class Section(_Strict):
    section_id: str = Field(..., pattern=ID_PATTERN, examples=["MATH_A"])
    subject: Subject
    question_type: QuestionType
    num_questions: int = Field(..., ge=1)
    max_attempts: Optional[int] = Field(
        None, ge=1, description="Max questions that will be evaluated (e.g. 5 of 10 numericals)"
    )
    marking: MarkingScheme

    @model_validator(mode="after")
    def _max_attempts_le_questions(self) -> "Section":
        if self.max_attempts is not None and self.max_attempts > self.num_questions:
            raise ValueError("max_attempts cannot exceed num_questions")
        return self


class Blueprint(_Strict):
    exam_type: ExamType
    kind: AssessmentKind = Field(AssessmentKind.MOCK, description="mock | exam | homework (untimed)")
    duration_minutes: int = Field(..., ge=1, le=600, description="Time limit; for homework only a nominal value")
    sections: List[Section] = Field(..., min_length=1)

    @field_validator("sections")
    @classmethod
    def _unique_section_ids(cls, v: List[Section]) -> List[Section]:
        ids = [s.section_id for s in v]
        if len(ids) != len(set(ids)):
            raise ValueError("section_id values must be unique")
        return v

    @model_serializer(mode="wrap")
    def _omit_default_kind(self, handler):
        # Papers stored before `kind` existed have no such key. Leaving the default out keeps
        # their stored blueprint, payload hashes and paper-match checks byte-for-byte unchanged.
        data = handler(self)
        if isinstance(data, dict) and data.get("kind") in (AssessmentKind.MOCK, AssessmentKind.MOCK.value):
            data.pop("kind")
        return data

    def section(self, section_id: str) -> Optional[Section]:
        return next((s for s in self.sections if s.section_id == section_id), None)

    @property
    def max_marks(self) -> float:
        return sum(
            (s.max_attempts or s.num_questions) * s.marking.correct for s in self.sections
        )


# --------------------------------------------------------------------------
# Question metadata (static, shared across students)
# --------------------------------------------------------------------------


def _normalize_answer(value: Optional[str], qtype: QuestionType) -> Optional[str]:
    """Canonicalize answers: 'Option B' / 'b' -> 'B'; '  2.50 ' -> '2.50'."""
    if value is None:
        return None
    v = value.strip()
    if v == "":
        return None
    if qtype == QuestionType.MCQ_SINGLE:
        v = re.sub(r"^(option\s*)", "", v, flags=re.IGNORECASE).strip().upper()
        if v not in MCQ_OPTIONS:
            raise ValueError(f"MCQ answer must be one of {MCQ_OPTIONS}, got {value!r}")
    else:
        if not _NUMERIC_RE.match(v):
            raise ValueError(f"numerical answer must be a number, got {value!r}")
    return v


class Question(_Strict):
    question_id: str = Field(..., pattern=ID_PATTERN, examples=["Q14"])
    section_id: str = Field(..., pattern=ID_PATTERN)
    question_type: QuestionType
    # Taxonomy: subject comes from the section; chapter → topic → subtopic here.
    chapter: str = Field(..., min_length=1, examples=["Integral Calculus"])
    topic: str = Field(..., min_length=1, examples=["Integration"])
    subtopic: str = Field(..., min_length=1, examples=["Integration by Parts"])
    difficulty: Difficulty
    correct_answer: str = Field(..., examples=["B", "2.5"])
    numerical_tolerance: float = Field(
        0.0, ge=0, description="Absolute tolerance when comparing numerical answers"
    )
    expected_time_seconds: Optional[int] = Field(
        None, ge=1, description="Benchmark solving time; falls back to difficulty defaults if null"
    )
    question_text: Optional[str] = Field(None, description="Statement or a reference to it")
    question_image_url: Optional[str] = None

    @model_validator(mode="after")
    def _normalize_key(self) -> "Question":
        self.correct_answer = _normalize_answer(self.correct_answer, self.question_type)  # type: ignore[assignment]
        if self.correct_answer is None:
            raise ValueError("correct_answer is required")
        return self


# --------------------------------------------------------------------------
# Attempt telemetry (per student, per question)
# --------------------------------------------------------------------------


class AnswerChange(_Strict):
    answer: Optional[str] = Field(None, description="Answer after the change; null = cleared")
    at_seconds: int = Field(..., ge=0, description="Seconds since exam start")


class Attempt(_Strict):
    student_answer: Optional[str] = Field(None, description="Final saved answer; null if blank")
    status: AttemptStatus
    time_spent_seconds: int = Field(..., ge=0, description="Total dwell time across all visits")
    first_seen_order: Optional[int] = Field(
        None, ge=1, description="1 = first question opened; null if never visited"
    )
    first_seen_at_seconds: Optional[int] = Field(None, ge=0)
    visits: int = Field(0, ge=0, description="Number of times the question was opened")
    answer_changes: int = Field(0, ge=0, description="Times the saved answer was changed/cleared")
    answer_history: List[AnswerChange] = Field(default_factory=list)

    @property
    def revisits(self) -> int:
        return max(self.visits - 1, 0)

    @property
    def attempted(self) -> bool:
        return self.student_answer is not None

    @model_validator(mode="after")
    def _consistent(self) -> "Attempt":
        if self.status == AttemptStatus.NOT_VISITED:
            if self.visits or self.time_spent_seconds or self.first_seen_order is not None:
                raise ValueError("not_visited questions must have zero visits/time and no first_seen_order")
        else:
            if self.visits < 1 or self.first_seen_order is None:
                raise ValueError("visited questions need visits >= 1 and a first_seen_order")
        if (self.status in ANSWERED_STATUSES) != (self.student_answer not in (None, "")):
            raise ValueError("status must be answered/answered_marked_for_review iff student_answer is set")
        return self


class RoughWorkRef(_Strict):
    """Pointer to a rough-work image. Binary data never goes in the payload/DB."""

    uri: Optional[str] = Field(None, description="Object-storage URI once uploaded (Step 5)")
    filename: Optional[str] = Field(
        None, description="Local file name to match during bulk upload (e.g. MOCK_01_Q14.jpg)"
    )
    page: Optional[int] = Field(None, ge=1)

    @model_validator(mode="after")
    def _has_locator(self) -> "RoughWorkRef":
        if not (self.uri or self.filename):
            raise ValueError("rough_work needs a uri or a filename")
        return self


class AssessmentItem(_Strict):
    question: Question
    attempt: Attempt
    rough_work: Optional[RoughWorkRef] = None

    @model_validator(mode="after")
    def _normalize_student_answer(self) -> "AssessmentItem":
        qtype = self.question.question_type
        self.attempt.student_answer = _normalize_answer(self.attempt.student_answer, qtype)
        for change in self.attempt.answer_history:
            change.answer = _normalize_answer(change.answer, qtype)
        return self

    @property
    def is_correct(self) -> Optional[bool]:
        """None when unattempted."""
        ans = self.attempt.student_answer
        if ans is None:
            return None
        key = self.question.correct_answer
        if self.question.question_type == QuestionType.NUMERICAL:
            return abs(float(ans) - float(key)) <= self.question.numerical_tolerance
        return ans == key


# --------------------------------------------------------------------------
# Assessment (top-level payload)
# --------------------------------------------------------------------------


class Assessment(_Strict):
    schema_version: str = Field(SCHEMA_VERSION, pattern=r"^1\.\d+\.\d+$")
    student_id: str = Field(..., pattern=ID_PATTERN, examples=["S101"])
    assessment_id: str = Field(..., pattern=ID_PATTERN, examples=["MOCK_01"])
    title: Optional[str] = None
    taken_at: datetime
    blueprint: Blueprint
    items: List[AssessmentItem] = Field(..., min_length=1)

    @model_validator(mode="after")
    def _cross_checks(self) -> "Assessment":
        errors: List[str] = []
        bp = self.blueprint

        qids = [it.question.question_id for it in self.items]
        dupes = {q for q in qids if qids.count(q) > 1}
        if dupes:
            errors.append(f"duplicate question_id(s): {sorted(dupes)}")

        per_section: dict = {}
        for it in self.items:
            q = it.question
            sec = bp.section(q.section_id)
            if sec is None:
                errors.append(f"{q.question_id}: unknown section_id {q.section_id!r}")
                continue
            if q.question_type != sec.question_type:
                errors.append(
                    f"{q.question_id}: question_type {q.question_type.value} "
                    f"does not match section {sec.section_id} ({sec.question_type.value})"
                )
            per_section.setdefault(sec.section_id, []).append(it)

        for sec in bp.sections:
            items = per_section.get(sec.section_id, [])
            if len(items) > sec.num_questions:
                errors.append(
                    f"section {sec.section_id}: {len(items)} questions exceeds blueprint ({sec.num_questions})"
                )

        orders = [it.attempt.first_seen_order for it in self.items if it.attempt.first_seen_order]
        if len(orders) != len(set(orders)):
            errors.append("first_seen_order values must be unique")

        total_time = sum(it.attempt.time_spent_seconds for it in self.items)
        if bp.kind != AssessmentKind.HOMEWORK and total_time > bp.duration_minutes * 60:
            errors.append(
                f"total time_spent_seconds ({total_time}) exceeds exam duration ({bp.duration_minutes * 60})"
            )

        if errors:
            raise ValueError("; ".join(errors))
        return self

    def subject_of(self, item: AssessmentItem) -> Subject:
        sec = self.blueprint.section(item.question.section_id)
        assert sec is not None
        return sec.subject
