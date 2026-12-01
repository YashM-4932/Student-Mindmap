"""Steps 8-11 through the API: analytics digest, incremental memory, insights lifecycle."""

from collections import Counter

import pytest

from app.ai.claude import get_claude
from app.main import app as fastapi_app
from tests.fakes import FakeClaude, vision_answer
from tests.helpers import add_student, perfect_sitting, sample, upload_and_process
from tests.images import text_page

SID = "S101"


def report(client, aid, sid=SID):
    r = client.get(f"/api/students/{sid}/sittings/{aid}/report")
    assert r.status_code == 200, r.text
    return r.json()


def profile(client, sid=SID):
    return client.get(f"/api/students/{sid}/profile").json()


def skills(client, sid=SID):
    return {s["skill_key"]: s for s in profile(client, sid)["skills"]}


def test_report_matches_independent_calculation_without_llm(client):
    """Step 8 'Done when': a complete performance report without any LLM call."""
    add_student(client)
    payload = sample("MOCK_01_S101.json")
    summary = upload_and_process(client, "MOCK_01_S101.json")
    # No images uploaded yet: nothing to analyse, and no AI configured either.
    assert summary["ai_available"] is False and summary["vision"]["analysed"] == 0

    items = payload["items"]
    answered = [i for i in items if i["attempt"]["student_answer"] is not None]
    correct = [i for i in answered if i["attempt"]["student_answer"] == i["question"]["correct_answer"]]
    marks = 4 * len(correct) - 1 * (len(answered) - len(correct))

    d = report(client, "MOCK_01")["digest"]
    assert d["score"]["marks"] == marks and d["score"]["max_marks"] == 300
    assert d["score"]["attempted"] == len(answered) and d["score"]["correct"] == len(correct)
    assert d["score"]["accuracy"] == round(len(correct) / len(answered), 3)
    assert sum(s["questions"] for s in d["sections"].values()) == 75 and len(d["sections"]) == 6
    assert sum(d["diagnoses"].values()) == 75
    visited = sum(1 for i in items if i["attempt"]["visits"])
    assert d["first_pass"]["coverage"] == round(visited / 75, 3)
    assert d["final_segment"]["not_visited"] == 75 - visited
    excess = [s["excess_seconds"] for s in d["time_sinks"]]
    assert excess == sorted(excess, reverse=True)
    assert d["time"]["benchmark_sources"] == {"question": 75, "difficulty_default": 0}
    # Without rough-work evidence no time savings are claimed.
    assert d["potential_time_savings"]["total_seconds"] == 0


def test_memory_updates_incrementally_and_only_once(client):
    """Step 9 'Done when': a second assessment updates the existing model."""
    add_student(client)
    upload_and_process(client, "MOCK_01_S101.json")
    first = skills(client)
    assert profile(client)["sittings"] == 1

    # Re-processing the same sitting changes nothing (memory applied once).
    again = client.post(f"/api/students/{SID}/sittings/MOCK_01/process").json()
    assert again["memory"]["applied"] is False
    assert skills(client) == first

    upload_and_process(client, "MOCK_02_S101.json")
    second = skills(client)
    p2 = sample("MOCK_02_S101.json")
    answered2 = Counter(i["question"]["subtopic"] for i in p2["items"] if i["attempt"]["student_answer"] is not None)
    for key, s in second.items():
        if s["level"] != "subtopic":
            continue
        before = first.get(key, {"attempts": 0})["attempts"]
        assert s["attempts"] == before + answered2.get(key.split("/")[-1], 0)
        assert s["mastery"] == pytest.approx((s["correct"] + 1) / (s["attempts"] + 2), abs=1e-4)
    assert profile(client)["sittings"] == 2
    deltas = report(client, "MOCK_02")["skill_deltas"]
    assert deltas and all({"mastery_before", "mastery_after"} <= set(v) for v in deltas.values())


