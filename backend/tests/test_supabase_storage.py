"""SupabaseStorage against a mocked Supabase Storage API (no network, no real keys)."""

from __future__ import annotations

import base64
import json

import pytest

from app.core.config import get_settings
from app.storage import (
    LocalStorage,
    StorageError,
    SupabaseStorage,
    _privileged_key_problem,
    content_type_for,
    delete_prefix_quietly,
    delete_quietly,
    get_storage,
    object_size,
    storage_headers,
)
from tests.fake_supabase import BUCKET, SECRET, URL, FakeSupabaseStorage

KEY = "rough_work/S101/MOCK_01/Q14/p1_abc.png"


@pytest.fixture
def fake():
    return FakeSupabaseStorage()


@pytest.fixture
def st(fake):
    return fake.storage()


# ---------------------------------------------------------------- upload / download / delete / exists
def test_upload_download_overwrite_delete(fake, st):
    uri = st.put(KEY, b"\x89PNG data")
    assert uri == f"supabase://{KEY}"  # same relative key as local storage
    assert fake.objects[KEY] == (b"\x89PNG data", "image/png")  # MIME type sent with the upload
    assert st.exists(uri) and st.get(uri) == b"\x89PNG data"
    assert st.local_path(uri) is None and object_size(st, uri) == 9

    st.put(KEY, b"replaced")  # overwrite, like LocalStorage
    assert st.get(uri) == b"replaced"

    st.delete(uri)
    assert not st.exists(uri) and KEY not in fake.objects
    st.delete(uri)  # deleting twice is fine
    assert object_size(st, uri) == 0


@pytest.mark.parametrize("key, ctype", [
    ("papers/7/question_paper/1_ab/original.pdf", "application/pdf"),
    ("papers/7/answer_key/1_ab/original.jpg", "image/jpeg"),
    ("papers/7/question_paper/1_ab/p001.png", "image/png"),
    ("raw/sittings/S101/MOCK_01/abc.json", "application/json"),
    ("rough_work/S1/A/Q1/p1_x_original.JPEG", "image/jpeg"),
    ("misc/blob", "application/octet-stream"),
])
def test_content_types(fake, st, key, ctype):
    st.put(key, b"x")
    assert fake.objects[key][1] == ctype == content_type_for(key)


def test_missing_object_is_file_not_found(st):
    with pytest.raises(FileNotFoundError):
        st.get(f"supabase://{KEY}")
    assert st.exists(f"supabase://{KEY}") is False


def test_delete_prefix_removes_nested_objects_only(fake, st):
    for k in ("papers/7/question_paper/1_a/original.pdf", "papers/7/question_paper/1_a/p001.png",
              "papers/7/answer_key/1_b/p001.png", "papers/7/stray.png", "papers/70/keep.png"):
        st.put(k, b"x")
    st.delete_prefix("papers/7")
    assert sorted(fake.objects) == ["papers/70/keep.png"]
    delete_prefix_quietly(st, "papers/7")  # already empty: no error


# ---------------------------------------------------------------- error handling
def test_network_failure_is_storage_error(fake, st):
    fake.down = True
    for call in (lambda: st.put(KEY, b"x"), lambda: st.get(f"supabase://{KEY}"),
                 lambda: st.exists(f"supabase://{KEY}"), lambda: st.delete(f"supabase://{KEY}")):
        with pytest.raises(StorageError, match="unreachable"):
            call()
    delete_quietly(st, [f"supabase://{KEY}"])  # best-effort cleanup only logs


def test_rejected_key_is_storage_error(fake):
    st = fake.storage(key="sb_secret_wrong")
    with pytest.raises(StorageError, match="rejected the storage key"):
        st.put(KEY, b"x")
    with pytest.raises(StorageError):  # not mistaken for a missing file
        st.get(f"supabase://{KEY}")


def test_missing_bucket_is_storage_error_not_missing_file(fake):
    st = fake.storage(bucket="no-such-bucket")
    with pytest.raises(StorageError, match="not available"):
        st.put(KEY, b"x")
    with pytest.raises(StorageError, match="not available"):
        st.get(f"supabase://{KEY}")
    with pytest.raises(StorageError):
        st.exists(f"supabase://{KEY}")


