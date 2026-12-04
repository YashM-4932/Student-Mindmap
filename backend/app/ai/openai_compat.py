"""OpenAI-compatible chat-completions provider (Groq, Google Gemini, or any other OpenAI-compatible
API) behind the AI gateway interface.

Implements the same `structured(...)` contract as `AnthropicClaude`, so the pipeline, the
validators, the retry/fallback logic and the token ledger work unchanged:

* the Pydantic output schema is sent in the system prompt and JSON mode is requested;
  the reply is parsed and validated against the same Pydantic model
* Anthropic-style content blocks (text + base64 images) are converted to the
  chat-completions format (text parts + data-URL image parts)
* rate limits (429) and server errors are retried a few times, honouring `retry-after`
* every failure becomes `ClaudeUnavailable` with the same status vocabulary

Provider differences: Groq's per-minute output cap ("Request too large ... OTPM") is learned and
honoured only for Groq. Gemini gets `reasoning_effort`, its per-minute 429s are retried (honouring
its `retryDelay`), and its per-day quota (RESOURCE_EXHAUSTED ... PerDay) stops the run. Truncated
or JSON-check-failed replies are handled the same way for every provider.
"""

from __future__ import annotations

import json
import re
import time
from typing import Any, List, Optional

import httpx
from pydantic import BaseModel, ValidationError

from app.ai.claude import ClaudeUnavailable, StructuredResult, Usage

_THINK = re.compile(r"<think>.*?</think>", re.S)
_FENCE = re.compile(r"^```(?:json)?\s*|\s*```$", re.S)
MAX_RETRIES = 4
MAX_RETRY_WAIT = 60.0  # Groq's per-minute limits ask for waits of up to about a minute
_OUTPUT_LIMIT = re.compile(r"output tokens per minute \(OTPM\): Limit (\d+)")
_DAILY = re.compile(r"per day|\(TPD\)|\(RPD\)")
_TRY_AGAIN = re.compile(r"try again in (?:(\d+)m)?(\d+(?:\.\d+)?)s")
# Gemini: RetryInfo {"retryDelay": "35s"} or "Please retry in 35.2s" in the message.
_GEMINI_RETRY = re.compile(r'"retryDelay"\s*:\s*"(\d+(?:\.\d+)?)s"|retry in (\d+(?:\.\d+)?)s', re.I)
_GEMINI_DAILY = re.compile(r"PerDay|per day", re.I)
GEMINI_DAILY_MESSAGE = "Gemini daily quota used up; resets at midnight Pacific"


def is_daily_quota(provider: str, r: httpx.Response) -> bool:
    """A 429 that means the provider's per-day allowance is spent (retrying today won't help)."""
    if r.status_code != 429:
        return False
    if provider == "gemini":
        return _GEMINI_DAILY.search(r.text) is not None
    return _DAILY.search(r.text) is not None


def _retry_wait(r: httpx.Response, attempt: int) -> float:
    """Seconds to wait before retrying: the retry-after header, else the "try again in 1m2.5s"
    hint in Groq's error message, else exponential backoff."""
    try:
        return float(r.headers.get("retry-after", ""))
    except ValueError:
        pass
    gemini = _GEMINI_RETRY.search(r.text)
    if gemini:
        return float(gemini.group(1) or gemini.group(2)) + 0.5
    hint = _TRY_AGAIN.search(r.text)
    if hint:
        return int(hint.group(1) or 0) * 60 + float(hint.group(2)) + 0.5
    return 2.0 ** attempt


def convert_content(blocks: List[dict]) -> Any:
    """Anthropic-style blocks → chat-completions user content (plain text when there are no images)."""
    parts = []
    for b in blocks:
        if b.get("type") == "text":
            parts.append({"type": "text", "text": b["text"]})
        elif b.get("type") == "image":
            src = b["source"]
            parts.append({"type": "image_url", "image_url": {"url": f"data:{src['media_type']};base64,{src['data']}"}})
    if all(p["type"] == "text" for p in parts):
        return "\n\n".join(p["text"] for p in parts)
    return parts


_OPEN_THINK = re.compile(r"^\s*<think>.*?(?=\{)", re.S)  # a <think> block cut off before </think>
# A backslash that does not start a valid JSON escape: models often write LaTeX (\, \alpha \sqrt)
# inside JSON strings with single backslashes, which is invalid JSON.
_ESCAPE = re.compile(r'\\(["\\/bfnrt]|u[0-9a-fA-F]{4})?')


def _repair_escapes(text: str) -> str:
    return _ESCAPE.sub(lambda m_: m_.group(0) if m_.group(1) else "\\\\", text)
# Single-backslash LaTeX that happens to be a *valid* JSON escape is silently turned into a
# control character (\text -> TAB + "ext", \frac -> form feed + "rac"). Put the command back.
# \nu, \neq, \nabla ... decoded as a newline followed by the rest of the command name
_LATEX_AFTER_NEWLINE = ("u", "eq", "e", "abla", "ot", "leq", "geq", "ewline", "mid", "parallel")
_CTRL_LATEX = re.compile(r"[\t\x0c\x08\r](?=[A-Za-z])|\n(?=(?:%s)\b)" % "|".join(_LATEX_AFTER_NEWLINE))
_CTRL_NAME = {"\t": "\\t", "\x0c": "\\f", "\x08": "\\b", "\r": "\\r", "\n": "\\n"}


