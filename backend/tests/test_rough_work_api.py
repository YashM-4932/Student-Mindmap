import hashlib
import io
import json

import pytest
from PIL import Image
from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

import app.services.image_preprocessing as ip
import app.services.rough_work as rw
from app import models as m
from app.core.config import Settings, get_settings
from app.main import app as fastapi_app
from app.schemas import Assessment
from app.storage import StorageError, get_storage
from tests.helpers import add_student, sample
from tests.images import decode, text_page

SID, AID = "S101", "MOCK_01"
SITTING_RW = f"/api/students/{SID}/sittings/{AID}/rough-work"


def qpath(qid: str) -> str:
    return f"/api/students/{SID}/sittings/{AID}/questions/{qid}/rough-work"


def put_image(client, qid, data, name="page.jpg", page=None, ctype="image/jpeg"):
    url = qpath(qid) + (f"?page={page}" if page else "")
    return client.post(url, files={"file": (name, data, ctype)})


def stored_files(storage) -> list:
    if not storage.root.exists():
        return []
    return sorted(p.relative_to(storage.root).as_posix() for p in storage.root.rglob("*") if p.is_file())


class BrokenStorage:
    """Writes fail; everything else delegates to the real storage."""

    def __init__(self, inner):
        self.inner = inner

    def put(self, key, data):
        raise StorageError("disk full")

    def __getattr__(self, name):
        return getattr(self.inner, name)


@pytest.fixture
def seeded(client):
    add_student(client, SID)
    payload = sample("MOCK_01_S101.json")
    assert client.post("/api/sittings", json=payload).status_code == 201
    refs = [i for i in payload["items"] if i.get("rough_work")]
    norefs = [i["question"]["question_id"] for i in payload["items"] if not i.get("rough_work")]
    return {
        "payload": payload,
        "refs": refs,
        "ref_qid": refs[0]["question"]["question_id"],
        "ref_filename": refs[0]["rough_work"]["filename"],
        "norefs": norefs,
    }


def test_upload_fills_payload_reference_and_serves_both_files(client, seeded):
    """Step 5 'Done when': given a question ID, retrieve the correct image URI and file."""
    assert client.get(SITTING_RW).json()["counts"] == {"pending_upload": len(seeded["refs"])}
    qid, data = seeded["ref_qid"], text_page(angle=3)

    r = put_image(client, qid, data)
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["outcome"] == "created" and body["status"] == "uploaded"
    assert body["filename"] == seeded["ref_filename"]  # the payload's reference is kept
    assert body["uri"].startswith(f"local://rough_work/{SID}/{AID}/{qid}/p1_")
    assert body["original_uri"].endswith("_original.jpg")
    assert body["preprocessing"]["original"]["sha256"] == hashlib.sha256(data).hexdigest()
    assert body["preprocessing"]["deskew_degrees"] == pytest.approx(-3, abs=0.6)

    assert [x["uri"] for x in client.get(qpath(qid)).json()] == [body["uri"]]

    processed = client.get(body["file_url"])
    assert processed.status_code == 200 and processed.headers["content-type"] == "image/png"
    assert decode(processed.content).size == (body["width"], body["height"])
    original = client.get(body["original_file_url"])
    assert original.content == data and original.headers["content-type"] == "image/jpeg"

    assert client.get(SITTING_RW).json()["counts"] == {"pending_upload": len(seeded["refs"]) - 1, "uploaded": 1}
    detail = client.get(f"/api/students/{SID}/sittings/{AID}").json()
    item = next(i for i in detail["items"] if i["question"]["question_id"] == qid)
    assert item["rough_work"][0]["file_url"] == body["file_url"]


def test_pending_image_has_no_file_yet(client, seeded):
    r = client.get(qpath(seeded["ref_qid"]) + "/1/file")
    assert r.status_code == 404 and "pending_upload" in r.json()["detail"]


def test_reupload_same_is_noop_and_different_replaces(client, seeded, storage):
    qid = seeded["norefs"][0]
    first = put_image(client, qid, text_page(seed=1)).json()
    again = put_image(client, qid, text_page(seed=1))
    assert again.status_code == 200 and again.json()["outcome"] == "unchanged"
    assert again.json()["uri"] == first["uri"]

    second = put_image(client, qid, text_page(seed=2))
    assert second.status_code == 200 and second.json()["outcome"] == "replaced"
    files = [f for f in stored_files(storage) if f.startswith("rough_work/")]
    assert len(files) == 2  # old processed + original deleted, new pair kept
    assert second.json()["uri"].split("://", 1)[1] in files
    assert first["uri"].split("://", 1)[1] not in files


