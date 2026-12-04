"""Google Gemini through the OpenAI-compatible provider, runtime provider switching, and the AI
settings API. Mock transports only: no network."""

import json

import httpx
import pytest

from app.ai import claude as claude_mod
from app.ai.claude import ClaudeUnavailable, build_llm, get_claude, set_ai_switch
from app.ai.openai_compat import GEMINI_DAILY_MESSAGE, MAX_RETRIES, OpenAICompatibleLLM
from app.api import health as health_mod
from app.core.config import Settings, get_settings
from app.services.vision import VisionOutput
from tests.fakes import vision_answer

TEXT = [{"type": "text", "text": "x"}]
BASE = "https://generativelanguage.googleapis.com/v1beta/openai"


def make(handler, sleep=lambda s: None, provider="gemini", effort="low"):
    client = httpx.Client(base_url=BASE, transport=httpx.MockTransport(handler))
    return OpenAICompatibleLLM(api_key="k", model="gemini-3.5-flash-lite", base_url=BASE, client=client,
                               sleep=sleep, provider=provider, reasoning_effort=effort, max_tokens=8192)


def ok(content, finish="stop"):
    return httpx.Response(200, json={
        "model": "gemini-3.5-flash-lite",
        "choices": [{"message": {"content": content, "extra_content": {"google": {}}}, "finish_reason": finish}],
        "usage": {"prompt_tokens": 700, "completion_tokens": 90}})


def gemini_429(quota_id, delay="7s"):
    return httpx.Response(429, json=[{"error": {
        "code": 429, "status": "RESOURCE_EXHAUSTED",
        "message": "You exceeded your current quota, please check your plan and billing details.",
        "details": [
            {"@type": "type.googleapis.com/google.rpc.QuotaFailure",
             "violations": [{"quotaMetric": "generativelanguage.googleapis.com/generate_content_free_tier_requests",
                             "quotaId": quota_id}]},
            {"@type": "type.googleapis.com/google.rpc.RetryInfo", "retryDelay": delay}]}}])


# ------------------------------------------------------------------ request body

