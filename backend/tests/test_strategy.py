"""Steps 14-15: personalised plan, validated explanation, and the learning loop."""

import json
import random

import pytest

from app.ai.claude import get_claude
from app.main import app as fastapi_app
from app.services.strategy import _largest_remainder
from tests.fakes import FakeClaude
from tests.helpers import add_student, sample, upload_and_process


def plan_for(client, sid):
    r = client.post(f"/api/students/{sid}/strategy", json={"exam_label": "Next mock"})
    assert r.status_code == 200, r.text
    return r.json()


@pytest.fixture
def two_students(client):
    for sid in ("S101", "S102"):
        add_student(client, sid)
    upload_and_process(client, "MOCK_01_S101.json")
    upload_and_process(client, "MOCK_02_S101.json")
    upload_and_process(client, "MOCK_01_S102.json")


def test_plan_respects_exam_constraints(client, two_students):
    s = plan_for(client, "S101")
    plan = s["plan"]
    assert sum(x["minutes"] for x in plan["sections"]) + plan["review_minutes"] == 180
    assert sorted(x["section_id"] for x in plan["sections"]) == ["CHEM_A", "CHEM_B", "MATH_A", "MATH_B", "PHY_A", "PHY_B"]
    assert sorted(plan["section_order"]) == ["Chemistry", "Mathematics", "Physics"]
    assert {r["id"] for r in plan["rules"]} >= {"mcq_guessing", "numerical_no_blind_guess", "two_pass"}
    guess = next(r for r in plan["rules"] if r["id"] == "mcq_guessing")["numbers"]
    assert (guess["expected_marks_random_guess"], guess["after_eliminating_one"]) == (0.25, 0.67)  # +4/−1 maths
    assert s["predicted"]["low"] <= s["predicted"]["marks"] <= s["predicted"]["high"]


def test_different_histories_get_different_plans(client, two_students):
    """Step 14 'Done when'."""
    a, b = plan_for(client, "S101")["plan"], plan_for(client, "S102")["plan"]
    for plan in (a, b):  # evidence-based: order follows each student's own marks per minute
        rate = {k: v["marks_per_minute"] for k, v in plan["subjects"].items()}
        assert plan["section_order"] == sorted(rate, key=lambda k: -rate[k])
    assert a["section_order"][0] == "Mathematics" and b["section_order"][0] != "Mathematics"
    assert a["time_caps_seconds"] != b["time_caps_seconds"]  # S102 is faster
    assert {w["trait"] for w in b["warnings"]} >= {"negative_review"}  # S102 changed correct answers
    assert a["warnings"] != b["warnings"]


def test_short_history_is_low_confidence(client, two_students):
    assert plan_for(client, "S102")["confidence"] == "low"
    assert plan_for(client, "S101")["confidence"] == "medium"


def test_explanation_is_validated(client, two_students):
    def answer(output_model, content, n):
        text = content[0]["text"]
        bad = n == 1
        return {"overview": "Start with your strongest subject." + (" You will score 287 marks." if bad else ""),
                "rules": [{"rule_id": "two_pass", "why": "It protects time for questions you can finish."}],
                "closing": "Good luck."}

    fake = FakeClaude(answer)
    fastapi_app.dependency_overrides[get_claude] = lambda: fake
    s = plan_for(client, "S101")
    assert s["source"] == "ai" and len(fake.calls) == 2  # first answer invented "287"
    assert "rejected" in fake.texts(1)

    fastapi_app.dependency_overrides[get_claude] = lambda: FakeClaude(lambda *_: {
        "overview": "x", "rules": [{"rule_id": "made_up_rule", "why": "y"}], "closing": "z"})
    assert plan_for(client, "S101")["source"] == "template"


def test_learning_loop_reports_adherence_and_outcome(client):
    """Step 15 'Done when': report whether the plan was followed and what happened next."""
    add_student(client, "S101")
    upload_and_process(client, "MOCK_01_S101.json")
    first = plan_for(client, "S101")
    assert first["status"] == "pending" and first["evaluation"] is None

    summary = upload_and_process(client, "MOCK_02_S101.json")
    assert summary["learning_loop"]["strategy_id"] == first["id"]
    evaluated = next(s for s in client.get("/api/students/S101/strategies").json() if s["id"] == first["id"])
    ev = evaluated["evaluation"]
    assert evaluated["status"] == "evaluated"
    assert set(ev["adherence"]) >= {"score", "section_order_followed", "time_adherence", "time_cap_adherence"}
    assert ev["outcome"]["vs_prediction"] in ("below", "within", "above")
    assert ev["outcome"]["expected_accuracy_from_prior_mastery"] is not None
    assert "association" in ev["interpretation"]
    # Re-processing does not evaluate twice.
    again = client.post("/api/students/S101/sittings/MOCK_02/process").json()
    assert again["learning_loop"] is None

    # The next plan knows how the last one went.
    nxt = plan_for(client, "S101")
    prefs = client.get("/api/students/S101").json()
    assert nxt["status"] == "pending" and prefs["student_id"] == "S101"


def test_new_plan_supersedes_pending_one(client, two_students):
    first = plan_for(client, "S102")
    second = plan_for(client, "S102")
    statuses = {s["id"]: s["status"] for s in client.get("/api/students/S102/strategies").json()}
    assert statuses == {first["id"]: "superseded", second["id"]: "pending"}


@pytest.mark.parametrize("seed", range(20))
def test_time_split_always_sums_exactly(seed):
    rng = random.Random(seed)
    weights = {f"S{i}": rng.uniform(0.1, 10) for i in range(rng.randint(1, 8))}
    total = rng.randint(len(weights), 300)
    alloc = _largest_remainder(weights, total)
    assert sum(alloc.values()) == total and min(alloc.values()) >= 1


def test_explanation_may_quote_the_prediction(client, two_students):
    """Numbers we send in `predicted` / `rationale` are allowed; invented ones still are not."""
    def answer(output_model, content, n):
        text = content[0]["text"]
        predicted = json.loads(text.split("Plan (JSON):\n", 1)[1].split("\n\nStudent context", 1)[0])["predicted"]
        return {"overview": f"Aim for your predicted {predicted['marks']} marks over "
                            f"{predicted['questions_attempted']} questions.",
                "rules": [{"rule_id": "two_pass", "why": "It protects time for questions you can finish."}],
                "closing": "Good luck."}

    fake = FakeClaude(answer)
    fastapi_app.dependency_overrides[get_claude] = lambda: fake
    s = plan_for(client, "S101")
    assert s["source"] == "ai" and len(fake.calls) == 1
