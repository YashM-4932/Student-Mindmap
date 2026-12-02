"""Fixes for the gaps listed in docs/Student_Mindmap_Architecture.md (2026-12-03):

* memory rebuilt when an older test arrives after a newer one, or a regrade changes a mark
* candidate insight cards expire
* trend over a recent window of tests, not the last step only
* the token budget covers the whole prompt (system text, schema, plan), not just the context
* Groq rate-limit handling and the retry path for rough work left waiting
* strategy explanations may quote any number the prompt showed
"""

import json
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

from app import crud
from app import models as m
from app.ai.claude import ClaudeUnavailable, get_claude
from app.ai.openai_compat import OpenAICompatibleLLM
from app.core.config import Settings
from app.main import app as fastapi_app
from app.services import context_builder as cb
from app.services import feedback, memory, rough_work_retry, strategy
from app.services.vision import VisionOutput
from tests.fakes import FakeClaude, vision_answer
from tests.helpers import add_student, perfect_sitting, sample, upload_and_process, varied_sitting
from tests.images import text_page

SID = "S101"
IST = timezone(timedelta(hours=5, minutes=30))


@pytest.fixture
def session(engine):
    with sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)() as s:
        yield s


def profile(client, sid=SID):
    return client.get(f"/api/students/{sid}/profile").json()


def comparable(p):
    """Profile without ids (rebuilds renumber insight cards)."""
    cards = sorted(({k: v for k, v in i.items() if k != "id"} for i in p["insights"]),
                   key=lambda c: (c["pattern_id"], c["scope"]))
    return {"skills": p["skills"], "behavior": p["behavior"], "insights": cards, "sittings": p["sittings"]}


def at(day: int) -> str:
    return (datetime(2026, 1, 1, 9, 0, tzinfo=IST) + timedelta(days=day)).isoformat()


# ------------------------------------------------------------------ out-of-order uploads


def test_older_test_uploaded_after_newer_one_gives_date_order_memory(client):
    base = sample("MOCK_01_S101.json")
    tests = [varied_sitting(base, f"T{i}", at(7 * i), seed=i) for i in range(3)]

    add_student(client, SID)
    for t in (tests[0], tests[2]):
        upload_and_process(client, t)
    late = upload_and_process(client, tests[1])  # older than T2, uploaded after it
    assert late["memory"].get("rebuilt") is True and "older test" in late["memory"]["reason"]
    assert late["learning_loop"] is None  # an old test never scores the current plan
    out_of_order = comparable(profile(client))

    # The same tests replayed strictly by date must give exactly the same memory.
    assert client.post(f"/api/students/{SID}/memory/rebuild").json()["sittings_replayed"] == 3
    assert comparable(profile(client)) == out_of_order


def test_in_order_upload_still_applies_incrementally(client):
    add_student(client, SID)
    upload_and_process(client, "MOCK_01_S101.json")
    second = upload_and_process(client, "MOCK_02_S101.json")
    assert second["memory"]["applied"] is True and not second["memory"].get("rebuilt")


# ------------------------------------------------------------------------------ regrades


def test_changed_mark_rebuilds_memory_even_if_diagnosis_label_is_unchanged(client, session):
    add_student(client, SID)
    upload_and_process(client, "MOCK_01_S101.json")
    before = {s["skill_key"]: s for s in profile(client)["skills"]}

    sitting = crud.get_sitting(session, crud.find_sitting(session, SID, "MOCK_01").id)
    wrong = next(a for a in sitting.attempts if a.student_answer is not None and a.is_correct is False)
    wrong.is_correct = True  # what a regrade does (e.g. a bonus or an extra accepted answer)
    session.commit()

    summary = client.post(f"/api/students/{SID}/sittings/MOCK_01/process").json()
    assert summary["memory"].get("rebuilt") is True
    after = {s["skill_key"]: s for s in profile(client)["skills"]}
    subject = wrong.question.subject.value
    assert after[subject]["correct"] == before[subject]["correct"] + 1

    again = client.post(f"/api/students/{SID}/sittings/MOCK_01/process").json()
    assert again["memory"]["applied"] is False  # nothing changed this time


