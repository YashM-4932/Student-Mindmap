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
    cfg.set_main_option("sqlalchemy.url", url)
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
