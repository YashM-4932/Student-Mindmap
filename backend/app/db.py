"""Database engine and session factory.

Works with SQLite (local dev) and PostgreSQL (production) — only DATABASE_URL changes.

PostgreSQL runs behind Supabase's transaction pooler (PgBouncer-style, port 6543) on Vercel
serverless functions, so the engine:
  * keeps no client-side pool (NullPool): each session opens a connection and closes it when it
    is done. A frozen or recycled function instance can't hold idle connections, and the pooler
    does the pooling;
  * turns off Psycopg 3 server-side prepared statements (prepare_threshold=None): a transaction
    pooler hands each transaction to any backend connection, so a statement prepared on one is
    missing (or already exists) on the next;
  * gives up connecting after a few seconds instead of hanging the function until it times out.
"""

from typing import Iterator

from sqlalchemy import MetaData, create_engine, event
from sqlalchemy.engine import Engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker
from sqlalchemy.pool import NullPool

from app.core.config import get_settings, normalize_database_url

# Deterministic constraint names so Alembic migrations work on SQLite (batch mode) and Postgres.
NAMING_CONVENTION = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


class Base(DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING_CONVENTION)


POSTGRES_CONNECT_TIMEOUT_SECONDS = 10
SQLITE_BUSY_TIMEOUT_SECONDS = 30


def make_engine(url: str) -> Engine:
    url = normalize_database_url(url)
    is_sqlite = url.startswith("sqlite")
    if url.startswith("postgresql"):
        engine = create_engine(
            url,
            poolclass=NullPool,
            connect_args={"prepare_threshold": None, "connect_timeout": POSTGRES_CONNECT_TIMEOUT_SECONDS},
        )
    else:
        engine = create_engine(
            url,
            # timeout: wait up to this long for another writer instead of failing at once
            # with "database is locked".
            connect_args={"check_same_thread": False, "timeout": SQLITE_BUSY_TIMEOUT_SECONDS} if is_sqlite else {},
            pool_pre_ping=not is_sqlite,
        )
    if is_sqlite:
        on_disk = ":memory:" not in url and url.rstrip("/") not in ("sqlite:", "sqlite://")

        @event.listens_for(engine, "connect")
        def _sqlite_pragmas(dbapi_conn, _record):  # pragma: no cover - trivial
            cur = dbapi_conn.cursor()
            # SQLite ignores foreign keys unless asked; keep behaviour close to Postgres.
            cur.execute("PRAGMA foreign_keys=ON")
            cur.execute(f"PRAGMA busy_timeout={SQLITE_BUSY_TIMEOUT_SECONDS * 1000}")
            if on_disk:
                # WAL: readers never block the writer and the writer never blocks readers, so a
                # long background job (reading paper pages) can't lock everyone else out.
                cur.execute("PRAGMA journal_mode=WAL")
                cur.execute("PRAGMA synchronous=NORMAL")
            cur.close()

    return engine


engine = make_engine(get_settings().database_url)
SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)


def get_db() -> Iterator[Session]:
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
