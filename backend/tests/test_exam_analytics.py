"""Dashboard analytics: event replay, outcome x time categories, negative review, marks left."""

import copy

import pytest

from app.models.events import ExamEventType as T
from app.schemas.events import ExamEventIn
from app.services.event_replay import attempt_fields, replay
from tests.helpers import add_student, perfect_sitting, sample, upload_and_process


def ev(seq, at_s, type_, q=None, new=None):
    return ExamEventIn(seq=seq, at_ms=int(at_s * 1000), type=type_, question_id=q, new_answer=new)


# ----------------------------------------------------------------------------- replay


def test_replay_counts_only_active_time():
    tl = replay([
        ev(0, 0, T.EXAM_START),
        ev(1, 0, T.QUESTION_VIEW, "Q1"),
        ev(2, 30, T.FOCUS_LOST),
        ev(3, 330, T.FOCUS_GAINED),  # 5 minutes away from the tab: not solving time
        ev(4, 360, T.ANSWER_SAVE, "Q1", "B"),
        ev(5, 360, T.QUESTION_VIEW, "Q2"),
        ev(6, 400, T.IDLE_START),
        ev(7, 500, T.IDLE_END),
        ev(8, 520, T.QUESTION_VIEW, "Q1"),
        ev(9, 540, T.ANSWER_SAVE, "Q1", "C"),
        ev(10, 600, T.EXAM_SUBMIT),
    ])
    q1, q2 = tl.questions["Q1"], tl.questions["Q2"]
    assert q1.active_ms == (30 + 30 + 80) * 1000
    assert q2.active_ms == (40 + 20) * 1000
    assert q1.visits == 2 and q1.initial_answer == "B" and q1.final_answer == "C"
    assert q1.answer_after_first_visit == "B"
    assert tl.focus_lost_ms == 300_000 and tl.idle_ms == 100_000 and tl.submitted
    assert [v.is_revisit for v in tl.visits] == [False, False, True]

    fields = attempt_fields(tl, "Q1")
    assert fields == {"time_spent_seconds": 140, "first_seen_order": 1, "first_seen_at_seconds": 0, "visits": 2,
                      "answer_changes": 1, "answer_history": [{"answer": "B", "at_seconds": 360},
                                                              {"answer": "C", "at_seconds": 540}]}


def test_time_before_the_first_question_is_not_credited_to_it():
    """QA BUG-03: instructions read for 2 minutes before Q01 opened."""
    tl = replay([ev(0, 0, T.EXAM_START), ev(1, 120, T.QUESTION_VIEW, "Q01"),
                 ev(2, 150, T.ANSWER_SAVE, "Q01", "A"), ev(3, 180, T.EXAM_SUBMIT)])
    assert attempt_fields(tl, "Q01")["time_spent_seconds"] == 60


def test_repeated_view_of_same_question_is_one_visit():
    tl = replay([ev(0, 0, T.QUESTION_VIEW, "Q1"), ev(1, 5, T.QUESTION_VIEW, "Q1"), ev(2, 10, T.EXAM_SUBMIT)])
    assert tl.questions["Q1"].visits == 1 and tl.questions["Q1"].active_ms == 10_000


# ----------------------------------------------------------------------------- summary-only path


def test_dashboard_from_uploaded_summary(client):
    add_student(client, "S101")
    upload_and_process(client, "MOCK_01_S101.json")
    r = client.get("/api/students/S101/sittings/MOCK_01/dashboard")
    assert r.status_code == 200, r.text
    d = r.json()
    report = client.get("/api/students/S101/sittings/MOCK_01/report").json()["digest"]

    assert d["telemetry_source"] == "summary"
    assert d["score"]["marks"] == report["score"]["marks"]
    assert sum(c["count"] for c in d["categories"].values()) == 75
    assert d["subject_movement"]["source"] == "first_pass_only" and d["subject_movement"]["rapid_switches"] is None
    # difficulty accuracy always comes with its counts
    for row in d["difficulty"]:
        assert row["accuracy"] is None or row["accuracy"] == round(row["correct"] / row["attempted"], 3)
    # each question counted once in marks-left
    ids = [x["question_id"] for x in d["marks_left"]["confirmed"] + d["marks_left"]["estimated"]]
    assert len(ids) == len(set(ids))
    assert d["marks_left"]["potential_marks"] == pytest.approx(
        min(300, d["score"]["marks"] + d["marks_left"]["confirmed_marks"] + d["marks_left"]["estimated_marks"]), abs=0.01)
    # interval accuracy is correct / (correct + incorrect)
    for s in d["curve"]["intervals"]:
        if s["answered"]:
            assert s["accuracy"] == round(s["correct"] / s["answered"], 3)


