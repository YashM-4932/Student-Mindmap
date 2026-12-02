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