def test_overwrite_without_upsert_would_fail(fake, st):
    """Guards the upsert flag: the fake (like Supabase) refuses to replace without it."""
    st.put(KEY, b"a")
    assert fake.requests[-1].headers["x-upsert"] == "true"


@pytest.mark.parametrize("key", ["../escape.png", "a/../../b.png", "/abs.png", "a//b.png", "a/./b.png", "", "a\\b.png"])
def test_rejects_unsafe_keys(st, key):
    with pytest.raises(ValueError):
        st.put(key, b"x")


def test_foreign_uris_are_not_owned(st, tmp_path):
    assert not st.owns("local://a.png") and not st.exists("local://a.png")
    with pytest.raises(ValueError):
        st.get("local://a.png")
    assert not LocalStorage(tmp_path).owns(f"supabase://{KEY}")
    delete_quietly(st, ["local://a.png", None])  # skipped, no error


# ---------------------------------------------------------------- keys and configuration
def _jwt(role: str) -> str:
    enc = lambda d: base64.urlsafe_b64encode(json.dumps(d).encode()).decode().rstrip("=")  # noqa: E731
    return f"{enc({'alg': 'HS256'})}.{enc({'role': role, 'iss': 'supabase'})}.signature"


def test_key_headers_follow_supabase_rules():
    assert storage_headers("sb_secret_x") == {"apikey": "sb_secret_x"}  # never as Bearer
    legacy = _jwt("service_role")
    assert storage_headers(legacy) == {"apikey": legacy, "Authorization": f"Bearer {legacy}"}


def test_only_privileged_keys_are_accepted():
    assert _privileged_key_problem("sb_secret_abc") is None
    assert _privileged_key_problem(_jwt("service_role")) is None
    assert "publishable" in _privileged_key_problem("sb_publishable_abc")
    assert "anon" in _privileged_key_problem(_jwt("anon"))
    assert _privileged_key_problem("not-a-key") is not None


@pytest.fixture
def env(monkeypatch):
    def _set(**values):
        for k, v in values.items():
            monkeypatch.setenv(k, v)
        get_settings.cache_clear()
    yield _set
    get_settings.cache_clear()


def test_get_storage_local_by_default(env, tmp_path):
    env(STORAGE_BACKEND="local", STORAGE_DIR=str(tmp_path))
    assert isinstance(get_storage(), LocalStorage)


def test_get_storage_supabase(env):
    env(STORAGE_BACKEND="supabase", SUPABASE_URL=URL, SUPABASE_SECRET_KEY=SECRET,
        SUPABASE_STORAGE_BUCKET=BUCKET)
    s = get_storage()
    assert isinstance(s, SupabaseStorage) and s.bucket == BUCKET


def test_get_storage_supabase_legacy_service_role_fallback(env):
    env(STORAGE_BACKEND="supabase", SUPABASE_URL=URL, SUPABASE_SECRET_KEY="",
        SUPABASE_SERVICE_ROLE_KEY=_jwt("service_role"))
    assert isinstance(get_storage(), SupabaseStorage)


@pytest.mark.parametrize("values, message", [
    ({"SUPABASE_URL": "", "SUPABASE_SECRET_KEY": SECRET}, "SUPABASE_URL"),
    ({"SUPABASE_URL": URL, "SUPABASE_SECRET_KEY": "", "SUPABASE_SERVICE_ROLE_KEY": ""}, "SUPABASE_SECRET_KEY"),
    ({"SUPABASE_URL": URL, "SUPABASE_SECRET_KEY": "sb_publishable_abc"}, "publishable"),
])
def test_get_storage_supabase_misconfigured(env, values, message):
    env(STORAGE_BACKEND="supabase", **values)
    with pytest.raises(StorageError, match=message):
        get_storage()


def test_unknown_backend(env):
    env(STORAGE_BACKEND="s3")
    with pytest.raises(StorageError, match="unsupported"):
        get_storage()