def test_negative_review_from_answer_history(client):
    payload = sample("MOCK_01_S101.json")
    item = next(it for it in payload["items"] if it["question"]["question_type"] == "mcq_single"
                and it["attempt"]["status"] == "answered" and it["attempt"]["visits"] == 1)
    key = item["question"]["correct_answer"]
    wrong = next(o for o in "ABCD" if o != key)
    t = item["attempt"]["first_seen_at_seconds"]
    item["attempt"].update(student_answer=wrong, answer_changes=1,
                           answer_history=[{"answer": key, "at_seconds": t + 20}, {"answer": wrong, "at_seconds": t + 40}])
    add_student(client, "S101")
    upload_and_process(client, payload)
    d = client.get("/api/students/S101/sittings/MOCK_01/dashboard").json()
    flips = {x["question_id"]: x for x in d["negative_review"]["correct_to_incorrect"]}
    assert flips[item["question"]["question_id"]]["marks_lost"] == 5
    assert any(x["question_id"] == item["question"]["question_id"] and x["kind"] == "negative_review"
               for x in d["marks_left"]["confirmed"])
    assert any(h["id"] == "negative_review" for h in d["habits"]["negative"])


# ----------------------------------------------------------------------------- event path


def _online_exam():
    """A clean online exam on the MOCK_01 paper plus the events the player would have sent.

    Changes from a clean run: one Physics question saved right then changed to wrong on a later
    revisit; one Easy Chemistry question never opened; a 10-minute tab switch on question 1."""
    base = perfect_sitting(sample("MOCK_01_S101.json"), "ONLINE_01", "2026-11-20T09:00:00+05:30", ratio=0.5)
    items = base["items"]
    flip = next(it for it in items if it["question"]["section_id"] == "PHY_A")
    skip = next(it for it in items if it["question"]["section_id"] == "CHEM_A" and it["question"]["difficulty"] == "easy")
    key = flip["question"]["correct_answer"]
    wrong = next(o for o in "ABCD" if o != key)

    events, seq, t = [], 0, 0.0

    def add(type_, q=None, new=None, at=None):
        nonlocal seq
        events.append({"seq": seq, "at_ms": int((t if at is None else at) * 1000), "type": type_,
                       "question_id": q, "new_answer": new})
        seq += 1

    add("exam_start")
    order = [it for it in items if it is not skip]
    for n, it in enumerate(order):
        q = it["question"]
        add("question_view", q["question_id"])
        if n == 0:
            add("focus_lost", at=t + 10)
            t += 600
            add("focus_gained")
        t += it["attempt"]["time_spent_seconds"]
        add("answer_save", q["question_id"], q["correct_answer"])
    # revisit the first Physics question and spoil it
    add("question_view", flip["question"]["question_id"])
    t += 30
    add("answer_save", flip["question"]["question_id"], wrong.lower())  # raw player value, normalised later
    add("exam_submit")

    payload = copy.deepcopy(base)
    for it in payload["items"]:
        if it["question"]["question_id"] == flip["question"]["question_id"]:
            it["attempt"]["student_answer"] = wrong
        if it["question"]["question_id"] == skip["question"]["question_id"]:
            it["attempt"] = {"student_answer": None, "status": "not_visited", "time_spent_seconds": 0,
                             "first_seen_order": None, "first_seen_at_seconds": None, "visits": 0,
                             "answer_changes": 0, "answer_history": []}
    order_no = 1
    for it in payload["items"]:
        if it["attempt"]["visits"]:
            it["attempt"]["first_seen_order"] = order_no
            order_no += 1
    return payload, events, flip["question"]["question_id"], skip["question"]["question_id"]


