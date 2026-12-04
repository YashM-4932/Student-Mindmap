"""The OpenAI-compatible (Groq) provider, exercised with a mock transport — no network."""

import json

import httpx
import pytest

from app.ai.claude import ClaudeUnavailable, build_llm, credentials_available
from app.ai.openai_compat import MAX_RETRIES, OpenAICompatibleLLM, convert_content, parse_json
from app.core.config import Settings
from app.services.vision import VisionOutput
from tests.fakes import vision_answer

TEXT = [{"type": "text", "text": "x"}]


def make(handler, sleep=lambda s: None):
    client = httpx.Client(base_url="https://api.test/v1", transport=httpx.MockTransport(handler))
    return OpenAICompatibleLLM(api_key="k", model="qwen/test", base_url="https://api.test/v1", client=client, sleep=sleep)


def ok(content, finish="stop"):
    return httpx.Response(200, json={
        "model": "qwen/test", "choices": [{"message": {"content": content}, "finish_reason": finish}],
        "usage": {"prompt_tokens": 900, "completion_tokens": 120}})


def test_request_shape_and_parsing():
    seen = {}

    def handler(req):
        seen.update(url=str(req.url), auth=req.headers["authorization"], body=json.loads(req.content))
        return ok(json.dumps(vision_answer()))

    content = [{"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": "AAAA"}},
               {"type": "text", "text": "Question Q1"}]
    res = make(handler).structured(system="sys", content=content, output_model=VisionOutput)
    assert res.output.approach_used == "integration_by_parts"
    assert (res.usage.input_tokens, res.usage.output_tokens, res.usage.model) == (900, 120, "qwen/test")
    body = seen["body"]
    assert seen["url"].endswith("/chat/completions") and seen["auth"] == "Bearer k"
    assert body["model"] == "qwen/test" and body["response_format"] == {"type": "json_object"}
    assert body["messages"][0]["content"].startswith("sys") and '"legibility"' in body["messages"][0]["content"]
    user = body["messages"][1]["content"]
    assert user[0] == {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA"}}
    assert user[1] == {"type": "text", "text": "Question Q1"}


def test_text_only_content_is_sent_as_a_string():
    assert convert_content([{"type": "text", "text": "a"}, {"type": "text", "text": "b"}]) == "a\n\nb"


def test_reasoning_and_code_fences_are_stripped():
    assert parse_json('<think>let me see</think>\n```json\n{"a": 1}\n```') == {"a": 1}


@pytest.mark.parametrize("response, status, fatal", [
    (httpx.Response(401, json={"error": "invalid api key"}), "error", True),
    (httpx.Response(400, json={"error": {"code": "json_validate_failed"}}), "invalid", False),
    (ok("not json at all"), "invalid", False),
    (ok(json.dumps({"legibility": 2})), "invalid", False),
    (ok("{}", finish="length"), "truncated", False),
    (ok("{}", finish="content_filter"), "refused", False),
], ids=["auth", "json-validate", "not-json", "schema", "truncated", "filtered"])
def test_failures_become_unavailable(response, status, fatal):
    with pytest.raises(ClaudeUnavailable) as exc:
        make(lambda req: response).structured(system="s", content=TEXT, output_model=VisionOutput)
    assert exc.value.status == status and exc.value.fatal is fatal


def test_rate_limits_are_retried_with_retry_after():
    calls, waits = {"n": 0}, []

    def handler(req):
        calls["n"] += 1
        if calls["n"] < 3:
            return httpx.Response(429, headers={"retry-after": "1.5"}, json={})
        return ok(json.dumps(vision_answer()))

    res = make(handler, sleep=waits.append).structured(system="s", content=TEXT, output_model=VisionOutput)
    assert calls["n"] == 3 and waits == [1.5, 1.5] and res.output.confidence == 0.85


def test_persistent_rate_limit_gives_up_without_being_fatal():
    calls = {"n": 0}

    def handler(req):
        calls["n"] += 1
        return httpx.Response(429, json={"error": "rate limited"})

    with pytest.raises(ClaudeUnavailable) as exc:
        make(handler).structured(system="s", content=TEXT, output_model=VisionOutput)
    assert calls["n"] == MAX_RETRIES + 1 and not exc.value.fatal


@pytest.mark.parametrize("message", ["Request too large for model on output tokens per minute",
                                     "Rate limit reached on tokens per day (TPD)"])
def test_unretryable_rate_limits_fail_fast(message):
    calls = {"n": 0}

    def handler(req):
        calls["n"] += 1
        return httpx.Response(429, json={"error": {"message": message}})

    with pytest.raises(ClaudeUnavailable):
        make(handler).structured(system="s", content=TEXT, output_model=VisionOutput)
    assert calls["n"] == 1


def test_settings_select_the_provider():
    groq = Settings(llm_provider="groq", groq_api_key="k", groq_model="qwen/x")
    assert credentials_available(groq)
    llm = build_llm(groq)
    assert isinstance(llm, OpenAICompatibleLLM) and llm.model == "qwen/x"
    assert build_llm(Settings(llm_provider="groq", groq_api_key="")) is None
    assert build_llm(Settings(llm_provider="groq", groq_api_key="k", claude_enabled=False)) is None


def test_stray_keys_in_model_output_are_dropped_not_fatal():
    """QA BUG-05: one extra null key ("first_wrong_sent") failed a whole rough-work read."""
    from app.ai.openai_compat import drop_unknown
    from app.services.vision import VisionOutput
    reply = {"legibility": 0.9, "approach_used": "energy", "solution_steps": ["a"], "first_wrong_step": None,
             "first_wrong_sent": None, "first_wrong_value": None, "error_type": "none", "efficiency": "optimal",
             "abandoned_attempts": 0, "final_answer_in_work": "B", "confidence": 0.8, "notes": None}
    out = VisionOutput.model_validate(drop_unknown(reply, VisionOutput))
    assert out.final_answer_in_work == "B"
