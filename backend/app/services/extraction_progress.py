"""Live progress of paper reading runs, kept in this process's memory.

A reading run is one database transaction, so its page-by-page progress cannot be seen in the
database until it ends. The run reports each page here instead, and GET /paper-imports/{id}
returns it as ``live``. An import marked "extracting" with no entry here has no run behind it
(the server stopped or restarted mid-run), which ``paper_imports`` turns into a clear failure.
This assumes one server process (how the app is run); with several workers it would need the DB.
"""

from __future__ import annotations

import threading
from datetime import datetime, timezone
from typing import Dict, Optional

_lock = threading.Lock()
_runs: Dict[int, dict] = {}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def start(import_id: int) -> None:
    """Called when a run is queued, before the import is committed as "extracting"."""
    with _lock:
        _runs[import_id] = {"total": 0, "done": 0, "step": "Starting", "started_at": _now(), "updated_at": _now()}


def set_total(import_id: int, total: int) -> None:
    with _lock:
        run = _runs.get(import_id)
        if run is not None:
            run.update(total=total, updated_at=_now())


def page(import_id: int, label: str) -> None:
    """A page is about to be read: count the previous one as done and name this one."""
    with _lock:
        run = _runs.get(import_id)
        if run is not None:
            run["started"] = run.get("started", 0) + 1
            run.update(done=run["started"] - 1, step=f"Reading {label}", updated_at=_now())


def step(import_id: int, label: str) -> None:
    """Name what is happening now without counting a page (e.g. the second part of a page)."""
    with _lock:
        run = _runs.get(import_id)
        if run is not None:
            run.update(step=label, updated_at=_now())


def finish(import_id: int) -> None:
    with _lock:
        _runs.pop(import_id, None)


def get(import_id: int) -> Optional[dict]:
    with _lock:
        run = _runs.get(import_id)
        if run is None:
            return None
        return {k: v for k, v in run.items() if k != "started"}


def running(import_id: int) -> bool:
    with _lock:
        return import_id in _runs
