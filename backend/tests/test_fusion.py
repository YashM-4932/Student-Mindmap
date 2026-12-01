"""Step 7 rule table. Done when: conceptual mistake ≠ calculation slip ≠ inefficient-but-correct."""

from types import SimpleNamespace

import pytest

from app import models as m
from app.core.config import Settings
from app.schemas.analysis import Diagnosis as D
from app.schemas.assessment import AttemptStatus, Difficulty, QuestionType, Subject
from app.services.fusion import answers_match, diagnose
from tests.fakes import vision_answer

S = Settings()
ANALYZED, UNREADABLE = m.RoughWorkStatus.ANALYZED, m.RoughWorkStatus.UNREADABLE


def attempt(*, answer="B", key="A", ratio=1.0, visits=1, history=None, rw=None, rw_status=ANALYZED,
            qtype=QuestionType.MCQ_SINGLE, tolerance=0.0):
    q = SimpleNamespace(
        question_id="Q1", subject=Subject.MATHEMATICS, chapter="C", topic="T", subtopic="S",
        difficulty=Difficulty.MEDIUM, question_type=qtype, correct_answer=key,
        numerical_tolerance=tolerance, expected_time_seconds=100,
    )
    pages = []
    if rw is not None or rw_status == UNREADABLE:  # stored analyses carry the question id (vision.py)
        pages = [SimpleNamespace(page=1, status=rw_status, analysis={**(rw or {}), "question_id": "Q1"})]
    correct = None if answer is None else (answers_match(answer, q))
    return SimpleNamespace(
        question=q, sitting=SimpleNamespace(assessment_id="MOCK"), rough_work=pages,
        time_spent_seconds=int(ratio * 100), visits=visits, student_answer=answer, is_correct=correct,
        status=AttemptStatus.ANSWERED if answer else AttemptStatus.NOT_ANSWERED,
        answer_changes=len(history or []) and len(history) - 1, answer_history=history or [],
    )


CASES = [
    ("not visited", dict(answer=None, ratio=0, visits=0), D.SKIPPED, "R00", True),
    ("blank after long dwell", dict(answer=None, ratio=2.0, visits=3), D.SKIPPED, "R01", True),
    ("correct, quick", dict(answer="A", ratio=0.8), D.CORRECT_EFFICIENT, "R12", True),
    ("correct, slow, non-optimal method shown", dict(answer="A", ratio=1.8, rw=vision_answer(efficiency="inefficient")),
     D.METHOD_INEFFICIENCY, "R10", True),
    ("correct, very slow, no rough work", dict(answer="A", ratio=2.5), D.METHOD_INEFFICIENCY, "R11", False),
    ("wrong principle early", dict(ratio=1.0, rw=vision_answer(error_type="conceptual", first_wrong_step=0)),
     D.CONCEPTUAL_GAP, "R22", True),
    ("arithmetic slip", dict(ratio=1.0, rw=vision_answer(error_type="computational", first_wrong_step=2)),
     D.COMPUTATIONAL_SLIP, "R23", True),
    ("work right, submitted wrong", dict(ratio=1.0, rw=vision_answer(final_answer_in_work="(A)")),
     D.SUBMISSION_ERROR, "R20", True),
    ("abandoned starts + long dwell", dict(ratio=1.8, rw=vision_answer(error_type="undetermined", abandoned_attempts=2)),
     D.APPROACH_THRASHING, "R21", True),
    ("fast wrong, no rough work", dict(ratio=0.2), D.RISKY_GUESS, "R30", False),
    ("fast wrong, blank rough work", dict(ratio=0.2, rw=vision_answer(error_type="undetermined", solution_steps=[])),
     D.RISKY_GUESS, "R25", True),
    ("changed a correct answer", dict(ratio=1.0, history=[{"answer": "A", "at_seconds": 10}, {"answer": "B", "at_seconds": 50}]),
     D.SUBMISSION_ERROR, "R32", True),
    ("wrong, rough work unreadable", dict(ratio=1.0, rw_status=UNREADABLE), D.INSUFFICIENT_EVIDENCE, "R39", False),
    ("numerical: work reaches key", dict(answer="7", key="2.5", tolerance=0.01, qtype=QuestionType.NUMERICAL,
                                         rw=vision_answer(final_answer_in_work="x = 2.50")), D.SUBMISSION_ERROR, "R20", True),
]


@pytest.mark.parametrize("label, kw, expected, rule, eligible", CASES, ids=[c[0] for c in CASES])
def test_rule_table(label, kw, expected, rule, eligible):
    d = diagnose(attempt(**kw), S)
    assert d.diagnosis == expected, d.rationale
    assert d.rule_id.startswith(rule)
    assert d.eligible_for_memory is eligible
    assert d.rationale


def test_three_way_distinction_needs_rough_work():
    """Conceptual vs computational vs inefficient-but-correct are distinguished only with trusted rough work."""
    concept = diagnose(attempt(rw=vision_answer(error_type="conceptual", first_wrong_step=0)), S)
    slip = diagnose(attempt(rw=vision_answer(error_type="computational", first_wrong_step=2)), S)
    slow = diagnose(attempt(answer="A", ratio=1.8, rw=vision_answer(efficiency="inefficient")), S)
    assert {concept.diagnosis, slip.diagnosis, slow.diagnosis} == {D.CONCEPTUAL_GAP, D.COMPUTATIONAL_SLIP, D.METHOD_INEFFICIENCY}
    assert all(x.eligible_for_memory for x in (concept, slip, slow))
    # The same wrong answer with unreadable rough work is not guessed at.
    unknown = diagnose(attempt(rw=vision_answer(error_type="conceptual", first_wrong_step=0), rw_status=UNREADABLE), S)
    assert unknown.diagnosis == D.INSUFFICIENT_EVIDENCE and not unknown.eligible_for_memory
    assert "unreadable" in unknown.rationale