def _restore_latex(value: Any) -> Any:
    if isinstance(value, str):
        return _CTRL_LATEX.sub(lambda m_: _CTRL_NAME[m_.group(0)], value)
    if isinstance(value, list):
        return [_restore_latex(v) for v in value]
    if isinstance(value, dict):
        return {k: _restore_latex(v) for k, v in value.items()}
    return value


def clean_reply(text: str) -> str:
    """The JSON part of a reply: no <think> block (closed or cut off) and no ``` fences."""
    text = _OPEN_THINK.sub("", _THINK.sub("", text or "").strip())
    return _FENCE.sub("", text.strip()).strip()


def parse_json(text: str) -> Any:
    cleaned = clean_reply(text)
    try:
        value = json.loads(cleaned)
    except json.JSONDecodeError:
        value = json.loads(_repair_escapes(cleaned))  # repair single-backslash LaTeX
    return _restore_latex(value)


_QUOTA_WAIT = re.compile(r"try again in ([0-9hms.]+)", re.I)
_LIMIT_KIND = re.compile(r"on (tokens|requests) per day", re.I)


def quota_message(text: str) -> str:
    """A short, readable reason for a spent daily quota (no organisation ids or raw JSON)."""
    kind = _LIMIT_KIND.search(text or "")
    wait = _QUOTA_WAIT.search(text or "")
    out = f"the AI provider's {kind.group(1).lower() if kind else 'usage'}-per-day limit is used up"
    if wait:
        w = re.sub(r"\.\d+s$", "s", wait.group(1).rstrip("."))
        out += f"; try again in about {w}"
    return out + " (or use a paid tier)"


def drop_unknown(data, model):
    """Remove keys the output model does not define, at every level, before validation.

    The schemas stay strict (additionalProperties false is what the provider is asked for), but a
    model that adds one stray key ("first_wrong_sent": null, "label": "...") should not throw away
    an otherwise good reply."""
    if isinstance(model, type) and issubclass(model, BaseModel) and isinstance(data, dict):
        fields = model.model_fields
        return {k: _drop_in(v, fields[k].annotation) for k, v in data.items() if k in fields}
    return data


def _first_model(annotation):
    """The pydantic model inside an annotation such as List[Model] or Optional[Model]."""
    import typing
    if isinstance(annotation, type) and issubclass(annotation, BaseModel):
        return annotation
    for a in typing.get_args(annotation):
        found = _first_model(a)
        if found is not None:
            return found
    return None


def _drop_in(value, annotation):
    inner = _first_model(annotation)
    if inner is None:
        return value
    if isinstance(value, list):
        return [drop_unknown(v, inner) for v in value]
    return drop_unknown(value, inner)


def failed_generation(r: httpx.Response) -> Optional[str]:
    """Groq's json_validate_failed error carries what the model wrote; keep it for salvage."""
    try:
        err = (r.json() or {}).get("error")
    except (ValueError, AttributeError):
        return None
    return err.get("failed_generation") if isinstance(err, dict) else None