def test_publish_with_regrade_forces_rebuild():
    """paper_import re-processes regraded sittings with rebuild=True."""
    import inspect

    from app.services import paper_import

    assert "rebuild=True" in inspect.getsource(paper_import.publish)


# -------------------------------------------------------------------- candidate expiry


def test_candidate_cards_expire_after_two_tests_without_the_pattern(client):
    add_student(client, SID)
    upload_and_process(client, "MOCK_01_S101.json")
    candidates = {(i["pattern_id"], i["scope"]) for i in profile(client)["insights"] if i["status"] == "candidate"}
    assert candidates

    base = sample("MOCK_01_S101.json")
    upload_and_process(client, perfect_sitting(base, "CLEAN1", "2026-11-20T09:00:00+05:30"))
    cards = {(i["pattern_id"], i["scope"]): i for i in profile(client)["insights"]}
    assert all(cards[k]["status"] == "candidate" and cards[k]["misses"] == 1 for k in candidates)

    upload_and_process(client, perfect_sitting(base, "CLEAN2", "2026-11-27T09:00:00+05:30"))
    cards = {(i["pattern_id"], i["scope"]): i for i in profile(client)["insights"]}
    assert all(cards[k]["status"] == "resolved" for k in candidates)


def test_candidate_seen_again_opens_and_resets_misses(client):
    add_student(client, SID)
    upload_and_process(client, "MOCK_01_S101.json")
    base = sample("MOCK_01_S101.json")
    upload_and_process(client, perfect_sitting(base, "CLEAN1", "2026-11-10T09:00:00+05:30"))
    upload_and_process(client, "MOCK_02_S101.json")
    opened = [i for i in profile(client)["insights"] if i["status"] == "open"]
    assert opened and all(i["misses"] == 0 for i in opened)


def test_old_unconfirmed_candidate_expires_by_age():
    card = m.InsightCard(status=m.InsightStatus.CANDIDATE, last_seen_at=datetime(2026, 1, 1, tzinfo=timezone.utc))
    soon = m.Sitting(taken_at=datetime(2026, 2, 1, tzinfo=timezone.utc))
    late = m.Sitting(taken_at=datetime(2026, 1, 1, tzinfo=timezone.utc) + timedelta(days=memory.CANDIDATE_MAX_AGE_DAYS + 1))
    assert not memory._too_old(card, soon) and memory._too_old(card, late)


# ---------------------------------------------------------------------- windowed trend


def test_trend_covers_the_last_three_tests(client, session):
    add_student(client, SID)
    base = sample("MOCK_01_S101.json")
    for i in range(4):
        upload_and_process(client, varied_sitting(base, f"W{i}", at(7 * i), seed=10 + i, wrong_rate=0.15 + 0.15 * i))

    digests = {}
    for aid in ("W0", "W1", "W2", "W3"):
        s = crud.find_sitting(session, SID, aid)
        digests[aid] = session.scalar(select(m.SessionDigest).where(m.SessionDigest.sitting_id == s.id)).skill_deltas
    skills = {s["skill_key"]: s for s in profile(client)["skills"]}
    for key in ("Physics", "Chemistry", "Mathematics"):
        expected = digests["W3"][key]["mastery_after"] - digests["W1"][key]["mastery_before"]
        assert skills[key]["trend"] == pytest.approx(expected, abs=1e-4)
        last_step = digests["W3"][key]["mastery_after"] - digests["W3"][key]["mastery_before"]
        assert skills[key]["trend"] != pytest.approx(last_step, abs=1e-6) or expected == pytest.approx(last_step)


# ------------------------------------------------------------------------ token budget


def test_budget_counts_reserved_prompt_text():
    blocks = {"a": {"keep": "x" * 300}, "b": ["y" * 60] * 30}
    whole = cb._fit(blocks, ["a", "b"], budget=1000, reserved=0)
    reserved = cb._fit(blocks, ["a", "b"], budget=1000, reserved=600)
    assert whole.stats["reserved_tokens"] == 0 and "b" not in whole.stats["trimmed"]
    assert reserved.tokens <= 1000 and "b" in reserved.stats["trimmed"]
    assert reserved.tokens == reserved.stats["context_tokens_estimate"] + 600


