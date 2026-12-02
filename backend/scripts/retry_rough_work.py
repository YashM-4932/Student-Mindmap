"""Analyse rough-work pages still waiting after AI errors or rate limits.

Run from ``backend/`` (uses the configured AI provider and the live database):

    python -m scripts.retry_rough_work            # every student
    python -m scripts.retry_rough_work S101       # one student
    python -m scripts.retry_rough_work --pause 30 # seconds between tests (default 20)

Safe to run again: pages already analysed are never re-sent, and a run that hits the provider's
daily quota stops and leaves the rest for the next run.
"""

from __future__ import annotations

import argparse
import json

import app.models  # noqa: F401
from app.ai.claude import get_claude
from app.core.config import get_settings
from app.db import SessionLocal
from app.services.rough_work_retry import retry_pending
from app.storage import get_storage


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("student_id", nargs="?")
    parser.add_argument("--pause", type=float, default=20.0, help="seconds to wait between tests")
    args = parser.parse_args()
    with SessionLocal() as db:
        out = retry_pending(db, get_storage(), get_claude(), get_settings(), student_id=args.student_id,
                            pause_seconds=args.pause)
    for r in out["sittings"]:
        print(f"{r['student_id']} {r['assessment_id']}: waiting {r['waiting_before']} -> {r['waiting_after']} "
              f"(analysed {r['analysed']}, unreadable {r['unreadable']}, failed {r['failed']})"
              + (" memory rebuilt" if r["memory_rebuilt"] else "")
              + (f" errors: {json.dumps(r['errors'])[:300]}" if r["errors"] else ""))
    if out["stopped"]:
        print(f"stopped early: {out['stopped'][:300]}")
    print(f"pages still waiting: {out['pages_still_waiting']}")


if __name__ == "__main__":
    main()
