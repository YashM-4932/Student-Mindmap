import pytest

from app.storage import LocalStorage, delete_quietly


def test_roundtrip_and_delete(tmp_path):
    st = LocalStorage(tmp_path)
    uri = st.put("rough_work/S101/MOCK_01/Q14/p1_abc.png", b"\x89PNG data")
    assert uri == "local://rough_work/S101/MOCK_01/Q14/p1_abc.png"
    assert st.exists(uri) and st.get(uri) == b"\x89PNG data"
    assert st.local_path(uri) == tmp_path.resolve() / "rough_work" / "S101" / "MOCK_01" / "Q14" / "p1_abc.png"
    assert not list(tmp_path.rglob(".tmp-*"))  # atomic write leaves no temp files

    st.put("rough_work/S101/MOCK_01/Q14/p1_abc.png", b"replaced")
    assert st.get(uri) == b"replaced"

    st.delete(uri)
    assert not st.exists(uri) and st.local_path(uri) is None
    st.delete(uri)  # deleting twice is fine


@pytest.mark.parametrize("key", ["../escape.png", "a/../../b.png", "/abs.png", "a//b.png", "a/./b.png", "", "a\\b.png"])
def test_rejects_unsafe_keys(tmp_path, key):
    with pytest.raises(ValueError):
        LocalStorage(tmp_path).put(key, b"x")


def test_foreign_uris_are_ignored(tmp_path):
    st = LocalStorage(tmp_path)
    assert not st.owns("https://example.com/a.png") and st.local_path("s3://bucket/a.png") is None
    delete_quietly(st, ["https://example.com/a.png", None, "local://missing.png"])  # no error


def test_raw_archive_keeps_the_uploaded_bytes(client, storage):
    """QA BUG-07: L0 held only the re-serialised payload; CSV originals were lost."""
    from tests.helpers import add_student, sample
    import json as _json
    add_student(client)
    body = _json.dumps(sample("MOCK_01_S101.json"), indent=3).encode()
    r = client.post("/api/sittings", content=body, headers={"Content-Type": "application/json"})
    assert r.status_code == 201, r.text
    originals = [p for p in storage.root.rglob("*.original.json")]
    assert len(originals) == 1 and originals[0].read_bytes() == body
    assert client.delete("/api/students/S101/sittings/MOCK_01").status_code == 204
    assert not list(storage.root.rglob("*.original.json"))

