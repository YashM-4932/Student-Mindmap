import copy
import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from app.schemas import Assessment, RoughWorkAnalysis

SAMPLES = sorted((Path(__file__).resolve().parents[2] / "sample_data").glob("MOCK_*.json"))


def load(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


@pytest.fixture
def sample() -> dict:
    assert SAMPLES, "run `python -m scripts.generate_samples` first"
    return load(SAMPLES[0])


@pytest.mark.parametrize("path", SAMPLES, ids=lambda p: p.name)
def test_samples_validate(path: Path):
    a = Assessment.model_validate(load(path))
    assert len(a.items) == 75
    assert a.blueprint.max_marks == 300
    total = sum(it.attempt.time_spent_seconds for it in a.items)
    assert total <= a.blueprint.duration_minutes * 60


def test_samples_differ_between_students():
    by_name = {p.name: Assessment.model_validate(load(p)) for p in SAMPLES}
    s101 = by_name["MOCK_01_S101.json"]
    s102 = by_name["MOCK_01_S102.json"]
    # Same paper, same questions...
    assert [i.question for i in s101.items] == [i.question for i in s102.items]
    # ...different behaviour.
    assert [i.attempt for i in s101.items] != [i.attempt for i in s102.items]


def test_mcq_answer_normalisation(sample):
    item = next(i for i in sample["items"] if i["question"]["question_type"] == "mcq_single")
    item["question"]["correct_answer"] = "Option b"
    item["attempt"].update(student_answer="option B", status="answered", visits=max(item["attempt"]["visits"], 1))
    if item["attempt"]["first_seen_order"] is None:
        item["attempt"]["first_seen_order"] = 999
        item["attempt"]["first_seen_at_seconds"] = 0
    a = Assessment.model_validate(sample)
    parsed = next(i for i in a.items if i.question.question_id == item["question"]["question_id"])
    assert parsed.question.correct_answer == "B"
    assert parsed.attempt.student_answer == "B"
    assert parsed.is_correct is True


def test_numerical_tolerance():
    from app.schemas.assessment import AssessmentItem

    item = AssessmentItem.model_validate(
        {
            "question": {
                "question_id": "Q1", "section_id": "MATH_B", "question_type": "numerical",
                "chapter": "c", "topic": "t", "subtopic": "s", "difficulty": "easy",
                "correct_answer": "2.50", "numerical_tolerance": 0.01,
            },
            "attempt": {
                "student_answer": "2.505", "status": "answered", "time_spent_seconds": 60,
                "first_seen_order": 1, "visits": 1,
            },
        }
    )
    assert item.is_correct is True


@pytest.mark.parametrize(
    "mutate, msg",
    [
        (lambda d: d["items"].append(copy.deepcopy(d["items"][0])), "duplicate question_id"),
        (lambda d: d["items"][0]["question"].__setitem__("section_id", "BIO_A"), "unknown section_id"),
        (lambda d: d["items"][0].__setitem__("surprise", 1), "Extra inputs are not permitted"),
        (lambda d: d["items"][0]["question"].__setitem__("correct_answer", "E"), "MCQ answer must be one of"),
        (
            lambda d: next(i for i in d["items"] if i["attempt"]["visits"])["attempt"].__setitem__(
                "time_spent_seconds", 99999
            ),
            "exceeds exam duration",
        ),
        (lambda d: d["blueprint"]["sections"][0]["marking"].__setitem__("incorrect", 1), "less than or equal to 0"),
    ],
)
def test_invalid_payloads_rejected(sample, mutate, msg):
    mutate(sample)
    with pytest.raises(ValidationError) as exc:
        Assessment.model_validate(sample)
    assert msg in str(exc.value)


def test_status_must_match_answer(sample):
    att = next(i["attempt"] for i in sample["items"] if i["attempt"]["student_answer"])
    att["status"] = "not_answered"
    with pytest.raises(ValidationError, match="status must be answered"):
        Assessment.model_validate(sample)


def test_rough_work_analysis_contract():
    ok = RoughWorkAnalysis.model_validate(
        {
            "question_id": "Q14", "legibility": 0.95, "approach_used": "integration_by_parts",
            "solution_steps": ["Selected u and dv", "Applied IBP", "Expanded"],
            "first_wrong_step": None, "error_type": "none", "efficiency": "inefficient",
            "confidence": 0.91,
        }
    )
    assert ok.error_type.value == "none"
    with pytest.raises(ValidationError, match="must index into solution_steps"):
        RoughWorkAnalysis.model_validate({**ok.model_dump(), "error_type": "computational", "first_wrong_step": 7})
    with pytest.raises(ValidationError, match="cannot have a first_wrong_step"):
        RoughWorkAnalysis.model_validate({**ok.model_dump(), "first_wrong_step": 1})
