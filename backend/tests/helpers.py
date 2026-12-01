import json

from tests.conftest import SAMPLE_DIR


def sample(name: str) -> dict:
    return json.loads((SAMPLE_DIR / name).read_text(encoding="utf-8"))


def add_student(client, sid: str = "S101", consent: bool = True) -> dict:
    r = client.post("/api/students", json={"student_id": sid, "display_name": f"Student {sid}"})
    assert r.status_code == 201, r.text
    if consent:
        r = client.post(f"/api/students/{sid}/consent", json={"ai_processing": True, "given_by": "self"})
        assert r.status_code == 200, r.text
    return r.json()


def upload_and_process(client, name: str, sid: str = None) -> dict:
    payload = sample(name) if isinstance(name, str) else name
    sid = sid or payload["student_id"]
    r = client.post("/api/sittings", json=payload)
    assert r.status_code in (200, 201), r.text
    r = client.post(f"/api/students/{sid}/sittings/{payload['assessment_id']}/process")
    assert r.status_code == 200, r.text
    return r.json()


def varied_sitting(base: dict, assessment_id: str, taken_at: str, seed: int, student_id: str = None,
                   wrong_rate: float = 0.3) -> dict:
    """A plausible synthetic sitting on a copy of `base`'s paper (for history-length tests)."""
    import random

    rng = random.Random(seed)
    p = perfect_sitting(base, assessment_id, taken_at)
    if student_id:
        p["student_id"] = student_id
    clock = 0
    for item in p["items"]:
        q, a = item["question"], item["attempt"]
        a["time_spent_seconds"] = int((q["expected_time_seconds"] or 150) * rng.uniform(0.3, 1.0))
        a["first_seen_at_seconds"] = clock
        clock += a["time_spent_seconds"]
        if rng.random() < wrong_rate:
            if q["question_type"] == "mcq_single":
                a["student_answer"] = next(o for o in "ABCD" if o != q["correct_answer"])
            else:
                a["student_answer"] = "9999"
        elif rng.random() < 0.1:
            a.update(student_answer=None, status="not_answered")
    return p


def perfect_sitting(base: dict, assessment_id: str, taken_at: str, ratio: float = 0.8) -> dict:
    """A clean sitting on a copy of `base`'s paper: every answer right, in sequence, no hesitation."""
    import copy

    p = copy.deepcopy(base)
    p["assessment_id"], p["taken_at"], p["title"] = assessment_id, taken_at, f"Clean run {assessment_id}"
    clock = 0
    for n, item in enumerate(p["items"], start=1):
        q = item["question"]
        spent = int((q["expected_time_seconds"] or 150) * ratio)
        item["attempt"] = {
            "student_answer": q["correct_answer"], "status": "answered", "time_spent_seconds": spent,
            "first_seen_order": n, "first_seen_at_seconds": clock, "visits": 1, "answer_changes": 0,
            "answer_history": [],
        }
        item.pop("rough_work", None)
        clock += spent
    return p