def _bump_pipeline(monkeypatch, version="test-next"):
    monkeypatch.setattr(ip, "PIPELINE_VERSION", version)
    monkeypatch.setattr(rw, "PIPELINE_VERSION", version)


def test_same_image_is_reprocessed_after_pipeline_change(client, seeded, storage, monkeypatch):
    qid = seeded["norefs"][0]
    first = put_image(client, qid, text_page(seed=1)).json()
    _bump_pipeline(monkeypatch)
    again = put_image(client, qid, text_page(seed=1))
    assert again.status_code == 200 and again.json()["outcome"] == "reprocessed"
    assert again.json()["preprocessing"]["pipeline_version"] == "test-next"
    assert again.json()["original_uri"] == first["original_uri"]  # same original, new derived image
    files = [f for f in stored_files(storage) if f.startswith("rough_work/")]
    assert again.json()["uri"].split("://", 1)[1] in files
    assert first["uri"].split("://", 1)[1] not in files
    assert len(files) == 2


def test_reprocess_outdated_uses_stored_originals(client, seeded, engine, storage, monkeypatch):
    for i, qid in enumerate(seeded["norefs"][:2]):
        put_image(client, qid, text_page(seed=20 + i))
    _bump_pipeline(monkeypatch)
    with sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)() as db:
        assert rw.reprocess_outdated(db, storage, Settings()) == {"reprocessed": 2}
        assert rw.reprocess_outdated(db, storage, Settings()) == {"current": 2}
    for item in client.get(SITTING_RW).json()["items"]:
        if item["status"] == "uploaded":
            assert item["preprocessing"]["pipeline_version"] == "test-next"
            assert client.get(item["file_url"]).status_code == 200


def test_multiple_pages_per_question(client, seeded):
    qid = seeded["norefs"][0]
    assert put_image(client, qid, text_page(seed=3), page=2).status_code == 201
    assert put_image(client, qid, text_page(seed=4, fmt="PNG"), name="p1.png", ctype="image/png").status_code == 201
    assert [x["page"] for x in client.get(qpath(qid)).json()] == [1, 2]
    assert put_image(client, qid, text_page(seed=5), page=9).status_code == 422


def test_invalid_uploads_rejected_and_nothing_stored(client, seeded, storage):
    qid = seeded["norefs"][0]
    gif = io.BytesIO()
    Image.new("RGB", (400, 400), "white").save(gif, "GIF")
    small = io.BytesIO()
    Image.new("L", (120, 120), 255).save(small, "PNG")

    assert put_image(client, qid, b"meeting notes", name="notes.jpg").status_code == 415
    assert put_image(client, qid, gif.getvalue(), name="x.gif", ctype="image/gif").status_code == 415
    assert put_image(client, qid, text_page()[:4000]).status_code == 422
    assert put_image(client, qid, small.getvalue(), name="s.png", ctype="image/png").status_code == 422
    assert put_image(client, "Q99", text_page()).status_code == 404
    bad_student = f"/api/students/S999/sittings/{AID}/questions/{qid}/rough-work"
    assert client.post(bad_student, files={"file": ("a.jpg", text_page(), "image/jpeg")}).status_code == 404

    assert client.get(qpath(qid)).json() == []
    assert not [f for f in stored_files(storage) if f.startswith("rough_work/")]


def test_size_limit_is_configurable(client, seeded):
    fastapi_app.dependency_overrides[get_settings] = lambda: Settings(rough_work_max_bytes=50_000)
    assert put_image(client, seeded["norefs"][0], text_page()).status_code == 413


