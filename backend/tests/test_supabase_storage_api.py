"""The upload and serving endpoints work unchanged when files live in Supabase Storage (mocked)."""

from __future__ import annotations

import pytest

from tests.fake_supabase import FakeSupabaseStorage
from tests.helpers import add_student, sample
from tests.images import decode, text_page
from tests.test_paper_import import _imported, api  # noqa: F401 (fixture)

SID, AID = "S101", "MOCK_01"


@pytest.fixture
def fake():
    return FakeSupabaseStorage()


@pytest.fixture
def storage(fake):  # replaces conftest's LocalStorage for every client in this module
    return fake.storage()


def test_sitting_and_rough_work_round_trip(client, fake):
    add_student(client, SID)
    payload = sample("MOCK_01_S101.json")
    assert client.post("/api/sittings", json=payload).status_code == 201
    assert any(k.startswith(f"raw/sittings/{SID}/{AID}/") for k in fake.objects)  # L0 payload stored

    qid = next(i for i in payload["items"] if i.get("rough_work"))["question"]["question_id"]
    data = text_page(angle=3)
    r = client.post(f"/api/students/{SID}/sittings/{AID}/questions/{qid}/rough-work",
                    files={"file": ("page.jpg", data, "image/jpeg")})
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["uri"].startswith(f"supabase://rough_work/{SID}/{AID}/{qid}/p1_")
    assert body["file_url"] and body["original_file_url"]  # the frontend still gets image links

    processed = client.get(body["file_url"])
    assert processed.status_code == 200 and processed.headers["content-type"] == "image/png"
    assert decode(processed.content).size == (body["width"], body["height"])
    original = client.get(body["original_file_url"])
    assert original.content == data and original.headers["content-type"] == "image/jpeg"

    # deleting the student removes the objects too
    assert client.delete(f"/api/students/{SID}").status_code == 204
    assert not any(k.startswith("rough_work/") for k in fake.objects)


def test_missing_object_is_404_and_outage_is_503(client, fake):
    add_student(client, SID)
    payload = sample("MOCK_01_S101.json")
    assert client.post("/api/sittings", json=payload).status_code == 201
    qid = next(i for i in payload["items"] if i.get("rough_work"))["question"]["question_id"]
    body = client.post(f"/api/students/{SID}/sittings/{AID}/questions/{qid}/rough-work",
                       files={"file": ("page.jpg", text_page(), "image/jpeg")}).json()

    fake.down = True
    assert client.get(body["file_url"]).status_code == 503
    fake.down = False
    fake.objects.clear()
    assert client.get(body["file_url"]).status_code == 404


def test_paper_upload_preview_and_delete(api, fake):  # noqa: F811
    iid = _imported(api)
    keys = [k for k in fake.objects if k.startswith(f"papers/{iid}/")]
    assert len(keys) == 5 and any(k.endswith("original.pdf") for k in keys)

    imp = api.get(f"/api/paper-imports/{iid}").json()
    page_id = imp["documents"][0]["pages"][0]["id"]
    img = api.get(f"/api/paper-imports/{iid}/pages/{page_id}/image")
    assert img.status_code == 200 and img.headers["content-type"] == "image/png"

    plan = api.get(f"/api/paper-imports/{iid}/deletion").json()
    assert plan["files"] == 5 and plan["bytes"] == sum(len(fake.objects[k][0]) for k in keys)

    fake.objects[f"papers/{iid}/stray.png"] = (b"x", "image/png")
    assert api.delete(f"/api/paper-imports/{iid}").status_code == 204
    assert not any(k.startswith(f"papers/{iid}/") for k in fake.objects)
