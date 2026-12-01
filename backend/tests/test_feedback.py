"""Step 13. Done when: the report cites actual questions and historical patterns, not generic advice."""

import pytest

from app.ai.claude import ClaudeUnavailable, get_claude
from app.main import app as fastapi_app
from tests.fakes import FakeClaude
from tests.helpers import add_student, sample, upload_and_process

SID = "S101"
URL = f"/api/students/{SID}/sittings/MOCK_02/feedback"


@pytest.fixture
def two_mocks(client):
    add_student(client)
    upload_and_process(client, "MOCK_01_S101.json")
    upload_and_process(client, "MOCK_02_S101.json")
    ctx = client.get(f"/api/students/{SID}/sittings/MOCK_02/context/feedback").json()
    return ctx


def use(fake):
    fastapi_app.dependency_overrides[get_claude] = lambda: fake


def good_answer(ctx):
    problem = ctx["blocks"]["problem_attempts"][0]
    insight = ctx["blocks"]["historical_insights"][0]
    score = ctx["blocks"]["assessment"]["score"]
    return {
        "summary": f"You scored {score['marks']} out of {score['max_marks']}.",
        "findings": [
            {"type": "time_management", "question_ids": [problem["question_id"]], "insight_ids": [insight["insight_id"]],
             "finding": "You again spent long on questions you did not finish.",
             "recommendation": "Cap each question and move on."},
            {"type": "positive_pattern", "question_ids": [], "insight_ids": [],
             "finding": "Mathematics was strong.", "recommendation": "Start with it."},
        ],
        "next_steps": ["Practise Electrostatics under a time limit."],
    }


def test_template_report_without_ai_is_evidence_linked(client, two_mocks):
    r = client.post(URL)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["source"] == "template" and body["validation"]["reason"] == "AI not configured"
    report = body["report"]
    qids_in_sitting = {p["question_id"] for p in two_mocks["blocks"]["problem_attempts"]} | {
        s["question_id"] for s in two_mocks["blocks"]["assessment"]["time_sinks"]}
    cited = [q for f in report["findings"] for q in f["question_ids"]]
    assert cited and set(cited) <= qids_in_sitting
    assert any(f["insight_ids"] for f in report["findings"]), "should cite the recurring overinvestment insight"
    assert report["metrics"]["score"] == two_mocks["blocks"]["assessment"]["score"]
    assert client.get(URL).json()["report"] == report


def test_claude_report_is_validated_and_numbers_come_from_python(client, two_mocks):
    fake = FakeClaude(lambda *_: good_answer(two_mocks))
    use(fake)
    body = client.post(URL).json()
    assert body["source"] == "ai" and body["model"] == "fake-claude"
    assert body["validation"]["attempts"] == [{"attempt": 1, "issues": []}]
    assert body["report"]["metrics"]["score"]["marks"] == two_mocks["blocks"]["assessment"]["score"]["marks"]
    # The prompt is the bounded context, nothing more.
    sent = fake.texts(0)
    assert '"problem_attempts"' in sent and '"historical_insights"' in sent
    usage = client.get("/api/usage", params={"student_id": SID}).json()["by_task"]
    row = next(u for u in usage if u["task"] == "feedback")
    assert row["calls"] == 1 and row["avg_context_tokens"] == two_mocks["stats"]["tokens_estimate"]


def test_invented_ids_trigger_one_retry_then_succeed(client, two_mocks):
    bad = good_answer(two_mocks)
    bad["findings"][0]["question_ids"] = ["Q99"]
    fake = FakeClaude(lambda model, content, n: bad if n == 1 else good_answer(two_mocks))
    use(fake)
    body = client.post(URL).json()
    assert body["source"] == "ai" and len(fake.calls) == 2
    assert "Q99" in body["validation"]["attempts"][0]["issues"][0]
    assert "rejected" in fake.texts(1)  # the retry tells the model what was wrong


def test_invented_numbers_fall_back_to_template(client, two_mocks):
    bad = good_answer(two_mocks)
    bad["findings"][0]["finding"] = "You would gain 37.5 marks by skipping fewer questions."
    use(FakeClaude(lambda *_: bad))
    body = client.post(URL).json()
    assert body["source"] == "template"
    assert all(any("37.5" in i for i in a["issues"]) for a in body["validation"]["attempts"])


@pytest.mark.parametrize("error", [ClaudeUnavailable("API error 529"), ClaudeUnavailable("no key", fatal=True)])
def test_api_failures_fall_back_to_template(client, two_mocks, error):
    fake = FakeClaude(lambda *_: error)
    use(fake)
    body = client.post(URL).json()
    assert body["source"] == "template"
    assert len(fake.calls) == (1 if error.fatal else 2)


def test_feedback_processes_the_sitting_first(client):
    add_student(client)
    client.post("/api/sittings", json=sample("MOCK_01_S101.json"))
    r = client.post(f"/api/students/{SID}/sittings/MOCK_01/feedback")
    assert r.status_code == 200 and r.json()["report"]["metrics"]["score"]["max_marks"] == 300
