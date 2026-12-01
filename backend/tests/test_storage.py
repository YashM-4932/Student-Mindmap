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
