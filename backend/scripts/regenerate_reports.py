"""Rewrite saved feedback reports (and, with --plans, pending pre-exam plans) with the current
context recipe and validators, e.g. after the context gained the tested-topics block.

Run from ``backend/`` (uses the configured AI provider; one or two calls per report/plan):

    python -m scripts.regenerate_reports            # feedback reports only
    python -m scripts.regenerate_reports --plans    # also re-explain pending plans
    python -m scripts.regenerate_reports --pause 20 # seconds between AI calls (default 15)

Students without AI consent get the rule-based template, as in the app. A plan is replaced by
a new pending plan for the same exam; the old one stays in history as "superseded".
"""

from __future__ import annotations

import argparse
import time

from sqlalchemy import select

import app.models  # noqa: F401
from app import crud
from app import models as m
from app.ai.claude import get_claude
from app.core.config import get_settings
from app.db import SessionLocal
from app.schemas.assessment import Blueprint
from app.services import feedback, privacy, strategy


def _until_ai(db, make, claude, tries: int, wait: float, label: str):
    """Run ``make()``; when AI is available but the result fell back to the template (rate limit,
    daily quota, invalid output), undo it and try again later, so an AI-written report is never
    replaced by a template one just because the provider was busy. Keeps the last try."""
    for n in range(1, tries + 1):
        row = make()
        if claude is None or row.source == "ai" or n == tries:
            db.commit()
            return row
        db.rollback()
        print(f"{label}: AI unavailable or invalid (try {n}/{tries}); waiting {wait:g}s", flush=True)
        time.sleep(wait)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--plans", action="store_true", help="also regenerate pending plans")
    parser.add_argument("--pause", type=float, default=15.0, help="seconds to wait between AI calls")
    parser.add_argument("--tries", type=int, default=6, help="tries per item before keeping a template")
    parser.add_argument("--wait", type=float, default=300.0, help="seconds to wait after a failed try")
    args = parser.parse_args()
    settings, llm = get_settings(), get_claude()
    with SessionLocal() as db:
        rows = db.execute(select(m.FeedbackReport.sitting_id).join(m.Sitting, m.Sitting.id == m.FeedbackReport.sitting_id)
                          .order_by(m.Sitting.student_id, m.Sitting.taken_at)).scalars().all()
        for i, sitting_id in enumerate(rows):
            sitting = crud.get_sitting(db, sitting_id)
            claude, blocked = privacy.claude_for(db, sitting.student_id, llm)
            label = f"feedback {sitting.student_id} {sitting.assessment_id}"
            row = _until_ai(db, lambda: feedback.generate(db, claude, settings, crud.get_sitting(db, sitting_id)),
                            claude, args.tries, args.wait, label)
            s = row.context_stats or {}
            print(f"{label}: {row.source}"
                  f" (prompt estimate {s.get('tokens_estimate')}, tested topics "
                  f"{s.get('per_block', {}).get('tested_topics', 'dropped')} tokens"
                  + (f", trimmed {s['trimmed']}" if s.get("trimmed") else "")
                  + (f", dropped {s['dropped']}" if s.get("dropped") else "") + ")"
                  + (f" [{blocked}]" if blocked else ""), flush=True)
            if i < len(rows) - 1 and claude is not None:
                time.sleep(args.pause)

        if args.plans:
            pending = [(p.id, p.student_id, p.exam_label, p.blueprint, (p.plan or {}).get("question_picks") or {})
                       for p in db.scalars(select(m.Strategy).where(m.Strategy.status == "pending").order_by(m.Strategy.id))]
            for pid, sid, exam_label, blueprint, picks in pending:
                time.sleep(args.pause)
                claude, _ = privacy.claude_for(db, sid, llm)
                paper_id = picks.get("assessment_id")

                def make():
                    paper = db.get(m.Assessment, paper_id) if paper_id else None
                    return strategy.generate(db, claude, settings, sid, Blueprint.model_validate(blueprint),
                                             exam_label, paper=paper)

                new = _until_ai(db, make, claude, args.tries, args.wait, f"plan {sid}")
                print(f"plan {sid} '{exam_label}': #{pid} -> #{new.id} ({new.source})", flush=True)


if __name__ == "__main__":
    main()
