"""The real Anthropic gateway, exercised without network access."""

from types import SimpleNamespace

import pytest

from app.ai.claude import AnthropicClaude, ClaudeUnavailable, credentials_available
from app.core.config import Settings
from app.services.vision import VisionOutput
from tests.fakes import vision_answer


@pytest.fixture
def no_credentials(monkeypatch, tmp_path):
    for var in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_PROFILE"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))


def test_missing_credentials_is_a_fatal_unavailable_not_a_crash(no_credentials):
    """Regression: the SDK raises TypeError when it cannot resolve credentials."""
    settings = Settings(llm_provider="anthropic", anthropic_api_key="", groq_api_key="")  # ignore a Groq .env
    assert not credentials_available(settings)
    claude = AnthropicClaude(settings)
    with pytest.raises(ClaudeUnavailable) as exc:
        claude.structured(system="s", content=[{"type": "text", "text": "x"}], output_model=VisionOutput)
    assert exc.value.fatal


class _Parse:
    def __init__(self, response):
        self.response = response
        self.kwargs = None

    def parse(self, **kwargs):
        self.kwargs = kwargs
        return self.response


def _client(response):
    parse = _Parse(response)
    return SimpleNamespace(beta=SimpleNamespace(messages=parse)), parse


def _resp(stop_reason="end_turn", parsed=None, stop_details=None):
    usage = SimpleNamespace(input_tokens=1500, output_tokens=200, cache_read_input_tokens=0, cache_creation_input_tokens=0)
    return SimpleNamespace(model="claude-opus-5-5", usage=usage, stop_reason=stop_reason, stop_details=stop_details,
                           parsed_output=parsed)


def test_request_shape_uses_structured_output_effort_and_fallbacks():
    parsed = VisionOutput.model_validate(vision_answer())
    client, parse = _client(_resp(parsed=parsed))
    res = AnthropicClaude(Settings(anthropic_api_key="test"), client=client).structured(
        system="sys", content=[{"type": "text", "text": "hi"}], output_model=VisionOutput)
    assert res.output == parsed and res.usage.input_tokens == 1500 and res.usage.model == "claude-opus-5-5"
    k = parse.kwargs
    assert k["model"] == "claude-opus-5-5" and k["output_format"] is VisionOutput
    assert k["fallbacks"] == "default" and k["betas"] == ["server-side-fallback-2026-07-01"]
    assert k["output_config"] == {"effort": "medium"} and "thinking" not in k and "temperature" not in k


@pytest.mark.parametrize("stop, status", [("refusal", "refused"), ("max_tokens", "truncated"), ("end_turn", "invalid")])
def test_unusable_responses_become_unavailable(stop, status):
    details = SimpleNamespace(category="cyber") if stop == "refusal" else None
    client, _ = _client(_resp(stop_reason=stop, parsed=None, stop_details=details))
    with pytest.raises(ClaudeUnavailable) as exc:
        AnthropicClaude(Settings(anthropic_api_key="test"), client=client).structured(
            system="s", content=[], output_model=VisionOutput)
    assert exc.value.status == status and exc.value.usage is not None