class OpenAICompatibleLLM:
    def __init__(self, *, api_key: str, model: str, base_url: str, max_tokens: int = 2048,
                 provider: str = "groq", client: Optional[httpx.Client] = None, sleep=time.sleep,
                 reasoning_effort: Optional[str] = None, pages_per_call: int = 1):
        self.model = model
        self.provider = provider
        # Gemini only: "low" keeps its thinking short (thinking tokens count against max_tokens).
        self.reasoning_effort = reasoning_effort if provider == "gemini" else None
        # Paper pages per call (paper_extraction groups pages by this). Gemini only: Groq's
        # per-minute output allowance is too small for several pages in one reply.
        self.pages_per_call = max(1, int(pages_per_call or 1)) if provider == "gemini" else 1
        # No media resolution is sent: Gemini's OpenAI-compatible endpoint rejects it (400 "Unknown
        # name" both as extra_body.google.media_resolution and inside generation_config, checked
        # 2026-12-04), so images use Google's default (1,120 tokens per image on Gemini 3).
        self.max_tokens = max_tokens
        # Learned from a 429 "Request too large" (output tokens per minute below max_tokens):
        # later calls ask for no more than this, instead of being refused first every time.
        self._output_cap: Optional[int] = None
        self._sleep = sleep
        self._owns_client = client is None  # never close a client the caller passed in
        self._client = client or httpx.Client(base_url=base_url, timeout=180.0)
        self._headers = {"Authorization": f"Bearer {api_key}"}

    def close(self) -> None:
        """Release the HTTP connection pool (safe to call more than once)."""
        if self._owns_client:
            self._client.close()

    def _post(self, body: dict) -> httpx.Response:
        attempt = 0
        while True:
            try:
                r = self._client.post("/chat/completions", json=body, headers=self._headers)
            except httpx.TimeoutException as exc:
                if attempt >= MAX_RETRIES:
                    raise ClaudeUnavailable(f"timed out: {exc}") from exc
            except httpx.HTTPError as exc:
                if attempt >= MAX_RETRIES:
                    raise ClaudeUnavailable(f"connection error: {exc}") from exc
            else:
                if r.status_code != 429 and r.status_code < 500:
                    return r
                if r.status_code == 429 and self.provider == "groq" and "Request too large" in r.text:
                    limit = _OUTPUT_LIMIT.search(r.text)
                    # The reply limit (max_tokens) is above the per-minute output allowance: ask
                    # again once with a limit that fits, instead of failing every call.
                    if limit and int(limit.group(1)) - 50 >= 256 and body["max_tokens"] > int(limit.group(1)) - 50:
                        self._output_cap = int(limit.group(1)) - 50
                        body = {**body, "max_tokens": self._output_cap}
                        continue
                    return r  # waiting won't help: the request exceeds a limit
                if is_daily_quota(self.provider, r):
                    return r  # the daily quota is spent; only a later run can succeed
                if attempt >= MAX_RETRIES:
                    return r
                self._sleep(min(MAX_RETRY_WAIT, max(0.5, _retry_wait(r, attempt))))
                attempt += 1
                continue
            self._sleep(min(MAX_RETRY_WAIT, 2.0 ** attempt))
            attempt += 1

    @property
    def output_cap(self) -> Optional[int]:
        """The per-minute output cap learned from a 429 "Request too large", if any. Callers that
        can split their work (paper page reading) size each request to fit under it."""
        return self._output_cap

    def structured(self, *, system, content, output_model, max_tokens=None, effort=None):
        schema = output_model.model_json_schema()
        instructions = (
            f"{system}\n\nRespond with one JSON object that matches this JSON Schema: no extra fields, "
            "no prose outside the JSON. Fields with a default may be left out when they would have "
            "that default. Write compact JSON on one line (no indentation), and double every "
            "backslash inside strings (LaTeX \\frac is written \\\\frac in JSON).\n"
            f"{json.dumps(schema, separators=(',', ':'))}"
        )
        body = {
            "model": self.model,
            "messages": [{"role": "system", "content": instructions},
                         {"role": "user", "content": convert_content(content)}],
            "response_format": {"type": "json_object"},
            # GROQ_MAX_TOKENS is the default reply limit; a caller may ask for more (a page of a
            # question paper needs ~2,000 tokens). Groq only charges the tokens actually used.
            "max_tokens": min(max_tokens or self.max_tokens, self._output_cap or 10 ** 9),
            "temperature": 0.2,
        }
        if self.reasoning_effort:
            body["reasoning_effort"] = self.reasoning_effort
        started = time.perf_counter()
        r = self._post(body)
        partial = None
        if r.status_code == 400 and "json_validate_failed" in r.text:
            # The provider's JSON check rejected the reply (often LaTeX backslashes, or a reply cut
            # off at max_tokens). Ask once more without strict JSON mode and repair it ourselves.
            partial = failed_generation(r)
            r = self._post({k: v for k, v in body.items() if k != "response_format"})
        if r.status_code != 200:
            detail = r.text[:400]
            if r.status_code in (401, 403, 404):
                raise ClaudeUnavailable(f"{self.provider} {r.status_code}: {detail}", fatal=True)
            if is_daily_quota(self.provider, r):
                # Every further call today fails the same way: stop this run; a later run retries.
                reason = GEMINI_DAILY_MESSAGE if self.provider == "gemini" else quota_message(r.text)
                raise ClaudeUnavailable(f"{self.provider} 429 (daily quota spent): {reason}", fatal=True)
            status = "invalid" if "json_validate_failed" in detail else "error"
            raise ClaudeUnavailable(f"{self.provider} {r.status_code}: {detail}", status=status,
                                    partial=failed_generation(r) or partial)

        data = r.json()
        u = data.get("usage") or {}
        usage = Usage(
            model=data.get("model") or self.model,
            input_tokens=int(u.get("prompt_tokens") or 0),
            output_tokens=int(u.get("completion_tokens") or 0),
            latency_ms=round((time.perf_counter() - started) * 1000),
        )
        choice = (data.get("choices") or [{}])[0]
        finish = choice.get("finish_reason")
        text = (choice.get("message") or {}).get("content") or ""
        if finish == "length":
            raise ClaudeUnavailable("output truncated at max_tokens", status="truncated", usage=usage, partial=text)
        if finish == "content_filter":
            raise ClaudeUnavailable("declined by the provider's content filter", status="refused", usage=usage)
        try:
            parsed = output_model.model_validate(drop_unknown(parse_json(text), output_model))
        except (ValueError, ValidationError) as exc:
            raise ClaudeUnavailable(f"invalid structured output: {exc}", status="invalid", usage=usage,
                                    partial=text) from exc
        return StructuredResult(parsed, usage)
