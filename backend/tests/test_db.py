from datetime import datetime, timezone

import pytest
from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError, StatementError

from app import crud
from app import models as m


def seed_sitting(db, a):
    """Store one validated sample Assessment via the CRUD layer."""
    if db.get(m.Student, a.student_id) is None:
        crud.create_student(db, a.student_id)
    if db.get(m.Assessment, a.assessment_id) is None:
        crud.create_assessment(db, a.assessment_id, a.blueprint, [it.question for it in a.items], title=a.title)
    sitting = crud.create_sitting(db, a.student_id, a.assessment_id, a.taken_at)
    for it in a.items:
        att = crud.create_question_attempt(db, sitting, it.question.question_id, it.attempt, it.is_correct)
        if it.rough_work:
            crud.create_rough_work(db, att, filename=it.rough_work.filename)
    db.commit()
    return sitting


def test_create_and_retrieve_by_id(db, load_sample):
    a = load_sample("MOCK_01_S101.json")
    sitting = seed_sitting(db, a)
    db.expire_all()

    student = crud.get_student(db, "S101")
    paper = crud.get_assessment(db, "MOCK_01")
    assert student.id == "S101"
    assert len(paper.questions) == 75
    assert paper.blueprint["duration_minutes"] == 180

    got = crud.get_sitting(db, sitting.id)
    assert len(got.attempts) == 75
    assert sum(1 for x in got.attempts if x.is_correct) == sum(1 for it in a.items if it.is_correct)

    # Attempt by external IDs, telemetry preserved.
    src = next(it for it in a.items if it.attempt.answer_history)
    row = crud.find_question_attempt(db, "S101", "MOCK_01", src.question.question_id)
    assert row.time_spent_seconds == src.attempt.time_spent_seconds
    assert row.visits == src.attempt.visits and row.revisits == src.attempt.revisits
    assert len(row.answer_history) == len(src.attempt.answer_history)
    assert crud.get_question_attempt(db, row.id).question.question_id == src.question.question_id

    # Rough work retrievable for the right question.
    rw_item = next(it for it in a.items if it.rough_work)
    imgs = crud.get_rough_work_for_question(db, "S101", "MOCK_01", rw_item.question.question_id)
    assert [r.filename for r in imgs] == [rw_item.rough_work.filename]
    assert imgs[0].status == m.RoughWorkStatus.PENDING_UPLOAD


def test_same_paper_shared_across_students(db, load_sample):
    seed_sitting(db, load_sample("MOCK_01_S101.json"))
    seed_sitting(db, load_sample("MOCK_01_S102.json"))
    assert db.scalar(select(func.count()).select_from(m.Question)) == 75
    assert db.scalar(select(func.count()).select_from(m.Sitting)) == 2
    assert db.scalar(select(func.count()).select_from(m.QuestionAttempt)) == 150


def test_second_paper_same_student(db, load_sample):
    seed_sitting(db, load_sample("MOCK_01_S101.json"))
    seed_sitting(db, load_sample("MOCK_02_S101.json"))
    sittings = crud.list_sittings_for_student(db, "S101")
    assert [s.assessment_id for s in sittings] == ["MOCK_01", "MOCK_02"]


def test_duplicate_guards(db, load_sample):
    a = load_sample("MOCK_01_S101.json")
    sitting = seed_sitting(db, a)
    with pytest.raises(crud.Conflict):
        crud.create_student(db, "S101")
    with pytest.raises(crud.Conflict):
        crud.create_sitting(db, "S101", "MOCK_01", a.taken_at)
    # DB-level unique constraint backs up the app-level check.
    with pytest.raises(IntegrityError):
        crud.create_question_attempt(db, sitting, "Q01", a.items[0].attempt, None)
    db.rollback()


def test_not_found(db):
    with pytest.raises(crud.NotFound):
        crud.get_student(db, "NOPE")
    with pytest.raises(crud.NotFound):
        crud.get_assessment(db, "NOPE")
    with pytest.raises(crud.NotFound):
        crud.create_sitting(db, "NOPE", "NOPE", datetime.now(timezone.utc))


def test_foreign_keys_enforced(db):
    db.add(m.QuestionAttempt(sitting_id=999, question_pk=999, status="answered", time_spent_seconds=1))
    with pytest.raises(IntegrityError):
        db.flush()
    db.rollback()


def test_enum_check_constraint(db, load_sample):
    seed_sitting(db, load_sample("MOCK_01_S101.json"))
    with pytest.raises(IntegrityError):
        db.execute(text("UPDATE question_attempts SET status = 'bogus' WHERE id = 1"))
    db.rollback()
    with pytest.raises(StatementError):
        db.execute(select(m.QuestionAttempt).where(m.QuestionAttempt.status == "bogus")).all()
    db.rollback()


def test_delete_student_cascades_but_keeps_paper(db, load_sample):
    seed_sitting(db, load_sample("MOCK_01_S101.json"))
    db.add(m.SkillState(student_id="S101", skill_key="Mathematics", level=m.SkillLevel.SUBJECT))
    db.add(m.BehaviorProfile(student_id="S101", traits={}))
    db.commit()

    crud.delete_student(db, "S101")
    db.commit()
    for model in (m.Sitting, m.QuestionAttempt, m.RoughWork, m.SkillState, m.BehaviorProfile):
        assert db.scalar(select(func.count()).select_from(model)) == 0, model.__name__
    assert db.scalar(select(func.count()).select_from(m.Question)) == 75


def test_memory_tables(db, load_sample):
    sitting = seed_sitting(db, load_sample("MOCK_01_S101.json"))
    key = "Mathematics/Integral Calculus/Integration/Integration by Parts"
    db.add_all(
        [
            m.SessionDigest(sitting_id=sitting.id, student_id="S101", total_marks=120, max_marks=300, metrics={}),
            m.SkillState(student_id="S101", skill_key=key, level=m.SkillLevel.SUBTOPIC, attempts=3, correct=2,
                         mastery=(2 + 1) / (3 + 2)),
            m.InsightCard(student_id="S101", pattern_id="overinvestment", status=m.InsightStatus.CANDIDATE,
                          evidence_refs=[{"assessment_id": "MOCK_01", "question_id": "Q14"}]),
        ]
    )
    db.commit()
    card = db.scalar(select(m.InsightCard))
    assert card.scope == "global" and card.evidence_refs[0]["question_id"] == "Q14"
    assert db.scalar(select(m.SkillState.mastery)) == pytest.approx(0.6)

    # One insight per (student, pattern, scope); one skill row per (student, key).
    db.add(m.InsightCard(student_id="S101", pattern_id="overinvestment"))
    with pytest.raises(IntegrityError):
        db.flush()
    db.rollback()
    db.add(m.SkillState(student_id="S101", skill_key=key, level=m.SkillLevel.SUBTOPIC))
    with pytest.raises(IntegrityError):
        db.flush()
    db.rollback()
