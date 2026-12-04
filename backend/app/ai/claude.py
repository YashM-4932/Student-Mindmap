"""The single gateway to the Claude API (used by Steps 6, 13 and 14).

Everything model-specific lives here: model choice, refusal fallbacks, structured outputs,
effort, and turning every failure into one exception type (``ClaudeUnavailable``) so each
caller can fall back to its deterministic path. Callers record each call in the token
ledger (``app.ai.ledger``).

Calls use structured outputs (`beta.messages.parse` with a Pydantic `output_format`), so the
response is schema-valid JSON or an error, and server-side refusal fallbacks
(`fallbacks="default"`), so a safety decline is retried on a fallback model in the same call.
"""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass
from typing import Any, Generic, List, Optional, Protocol, Type, TypeVar

from pydantic import BaseModel, ValidationError

from app.core.config import Settings

log = logging.getLogger(__name__)

T = TypeVar("T", bound=BaseModel)
FALLBACK_BETA = "server-side-fallback-2026-07-01"


@dataclass
class Usage:
    model: str
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    latency_ms: int = 0


@dataclass
class StructuredResult(Generic[T]):
    output: T
    usage: Usage


class ClaudeUnavailable(RuntimeError):
    """No usable answer. ``fatal`` means further calls in this run will fail the same way
    (no credentials, bad model, the provider's daily quota spent) and should not be attempted."""

    def __init__(self, reason: str, *, status: str = "error", fatal: bool = False, usage: Optional[Usage] = None,
                 partial: Optional[str] = None):
        super().__init__(reason)
        self.reason = reason
        self.status = status  # error | refused | invalid | truncated
        self.fatal = fatal
        self.usage = usage
        # The raw (incomplete or invalid) reply text when there was one, so a caller can keep
        # the complete parts of a cut-off answer (see paper_extraction).
        self.partial = partial


class Claude(Protocol):
    model: str

    def structured(
        self,
        *,
        system: str,
        content: List[dict],
        output_model: Type[T],
        max_tokens: Optional[int] = None,
        effort: Optional[str] = None,
    ) -> StructuredResult[T]: ...


class AnthropicClaude:
    def __init__(self, settings: Settings, client: Any = None):
        import anthropic

        self._anthropic = anthropic
        self.settings = settings
        self.model = settings.claude_model
        self._client = client or anthropic.Anthropic(
            api_key=settings.anthropic_api_key or None, max_retries=2, timeout=180.0
        )

    def close(self) -> None:
        """Release the HTTP connection pool (safe to call more than once)."""
        close = getattr(self._client, "close", None)
        if callable(close):
            close()

    def structured(self, *, system, content, output_model, max_tokens=None, effort=None):
        a = self._anthropic
        started = time.perf_counter()
        try:
            resp = self._client.beta.messages.parse(
                model=self.model,
                max_tokens=max_tokens or self.settings.claude_max_tokens,
                betas=[FALLBACK_BETA],
                fallbacks="default",
                output_config={"effort": effort or self.settings.claude_effort},
                system=system,
                messages=[{"role": "user", "content": content}],
                output_format=output_model,
            )
        except (a.AuthenticationError, a.PermissionDeniedError, a.NotFoundError) as exc:
            raise ClaudeUnavailable(f"{type(exc).__name__}: {exc}", fatal=True) from exc
        except a.APIStatusError as exc:  # 429 / 5xx after the SDK's own retries, 400s
            raise ClaudeUnavailable(f"API error {exc.status_code}: {exc}") from exc
        except a.APIConnectionError as exc:
            raise ClaudeUnavailable(f"connection error: {exc}") from exc
        except (ValidationError, ValueError) as exc:  # parsed JSON failed the Pydantic model
            raise ClaudeUnavailable(f"invalid structured output: {exc}", status="invalid") from exc
        except a.AnthropicError as exc:  # other client-side SDK errors
            raise ClaudeUnavailable(f"{type(exc).__name__}: {exc}", fatal=True) from exc
        except TypeError as exc:  # the SDK raises TypeError when no credentials can be resolved
            if "authentication" not in str(exc).lower():
                raise
            raise ClaudeUnavailable(f"no Anthropic credentials: {exc}", fatal=True) from exc

        u = resp.usage
        usage = Usage(
            model=resp.model,
            input_tokens=u.input_tokens or 0,
            output_tokens=u.output_tokens or 0,
            cache_read_tokens=u.cache_read_input_tokens or 0,
            cache_write_tokens=u.cache_creation_input_tokens or 0,
            latency_ms=round((time.perf_counter() - started) * 1000),
        )
        if resp.stop_reason == "refusal":
            category = getattr(resp.stop_details, "category", None) if resp.stop_details else None
            raise ClaudeUnavailable(f"declined (category: {category})", status="refused", usage=usage)
        if resp.stop_reason == "max_tokens":
            raise ClaudeUnavailable("output truncated at max_tokens", status="truncated", usage=usage)
        if resp.parsed_output is None:
            raise ClaudeUnavailable("no structured output in response", status="invalid", usage=usage)
        return StructuredResult(resp.parsed_output, usage)


# The providers served by app.ai.openai_compat, and the settings prefix each one's
# api_key / model / base_url / max_tokens are read from.
OPENAI_COMPAT_PROVIDERS = {"groq": "groq", "gemini": "gemini", "openai_compat": "openai_compat"}
PROVIDER_LABELS = {"anthropic": "Anthropic Claude", "groq": "Groq", "gemini": "Google Gemini",
                   "openai_compat": "OpenAI-compatible"}


