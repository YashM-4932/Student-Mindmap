import atexit
import json
import os
import shutil
import tempfile
from pathlib import Path

# Hermetic tests: environment variables outrank .env, so the developer's real AI keys are never
# read and no test can reach a real AI API. Must run before any app module is imported.
# AI tuning variables in the developer's shell (CLAUDE_EFFORT=high, GROQ_MAX_TOKENS ...) would
# change the settings the tests assert on, so they are cleared too.
for _name in list(os.environ):
    if _name.upper().startswith(("CLAUDE_", "ANTHROPIC_", "GROQ_", "GEMINI_", "OPENAI_COMPAT_", "LLM_")):
        del os.environ[_name]
os.environ.update({"LLM_PROVIDER": "anthropic", "GROQ_API_KEY": "", "ANTHROPIC_API_KEY": "", "API_AUTH_TOKEN": "",
                   "GEMINI_API_KEY": "", "OPENAI_COMPAT_API_KEY": "", "OPENAI_COMPAT_BASE_URL": ""})

# Point the app's default database and storage at a throw-away folder. app.db builds its engine
# at import time from DATABASE_URL, so without this the test run opens (and on a fresh checkout
# creates) backend/student_mindmap.db, and any test missing a dependency override would write
# into the developer's real data. Per-test fixtures below still use their own tmp_path copies.
_TEST_ROOT = Path(tempfile.mkdtemp(prefix="student_mindmap_tests_"))
os.environ["DATABASE_URL"] = f"sqlite:///{(_TEST_ROOT / 'default.db').as_posix()}"
os.environ["STORAGE_DIR"] = str(_TEST_ROOT / "storage")
atexit.register(shutil.rmtree, _TEST_ROOT, ignore_errors=True)

import pytest  # noqa: E402
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import sessionmaker

import app.models  # noqa: F401  (register tables)
from app.ai.claude import get_claude
from app.db import Base, get_db, make_engine
from app.main import app as fastapi_app
from app.schemas import Assessment
from app.storage import LocalStorage, get_storage

SAMPLE_DIR = Path(__file__).resolve().parents[2] / "sample_data"


# CI also runs the suite against PostgreSQL: set TEST_DATABASE_URL (e.g.
# postgresql+psycopg://user:pass@localhost:5432/mindmap_test) to a database the tests may wipe.
# Unset, every test gets its own throw-away SQLite file.
TEST_DATABASE_URL = os.environ.get("TEST_DATABASE_URL", "").strip()


def reset_schema(eng) -> None:
    """Empty the shared test database: drop every app table (and Alembic's marker), recreate none."""
    Base.metadata.drop_all(eng)
    with eng.begin() as conn:
        conn.execute(text("DROP TABLE IF EXISTS alembic_version"))


@pytest.fixture
def engine(tmp_path):
    if TEST_DATABASE_URL:
        eng = make_engine(TEST_DATABASE_URL)
        reset_schema(eng)  # tests share one database, so start each from an empty schema
    else:
        eng = make_engine(f"sqlite:///{(tmp_path / 'test.db').as_posix()}")
    Base.metadata.create_all(eng)
    yield eng
    eng.dispose()


@pytest.fixture
def db(engine):
    session = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)()
    yield session
    session.rollback()
    session.close()


@pytest.fixture
def storage(tmp_path):
    return LocalStorage(tmp_path / "storage")


@pytest.fixture
def client(engine, storage):
    """API client on a throw-away database and storage folder."""
    Session = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)

    def _db():
        s = Session()
        try:
            yield s
        finally:
            s.close()

    fastapi_app.dependency_overrides[get_db] = _db
    fastapi_app.dependency_overrides[get_storage] = lambda: storage
    fastapi_app.dependency_overrides[get_claude] = lambda: None  # tests never call the real API
    with TestClient(fastapi_app) as c:
        yield c
    fastapi_app.dependency_overrides.clear()


@pytest.fixture
def load_sample():
    def _load(name: str) -> Assessment:
        return Assessment.model_validate(json.loads((SAMPLE_DIR / name).read_text(encoding="utf-8")))

    return _load
