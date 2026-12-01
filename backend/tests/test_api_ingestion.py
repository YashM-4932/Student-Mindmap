import copy

from tests.conftest import SAMPLE_DIR
from tests.helpers import add_student, sample


# ------------------------------------------------------------------ students


def test_student_crud(client):
    add_student(client)
    assert client.post("/api/students", json={"student_id": "S101"}).status_code == 409
    assert client.post("/api/students", json={"student_id": "bad id!"}).status_code == 422
    assert client.get("/api/students/S101").json()["display_name"] == "Student S101"
    assert client.get("/api/students/NOPE").status_code == 404
    assert [s["student_id"] for s in client.get("/api/students").json()] == ["S101"]


# ------------------------------------------------------------- JSON sitting


def test_upload_mock_and_retrieve_all_question_data(client):
    """Roadmap Step 4 'Done when': upload one mock test and retrieve all its question-level data."""
    add_student(client)
    payload = sample("MOCK_01_S101.json")
    r = client.post("/api/sittings", json=payload)
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["created"] and body["paper_created"]
    assert body["questions"] == 75
    assert body["rough_work_refs"] == sum(1 for i in payload["items"] if i.get("rough_work"))

    detail = client.get("/api/students/S101/sittings/MOCK_01").json()
    assert len(detail["items"]) == 75
    assert detail["correct"] == body["correct"]
    by_qid = {i["question"]["question_id"]: i for i in detail["items"]}
    for src in payload["items"]:
        got = by_qid[src["question"]["question_id"]]
        assert got["question"]["topic"] == src["question"]["topic"]
        assert got["attempt"]["student_answer"] == src["attempt"]["student_answer"]
        assert got["attempt"]["time_spent_seconds"] == src["attempt"]["time_spent_seconds"]
        assert got["attempt"]["visits"] == src["attempt"]["visits"]
        assert got["attempt"]["first_seen_order"] == src["attempt"]["first_seen_order"]
        assert got["attempt"]["answer_changes"] == src["attempt"]["answer_changes"]
        assert len(got["attempt"]["answer_history"]) == len(src["attempt"]["answer_history"])
        assert bool(got["rough_work"]) == bool(src.get("rough_work"))

    summary = client.get("/api/students/S101/sittings").json()
    assert [s["assessment_id"] for s in summary] == ["MOCK_01"]
    paper = client.get("/api/assessments/MOCK_01").json()
    assert paper["max_marks"] == 300 and len(paper["questions"]) == 75


def test_unknown_student_is_404(client):
    r = client.post("/api/sittings", json=sample("MOCK_01_S101.json"))
    assert r.status_code == 404
    assert client.get("/api/assessments/MOCK_01").status_code == 404  # nothing half-written


def test_reupload_identical_is_idempotent(client):
    add_student(client)
    payload = sample("MOCK_01_S101.json")
    first = client.post("/api/sittings", json=payload).json()
    r = client.post("/api/sittings", json=payload)
    assert r.status_code == 200
    assert r.json()["created"] is False and r.json()["sitting_id"] == first["sitting_id"]
    assert len(client.get("/api/students/S101/sittings").json()) == 1


def test_changed_reupload_conflicts_until_deleted(client):
    add_student(client)
    payload = sample("MOCK_01_S101.json")
    client.post("/api/sittings", json=payload)
    changed = copy.deepcopy(payload)
    item = next(i for i in changed["items"] if i["attempt"]["time_spent_seconds"] > 1)
    item["attempt"]["time_spent_seconds"] -= 1  # S101 used the full 180 min, so subtract
    assert client.post("/api/sittings", json=changed).status_code == 409

    assert client.delete("/api/students/S101/sittings/MOCK_01").status_code == 204
    assert client.post("/api/sittings", json=changed).status_code == 201
    assert client.get("/api/assessments/MOCK_01").status_code == 200  # paper survived delete


