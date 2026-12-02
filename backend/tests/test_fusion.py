"""Step 7 rule table. Done when: conceptual mistake ≠ calculation slip ≠ inefficient-but-correct."""

from types import SimpleNamespace

import pytest

from app import models as m
from app.core.config import Settings
from app.schemas.analysis import Diagnosis as D
from app.schemas.assessment import AttemptStatus, Difficulty, QuestionType, Subject
from app.schemas.analysis import RoughWorkAnalysis
from app.services.fusion import answers_match, diagnose, diagnose_with_inputs, merge_analyses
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


# ---- gap-closing rules ---------------------------------------------------------------

GAP_CASES = [
    ("correct, very fast, blank rough work = lucky guess",
     dict(answer="A", ratio=0.15, rw=vision_answer(solution_steps=[])), D.RISKY_GUESS, "R13", False),
    ("correct, very fast, no rough work uploaded stays correct",
     dict(answer="A", ratio=0.15), D.CORRECT_EFFICIENT, "R12", True),
    ("correct, but rough work uses a wrong principle",
     dict(answer="A", ratio=1.0, rw=vision_answer(error_type="conceptual", first_wrong_step=1)),
     D.CONCEPTUAL_GAP, "R14", True),
    ("correct, non-optimal method just over benchmark",
     dict(answer="A", ratio=1.15, rw=vision_answer(efficiency="inefficient", better_approach="symmetry")),
     D.METHOD_INEFFICIENCY, "R15", False),
    ("changed from correct beats rough-work rules",
     dict(ratio=1.0, history=[{"answer": "A"}, {"answer": "B"}],
          rw=vision_answer(error_type="computational", first_wrong_step=2)), D.SUBMISSION_ERROR, "R32", True),
    ("flip-flopping between wrong answers, slow",
     dict(ratio=1.2, history=[{"answer": "B"}, {"answer": "C"}, {"answer": "B"}]), D.APPROACH_THRASHING, "R33", False),
    ("flip-flopping between wrong answers, quick",
     dict(ratio=0.6, history=[{"answer": "C"}, {"answer": "D"}, {"answer": "B"}]), D.RISKY_GUESS, "R33", False),
    ("readable work, undetermined error type",
     dict(ratio=1.0, rw=vision_answer(error_type="undetermined", first_wrong_step=1)),
     D.INSUFFICIENT_EVIDENCE, "R26", False),
]


@pytest.mark.parametrize("label, kw, expected, rule, eligible", GAP_CASES, ids=[c[0] for c in GAP_CASES])
def test_gap_rules(label, kw, expected, rule, eligible):
    d = diagnose(attempt(**kw), S)
    assert d.diagnosis == expected, d.rationale
    assert d.rule_id.startswith(rule), d.rule_id
    assert d.eligible_for_memory is eligible
    assert d.rationale


def test_flip_flop_adds_secondary_to_rough_work_label():
    d = diagnose(attempt(ratio=1.0, history=[{"answer": "B"}, {"answer": "C"}, {"answer": "B"}],
                         rw=vision_answer(error_type="conceptual", first_wrong_step=0)), S)
    assert d.diagnosis == D.CONCEPTUAL_GAP and D.APPROACH_THRASHING in d.secondary


def test_all_analysed_pages_are_merged():
    a = attempt(ratio=1.0, rw=vision_answer(solution_steps=["Set up"], error_type="none"))
    page2 = vision_answer(solution_steps=["Expanded", "Added terms"], error_type="computational",
                          first_wrong_step=1, final_answer_in_work="7", abandoned_attempts=1)
    a.rough_work.append(SimpleNamespace(page=2, status=ANALYZED, analysis={**page2, "question_id": "Q1"}))
    d, inputs = diagnose_with_inputs(a, S)
    assert d.diagnosis == D.COMPUTATIONAL_SLIP
    assert inputs["rough_work_pages"] == 2 and inputs["steps"] == 3 and inputs["first_wrong_step"] == 2
    assert "step 3" in d.rationale


def test_merge_keeps_earliest_definite_error_and_worst_efficiency():
    one = RoughWorkAnalysis.model_validate({**vision_answer(error_type="undetermined", first_wrong_step=0,
                                                             efficiency="acceptable"), "question_id": "Q1"})
    two = RoughWorkAnalysis.model_validate({**vision_answer(error_type="conceptual", first_wrong_step=2,
                                                             efficiency="inefficient", final_answer_in_work="B"),
                                            "question_id": "Q1"})
    merged = merge_analyses([one, two])
    assert merged.error_type.value == "conceptual" and merged.first_wrong_step == 5
    assert merged.efficiency.value == "inefficient" and merged.final_answer_in_work == "B"
    assert len(merged.solution_steps) == 6


def _paper(*specs, duration_minutes=10, kind="mock"):
    """Attempts in paper order; each spec = (visits, seconds, first_seen_order, answer)."""
    assessment = SimpleNamespace(duration_minutes=duration_minutes, blueprint={"kind": kind})
    sitting = SimpleNamespace(assessment_id="MOCK", assessment=assessment, attempts=[])
    for pk, (visits, seconds, order, answer) in enumerate(specs, start=1):
        a = attempt(answer=answer, ratio=seconds / 100, visits=visits)
        a.question_pk, a.first_seen_order, a.sitting = pk, order, sitting
        sitting.attempts.append(a)
    return sitting.attempts


def _skip(a):
    d, inputs = diagnose_with_inputs(a, S)
    assert d.diagnosis == D.SKIPPED
    return d.rule_id, inputs.get("skip_kind")


def test_skip_kinds_from_navigation_order():
    # Time left over (300 s of 600 s): Q2 passed over, Q4 never reached, Q3 opened and dropped quickly.
    q1, q2, q3, q4 = _paper((1, 200, 1, "A"), (0, 0, None, None), (1, 10, 2, None), (0, 0, None, None))
    assert _skip(q2) == ("R04_passed_over", "deliberate")
    assert _skip(q4) == ("R02_never_reached", "never_reached")
    assert _skip(q3) == ("R05_skipped_after_glance", "deliberate")


def test_skip_kinds_when_time_ran_out():
    # 590 s of 600 s used: the last opened blank and the unseen tail ran out of time.
    q1, q2, q3, q4 = _paper((1, 400, 1, "A"), (1, 120, 2, None), (1, 70, 3, None), (0, 0, None, None))
    assert _skip(q4) == ("R03_out_of_time_unseen", "out_of_time")
    assert _skip(q3) == ("R06_out_of_time_blank", "out_of_time")
    assert _skip(q2) == ("R01_left_blank", "gave_up")


def test_homework_never_runs_out_of_time():
    q1, q2 = _paper((1, 590, 1, "A"), (0, 0, None, None), kind="homework")
    assert _skip(q2) == ("R02_never_reached", "never_reached")
