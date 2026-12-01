"""Step 17: the whole student journey through the public API, with no manual database edits."""

from collections import Counter

from sqlalchemy import func, select
from sqlalchemy.orm import sessionmaker

from app import models as m
from app.ai.claude import ClaudeUnavailable, get_claude
from app.main import app as fastapi_app
from tests.fakes import FakeClaude, vision_answer
from tests.helpers import add_student, sample
from tests.images import text_page

SID = "S101"


def smart_claude():
    """Plays every Claude role: rough-work reader, feedback writer and plan explainer."""

    def respond(output_model, content, n):
        name = output_model.__name__
        text = "\n".join(b["text"] for b in content if b.get("type") == "text")
        if name == "VisionOutput":
            answer_key = text.split("Answer key: ")[1].split("\n")[0]
            submitted = text.split("submitted answer: ")[1].split("\n")[0]
            if submitted == answer_key:
                return vision_answer(efficiency="inefficient")
            return vision_answer(error_type="conceptual", first_wrong_step=0)
        if name == "FeedbackOutput":
            import json
            ctx = json.loads(text.split("(JSON):\n", 1)[1].split("\n\nYour previous", 1)[0])
            problem = ctx["problem_attempts"][0]["question_id"]
            insight = [i["insight_id"] for i in ctx["historical_insights"][:1]]
            return {"summary": "Most marks went where you rushed a principle.", "findings": [
                {"type": "conceptual_gap", "question_ids": [problem], "insight_ids": insight,
                 "finding": "The first step used the wrong principle.", "recommendation": "Revise the definition first."}],
                    "next_steps": ["Redo the marked questions."]}
        if name == "StrategyExplanation":
            return {"overview": "Start where you score fastest.", "rules": [
                {"rule_id": "two_pass", "why": "It keeps time for questions you can finish."}], "closing": "You can do this."}
        raise AssertionError(name)

    return FakeClaude(respond)


def upload(client, name, with_images=True):
    payload = sample(name)
    assert client.post("/api/sittings", json=payload).status_code == 201
    if with_images:
        names = [i["rough_work"]["filename"] for i in payload["items"] if i.get("rough_work")]
        files = [("files", (n, text_page(seed=k, size=(900, 1200), margin=120), "image/jpeg")) for k, n in enumerate(names)]
        r = client.post(f"/api/students/{SID}/sittings/{payload['assessment_id']}/rough-work", files=files).json()
        assert len(r["stored"]) == len(names) and not r["failed"]
    return payload


def counts(engine):
    with sessionmaker(bind=engine)() as db:
        return {model.__name__: db.scalar(select(func.count()).select_from(model)) for model in (
            m.Sitting, m.QuestionAttempt, m.RoughWork, m.QuestionDiagnosisRecord, m.SessionDigest,
            m.SkillState, m.InsightCard, m.BehaviorProfile, m.FeedbackReport, m.Strategy)}


def test_full_student_journey(client, engine):
    fake = smart_claude()
    fastapi_app.dependency_overrides[get_claude] = lambda: fake
    add_student(client, SID)

    # Mock 1: telemetry + rough work → Claude extraction → fusion → analytics → memory
    upload(client, "MOCK_01_S101.json")
    s1 = client.post(f"/api/students/{SID}/sittings/MOCK_01/process").json()
    assert s1["vision"]["analysed"] == 8 and s1["memory"]["applied"]
    report1 = client.get(f"/api/students/{SID}/sittings/MOCK_01/report").json()
    used_rw = [d for d in report1["diagnoses"] if "rough_work" in d["evidence_sources"]]
    assert len(used_rw) == 8  # L1 diagnoses include the extracted evidence
    assert report1["digest"]["score"]["max_marks"] == 300  # L2 digest
    profile1 = client.get(f"/api/students/{SID}/profile").json()  # L3
    assert profile1["sittings"] == 1 and profile1["skills"]

    fb1 = client.post(f"/api/students/{SID}/sittings/MOCK_01/feedback").json()
    assert fb1["source"] == "ai"
    finding = fb1["report"]["findings"][0]
    assert finding["question_ids"] and finding["question_ids"][0] in {d["question_id"] for d in report1["diagnoses"]}

    plan1 = client.post(f"/api/students/{SID}/strategy", json={"exam_label": "Mock 2"}).json()
    assert plan1["source"] == "ai" and plan1["confidence"] == "low"

    # Mock 2: the profile changes incrementally and the plan is evaluated.
    snapshot = counts(engine)
    upload(client, "MOCK_02_S101.json")
    s2 = client.post(f"/api/students/{SID}/sittings/MOCK_02/process").json()
    assert s2["learning_loop"]["strategy_id"] == plan1["id"]
    profile2 = client.get(f"/api/students/{SID}/profile").json()
    assert profile2["sittings"] == 2
    keys1 = {s["skill_key"]: s["attempts"] for s in profile1["skills"]}
    grew = [s for s in profile2["skills"] if s["attempts"] > keys1.get(s["skill_key"], 0)]
    assert grew and all(s["attempts"] >= keys1.get(s["skill_key"], 0) for s in profile2["skills"])
    after = counts(engine)
    assert after["Sitting"] == snapshot["Sitting"] + 1 and after["QuestionAttempt"] == snapshot["QuestionAttempt"] + 75

    plan2 = client.post(f"/api/students/{SID}/strategy", json={}).json()
    assert plan2["confidence"] == "medium" and plan2["based_on_sittings"] == 2
    statuses = Counter(s["status"] for s in client.get(f"/api/students/{SID}/strategies").json())
    assert statuses == {"evaluated": 1, "pending": 1}

    # The token ledger saw every Claude call, tagged with student and task.
    usage = {(u["task"], u["status"]): u["calls"] for u in client.get("/api/usage", params={"student_id": SID}).json()["by_task"]}
    assert usage[("vision", "ok")] == 16 and usage[("feedback", "ok")] == 1 and usage[("strategy", "ok")] == 2


