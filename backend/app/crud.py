"""Basic create / read / delete operations (roadmap Step 3).

Conventions:
  * Functions ``flush`` but never ``commit`` — the caller (API route / service) owns the
    transaction, so a multi-step ingestion (Step 4) is all-or-nothing.
  * Lookups take *external* IDs (S101, MOCK_01, Q14) where that is what callers have.
  * ``NotFound`` / ``Conflict`` map cleanly onto HTTP 404 / 409 later.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Iterable, List, Optional

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app import models as m
from app import schemas as s


class NotFound(LookupError):
    pass


class Conflict(ValueError):
    pass


# ---------------------------------------------------------------- students


def create_student(
    db: Session, student_id: str, display_name: Optional[str] = None, target_exam: Optional[s.ExamType] = None
) -> m.Student:
    if db.get(m.Student, student_id) is not None:
        raise Conflict(f"student {student_id} already exists")
    student = m.Student(id=student_id, display_name=display_name, target_exam=target_exam, profile={})
    db.add(student)
    db.flush()
    return student


def get_student(db: Session, student_id: str) -> m.Student:
    student = db.get(m.Student, student_id)
    if student is None:
        raise NotFound(f"student {student_id} not found")
    return student


def list_students(db: Session) -> List[m.Student]:
    return list(db.scalars(select(m.Student).order_by(m.Student.id)))


def delete_student(db: Session, student_id: str) -> None:
    """Removes the student and everything derived from them (sittings, attempts, memory)."""
    db.delete(get_student(db, student_id))
    db.flush()


# ------------------------------------------------------- assessments (papers)


def create_assessment(
    db: Session,
    assessment_id: str,
    blueprint: s.Blueprint,
    questions: Iterable[s.Question],
    title: Optional[str] = None,
    schema_version: str = s.SCHEMA_VERSION,
) -> m.Assessment:
    if db.get(m.Assessment, assessment_id) is not None:
        raise Conflict(f"assessment {assessment_id} already exists")
    paper = m.Assessment(
        id=assessment_id,
        title=title,
        exam_type=blueprint.exam_type,
        duration_minutes=blueprint.duration_minutes,
        blueprint=blueprint.model_dump(mode="json"),
        schema_version=schema_version,
    )
    for q in questions:
        section = blueprint.section(q.section_id)
        if section is None:
            raise ValueError(f"{q.question_id}: unknown section_id {q.section_id}")
        paper.questions.append(
            m.Question(
                question_id=q.question_id,
                section_id=q.section_id,
                subject=section.subject,
                question_type=q.question_type,
                chapter=q.chapter,
                topic=q.topic,
                subtopic=q.subtopic,
                difficulty=q.difficulty,
                correct_answer=q.correct_answer,
                numerical_tolerance=q.numerical_tolerance,
                expected_time_seconds=q.expected_time_seconds,
                question_text=q.question_text,
                question_image_url=q.question_image_url,
            )
        )
    db.add(paper)
    db.flush()
    return paper


def get_assessment(db: Session, assessment_id: str) -> m.Assessment:
    paper = db.scalar(
        select(m.Assessment)
        .where(m.Assessment.id == assessment_id)
        .options(selectinload(m.Assessment.questions))
    )
    if paper is None:
        raise NotFound(f"assessment {assessment_id} not found")
    return paper


def get_question(db: Session, assessment_id: str, question_id: str) -> m.Question:
    q = db.scalar(
        select(m.Question).where(m.Question.assessment_id == assessment_id, m.Question.question_id == question_id)
    )
    if q is None:
        raise NotFound(f"question {question_id} not found in {assessment_id}")
    return q


# ------------------------------------------------------------------ sittings


def create_sitting(
    db: Session,
    student_id: str,
    assessment_id: str,
    taken_at: datetime,
    schema_version: str = s.SCHEMA_VERSION,
    payload_sha256: Optional[str] = None,
) -> m.Sitting:
    get_student(db, student_id)
    get_assessment(db, assessment_id)
    if find_sitting(db, student_id, assessment_id) is not None:
        raise Conflict(f"{student_id} already has a sitting for {assessment_id}")
    # Store UTC: SQLite drops offsets, so mixed time zones would otherwise sort wrongly.
    taken_at = taken_at.astimezone(timezone.utc) if taken_at.tzinfo else taken_at.replace(tzinfo=timezone.utc)
    sitting = m.Sitting(
        student_id=student_id,
        assessment_id=assessment_id,
        taken_at=taken_at,
        schema_version=schema_version,
        payload_sha256=payload_sha256,
    )
    db.add(sitting)
    db.flush()
    return sitting


def find_sitting(db: Session, student_id: str, assessment_id: str) -> Optional[m.Sitting]:
    return db.scalar(
        select(m.Sitting).where(m.Sitting.student_id == student_id, m.Sitting.assessment_id == assessment_id)
    )


def get_sitting(db: Session, sitting_id: int) -> m.Sitting:
    sitting = db.scalar(
        select(m.Sitting)
        .where(m.Sitting.id == sitting_id)
        .options(
            selectinload(m.Sitting.attempts).selectinload(m.QuestionAttempt.question),
            selectinload(m.Sitting.attempts).selectinload(m.QuestionAttempt.rough_work),
        )
    )
    if sitting is None:
        raise NotFound(f"sitting {sitting_id} not found")
    return sitting


def get_sitting_for(db: Session, student_id: str, assessment_id: str) -> m.Sitting:
    """Fully loaded sitting by external ids, or NotFound."""
    found = find_sitting(db, student_id, assessment_id)
    if found is None:
        raise NotFound(f"no sitting for {student_id} on {assessment_id}")
    return get_sitting(db, found.id)


def list_sittings_for_student(db: Session, student_id: str) -> List[m.Sitting]:
    return list(
        db.scalars(select(m.Sitting).where(m.Sitting.student_id == student_id).order_by(m.Sitting.taken_at))
    )


# --------------------------------------------------------- question attempts


def create_question_attempt(
    db: Session, sitting: m.Sitting, question_id: str, attempt: s.Attempt, is_correct: Optional[bool]
) -> m.QuestionAttempt:
    question = get_question(db, sitting.assessment_id, question_id)
    row = m.QuestionAttempt(
        sitting_id=sitting.id,
        question_pk=question.id,
        student_answer=attempt.student_answer,
        is_correct=is_correct,
        status=attempt.status,
        time_spent_seconds=attempt.time_spent_seconds,
        first_seen_order=attempt.first_seen_order,
        first_seen_at_seconds=attempt.first_seen_at_seconds,
        visits=attempt.visits,
        answer_changes=attempt.answer_changes,
        answer_history=[c.model_dump(mode="json") for c in attempt.answer_history],
    )
    db.add(row)
    db.flush()
    return row


def get_question_attempt(db: Session, attempt_id: int) -> m.QuestionAttempt:
    row = db.get(m.QuestionAttempt, attempt_id)
    if row is None:
        raise NotFound(f"question attempt {attempt_id} not found")
    return row


def find_question_attempt(
    db: Session, student_id: str, assessment_id: str, question_id: str
) -> m.QuestionAttempt:
    row = db.scalar(
        select(m.QuestionAttempt)
        .join(m.Sitting, m.QuestionAttempt.sitting_id == m.Sitting.id)
        .join(m.Question, m.QuestionAttempt.question_pk == m.Question.id)
        .where(
            m.Sitting.student_id == student_id,
            m.Sitting.assessment_id == assessment_id,
            m.Question.question_id == question_id,
        )
    )
    if row is None:
        raise NotFound(f"no attempt for {student_id}/{assessment_id}/{question_id}")
    return row


# ----------------------------------------------------------------- rough work


def create_rough_work(
    db: Session,
    attempt: m.QuestionAttempt,
    *,
    uri: Optional[str] = None,
    filename: Optional[str] = None,
    page: int = 1,
    content_type: Optional[str] = None,
    size_bytes: Optional[int] = None,
) -> m.RoughWork:
    if not (uri or filename):
        raise ValueError("rough work needs a uri or filename")
    row = m.RoughWork(
        attempt_id=attempt.id,
        page=page,
        uri=uri,
        filename=filename,
        content_type=content_type,
        size_bytes=size_bytes,
        status=m.RoughWorkStatus.UPLOADED if uri else m.RoughWorkStatus.PENDING_UPLOAD,
    )
    db.add(row)
    db.flush()
    return row


def get_rough_work_for_question(
    db: Session, student_id: str, assessment_id: str, question_id: str
) -> List[m.RoughWork]:
    attempt = find_question_attempt(db, student_id, assessment_id, question_id)
    return sorted(attempt.rough_work, key=lambda r: r.page)
