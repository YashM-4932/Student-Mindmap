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


def _perfect_topic(ctx):
    for t in ctx["blocks"]["tested_topics"]:
        c = t["this_test"]
        if c["questions"] and c["answered"] == c["questions"] == c["correct"]:
            return t["topic"].split("/")[-1]
    pytest.skip("no fully correct topic in this sitting")


def test_fully_correct_topic_is_never_called_weak(client, two_mocks):
    topic = _perfect_topic(two_mocks)
    bad = good_answer(two_mocks)
    bad["next_steps"] = [f"Revise {topic}; it is a weak area."]
    fake = FakeClaude(lambda model, content, n: bad if n == 1 else good_answer(two_mocks))
    use(fake)
    body = client.post(URL).json()
    assert body["source"] == "ai" and len(fake.calls) == 2
    assert any(topic in i and "answered correctly" in i for i in body["validation"]["attempts"][0]["issues"])
    assert "answered correctly" in fake.texts(1)


def test_template_never_lists_a_fully_correct_topic_as_weak(client, two_mocks):
    topic = _perfect_topic(two_mocks)
    report = client.post(URL).json()["report"]
    assert not any(topic in s for s in report["next_steps"])


def test_raw_decimals_are_shown_as_percentages_and_whole_marks(client, two_mocks):
    ans = good_answer(two_mocks)
    score = two_mocks["blocks"]["assessment"]["score"]
    acc = next(v["accuracy"] for v in two_mocks["blocks"]["assessment"]["subjects"].values() if v["accuracy"])
    ans["summary"] = f"You scored {float(score['marks'])} with accuracy {acc}."
    use(FakeClaude(lambda *_: ans))
    body = client.post(URL).json()
    assert body["source"] == "ai", body["validation"]
    summary = body["report"]["summary"]
    assert f"{round(acc * 100)}%" in summary and f"{float(score['marks'])}" not in summary or score["marks"] % 1


def test_grounding_checks_on_a_small_context():
    from app.services.context_builder import Context
    from app.services.feedback import FeedbackOutput, grounding_issues
    ctx = Context(blocks={
        "tested_topics": [{"topic": "Physics/Mechanics", "this_test": {"questions": 2, "answered": 2, "correct": 2}},
                          {"topic": "Physics/Optics", "this_test": {"questions": 2, "answered": 2, "correct": 1}}],
        "problem_attempts": [{"question_id": "Q01", "outcome": "correct"}, {"question_id": "Q02", "outcome": "wrong"}],
    })
    good = FeedbackOutput(summary="Mechanics went well; revise Optics.", next_steps=["Revise Optics."], findings=[
        {"type": "conceptual_gap", "question_ids": ["Q02"], "insight_ids": [], "finding": "Wrong lens formula in Optics.",
         "recommendation": "Revise lens sign conventions."}])
    assert grounding_issues(good, ctx) == []
    bad = FeedbackOutput(summary="Mechanics is a weak area.", next_steps=["Revise Mechanics."], findings=[
        {"type": "conceptual_gap", "question_ids": ["Q01"], "insight_ids": [], "finding": "Gap in Mechanics.",
         "recommendation": "Redo it."}])
    issues = grounding_issues(bad, ctx)
    assert any("Q01" in i for i in issues) and sum("Mechanics" in i for i in issues) == 3


def test_tidy_numbers():
    from app.services.wording import tidy_numbers
    assert tidy_numbers("accuracy 0.779 and 197.0 marks") == "accuracy 78% and 197 marks"
    assert tidy_numbers("took 0.5 s, version 1.0.2, 12.5 marks, 45%") == "took 0.5 s, version 1.0.2, 12.5 marks, 45%"
    assert tidy_numbers("") == ""
    assert tidy_numbers("Accuracy was 0.875. You scored 161.0.") == "Accuracy was 88%. You scored 161."