def test_patterns_open_then_improve_then_resolve(client):
    """Step 11 'Done when': a pattern seen across assessments becomes a persistent, traceable insight."""
    add_student(client)
    upload_and_process(client, "MOCK_01_S101.json")
    assert {i["status"] for i in profile(client)["insights"]} <= {"candidate"}
    upload_and_process(client, "MOCK_02_S101.json")
    opened = [i for i in profile(client)["insights"] if i["status"] == "open"]
    assert opened, "S101's recurring behaviour should open at least one insight"
    card = opened[0]
    assert card["frequency"] == 2 and card["evidence_refs"]
    assert {r["assessment_id"] for r in card["evidence_refs"]} <= {"MOCK_01", "MOCK_02"}

    base = sample("MOCK_01_S101.json")
    upload_and_process(client, perfect_sitting(base, "MOCK_C1", "2026-11-29T09:00:00+05:30"))
    statuses = {(i["pattern_id"], i["scope"]): i["status"] for i in profile(client)["insights"]}
    assert statuses[(card["pattern_id"], card["scope"])] == "improving"
    upload_and_process(client, perfect_sitting(base, "MOCK_C2", "2026-12-01T09:00:00+05:30"))
    statuses = {(i["pattern_id"], i["scope"]): i["status"] for i in profile(client)["insights"]}
    assert statuses[(card["pattern_id"], card["scope"])] == "resolved"


def test_rebuild_reproduces_incremental_state(client):
    add_student(client)
    upload_and_process(client, "MOCK_01_S101.json")
    upload_and_process(client, "MOCK_02_S101.json")
    before = profile(client)
    assert client.post(f"/api/students/{SID}/memory/rebuild").json()["sittings_replayed"] == 2
    after = profile(client)
    strip = lambda p: [{k: v for k, v in i.items() if k != "id"} for i in p["insights"]]  # noqa: E731
    assert after["skills"] == before["skills"] and strip(after) == strip(before)
    assert after["behavior"] == before["behavior"]


def test_untrusted_evidence_never_reaches_memory(client):
    add_student(client)
    upload_and_process(client, "MOCK_01_S101.json")
    # No rough work analysed → no conceptual-gap counts can exist, whatever the telemetry says.
    assert all(s["conceptual_errors"] == 0 for s in skills(client).values())
    low = [d for d in report(client, "MOCK_01")["diagnoses"] if d["confidence"] < 0.6]
    assert low and all(not d["eligible_for_memory"] for d in low)


def test_late_rough_work_evidence_rebuilds_memory(client):
    add_student(client)
    payload = sample("MOCK_01_S101.json")
    upload_and_process(client, "MOCK_01_S101.json")
    wrong = next(i for i in payload["items"]
                 if i["attempt"]["student_answer"] not in (None, i["question"]["correct_answer"]))
    qid, topic = wrong["question"]["question_id"], wrong["question"]
    client.post(f"/api/students/{SID}/sittings/MOCK_01/questions/{qid}/rough-work",
                files={"file": ("w.jpg", text_page(size=(900, 1200), margin=120), "image/jpeg")})

    fake = FakeClaude(lambda *_: vision_answer(error_type="conceptual", first_wrong_step=0, confidence=0.9))
    fastapi_app.dependency_overrides[get_claude] = lambda: fake
    summary = client.post(f"/api/students/{SID}/sittings/MOCK_01/process").json()
    assert summary["vision"]["analysed"] == 1 and summary["diagnoses"]["changed"] >= 1
    assert summary["memory"].get("rebuilt") is True

    d = next(x for x in report(client, "MOCK_01")["diagnoses"] if x["question_id"] == qid)
    assert d["diagnosis"] == "conceptual_gap" and "rough_work" in d["evidence_sources"]
    key = f"{topic['subject'] if 'subject' in topic else 'Physics'}"
    subtopic_key = next(k for k in skills(client) if k.endswith("/" + topic["subtopic"]))
    assert skills(client)[subtopic_key]["conceptual_errors"] == 1
    assert client.get("/api/usage").json()["by_task"][0]["task"] == "vision"


def test_mindmap_and_progress(client):
    add_student(client)
    upload_and_process(client, "MOCK_01_S101.json")
    upload_and_process(client, "MOCK_02_S101.json")
    tree = client.get(f"/api/students/{SID}/mindmap").json()["tree"]
    assert [n["name"] for n in tree] == ["Mathematics", "Physics", "Chemistry"]
    leaves = [st for s in tree for c in s["children"] for t in c["children"] for st in t["children"]]
    assert any(leaf["mastery"] is not None for leaf in leaves)
    assert all(leaf["level"] == "subtopic" for leaf in leaves)
    progress = client.get(f"/api/students/{SID}/progress").json()
    assert [p["assessment_id"] for p in progress] == ["MOCK_01", "MOCK_02"]
