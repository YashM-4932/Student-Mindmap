"""File storage for rough-work images and raw payloads (roadmap Step 5).

Only object *URIs* go in the database, never file bytes. Two backends implement the same
methods, chosen by STORAGE_BACKEND:

* ``local`` (default, local development): files under STORAGE_DIR. URI ``local://<key>``.
* ``supabase`` (Vercel, whose filesystem is read-only): objects in a private Supabase Storage
  bucket, reached with the server-side secret key. URI ``supabase://<key>``.

The key is the same relative, '/'-separated path in both, such as
``rough_work/S101/MOCK_01/Q14/p1_3fa2c1d09b7e44aa.png`` or ``papers/7/question_paper/1_ab12/p001.png``.
"""

from __future__ import annotations

import base64
import binascii
import contextlib
import json
import logging
import mimetypes
import os
import re
import shutil
import tempfile
from functools import lru_cache
from pathlib import Path
from typing import Any, Iterable, Optional, Protocol

from app.core.config import get_settings

log = logging.getLogger(__name__)

LOCAL_SCHEME = "local"
SUPABASE_SCHEME = "supabase"
SCHEMES = (LOCAL_SCHEME, SUPABASE_SCHEME)
_KEY_RE = re.compile(r"^[A-Za-z0-9_\-][A-Za-z0-9_\-./]*$")


class StorageError(RuntimeError):
    """The backend could not complete an operation (maps to HTTP 503)."""


class Storage(Protocol):
    def put(self, key: str, data: bytes) -> str: ...

    def get(self, uri: str) -> bytes: ...

    def exists(self, uri: str) -> bool: ...

    def delete(self, uri: str) -> None: ...

    def local_path(self, uri: str) -> Optional[Path]: ...

    def owns(self, uri: str) -> bool: ...


class LocalStorage:
    """Files under a root folder. Writes are atomic (temp file + rename)."""

    def __init__(self, root: Path):
        self.root = Path(root).resolve()

    # -- helpers -------------------------------------------------------------------------
    def owns(self, uri: str) -> bool:
        return isinstance(uri, str) and uri.startswith(f"{LOCAL_SCHEME}://")

    def _path_for_key(self, key: str) -> Path:
        parts = key.split("/")
        if not _KEY_RE.match(key) or any(p in ("", ".", "..") for p in parts):
            raise ValueError(f"invalid storage key {key!r}")
        path = self.root.joinpath(*parts).resolve()
        if not path.is_relative_to(self.root):
            raise ValueError(f"storage key escapes the storage root: {key!r}")
        return path

    def _path_for_uri(self, uri: str) -> Path:
        if not self.owns(uri):
            raise ValueError(f"not a {LOCAL_SCHEME}:// URI: {uri!r}")
        return self._path_for_key(uri[len(LOCAL_SCHEME) + 3:])

    # -- API -----------------------------------------------------------------------------
    def put(self, key: str, data: bytes) -> str:
        path = self._path_for_key(key)
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".tmp-")
            try:
                with os.fdopen(fd, "wb") as fh:
                    fh.write(data)
                os.replace(tmp, path)
            except BaseException:
                with contextlib.suppress(OSError):
                    os.unlink(tmp)
                raise
        except OSError as exc:
            raise StorageError(f"could not write {key}: {exc}") from exc
        return f"{LOCAL_SCHEME}://{key}"

    def get(self, uri: str) -> bytes:
        try:
            return self._path_for_uri(uri).read_bytes()
        except FileNotFoundError:
            raise
        except OSError as exc:
            raise StorageError(f"could not read {uri}: {exc}") from exc

    def exists(self, uri: str) -> bool:
        return self.owns(uri) and self._path_for_uri(uri).is_file()

    def delete(self, uri: str) -> None:
        try:
            self._path_for_uri(uri).unlink(missing_ok=True)
        except OSError as exc:
            raise StorageError(f"could not delete {uri}: {exc}") from exc

    def local_path(self, uri: str) -> Optional[Path]:
        if not self.owns(uri):
            return None
        path = self._path_for_uri(uri)
        return path if path.is_file() else None

    def delete_prefix(self, key: str) -> None:
        """Removes the folder ``key`` and everything under it (leftovers the DB no longer lists)."""
        path = self._path_for_key(key)
        if path == self.root:
            raise ValueError("refusing to delete the storage root")
        try:
            shutil.rmtree(path)
        except FileNotFoundError:
            pass
        except OSError as exc:
            raise StorageError(f"could not delete {key}/: {exc}") from exc


def _check_key(key: str) -> str:
    """Same rules as LocalStorage: relative, '/'-separated, no empty / '.' / '..' parts."""
    if not isinstance(key, str) or not _KEY_RE.match(key) or any(p in ("", ".", "..") for p in key.split("/")):
        raise ValueError(f"invalid storage key {key!r}")
    return key