def test_prompt_overhead_includes_system_and_schema():
    system_only = cb.prompt_overhead(feedback.SYSTEM)
    with_schema = cb.prompt_overhead(feedback.SYSTEM, feedback.FeedbackOutput)
    schema_chars = len(json.dumps(feedback.FeedbackOutput.model_json_schema(), separators=(",", ":")))
    assert system_only >= len(feedback.SYSTEM) / cb.CHARS_PER_TOKEN
    assert with_schema - system_only >= schema_chars / cb.CHARS_PER_TOKEN


def test_feedback_estimate_tracks_the_real_prompt(client):
    """The ledger's estimate is for the whole prompt: close to the characters actually sent."""
    add_student(client, SID)
    upload_and_process(client, "MOCK_01_S101.json")
    fake = FakeClaude(lambda *_: {"summary": "ok", "findings": [], "next_steps": []})
    fastapi_app.dependency_overrides[get_claude] = lambda: fake
    client.post(f"/api/students/{SID}/sittings/MOCK_01/feedback")
    call = fake.calls[0]
    sent_chars = (len(call["system"]) + len(fake.texts(0))
                  + len(json.dumps(call["output_model"].model_json_schema(), separators=(",", ":"))))
    ctx = client.get(f"/api/students/{SID}/sittings/MOCK_01/context/feedback").json()["stats"]
    sent_tokens = sent_chars / cb.CHARS_PER_TOKEN
    assert ctx["reserved_tokens"] > 0
    # the estimate also holds room for one retry note, so it sits a little above what was sent
    assert sent_tokens <= ctx["tokens_estimate"] <= sent_tokens + cb.RETRY_NOTE_TOKENS + 100
    row = client.get("/api/usage").json()["by_task"][0]
    assert row["avg_context_tokens"] == ctx["tokens_estimate"]


def test_strategy_budget_reserves_the_plan_json(client):
    add_student(client, SID)
    upload_and_process(client, "MOCK_01_S101.json")
    st = client.get(f"/api/students/{SID}/context/strategy").json()["stats"]
    assert st["reserved_tokens"] > cb.prompt_overhead(strategy.SYSTEM, strategy.StrategyExplanation)
    assert st["tokens_estimate"] <= Settings().prompt_token_budget


# ------------------------------------------------------------- strategy explanation


def test_explanation_may_quote_rationale_minutes(client):
    add_student(client, SID)
    upload_and_process(client, "MOCK_01_S101.json")

    def answer(output_model, content, n):
        plan = json.loads(content[0]["text"].split("Plan (JSON):\n", 1)[1].split("\n\nStudent context", 1)[0])
        work = plan["plan"]["duration_minutes"] - plan["plan"]["review_minutes"]
        return {"overview": f"{work} minutes go to the sections and {plan['plan']['review_minutes']} to review.",
                "rules": [{"rule_id": "two_pass", "why": "It protects time for questions you can finish."}],
                "closing": f"You can reach {plan['predicted']['marks']} marks."}

    fake = FakeClaude(answer)
    fastapi_app.dependency_overrides[get_claude] = lambda: fake
    row = client.post(f"/api/students/{SID}/strategy", json={}).json()
    assert row["source"] == "ai" and len(fake.calls) == 1


# ---------------------------------------------------------------- Groq rate limits


def groq(handler, sleep=lambda s: None):
    client = httpx.Client(base_url="https://api.test/v1", transport=httpx.MockTransport(handler))
    return OpenAICompatibleLLM(api_key="k", model="qwen/test", base_url="https://api.test/v1", client=client,
                               sleep=sleep, max_tokens=2048)


def ok(content):
    return httpx.Response(200, json={"model": "qwen/test", "choices": [{"message": {"content": content},
                                                                         "finish_reason": "stop"}],
                                     "usage": {"prompt_tokens": 10, "completion_tokens": 5}})


TEXT = [{"type": "text", "text": "x"}]


def test_too_large_output_request_is_retried_with_a_fitting_limit():
    sent = []

    def handler(req):
        body = json.loads(req.content)
        sent.append(body["max_tokens"])
        if body["max_tokens"] > 1000:
            return httpx.Response(429, text='{"error":{"message":"Request too large for model `q` on output '
                                            'tokens per minute (OTPM): Limit 1000, Requested 2048."}}')
        return ok(json.dumps(vision_answer()))

    groq(handler).structured(system="s", content=TEXT, output_model=VisionOutput)
    assert sent == [2048, 950]


