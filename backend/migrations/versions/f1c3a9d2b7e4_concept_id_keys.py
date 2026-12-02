"""concept id keys: re-key memory from name paths to canonical concept id paths

Revision ID: f1c3a9d2b7e4
Revises: d4a8c2e6f1b3
Create Date: 2026-12-02 18:30:00

Data only, no schema change. skill_states.skill_key, insight_cards.scope and the keys of
session_digests.skill_deltas held name paths ("Mathematics/Integral Calculus/Integration");
they become id paths ("Mathematics/integral-calculus/integration") via app.data.concepts, so
aliases and renamed topics share one history. Rows that now map to the same concept (e.g. an
alias and its canonical name) are merged by adding their counts. For exact numbers, replay
memory afterwards: ``python -m scripts.rebuild_memory``.
"""
import json
from collections import defaultdict
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

from app.data.concepts import key_for_path, label_for_key

revision: str = 'f1c3a9d2b7e4'
down_revision: Union[str, Sequence[str], None] = 'd4a8c2e6f1b3'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _json(v):
    return json.loads(v) if isinstance(v, str) else (v or {})


def _rekey(mapper) -> None:
    conn = op.get_bind()

    # skill_states ------------------------------------------------------------------------
    rows = conn.execute(sa.text(
        "SELECT id, student_id, skill_key, attempts, correct, conceptual_errors, computational_errors, "
        "avg_time_ratio, last_attempt_at FROM skill_states ORDER BY id")).mappings().all()
    groups = defaultdict(list)
    for r in rows:
        groups[(r["student_id"], mapper(r["skill_key"]))].append(r)
    for (_, key), rs in groups.items():
        keep = rs[0]
        if len(rs) == 1:
            if keep["skill_key"] != key:
                conn.execute(sa.text("UPDATE skill_states SET skill_key = :k WHERE id = :id"), {"k": key, "id": keep["id"]})
            continue
        n = sum(r["attempts"] for r in rs)
        c = sum(r["correct"] for r in rs)
        timed = [r for r in rs if r["avg_time_ratio"] is not None and r["attempts"]]
        ratio = (round(sum(r["avg_time_ratio"] * r["attempts"] for r in timed) / sum(r["attempts"] for r in timed), 3)
                 if timed else None)
        last = max((r["last_attempt_at"] for r in rs if r["last_attempt_at"] is not None), default=None)
        conn.execute(sa.text("DELETE FROM skill_states WHERE id IN :ids").bindparams(sa.bindparam("ids", expanding=True)),
                     {"ids": [r["id"] for r in rs[1:]]})
        conn.execute(sa.text(
            "UPDATE skill_states SET skill_key = :k, attempts = :n, correct = :c, conceptual_errors = :ce, "
            "computational_errors = :pe, avg_time_ratio = :ratio, last_attempt_at = :last, mastery = :mastery, "
            "confidence = :conf, trend = NULL WHERE id = :id"),
            {"k": key, "n": n, "c": c, "ce": sum(r["conceptual_errors"] for r in rs),
             "pe": sum(r["computational_errors"] for r in rs), "ratio": ratio, "last": last,
             "mastery": round((c + 1) / (n + 2), 4), "conf": round(n / (n + 5), 3), "id": keep["id"]})

    # insight_cards -----------------------------------------------------------------------
    cards = conn.execute(sa.text(
        "SELECT id, student_id, pattern_id, scope, frequency FROM insight_cards ORDER BY id")).mappings().all()
    groups = defaultdict(list)
    for r in cards:
        groups[(r["student_id"], r["pattern_id"], mapper(r["scope"]))].append(r)
    for (_, _, scope), rs in groups.items():
        keep = rs[0]
        if len(rs) > 1:
            conn.execute(sa.text("DELETE FROM insight_cards WHERE id IN :ids").bindparams(
                sa.bindparam("ids", expanding=True)), {"ids": [r["id"] for r in rs[1:]]})
            conn.execute(sa.text("UPDATE insight_cards SET frequency = :f WHERE id = :id"),
                         {"f": sum(r["frequency"] for r in rs), "id": keep["id"]})
        if keep["scope"] != scope:
            conn.execute(sa.text("UPDATE insight_cards SET scope = :s WHERE id = :id"), {"s": scope, "id": keep["id"]})

    # session_digests.skill_deltas --------------------------------------------------------
    digests = sa.table("session_digests", sa.column("id", sa.Integer),
                       sa.column("skill_deltas", sa.JSON().with_variant(sa.dialects.postgresql.JSONB(), "postgresql")))
    for d_id, deltas in conn.execute(sa.select(digests.c.id, digests.c.skill_deltas)).all():
        deltas = _json(deltas)
        out = {}
        for k, v in deltas.items():
            nk = mapper(k)
            if nk in out:  # two names for one concept in the same sitting
                v = {**out[nk], "attempts": out[nk].get("attempts", 0) + v.get("attempts", 0),
                     "correct": out[nk].get("correct", 0) + v.get("correct", 0)}
            out[nk] = v
        if out != deltas:
            conn.execute(digests.update().where(digests.c.id == d_id).values(skill_deltas=out))


def upgrade() -> None:
    _rekey(key_for_path)


def downgrade() -> None:
    _rekey(lambda k: k if k == "global" else label_for_key(k))