_CONTENT_TYPES = {
    ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp",
    ".pdf": "application/pdf", ".json": "application/json", ".csv": "text/csv",
}


def content_type_for(key: str) -> str:
    ext = os.path.splitext(key)[1].lower()
    return _CONTENT_TYPES.get(ext) or mimetypes.guess_type(key)[0] or "application/octet-stream"


def _privileged_key_problem(key: str) -> Optional[str]:
    """Why ``key`` can't be used for server-side storage access, or None if it looks right.

    New keys: ``sb_secret_...`` is right, ``sb_publishable_...`` is the browser key. Legacy
    keys are JWTs whose ``role`` claim is ``service_role`` (right) or ``anon`` (browser key).
    Only the unsigned payload is read here; Supabase itself checks the signature.
    """
    if key.startswith("sb_secret_"):
        return None
    if key.startswith("sb_publishable_"):
        return "a publishable key can't be used for server-side storage; use the secret key (sb_secret_...)"
    parts = key.split(".")
    if len(parts) == 3:
        try:
            payload = json.loads(base64.urlsafe_b64decode(parts[1] + "=" * (-len(parts[1]) % 4)))
        except (binascii.Error, ValueError):
            payload = None
        role = payload.get("role") if isinstance(payload, dict) else None
        if role == "service_role":
            return None
        if role is not None:
            return f"this is a legacy '{role}' key; use the secret key (sb_secret_...) or the legacy service_role key"
    return "unrecognised key format; use the secret key (sb_secret_...) or the legacy service_role key"


def storage_headers(key: str) -> dict:
    if key.startswith("sb_"):
        return {"apikey": key}
    return {"apikey": key, "Authorization": f"Bearer {key}"}


class SupabaseStorage:
    """Objects in a private Supabase Storage bucket (official ``supabase`` SDK, storage API only).

    Same contract as LocalStorage: ``put`` overwrites, ``get`` raises FileNotFoundError for a
    missing object, ``delete`` of a missing object is a no-op, and every other failure (network,
    rejected key, missing bucket) is a StorageError, which the API turns into HTTP 503.
    ``local_path`` is always None: there is no file on this server, so callers use ``get``.
    """

    def __init__(self, bucket_api: Any, bucket: str):
        self._api = bucket_api  # storage3 bucket proxy: client.storage.from_(bucket)
        self.bucket = bucket

    @classmethod
    def from_settings(cls, url: str, key: str, bucket: str, timeout: int = 30) -> "SupabaseStorage":
        # The storage client of the official supabase SDK (installed with `supabase`). Built
        # directly rather than via create_client so the headers follow Supabase's key rules:
        # new sb_secret_ keys go only on the `apikey` header (they aren't JWTs, so a Bearer copy
        # is parsed as a JWT and rejected); the legacy service_role JWT goes on both, as before.
        import httpx
        from storage3 import SyncStorageClient  # only needed when this backend is used

        http = httpx.Client(timeout=timeout, follow_redirects=True)
        client = SyncStorageClient(f"{url}/storage/v1/", storage_headers(key), http_client=http)
        return cls(client.from_(bucket), bucket)

    # -- helpers -------------------------------------------------------------------------
    def owns(self, uri: str) -> bool:
        return isinstance(uri, str) and uri.startswith(f"{SUPABASE_SCHEME}://")

    def _key_for_uri(self, uri: str) -> str:
        if not self.owns(uri):
            raise ValueError(f"not a {SUPABASE_SCHEME}:// URI: {uri!r}")
        return _check_key(uri[len(SUPABASE_SCHEME) + 3:])

    @staticmethod
    def _is_missing(exc: Exception) -> bool:
        """A missing *object* (not a missing bucket, which is a configuration problem)."""
        status = str(getattr(exc, "status", ""))
        code = str(getattr(exc, "code", "")).lower()
        message = str(getattr(exc, "message", exc)).lower()
        return (status == "404" or code in ("not_found", "nosuchkey")) and "bucket" not in message

    def _fail(self, action: str, target: str, exc: Exception) -> StorageError:
        status = getattr(exc, "status", None)
        message = getattr(exc, "message", None) or exc.__class__.__name__
        said = f"{getattr(exc, 'code', '')} {message}".lower()
        if str(status) in ("400", "401", "403") and any(w in said for w in ("jwt", "jws", "unauthor", "api key", "signature")):
            message = f"Supabase rejected the storage key ({message})"
        elif "bucket" in str(message).lower():
            message = f"bucket {self.bucket!r} is not available ({message})"
        return StorageError(f"could not {action} {target}: {message}")

    def _call(self, action: str, target: str, fn, *args, **kwargs):
        import httpx
        from storage3.exceptions import StorageApiError

        try:
            return fn(*args, **kwargs)
        except StorageApiError as exc:
            if action in ("read", "check") and self._is_missing(exc):
                raise FileNotFoundError(target) from exc
            raise self._fail(action, target, exc) from exc
        except httpx.HTTPError as exc:  # network failure or timeout
            raise StorageError(f"could not {action} {target}: Supabase Storage unreachable ({exc.__class__.__name__})") from exc

    # -- API -----------------------------------------------------------------------------
    def put(self, key: str, data: bytes) -> str:
        _check_key(key)
        self._call("write", key, self._api.upload, key, data,
                   {"content-type": content_type_for(key), "upsert": "true", "cache-control": "3600"})
        return f"{SUPABASE_SCHEME}://{key}"

    def get(self, uri: str) -> bytes:
        return self._call("read", uri, self._api.download, self._key_for_uri(uri))

    def exists(self, uri: str) -> bool:
        if not self.owns(uri):
            return False
        try:
            self._call("check", uri, self._api.info, self._key_for_uri(uri))
        except FileNotFoundError:
            return False
        return True

    def size(self, uri: str) -> int:
        try:
            info = self._call("check", uri, self._api.info, self._key_for_uri(uri))
        except FileNotFoundError:
            return 0
        return int((info or {}).get("size") or ((info or {}).get("metadata") or {}).get("size") or 0)

    def delete(self, uri: str) -> None:
        self._call("delete", uri, self._api.remove, [self._key_for_uri(uri)])  # missing → no-op

    def local_path(self, uri: str) -> Optional[Path]:
        return None

    def _list_keys(self, prefix: str) -> list:
        """Every object key under ``prefix`` (Supabase lists one folder level at a time)."""
        keys, folders = [], [prefix]
        while folders:
            folder = folders.pop()
            offset = 0
            while True:
                rows = self._call("list", folder, self._api.list, folder, {"limit": 1000, "offset": offset}) or []
                for row in rows:
                    path = f"{folder}/{row['name']}"
                    (keys if row.get("id") else folders).append(path)  # folders have no id
                if len(rows) < 1000:
                    break
                offset += 1000
        return keys

    def delete_prefix(self, key: str) -> None:
        """Removes every object under the folder ``key``."""
        _check_key(key)
        keys = self._list_keys(key)
        for i in range(0, len(keys), 1000):
            self._call("delete", f"{key}/", self._api.remove, keys[i:i + 1000])


