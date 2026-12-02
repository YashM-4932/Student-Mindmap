"""AI on/off switch and the status pill's endpoint (GET/PUT /api/ai)."""

import pytest

from app import models as m
from app.ai import claude as claude_mod
from app.ai.claude import ai_switch_on, get_claude, set_ai_switch


@pytest.fixture(autouse=True)
def _switch_back_on():
    yield
    set_ai_switch(True)  # the switch is process-wide; never leak "off" into other tests


def test_default_is_on(client):
    body = client.get("/api/ai").json()
    assert body["enabled"] is True
    assert client.get("/api/health").json()["ai_enabled"] is True


def test_turning_off_makes_get_claude_return_none(client, monkeypatch):
    sentinel = object()
    monkeypatch.setattr(claude_mod, "build_llm", lambda settings: sentinel)
    monkeypatch.setattr(claude_mod, "_llm_cache", None)
    monkeypatch.setattr(claude_mod, "credentials_available", lambda settings: True)
    assert get_claude() is sentinel

    r = client.put("/api/ai", json={"enabled": False})
    assert r.status_code == 200
    assert r.json()["enabled"] is False and r.json()["state"] == "off"
    assert ai_switch_on() is False
    assert get_claude() is None  # every AI step now takes its fallback

    r = client.put("/api/ai", json={"enabled": True})
    assert r.json()["enabled"] is True
    assert get_claude() is sentinel


def test_state_follows_last_ledger_row(client, db, monkeypatch):
    monkeypatch.setattr("app.api.health.credentials_available", lambda settings: True)
    assert client.get("/api/ai").json()["state"] == "ok"  # nothing called yet

    db.add(m.TokenUsage(task="vision", model="x", status="error", detail="groq 429 (daily quota spent)"))
    db.commit()
    body = client.get("/api/ai").json()
    assert body["state"] == "down"
    assert body["last_call"]["status"] == "error" and "quota" in body["last_call"]["detail"]

    # A reply that came back but was cut short still means the API is reachable.
    db.add(m.TokenUsage(task="feedback", model="x", status="truncated"))
    db.commit()
    assert client.get("/api/ai").json()["state"] == "ok"


def test_not_configured_without_credentials(client):
    # conftest clears every AI key, so the real check reports no credentials
    assert client.get("/api/ai").json()["state"] == "not_configured"


def test_bad_body_is_rejected(client):
    assert client.put("/api/ai", json={}).status_code == 422
    assert ai_switch_on() is True


# ------------------------------------------------------------------ replacing the API key from the app
from app.api import health as health_mod  # noqa: E402
from app.core.config import get_settings  # noqa: E402

NEW_KEY = "gsk_test_" + "a1b2c3d4e5f6g7h8" + "WXYZ"


@pytest.fixture
def env_file(tmp_path, monkeypatch):
    path = tmp_path / ".env"
    path.write_text("# secrets\nLLM_PROVIDER=groq\nGROQ_API_KEY=old_key_value_123456\nGROQ_MODEL=m\n", encoding="utf-8")
    monkeypatch.setattr(health_mod, "env_file_for", lambda name: path)
    monkeypatch.setenv("LLM_PROVIDER", "groq")
    monkeypatch.setenv("GROQ_API_KEY", "")
    get_settings.cache_clear()
    yield path
    get_settings.cache_clear()
    monkeypatch.setattr(health_mod, "_key_changed_at", None)


def test_good_key_is_saved_and_never_returned(client, env_file, monkeypatch):
    seen = {}
    monkeypatch.setattr(health_mod, "check_key", lambda p, k, s: (seen.setdefault("key", k) and True, "key works"))
    r = client.put("/api/ai/key", json={"api_key": f"  {NEW_KEY}  "})
    assert r.status_code == 200, r.text
    assert NEW_KEY not in r.text  # the key itself never comes back
    body = r.json()
    assert body["key_hint"] == "…WXYZ" and body["message"] == "Key saved and working"
    assert seen["key"] == NEW_KEY
    text = env_file.read_text(encoding="utf-8")
    assert f"GROQ_API_KEY={NEW_KEY}\n" in text and "old_key_value" not in text
    assert "# secrets" in text and "GROQ_MODEL=m" in text  # other lines kept
    assert get_settings().groq_api_key == NEW_KEY  # live settings reloaded
    assert NEW_KEY not in client.get("/api/ai").text


def test_rejected_key_is_not_saved(client, env_file, monkeypatch):
    monkeypatch.setattr(health_mod, "check_key", lambda p, k, s: (False, "groq rejected this key"))
    r = client.put("/api/ai/key", json={"api_key": NEW_KEY})
    assert r.status_code == 400 and "rejected" in r.json()["detail"]
    assert NEW_KEY not in r.text
    assert "old_key_value_123456" in env_file.read_text(encoding="utf-8")


def test_malformed_key_is_refused_before_any_call(client, env_file, monkeypatch):
    monkeypatch.setattr(health_mod, "check_key", lambda *a: pytest.fail("must not call the provider"))
    assert client.put("/api/ai/key", json={"api_key": "short"}).status_code == 422
    assert client.put("/api/ai/key", json={"api_key": "has spaces inside the key value"}).status_code == 422


def test_key_change_only_from_this_computer(client, env_file, monkeypatch):
    monkeypatch.setattr(health_mod, "_LOCAL_HOSTS", {"127.0.0.1"})  # the test client's host no longer counts
    monkeypatch.setattr(health_mod, "check_key", lambda *a: pytest.fail("must not call the provider"))
    assert client.put("/api/ai/key", json={"api_key": NEW_KEY}).status_code == 403


def test_old_errors_do_not_mark_a_new_key_down(client, db, env_file, monkeypatch):
    db.add(m.TokenUsage(task="vision", model="x", status="error", detail="groq 429 (daily quota spent)"))
    db.commit()
    monkeypatch.setattr(health_mod, "check_key", lambda *a: (True, "key works"))
    assert client.get("/api/ai").json()["state"] in ("down", "not_configured")
    assert client.put("/api/ai/key", json={"api_key": NEW_KEY}).json()["state"] == "ok"


def test_write_env_value_appends_when_missing(tmp_path):
    path = tmp_path / ".env"
    path.write_text("A=1", encoding="utf-8")
    health_mod.write_env_value(path, "GROQ_API_KEY", "k" * 24)
    assert path.read_text(encoding="utf-8") == "A=1\n" + "GROQ_API_KEY=" + "k" * 24 + "\n"