def test_second_student_same_paper_reuses_questions(client):
    add_student(client, "S101")
    add_student(client, "S102")
    assert client.post("/api/sittings", json=sample("MOCK_01_S101.json")).json()["paper_created"] is True
    r = client.post("/api/sittings", json=sample("MOCK_01_S102.json"))
    assert r.status_code == 201 and r.json()["paper_created"] is False


def test_answer_key_mismatch_with_stored_paper_conflicts(client):
    add_student(client, "S101")
    add_student(client, "S102")
    client.post("/api/sittings", json=sample("MOCK_01_S101.json"))
    bad = sample("MOCK_01_S102.json")
    q = next(i["question"] for i in bad["items"] if i["question"]["question_type"] == "mcq_single")
    q["correct_answer"] = next(o for o in "ABCD" if o != q["correct_answer"])
    r = client.post("/api/sittings", json=bad)
    assert r.status_code == 409
    assert q["question_id"] in r.json()["detail"] and "correct_answer" in r.json()["detail"]
    assert client.get("/api/students/S102/sittings").json() == []  # rolled back


def test_schema_violations_are_422(client):
    add_student(client)
    payload = sample("MOCK_01_S101.json")
    payload["items"][0]["question"]["section_id"] = "BIO_A"
    r = client.post("/api/sittings", json=payload)
    assert r.status_code == 422
    assert "unknown section_id" in r.text


# --------------------------------------------------------------- CSV sitting


def csv_upload(client, name="MOCK_01_S102.csv", **form):
    data = {"student_id": "S102", "assessment_id": "MOCK_01", "taken_at": "2026-11-08T14:00:00+05:30", **form}
    with open(SAMPLE_DIR / name, "rb") as fh:
        return client.post("/api/sittings/csv", data=data, files={"file": (name, fh, "text/csv")})


def test_csv_upload_equivalent_to_json(client):
    add_student(client, "S102")
    r = csv_upload(client, title="JEE Main Full Mock 01")
    assert r.status_code == 201, r.text
    csv_detail = client.get("/api/students/S102/sittings/MOCK_01").json()

    # The JSON version of the same sitting is byte-for-byte the same payload → idempotent.
    r2 = client.post("/api/sittings", json=sample("MOCK_01_S102.json"))
    assert r2.status_code == 200 and r2.json()["created"] is False
    assert csv_detail["questions"] == 75 and csv_detail["correct"] == r2.json()["correct"]


def test_csv_errors(client, tmp_path):
    add_student(client, "S102")
    bad = tmp_path / "bad.csv"
    bad.write_text("question_id,topic\nQ01,Limits\n", encoding="utf-8")
    with open(bad, "rb") as fh:
        r = client.post(
            "/api/sittings/csv",
            data={"student_id": "S102", "assessment_id": "X1", "taken_at": "2026-11-08T14:00:00+05:30"},
            files={"file": ("bad.csv", fh, "text/csv")},
        )
    assert r.status_code == 422 and "missing columns" in r.text

    assert csv_upload(client, blueprint_id="NEET").status_code == 422


# -------------------------------------------------------------- papers API


def test_create_paper_then_attach_questions(client):
    payload = sample("MOCK_01_S101.json")
    qs = [i["question"] for i in payload["items"]]
    r = client.post(
        "/api/assessments",
        json={"assessment_id": "MOCK_09", "title": "Mock 9", "blueprint": payload["blueprint"], "questions": qs[:10]},
    )
    assert r.status_code == 201 and len(r.json()["questions"]) == 10

    r = client.post("/api/assessments/MOCK_09/questions", json={"questions": qs[5:20]})
    assert r.json() == {"added": 10, "unchanged": 5, "total": 20}

    changed = dict(qs[0], correct_answer=next(o for o in "ABCD" if o != qs[0]["correct_answer"]))
    assert client.post("/api/assessments/MOCK_09/questions", json={"questions": [changed]}).status_code == 409
    assert client.post("/api/assessments", json={"assessment_id": "MOCK_09", "blueprint": payload["blueprint"]}).status_code == 409
    assert client.post("/api/assessments/NOPE/questions", json={"questions": qs[:1]}).status_code == 404