def test_storage_failure_marks_failed_but_telemetry_is_unaffected(client, seeded, storage):
    qid = seeded["ref_qid"]
    fastapi_app.dependency_overrides[get_storage] = lambda: BrokenStorage(storage)
    r = put_image(client, qid, text_page())
    assert r.status_code == 503

    row = next(i for i in client.get(SITTING_RW).json()["items"] if i["question_id"] == qid)
    assert row["status"] == "failed" and "disk full" in row["error"]
    assert client.get(f"/api/students/{SID}/sittings/{AID}").status_code == 200

    fastapi_app.dependency_overrides[get_storage] = lambda: storage  # storage recovers
    r = put_image(client, qid, text_page())
    assert r.status_code == 201
    assert r.json()["status"] == "uploaded" and r.json()["error"] is None


def test_preprocessing_failure_still_stores_a_usable_image(client, seeded, monkeypatch):
    def boom(*_):
        raise RuntimeError("boom")

    monkeypatch.setattr(ip, "_estimate_skew", boom)
    r = put_image(client, seeded["norefs"][0], text_page(angle=2))
    assert r.status_code == 201
    assert "boom" in r.json()["preprocessing"]["error"]
    assert client.get(r.json()["file_url"]).status_code == 200


def test_bulk_upload_matches_by_filename(client, seeded):
    refs, norefs = seeded["refs"], seeded["norefs"]
    files = [
        ("files", (refs[0]["rough_work"]["filename"], text_page(seed=10), "image/jpeg")),
        ("files", (refs[1]["rough_work"]["filename"].upper(), text_page(seed=11), "image/jpeg")),
        ("files", (f"{norefs[0]}.png", text_page(seed=12, fmt="PNG"), "image/png")),
        ("files", (f"{norefs[1]}_p2.jpg", text_page(seed=13), "image/jpeg")),
        ("files", ("holiday.jpg", text_page(seed=14), "image/jpeg")),
        ("files", (refs[2]["rough_work"]["filename"], b"not an image", "image/jpeg")),
    ]
    r = client.post(SITTING_RW, files=files)
    assert r.status_code == 200, r.text
    body = r.json()
    assert {(s["question_id"], s["page"]) for s in body["stored"]} == {
        (refs[0]["question"]["question_id"], 1),
        (refs[1]["question"]["question_id"], 1),
        (norefs[0], 1),
        (norefs[1], 2),
    }
    assert body["unmatched"] == ["holiday.jpg"]
    assert [(f["filename"], f["status_code"]) for f in body["failed"]] == [(refs[2]["rough_work"]["filename"], 415)]
    assert client.get(SITTING_RW).json()["counts"] == {"pending_upload": len(refs) - 2, "uploaded": 4}


def test_delete_page_and_sitting_remove_files(client, seeded, storage):
    qid = seeded["ref_qid"]
    put_image(client, qid, text_page())
    assert client.delete(qpath(qid) + "/1").status_code == 204
    assert client.get(qpath(qid)).json() == []
    assert not [f for f in stored_files(storage) if f.startswith("rough_work/")]
    assert client.delete(qpath(qid) + "/1").status_code == 404

    put_image(client, seeded["norefs"][0], text_page(seed=7))
    assert any(f.startswith("raw/") for f in stored_files(storage))
    assert client.delete(f"/api/students/{SID}/sittings/{AID}").status_code == 204
    assert stored_files(storage) == []


def test_raw_payload_archived_on_ingestion(client, engine, storage):
    add_student(client, SID)
    payload = sample("MOCK_01_S101.json")
    assert client.post("/api/sittings", json=payload).json()["warnings"] == []
    with sessionmaker(bind=engine)() as s:
        sitting = s.scalar(select(m.Sitting))
        uri, digest = sitting.raw_payload_uri, sitting.payload_sha256
    assert uri.startswith(f"local://raw/sittings/{SID}/{AID}/")
    raw = storage.get(uri)
    assert hashlib.sha256(raw).hexdigest() == digest
    assert Assessment.model_validate(json.loads(raw)) == Assessment.model_validate(payload)


def test_raw_payload_storage_failure_does_not_block_ingestion(client, engine, storage):
    add_student(client, SID)
    fastapi_app.dependency_overrides[get_storage] = lambda: BrokenStorage(storage)
    r = client.post("/api/sittings", json=sample("MOCK_01_S101.json"))
    assert r.status_code == 201 and r.json()["warnings"]
    with sessionmaker(bind=engine)() as s:
        assert s.scalar(select(m.Sitting.raw_payload_uri)) is None
