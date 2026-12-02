"""File storage for rough-work images and raw payloads (roadmap Step 5).

Only object *URIs* go in the database, never file bytes. Today the backend is a local
folder; an S3 or Cloudinary class can implement the same methods later without any
change to callers.

URI scheme: ``local://<key>``, where key is a relative, '/'-separated path such as
``rough_work/S101/MOCK_01/Q14/p1_3fa2c1d09b7e44aa.png``.
"""

from __future__ import annotations

import contextlib
import logging
import os
import re
import shutil
import tempfile
from functools import lru_cache
from pathlib import Path
from typing import Iterable, Optional, Protocol

from app.core.config import get_settings

log = logging.getLogger(__name__)

LOCAL_SCHEME = "local"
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


def get_storage() -> Storage:
    """FastAPI dependency (overridden in tests)."""
    settings = get_settings()
    if settings.storage_backend != "local":
        raise RuntimeError(f"unsupported storage backend {settings.storage_backend!r}")
    return _local(str(settings.storage_dir))