def object_size(storage: Storage, uri: str) -> int:
    """Bytes stored at ``uri``, or 0 if unknown or missing (for 'frees N MB' estimates)."""
    try:
        path = storage.local_path(uri)
        if path is not None:
            return path.stat().st_size
        size = getattr(storage, "size", None)
        return size(uri) if size is not None and storage.owns(uri) else 0
    except (OSError, ValueError, StorageError):
        return 0


def delete_quietly(storage: Storage, uris: Iterable[Optional[str]]) -> None:
    """Best-effort cleanup after a DB commit. Orphaned files are harmless; missing ones are not."""
    for uri in uris:
        if not uri or not storage.owns(uri):
            continue
        try:
            storage.delete(uri)
        except (StorageError, ValueError) as exc:
            log.warning("could not delete %s: %s", uri, exc)


def delete_prefix_quietly(storage: Storage, key: str) -> None:
    """Best-effort removal of a whole folder, for backends that support it."""
    remove = getattr(storage, "delete_prefix", None)
    if remove is None:
        return
    try:
        remove(key)
    except (StorageError, ValueError) as exc:
        log.warning("could not delete %s/: %s", key, exc)


@lru_cache
def _local(root: str) -> LocalStorage:
    return LocalStorage(Path(root))


@lru_cache
def _supabase(url: str, key: str, bucket: str, timeout: int) -> SupabaseStorage:
    return SupabaseStorage.from_settings(url, key, bucket, timeout)


def get_storage() -> Storage:
    """FastAPI dependency (overridden in tests)."""
    settings = get_settings()
    backend = settings.storage_backend.strip().lower()
    if backend == "local":
        return _local(str(settings.storage_dir))
    if backend == "supabase":
        key = settings.supabase_storage_key
        missing = [n for n, v in (("SUPABASE_URL", settings.supabase_url),
                                  ("SUPABASE_SECRET_KEY", key),
                                  ("SUPABASE_STORAGE_BUCKET", settings.supabase_storage_bucket)) if not v]
        if missing:
            raise StorageError(f"STORAGE_BACKEND=supabase needs {', '.join(missing)}")
        problem = _privileged_key_problem(key)
        if problem:
            raise StorageError(f"SUPABASE_SECRET_KEY: {problem}")
        return _supabase(settings.supabase_url.rstrip("/"), key, settings.supabase_storage_bucket,
                         settings.supabase_storage_timeout)
    raise StorageError(f"unsupported STORAGE_BACKEND {settings.storage_backend!r} (use local or supabase)")
