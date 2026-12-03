"""DATABASE_URL handling and the PostgreSQL engine settings for Supabase's transaction pooler."""

import os
import subprocess
import sys
from pathlib import Path

import pytest
from sqlalchemy import text
from sqlalchemy.pool import NullPool

from app.core.config import Settings, normalize_database_url
from app.db import make_engine
from tests.conftest import TEST_DATABASE_URL

BACKEND = Path(__file__).resolve().parents[1]
POOLER = "aws-0-ap-south-1.pooler.supabase.com:6543"


@pytest.mark.parametrize("given, expected", [
    (f"postgres://u.ref:pw@{POOLER}/postgres", f"postgresql+psycopg://u.ref:pw@{POOLER}/postgres"),
    (f"postgresql://u.ref:pw@{POOLER}/postgres", f"postgresql+psycopg://u.ref:pw@{POOLER}/postgres"),
    (f"postgresql+psycopg://u:pw@{POOLER}/postgres", f"postgresql+psycopg://u:pw@{POOLER}/postgres"),
    # percent-encoded password survives untouched
    (f"postgresql://u:p%40ss%25w0rd@{POOLER}/postgres", f"postgresql+psycopg://u:p%40ss%25w0rd@{POOLER}/postgres"),
    # params libpq rejects are dropped, real ones kept
    (f"postgres://u:pw@{POOLER}/postgres?sslmode=require&supa=base-pooler.x",
     f"postgresql+psycopg://u:pw@{POOLER}/postgres?sslmode=require"),
    (f"  postgresql://u:pw@{POOLER}/postgres?pgbouncer=true \n", f"postgresql+psycopg://u:pw@{POOLER}/postgres"),
    ("sqlite:///./x.db", "sqlite:///./x.db"),
    ("sqlite:////tmp/a%20b.db", "sqlite:////tmp/a%20b.db"),
])
def test_normalize_database_url(given, expected):
    assert normalize_database_url(given) == expected


def test_database_url_read_from_environment(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", f"postgres://u:pw@{POOLER}/postgres")
    assert Settings().database_url == f"postgresql+psycopg://u:pw@{POOLER}/postgres"


def test_postgres_engine_is_serverless_safe():
    eng = make_engine(f"postgresql://u:pw@{POOLER}/postgres")  # no connection is opened
    try:
        assert eng.dialect.driver == "psycopg"
        assert isinstance(eng.pool, NullPool)
    finally:
        eng.dispose()


def test_sqlite_engine_unchanged(tmp_path):
    eng = make_engine(f"sqlite:///{(tmp_path / 'x.db').as_posix()}")
    try:
        assert not isinstance(eng.pool, NullPool)
        with eng.connect() as c:
            assert c.execute(text("PRAGMA foreign_keys")).scalar() == 1
    finally:
        eng.dispose()


def test_alembic_reads_percent_encoded_password_from_database_url():
    """Offline mode renders SQL without connecting, so this needs no server (the initial revision:
    a later data migration reads rows, which offline mode cannot)."""
    env = {**os.environ, "DATABASE_URL": f"postgresql://u.ref:p%40ss%25w0rd@{POOLER}/postgres"}
    r = subprocess.run([sys.executable, "-m", "alembic", "upgrade", "c4f0e4ef0c7f", "--sql"],
                       cwd=BACKEND, env=env, capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stderr[-2000:]
    assert "CREATE TABLE students" in r.stdout


@pytest.mark.skipif(not TEST_DATABASE_URL, reason="set TEST_DATABASE_URL to check a live PostgreSQL connection")
def test_postgres_engine_runs_repeated_queries_without_prepared_statements():
    eng = make_engine(TEST_DATABASE_URL)
    try:
        with eng.connect() as c:
            for _ in range(10):  # more than psycopg's default prepare_threshold (5)
                assert c.execute(text("SELECT 1")).scalar() == 1
            assert c.connection.dbapi_connection.prepare_threshold is None
    finally:
        eng.dispose()