def test_dashboard_from_exam_events(client):
    payload, events, flipped, skipped = _online_exam()
    add_student(client, "S101")

    # Events stream in before the sitting exists; retries are idempotent.
    r = client.post("/api/students/S101/sittings/ONLINE_01/events", json={"events": events[:40]})
    assert r.status_code == 201 and r.json()["stored"] == 40
    r = client.post("/api/students/S101/sittings/ONLINE_01/events", json={"events": events})
    assert r.json()["stored"] == len(events) - 40 and r.json()["total"] == len(events)
    r = client.post("/api/students/S101/sittings/ONLINE_01/events", json={"events": events[:5]})
    assert r.status_code == 200 and r.json()["stored"] == 0

    derived = client.get("/api/students/S101/sittings/ONLINE_01/events/attempts").json()
    assert derived["focus_lost_seconds"] == 590 and derived["submitted"]

    upload_and_process(client, payload)
    d = client.get("/api/students/S101/sittings/ONLINE_01/dashboard").json()

    assert d["telemetry_source"] == "events"
    assert not any("differs from the submitted answer" in n for n in d["data_notes"])
    assert d["negative_review"]["marks_lost"] == 5
    assert [x["question_id"] for x in d["marks_left"]["confirmed"]] == [flipped]
    assert d["first_look"]["complete"] is False and d["first_look"]["completed_at_seconds"] is None
    assert d["first_look"]["exact"] is True
    # the flipped question was right when first left
    assert d["first_look"]["correct"] == d["first_look"]["attempted"]
    assert d["categories"]["not_visited"]["question_ids"] == [skipped]
    # Physics -> Chemistry -> Mathematics, then back to Physics for the revisit
    mv = d["subject_movement"]
    assert mv["source"] == "events" and mv["total_switches"] == 3 and mv["rapid_switches"] == 0
    # the 10-minute tab switch is not counted as solving time
    q1 = next(q for q in d["questions"] if q["question_id"] == events[1]["question_id"])
    assert q1["spent_seconds"] < 300
    # unvisited Easy: this test's Easy accuracy is the only history -> estimated, not confirmed
    est = {x["question_id"]: x for x in d["marks_left"]["estimated"]}
    p = d["marks_left"]["easy_probability"]
    assert est[skipped]["kind"] == "unvisited_easy"
    assert est[skipped]["marks"] == pytest.approx(max(0, 5 * p - 1), abs=0.01)
    assert any(h["id"] == "unvisited_easy" for h in d["habits"]["negative"])


def test_event_validation(client):
    add_student(client, "S101")
    bad = {"events": [{"seq": 0, "at_ms": 0, "type": "answer_save", "question_id": "Q1"}]}
    assert client.post("/api/students/S101/sittings/X/events", json=bad).status_code == 422
    bad = {"events": [{"seq": 0, "at_ms": 0, "type": "question_view"}]}
    assert client.post("/api/students/S101/sittings/X/events", json=bad).status_code == 422
    assert client.post("/api/students/NOPE/sittings/X/events",
                       json={"events": [{"seq": 0, "at_ms": 0, "type": "exam_start"}]}).status_code == 404


def test_expected_gain_formula():
    from app.services.exam_analytics import _easy_probability, Thresholds

    p, source, n = _easy_probability([], (8, 10), Thresholds())
    assert (p, source, n) == (0.8, "your earlier tests", 10)
    assert max(0, 4 * p - 1 * (1 - p)) == pytest.approx(3.0)


def test_exam_events_are_deleted_with_their_sitting_and_student(client):
    payload, events, _, _ = _online_exam()
    add_student(client, "S101")
    assert client.post("/api/students/S101/sittings/ONLINE_01/events", json={"events": events}).status_code == 201
    upload_and_process(client, payload)

    assert client.delete("/api/students/S101/sittings/ONLINE_01").status_code == 204
    assert client.get("/api/students/S101/sittings/ONLINE_01/events/attempts").status_code == 404

    # events streamed for a paper that was never uploaded go with the student (FK cascade)
    client.post("/api/students/S101/sittings/ONLINE_02/events", json={"events": events[:3]})
    assert client.delete("/api/students/S101").status_code in (200, 204)
    add_student(client, "S101")
    assert client.get("/api/students/S101/sittings/ONLINE_02/events/attempts").status_code == 404
