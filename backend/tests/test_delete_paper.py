"""Deleting an uploaded paper frees its stored scans and page images, and never erases results."""

from __future__ import annotations

from sqlalchemy.orm import Session

from app import models as m
from tests.test_paper_import import _extract, _imported, _review_and_publish, api  # noqa: F401 (fixture)


def _files(storage, iid):
    folder = storage.root / "papers" / str(iid)
    return [p for p in folder.rglob("*") if p.is_file()] if folder.exists() else []


def _preview(api, iid):
    r = api.get(f"/api/paper-imports/{iid}/deletion")
    assert r.status_code == 200, r.text
    return r.json()


def test_deleting_a_draft_paper_removes_its_files_and_folder(api, storage):
    iid = _imported(api)
    files = _files(storage, iid)
    assert len(files) == 5  # 2 originals + 2 paper pages + 1 key page

    p = _preview(api, iid)
    assert p["files"] == 5 and p["bytes"] == sum(f.stat().st_size for f in files)
    assert p["published"] is False and p["sittings"] == 0 and p["removes_paper"] is False

    # A stray file the database no longer lists (e.g. an earlier failed cleanup) goes too.
    (storage.root / "papers" / str(iid) / "stray.png").write_bytes(b"x")
    assert api.delete(f"/api/paper-imports/{iid}").status_code == 204
    assert not (storage.root / "papers" / str(iid)).exists()
    assert api.get(f"/api/paper-imports/{iid}").status_code == 404
    assert all(i["id"] != iid for i in api.get("/api/paper-imports").json())


def test_deleting_a_published_paper_nobody_sat_removes_the_paper_too(api, storage):
    iid = _imported(api)
    _extract(api, iid)
    _review_and_publish(api, iid)
    p = _preview(api, iid)
    assert p["published"] is True and p["sittings"] == 0 and p["removes_paper"] is True

    assert api.delete(f"/api/paper-imports/{iid}").status_code == 204
    assert api.get("/api/assessments/MOCK_09").status_code == 404
    assert _files(storage, iid) == []


def test_deleting_a_paper_students_sat_keeps_their_results(api, storage):
    iid = _imported(api)
    _extract(api, iid)
    _review_and_publish(api, iid)
    for sid in ("S910", "S911"):
        assert api.post("/api/students", json={"student_id": sid}).status_code == 201
        r = api.post("/api/assessments/MOCK_09/responses", json={
            "student_id": sid, "taken_at": "2026-12-01T09:00:00Z",
            "responses": [{"question_id": "Q01", "answer": "B", "time_spent_seconds": 50}]})
        assert r.status_code == 201, r.text
    before = api.get("/api/students/S910/sittings/MOCK_09").json()
    profile = api.get("/api/students/S910/profile").json()

    p = _preview(api, iid)
    assert p["sittings"] == 2 and p["students"] == 2 and p["removes_paper"] is False

    assert api.delete(f"/api/paper-imports/{iid}").status_code == 204
    assert _files(storage, iid) == []
    assert api.get("/api/assessments/MOCK_09").status_code == 200
    assert api.get("/api/students/S910/sittings/MOCK_09").json() == before
    assert api.get("/api/students/S910/profile").json() == profile
    # Answers can still be uploaded for the kept paper (grading no longer needs the import).
    assert api.post("/api/students", json={"student_id": "S912"}).status_code == 201
    r = api.post("/api/assessments/MOCK_09/responses", json={
        "student_id": "S912", "taken_at": "2026-12-01T09:00:00Z",
        "responses": [{"question_id": "Q02", "answer": "C"}]})
    assert r.status_code == 201 and r.json()["correct"] == 1


def test_a_paper_being_read_cannot_be_deleted(api, engine, storage):
    iid = _imported(api)
    with Session(engine) as db:
        db.get(m.PaperImport, iid).status = m.ImportStatus.EXTRACTING
        db.commit()
    assert api.delete(f"/api/paper-imports/{iid}").status_code == 409
    assert len(_files(storage, iid)) == 5


def test_missing_paper_is_404(api):
    assert api.get("/api/paper-imports/999/deletion").status_code == 404
    assert api.delete("/api/paper-imports/999").status_code == 404