def provider_key(settings: Settings, provider: Optional[str] = None) -> str:
    """The API key stored for `provider` (default: the configured one); "" when none."""
    provider = provider or settings.llm_provider
    if provider == "anthropic":
        return settings.anthropic_api_key
    return getattr(settings, f"{OPENAI_COMPAT_PROVIDERS[provider]}_api_key", "")


def credentials_available(settings: Settings, provider: Optional[str] = None) -> bool:
    """Credentials for a provider (default: the configured one): its key, or for Anthropic a
    key / token / `ant` profile. The other OpenAI-compatible provider also needs a base URL."""
    import os
    from pathlib import Path

    provider = provider or settings.llm_provider
    if provider == "openai_compat":
        return bool(settings.openai_compat_api_key and settings.openai_compat_base_url)
    if provider in OPENAI_COMPAT_PROVIDERS:
        return bool(provider_key(settings, provider))
    return bool(
        settings.anthropic_api_key
        or os.environ.get("ANTHROPIC_API_KEY")
        or os.environ.get("ANTHROPIC_AUTH_TOKEN")
        or os.environ.get("ANTHROPIC_PROFILE")
        or (Path.home() / ".config" / "anthropic").is_dir()
    )


def model_name(settings: Settings, provider: Optional[str] = None) -> str:
    provider = provider or settings.llm_provider
    if provider in OPENAI_COMPAT_PROVIDERS:
        return getattr(settings, f"{OPENAI_COMPAT_PROVIDERS[provider]}_model")
    return settings.claude_model


def build_llm(settings: Settings) -> Optional[Claude]:
    """The configured AI client, or None when AI is disabled or has no credentials."""
    if not settings.claude_enabled or not credentials_available(settings):
        return None
    try:
        provider = settings.llm_provider
        if provider in OPENAI_COMPAT_PROVIDERS:
            from app.ai.openai_compat import OpenAICompatibleLLM

            prefix = OPENAI_COMPAT_PROVIDERS[provider]
            return OpenAICompatibleLLM(
                api_key=getattr(settings, f"{prefix}_api_key"), model=getattr(settings, f"{prefix}_model"),
                base_url=getattr(settings, f"{prefix}_base_url"), max_tokens=getattr(settings, f"{prefix}_max_tokens"),
                provider=provider,
                reasoning_effort=settings.gemini_reasoning_effort if provider == "gemini" else None,
                pages_per_call=settings.gemini_pages_per_call if provider == "gemini" else 1,
            )
        return AnthropicClaude(settings)
    except Exception as exc:  # pragma: no cover - depends on the environment
        log.info("AI client unavailable: %s", exc)
        return None


# One AI client per process: each client owns an HTTP connection pool, so building one per
# request leaked connections. The client is created on first use and closed by `close_llm`
# (called from the FastAPI lifespan on shutdown). `get_claude` reads the current settings on
# every request and rebuilds the client whenever they change (e.g. provider or model switched
# from the app), so no restart is needed.
_llm_lock = threading.Lock()
_llm_cache: Optional[tuple] = None  # (settings key, client or None)


def _llm_key(settings: Settings) -> tuple:
    p = settings.llm_provider
    extra = ()
    if p in OPENAI_COMPAT_PROVIDERS:
        prefix = OPENAI_COMPAT_PROVIDERS[p]
        extra = tuple(getattr(settings, f"{prefix}_{f}") for f in ("api_key", "model", "base_url", "max_tokens"))
        if p == "gemini":
            extra += (settings.gemini_reasoning_effort, settings.gemini_pages_per_call)
    return (settings.claude_enabled, p, credentials_available(settings),
            settings.anthropic_api_key, settings.claude_model, settings.claude_effort,
            settings.claude_max_tokens) + extra


def _close_quietly(llm: Optional[Claude]) -> None:
    close = getattr(llm, "close", None)
    if callable(close):
        try:
            close()
        except Exception as exc:  # pragma: no cover - best effort on shutdown
            log.info("closing AI client failed: %s", exc)


# Runtime AI switch, flipped from the app's header (PUT /api/ai). Off means every AI step takes
# its deterministic fallback, exactly as when no credentials are set. Held in memory: a restart
# turns AI back on (the default).
_ai_switch_on = True


def ai_switch_on() -> bool:
    return _ai_switch_on


def set_ai_switch(on: bool) -> None:
    global _ai_switch_on
    _ai_switch_on = bool(on)


def get_claude() -> Optional[Claude]:
    """FastAPI dependency (name kept for compatibility): the shared AI client, or None."""
    global _llm_cache
    from app.core.config import get_settings

    if not _ai_switch_on:
        return None
    settings = get_settings()
    key = _llm_key(settings)
    with _llm_lock:
        if _llm_cache is not None and _llm_cache[0] == key:
            return _llm_cache[1]
        old = _llm_cache[1] if _llm_cache is not None else None
        llm = build_llm(settings)
        _llm_cache = (key, llm)
    _close_quietly(old)
    return llm


def close_llm() -> None:
    """Close the shared AI client (application shutdown). The next `get_claude` builds a new one."""
    global _llm_cache
    with _llm_lock:
        old = _llm_cache[1] if _llm_cache is not None else None
        _llm_cache = None
    _close_quietly(old)