def test_retries_do_not_duplicate_anything(client, engine):
    add_student(client, SID)
    payload = upload(client, "MOCK_01_S101.json", with_images=False)
    client.post(f"/api/students/{SID}/sittings/MOCK_01/process")
    before = counts(engine)
    profile = client.get(f"/api/students/{SID}/profile").json()

    assert client.post("/api/sittings", json=payload).status_code == 200  # duplicate submission
    for _ in range(3):
        client.post(f"/api/students/{SID}/sittings/MOCK_01/process")  # retried processing
    client.post(f"/api/students/{SID}/sittings/MOCK_01/feedback")
    client.post(f"/api/students/{SID}/sittings/MOCK_01/feedback")  # regenerated, replaces
    assert counts(engine) == {**before, "FeedbackReport": 1}
    assert client.get(f"/api/students/{SID}/profile").json() == profile


def test_failure_cases_degrade_gracefully(client):
    """Missing images, illegible handwriting, malformed output and API failures in one sitting."""
    calls = {"n": 0}

    def respond(output_model, content, n):
        if output_model.__name__ != "VisionOutput":
            return ClaudeUnavailable("API error 529: overloaded")  # feedback + plan fall back
        calls["n"] += 1
        return [
            vision_answer(legibility=0.1, confidence=0.2, solution_steps=[]),  # illegible
            {"legibility": "high"},  # malformed
            ClaudeUnavailable("API error 500"),  # API failure
        ][(calls["n"] - 1) % 3] if calls["n"] <= 3 else vision_answer()

    fastapi_app.dependency_overrides[get_claude] = lambda: FakeClaude(respond)
    add_student(client, SID)
    payload = sample("MOCK_01_S101.json")
    client.post("/api/sittings", json=payload)
    refs = [i for i in payload["items"] if i.get("rough_work")]
    for k, item in enumerate(refs[:5]):  # the other 3 referenced photos are never uploaded
        qid = item["question"]["question_id"]
        client.post(f"/api/students/{SID}/sittings/MOCK_01/questions/{qid}/rough-work",
                    files={"file": ("p.jpg", text_page(seed=k, size=(900, 1200), margin=120), "image/jpeg")})

    s = client.post(f"/api/students/{SID}/sittings/MOCK_01/process").json()
    assert (s["vision"]["unreadable"], s["vision"]["failed"], s["vision"]["analysed"]) == (1, 2, 2)
    assert s["memory"]["applied"] and s["score"]["questions"] == 75  # telemetry analysis still complete

    rw = client.get(f"/api/students/{SID}/sittings/MOCK_01/rough-work").json()["counts"]
    assert rw == {"pending_upload": 3, "unreadable": 1, "uploaded": 2, "analyzed": 2}

    fb = client.post(f"/api/students/{SID}/sittings/MOCK_01/feedback").json()
    assert fb["source"] == "template"
    plan = client.post(f"/api/students/{SID}/strategy", json={}).json()
    assert plan["source"] == "template" and sum(x["minutes"] for x in plan["plan"]["sections"]) + plan["plan"]["review_minutes"] == 180

    # A later run retries only the two failed images.
    s2 = client.post(f"/api/students/{SID}/sittings/MOCK_01/process").json()
    assert s2["vision"]["analysed"] == 2 and s2["vision"]["failed"] == 0