def test_gemini_request_body():
    seen = {}

    def handler(req):
        seen.update(url=str(req.url), auth=req.headers["authorization"], body=json.loads(req.content))
        return ok(json.dumps(vision_answer()))

    content = [{"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": "QUJD"}},
               {"type": "text", "text": "Question Q1"}]
    res = make(handler).structured(system="sys", content=content, output_model=VisionOutput, max_tokens=6000)
    body = seen["body"]
    assert seen["url"] == f"{BASE}/chat/completions" and seen["auth"] == "Bearer k"
    assert body["model"] == "gemini-3.5-flash-lite"
    assert body["reasoning_effort"] == "low"
    assert body["response_format"] == {"type": "json_object"}
    assert body["max_tokens"] == 6000
    user = body["messages"][1]["content"]
    assert user[0] == {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64,QUJD"}}
    assert user[1] == {"type": "text", "text": "Question Q1"}
    assert (res.usage.input_tokens, res.usage.output_tokens) == (700, 90)


def test_reasoning_effort_only_for_gemini():
    seen = {}

    def handler(req):
        seen["body"] = json.loads(req.content)
        return ok(json.dumps(vision_answer()))

    make(handler, provider="groq", effort="low").structured(system="s", content=TEXT, output_model=VisionOutput)
    assert "reasoning_effort" not in seen["body"]
    make(handler, effort=None).structured(system="s", content=TEXT, output_model=VisionOutput)
    assert "reasoning_effort" not in seen["body"]


# ------------------------------------------------------------------ rate limits and quota

def test_daily_quota_is_fatal_and_not_retried():
    calls = {"n": 0}

    def handler(req):
        calls["n"] += 1
        return gemini_429("GenerateRequestsPerDayPerProjectPerModel-FreeTier")

    with pytest.raises(ClaudeUnavailable) as exc:
        make(handler, sleep=lambda s: pytest.fail("must not wait")).structured(
            system="s", content=TEXT, output_model=VisionOutput)
    assert calls["n"] == 1
    assert exc.value.fatal is True and GEMINI_DAILY_MESSAGE in exc.value.reason


def test_per_minute_limit_is_retried_with_retry_delay():
    calls, waits = {"n": 0}, []

    def handler(req):
        calls["n"] += 1
        if calls["n"] < 3:
            return gemini_429("GenerateRequestsPerMinutePerProjectPerModel-FreeTier", delay="7s")
        return ok(json.dumps(vision_answer()))

    res = make(handler, sleep=waits.append).structured(system="s", content=TEXT, output_model=VisionOutput)
    assert res.output.approach_used == "integration_by_parts"
    assert calls["n"] == 3 and waits == [7.5, 7.5]


def test_per_minute_limit_gives_up_after_max_retries():
    calls = {"n": 0}

    def handler(req):
        calls["n"] += 1
        return gemini_429("GenerateRequestsPerMinutePerProjectPerModel-FreeTier")

    with pytest.raises(ClaudeUnavailable) as exc:
        make(handler).structured(system="s", content=TEXT, output_model=VisionOutput)
    assert calls["n"] == MAX_RETRIES + 1 and exc.value.fatal is False


def test_groq_output_cap_is_not_applied_to_gemini():
    """A 429 that looks like Groq's OTPM message must not shrink Gemini's reply limit."""
    calls = {"n": 0}

    def handler(req):
        calls["n"] += 1
        if calls["n"] == 1:
            return httpx.Response(429, json={"error": {"message": "Request too large: output tokens per minute (OTPM): Limit 1000"}})
        return ok(json.dumps(vision_answer()))

    llm = make(handler)
    llm.structured(system="s", content=TEXT, output_model=VisionOutput, max_tokens=6000)
    assert llm.output_cap is None


# ------------------------------------------------------------------ truncation, same as Groq

@pytest.mark.parametrize("provider", ["gemini", "groq"])
def test_truncation_handled_the_same(provider):
    cut = '{"questions":[{"n":1},{"n":2'

    def handler(req):
        return ok(cut, finish="length")

    with pytest.raises(ClaudeUnavailable) as exc:
        make(handler, provider=provider).structured(system="s", content=TEXT, output_model=VisionOutput)
    assert exc.value.status == "truncated" and exc.value.partial == cut and exc.value.usage.output_tokens == 90


@pytest.mark.parametrize("provider", ["gemini", "groq"])
def test_json_validate_failure_retried_without_json_mode(provider):
    bodies = []

    def handler(req):
        bodies.append(json.loads(req.content))
        if len(bodies) == 1:
            return httpx.Response(400, json={"error": {"code": "json_validate_failed", "failed_generation": "{"}})
        return ok(json.dumps(vision_answer()))

    make(handler, provider=provider).structured(system="s", content=TEXT, output_model=VisionOutput)
    assert "response_format" in bodies[0] and "response_format" not in bodies[1]


# ------------------------------------------------------------------ runtime switching

def _settings(**kw):
    base = dict(_env_file=None, claude_enabled=True, groq_api_key="g" * 24, gemini_api_key="m" * 24)
    base.update(kw)
    return Settings(**base)


def test_build_llm_picks_the_configured_provider():
    gem = build_llm(_settings(llm_provider="gemini", gemini_model="gemini-3.8-flash"))
    assert isinstance(gem, OpenAICompatibleLLM) and gem.provider == "gemini"
    assert gem.model == "gemini-3.8-flash" and gem.reasoning_effort == "low" and gem.max_tokens == 8192
    groq = build_llm(_settings(llm_provider="groq"))
    assert groq.provider == "groq" and groq.model == "qwen/qwen3.8-27b" and groq.reasoning_effort is None
    assert build_llm(_settings(llm_provider="openai_compat", openai_compat_api_key="x" * 24)) is None  # no base URL
    other = build_llm(_settings(llm_provider="openai_compat", openai_compat_api_key="x" * 24,
                                openai_compat_base_url="https://llm.test/v1", openai_compat_model="m1"))
    assert other.provider == "openai_compat" and other.model == "m1"
    for llm in (gem, groq, other):
        llm.close()


def test_get_claude_rebuilds_when_settings_change(monkeypatch):
    current = {"s": _settings(llm_provider="gemini")}
    monkeypatch.setattr("app.core.config.get_settings", lambda: current["s"])
    monkeypatch.setattr(claude_mod, "_llm_cache", None)
    set_ai_switch(True)
    a = get_claude()
    assert a.provider == "gemini" and get_claude() is a  # cached while nothing changes
    current["s"] = _settings(llm_provider="gemini", gemini_model="gemma-4-31b-it")
    b = get_claude()
    assert b is not a and b.model == "gemma-4-31b-it"
    current["s"] = _settings(llm_provider="groq")
    c = get_claude()
    assert c.provider == "groq"
    claude_mod.close_llm()


# ------------------------------------------------------------------ settings API

GEM_KEY = "AQ.test_" + "q1w2e3r4t5y6u7i8" + "GEMK"


@pytest.fixture
def env_file(tmp_path, monkeypatch):
    path = tmp_path / ".env"
    path.write_text("# secrets\nLLM_PROVIDER=groq\nGROQ_API_KEY=old_groq_value_123456\n", encoding="utf-8")
    monkeypatch.setattr(health_mod, "env_file_for", lambda name: path)
    for name, value in {"LLM_PROVIDER": "groq", "GROQ_API_KEY": "old_groq_value_123456", "GEMINI_API_KEY": "",
                        "GEMINI_MODEL": "gemini-3.5-flash-lite", "GROQ_MODEL": "qwen/qwen3.8-27b",
                        "OPENAI_COMPAT_BASE_URL": "", "OPENAI_COMPAT_MODEL": ""}.items():
        monkeypatch.setenv(name, value)
    get_settings.cache_clear()
    yield path
    get_settings.cache_clear()
    monkeypatch.setattr(health_mod, "_key_changed_at", None)


def test_status_lists_providers_without_keys(client, env_file):
    body = client.get("/api/ai").json()
    assert body["provider"] == "groq"
    assert body["providers"]["groq"] == {"label": "Groq", "has_key": True, "model": "qwen/qwen3.8-27b"}
    assert body["providers"]["gemini"]["has_key"] is False
    assert set(body["providers"]) == {"gemini", "groq", "anthropic", "openai_compat"}
    assert "old_groq_value" not in json.dumps(body)


def test_key_saved_per_provider_and_never_returned(client, env_file, monkeypatch):
    checked = []
    monkeypatch.setattr(health_mod, "check_key", lambda p, k, s: (checked.append(p) or True, "key works"))
    r = client.put("/api/ai/key", json={"api_key": GEM_KEY, "provider": "gemini"})
    assert r.status_code == 200, r.text
    assert GEM_KEY not in r.text and checked == ["gemini"]
    body = r.json()
    assert body["providers"]["gemini"]["has_key"] is True and body["providers"]["groq"]["has_key"] is True
    text = env_file.read_text(encoding="utf-8")
    assert f"GEMINI_API_KEY={GEM_KEY}\n" in text and "GROQ_API_KEY=old_groq_value_123456" in text
    assert body["provider"] == "groq"  # saving a key does not switch provider
    for path in ("/api/ai", "/api/health"):
        assert GEM_KEY not in client.get(path).text and "old_groq_value" not in client.get(path).text


def test_switch_provider_and_model_without_any_ai_call(client, env_file, monkeypatch):
    monkeypatch.setattr(health_mod, "check_key", lambda *a: pytest.fail("switching must not call the provider"))
    monkeypatch.setenv("GEMINI_API_KEY", GEM_KEY)
    r = client.put("/api/ai/provider", json={"provider": "gemini", "model": "gemini-3.8-flash"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["provider"] == "gemini" and body["model"] == "gemini-3.8-flash" and body["configured"] is True
    assert GEM_KEY not in r.text
    text = env_file.read_text(encoding="utf-8")
    assert "LLM_PROVIDER=gemini\n" in text and "GEMINI_MODEL=gemini-3.8-flash\n" in text
    health = client.get("/api/health").json()
    assert (health["ai_provider"], health["ai_model"]) == ("gemini", "gemini-3.8-flash")

    r = client.put("/api/ai/provider", json={"provider": "groq", "model": "qwen/qwen3.8-27b"})
    assert r.json()["provider"] == "groq"
    assert client.get("/api/health").json()["ai_provider"] == "groq"
    assert get_settings().gemini_api_key == GEM_KEY  # the other key is kept


@pytest.mark.parametrize("body", [
    {"provider": "gemini", "model": ""},
    {"provider": "gemini", "model": "   "},
    {"provider": "gemini", "model": "bad model name"},
    {"provider": "nope", "model": "m"},
    {"provider": "openai_compat", "model": "m"},  # needs a base URL
    {"provider": "openai_compat", "model": "m", "base_url": "ftp://x"},
])
def test_bad_provider_settings_refused(client, env_file, body):
    assert client.put("/api/ai/provider", json=body).status_code == 422
    assert "LLM_PROVIDER=groq" in env_file.read_text(encoding="utf-8")


def test_other_openai_compatible_provider(client, env_file):
    r = client.put("/api/ai/provider", json={"provider": "openai_compat", "model": "llama-x",
                                              "base_url": "https://llm.test/v1/"})
    assert r.status_code == 200, r.text
    assert r.json()["base_url"] == "https://llm.test/v1" and r.json()["configured"] is False  # no key yet


def test_provider_change_only_from_this_computer(client, env_file, monkeypatch):
    monkeypatch.setattr(health_mod, "_LOCAL_HOSTS", {"127.0.0.1"})
    assert client.put("/api/ai/provider", json={"provider": "gemini", "model": "m"}).status_code == 403


def test_connection_test_endpoint(client, env_file, monkeypatch):
    seen = []
    monkeypatch.setattr(health_mod, "check_key", lambda p, k, s: (seen.append((p, k)) or True, "key works"))
    r = client.post("/api/ai/test")
    assert r.status_code == 200 and r.json()["test_ok"] is True and seen == [("groq", "old_groq_value_123456")]
    assert "old_groq_value" not in r.text


def test_switching_provider_clears_old_errors_from_the_pill(client, db, env_file, monkeypatch):
    from app import models as m
    monkeypatch.setenv("GEMINI_API_KEY", GEM_KEY)
    db.add(m.TokenUsage(task="paper_key", model="qwen", status="error", detail="groq 429 (daily quota spent)"))
    db.commit()
    assert client.get("/api/ai").json()["state"] == "down"
    r = client.put("/api/ai/provider", json={"provider": "gemini", "model": "gemini-3.5-flash-lite"})
    assert r.json()["state"] == "ok"


def test_gemini_body_has_no_media_resolution():
    """Gemini's OpenAI-compatible endpoint answers 400 to any media-resolution field, so none is sent."""
    seen = {}

    def handler(req):
        seen["body"] = json.loads(req.content)
        return ok(json.dumps(vision_answer()))

    make(handler).structured(system="s", content=TEXT, output_model=VisionOutput)
    assert "extra_body" not in seen["body"] and "media_resolution" not in json.dumps(seen["body"])


def test_groq_reply_limit_defaults_to_5000(monkeypatch):
    monkeypatch.delenv("GROQ_MAX_TOKENS", raising=False)
    assert Settings(_env_file=None).groq_max_tokens == 5000
    seen = {}

    def handler(req):
        seen["body"] = json.loads(req.content)
        return ok(json.dumps(vision_answer()))

    client = httpx.Client(base_url="https://api.test/v1", transport=httpx.MockTransport(handler))
    groq = OpenAICompatibleLLM(api_key="k", model="q", base_url="https://api.test/v1", client=client,
                               provider="groq", max_tokens=Settings(_env_file=None).groq_max_tokens)
    groq.structured(system="s", content=TEXT, output_model=VisionOutput)
    assert seen["body"]["max_tokens"] == 5000 and groq.output_cap is None
