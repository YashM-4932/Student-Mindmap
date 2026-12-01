"""Process-level settings: API docs exposure and the shared AI client's lifecycle."""

import json
import os
import subprocess
import sys
from pathlib import Path

import httpx
import pytest

from app.ai import claude as gateway
from app.ai.openai_compat import OpenAICompatibleLLM
from app.core.config import Settings

BACKEND = Path(__file__).resolve().parents[1]

_PROBE = """
import json
from fastapi.testclient import TestClient
from app.main import app
with TestClient(app) as c:
    out = {}
    for path in ("/docs", "/redoc", "/openapi.json"):
        r = c.get(path)
        out[path] = {"status": r.status_code, "api": any(m in r.text.lower() for m in ("swagger", "redoc.standalone", '"openapi"'))}
print(json.dumps(out))
"""


def _probe(**env) -> dict:
    """Import the app in a fresh interpreter (settings are read once at import)."""
    full = {k: v for k, v in os.environ.items() if k not in ("ENVIRONMENT", "API_DOCS")}
    full.update({"API_AUTH_TOKEN": "", "ANTHROPIC_API_KEY": "", "GROQ_API_KEY": "", **env})
    r = subprocess.run([sys.executable, "-c", _PROBE], cwd=BACKEND, env=full, capture_output=True, text=True,
                       timeout=120)
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout.strip().splitlines()[-1])


def test_docs_are_on_in_development():
    out = _probe(ENVIRONMENT="development")
    assert all(v["status"] == 200 and v["api"] for v in out.values()), out


@pytest.mark.parametrize("env", [{"ENVIRONMENT": "production"}, {"ENVIRONMENT": "development", "API_DOCS": "false"}])
def test_docs_are_off_in_production(env):
    out = _probe(**env)
    # Nothing describes the API; the paths fall through to 404 or the frontend's index.html.
    assert not any(v["api"] for v in out.values()), out


def test_production_can_opt_back_in():
    out = _probe(ENVIRONMENT="production", API_DOCS="true")
    assert out["/openapi.json"]["api"], out


def test_settings_flags():
    assert Settings(environment="development").api_docs_enabled
    assert not Settings(environment="Production").api_docs_enabled
    assert Settings(environment="production", api_docs=True).api_docs_enabled


@pytest.fixture
def groq_settings(monkeypatch):
    settings = Settings(llm_provider="groq", groq_api_key="k", groq_model="qwen/x")
    monkeypatch.setattr("app.core.config.get_settings", lambda: settings)
    gateway.close_llm()
    yield settings
    gateway.close_llm()


def test_ai_client_is_shared_and_closed_on_shutdown(groq_settings):
    first = gateway.get_claude()
    assert isinstance(first, OpenAICompatibleLLM)
    assert gateway.get_claude() is first  # one client per process, not one per request
    assert not first._client.is_closed
    gateway.close_llm()
    assert first._client.is_closed
    second = gateway.get_claude()
    assert second is not first and not second._client.is_closed


def test_changed_ai_settings_replace_and_close_the_old_client(groq_settings, monkeypatch):
    first = gateway.get_claude()
    monkeypatch.setattr("app.core.config.get_settings",
                        lambda: Settings(llm_provider="groq", groq_api_key="k", groq_model="qwen/y"))
    second = gateway.get_claude()
    assert second.model == "qwen/y" and first._client.is_closed


def test_app_lifespan_closes_the_client(groq_settings):
    from fastapi.testclient import TestClient

    from app.main import app

    with TestClient(app):
        llm = gateway.get_claude()
    assert llm._client.is_closed


def test_injected_http_client_is_not_closed():
    client = httpx.Client(base_url="https://api.test/v1")
    OpenAICompatibleLLM(api_key="k", model="m", base_url="https://api.test/v1", client=client).close()
    assert not client.is_closed
    client.close()