def test_daily_quota_is_fatal_for_the_run():
    def handler(req):
        return httpx.Response(429, text='{"error":{"message":"Rate limit reached on tokens per day (TPD): '
                                        'Limit 200000. Please try again in 3m38.5s."}}')

    with pytest.raises(ClaudeUnavailable) as exc:
        groq(handler).structured(system="s", content=TEXT, output_model=VisionOutput)
    assert exc.value.fatal and "daily quota" in exc.value.reason


def test_per_minute_limit_waits_for_the_hint_in_the_message():
    waits, calls = [], {"n": 0}

    def handler(req):
        calls["n"] += 1
        if calls["n"] == 1:
            return httpx.Response(429, text='{"error":{"message":"Rate limit reached on tokens per minute (TPM): '
                                            'Limit 8000. Please try again in 20.5s."}}')
        return ok(json.dumps(vision_answer()))

    groq(handler, sleep=waits.append).structured(system="s", content=TEXT, output_model=VisionOutput)
    assert waits == [21.0]


# ------------------------------------------------------------- rough-work retry path


def upload_page(client, aid, qid, seed=0):
    r = client.post(f"/api/students/{SID}/sittings/{aid}/questions/{qid}/rough-work",
                    files={"file": ("p.jpg", text_page(seed=seed, size=(900, 1200), margin=120), "image/jpeg")})
    assert r.status_code in (200, 201), r.text


def test_retry_path_analyses_pages_left_waiting(client, session, storage):
    add_student(client, SID)
    payload = sample("MOCK_01_S101.json")
    upload_and_process(client, payload)
    wrong = [i["question"]["question_id"] for i in payload["items"]
             if i["attempt"]["student_answer"] not in (None, i["question"]["correct_answer"])][:2]
    for n, qid in enumerate(wrong):
        upload_page(client, "MOCK_01", qid, seed=n)

    # First run: the provider rate-limits every call, so the pages stay waiting.
    limited = FakeClaude(lambda *_: ClaudeUnavailable("groq 429: rate limit (TPM)"))
    fastapi_app.dependency_overrides[get_claude] = lambda: limited
    first = client.post(f"/api/students/{SID}/sittings/MOCK_01/process").json()
    assert first["vision"]["failed"] == 2
    assert [s.assessment_id for s in rough_work_retry.pending_sittings(session)] == ["MOCK_01"]

    # Daily quota spent: the retry stops after the first call and keeps the rest waiting.
    quota = FakeClaude(lambda *_: ClaudeUnavailable("groq 429 (daily quota spent)", fatal=True))
    out = rough_work_retry.retry_pending(session, storage, quota, Settings(), pause_seconds=0)
    assert len(quota.calls) == 1 and out["stopped"] and out["pages_still_waiting"] == 2

    # Later run with a working provider: everything is analysed and memory picks it up.
    good = FakeClaude(lambda *_: vision_answer(error_type="conceptual", first_wrong_step=0, confidence=0.9))
    out = rough_work_retry.retry_pending(session, storage, good, Settings(), pause_seconds=0)
    assert out["pages_still_waiting"] == 0 and out["stopped"] is None
    assert out["sittings"][0]["analysed"] == 2 and out["sittings"][0]["memory_rebuilt"] is True
    assert rough_work_retry.pending_sittings(session) == []


def test_retry_without_consent_leaves_pages_waiting(client, session, storage):
    add_student(client, SID, consent=False)
    payload = sample("MOCK_01_S101.json")
    upload_and_process(client, payload)
    qid = next(i["question"]["question_id"] for i in payload["items"]
               if i["attempt"]["student_answer"] not in (None, i["question"]["correct_answer"]))
    upload_page(client, "MOCK_01", qid)
    fake = FakeClaude(lambda *_: vision_answer())
    out = rough_work_retry.retry_pending(session, storage, fake, Settings(), pause_seconds=0)
    assert fake.calls == [] and out["pages_still_waiting"] == 1 and out["sittings"][0]["ai_blocked"]
