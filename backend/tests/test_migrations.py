"""The Alembic migrations must build exactly the schema the models describe."""

from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, inspect

from app.db import Base, make_engine
from tests.conftest import TEST_DATABASE_URL, reset_schema

BACKEND = Path(__file__).resolve().parents[1]


def _tables(url: str) -> set:
    eng = create_engine(url)
    try:
        return set(inspect(eng).get_table_names())
    finally:
        eng.dispose()  # close the pooled SQLite connection (avoids ResourceWarning)


def _cfg(url: str) -> Config:
    cfg = Config(str(BACKEND / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND / "migrations"))
    cfg.set_main_option("sqlalchemy.url", url.replace("%", "%%"))  # ConfigParser: % must be doubled
    return cfg


@pytest.mark.parametrize("backend", ["sqlite", "postgresql"])
def test_upgrade_matches_models_and_downgrades(tmp_path, backend):
    if backend == "sqlite":
        url = f"sqlite:///{(tmp_path / 'mig.db').as_posix()}"
    elif not TEST_DATABASE_URL:
        pytest.skip("set TEST_DATABASE_URL to check migrations on PostgreSQL")
    else:
        url = TEST_DATABASE_URL
        eng = make_engine(url)
        try:
            reset_schema(eng)
        finally:
            eng.dispose()
    cfg = _cfg(url)

    command.upgrade(cfg, "head")
    tables = _tables(url) - {"alembic_version"}
    assert tables == set(Base.metadata.tables)
    command.check(cfg)  # raises if models have drifted from migrations

    command.downgrade(cfg, "base")
    assert _tables(url) == {"alembic_version"}


def test_concept_id_migration_rekeys_and_merges_memory(tmp_path):
    from sqlalchemy import text

    url = f"sqlite:///{(tmp_path / 'mig.db').as_posix()}"
    cfg = _cfg(url)
    command.upgrade(cfg, "d4a8c2e6f1b3")
    eng = create_engine(url)
    now = "2026-01-01 00:00:00"
    ibp = "Mathematics/Integral Calculus/Integration/Integration by Parts"
    with eng.begin() as c:
        c.execute(text("INSERT INTO students (id, display_name, profile, consent_ai_processing, created_at, updated_at) "
                       "VALUES ('S1', 'S1', '{}', 0, :t, :t)"), {"t": now})
        for key, level, n, k in [(ibp, "subtopic", 3, 2), ("Mathematics/Integral Calculus/Integration/IBP", "subtopic", 1, 0),
                                 ("Physics/Astrophysics/Stellar Evolution", "topic", 2, 1), ("Mathematics", "subject", 4, 2)]:
            c.execute(text("INSERT INTO skill_states (student_id, skill_key, level, attempts, correct, conceptual_errors, "
                           "computational_errors, mastery, avg_time_ratio, confidence, created_at, updated_at) "
                           "VALUES ('S1', :k, :lv, :n, :c, 0, 0, 0.5, 1.0, 0.1, :t, :t)"),
                      {"k": key, "lv": level, "n": n, "c": k, "t": now})
        c.execute(text("INSERT INTO insight_cards (student_id, pattern_id, scope, status, frequency, confidence, severity, "
                       "summary, evidence_refs, created_at, updated_at) VALUES ('S1', 'conceptual_gap', "
                       "'Mathematics/Integral Calculus/Integration', 'open', 2, 0.6, 0.5, 's', '[]', :t, :t)"), {"t": now})
    command.upgrade(cfg, "head")
    with eng.connect() as c:
        rows = {r[0]: (r[1], r[2], r[3]) for r in c.execute(text("SELECT skill_key, attempts, correct, mastery FROM skill_states"))}
        scope = c.execute(text("SELECT scope FROM insight_cards")).scalar()
    assert rows["Mathematics/integral-calculus/integration/integration-by-parts"] == (4, 2, 0.5)  # alias merged
    assert "Physics/x:astrophysics/x:stellar-evolution" in rows and "Mathematics" in rows and len(rows) == 3
    assert scope == "Mathematics/integral-calculus/integration"

    command.downgrade(cfg, "d4a8c2e6f1b3")
    with eng.connect() as c:
        keys = {r[0] for r in c.execute(text("SELECT skill_key FROM skill_states"))}
    assert ibp in keys and "Physics/Astrophysics/Stellar evolution" in keys
    eng.dispose()
