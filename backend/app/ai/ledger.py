"""Token ledger (Step 12): one row per Claude call, success or failure."""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Optional

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app import models as m
from app.ai.claude import ClaudeUnavailable, Usage

log = logging.getLogger(__name__)


def record(
    db: Session,
    task: str,
    *,
    usage: Optional[Usage],
    model: str,
    status: str = "ok",
    student_id: Optional[str] = None,
    assessment_id: Optional[str] = None,
    context_tokens: Optional[int] = None,
    detail: Optional[str] = None,
) -> m.TokenUsage:
    row = m.TokenUsage(
        task=task,
        model=usage.model if usage else model,
        status=status,
        student_id=student_id,
        assessment_id=assessment_id,
        input_tokens=usage.input_tokens if usage else 0,
        output_tokens=usage.output_tokens if usage else 0,
        cache_read_tokens=usage.cache_read_tokens if usage else 0,
        cache_write_tokens=usage.cache_write_tokens if usage else 0,
        latency_ms=usage.latency_ms if usage else None,
        context_tokens_estimate=context_tokens,
        detail=(detail or "")[:1000] or None,
    )
    db.add(row)
    db.flush()
    return row


def record_failure(db: Session, task: str, exc: ClaudeUnavailable, *, model: str, **kw) -> m.TokenUsage:
    log.warning("AI %s call failed (%s, model %s): %s", task, exc.status, model, (exc.reason or "")[:300])
    return record(db, task, usage=exc.usage, model=model, status=exc.status, detail=exc.reason, **kw)


def month_tokens(db: Session, now: Optional[datetime] = None) -> int:
    """Input + output tokens recorded since the start of the current calendar month (UTC)."""
    now = now or datetime.now(timezone.utc)
    start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    total = db.scalar(select(func.coalesce(func.sum(m.TokenUsage.input_tokens + m.TokenUsage.output_tokens), 0))
                      .where(m.TokenUsage.created_at >= start))
    return int(total or 0)


def summary(db: Session, student_id: Optional[str] = None) -> dict:
    q = select(
        m.TokenUsage.task,
        m.TokenUsage.status,
        func.count(),
        func.sum(m.TokenUsage.input_tokens),
        func.sum(m.TokenUsage.output_tokens),
        func.avg(m.TokenUsage.context_tokens_estimate),
    ).group_by(m.TokenUsage.task, m.TokenUsage.status)
    if student_id:
        q = q.where(m.TokenUsage.student_id == student_id)
    rows = db.execute(q).all()
    return {
        "by_task": [
            {
                "task": t, "status": s, "calls": n, "input_tokens": int(i or 0), "output_tokens": int(o or 0),
                "avg_context_tokens": round(c) if c is not None else None,
            }
            for t, s, n, i, o, c in rows
        ],
        "total_input_tokens": int(sum(r[3] or 0 for r in rows)),
        "total_output_tokens": int(sum(r[4] or 0 for r in rows)),
    }
