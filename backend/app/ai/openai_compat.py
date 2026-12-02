"""OpenAI-compatible chat-completions provider (used for Groq) behind the AI gateway interface.

Implements the same `structured(...)` contract as `AnthropicClaude`, so the pipeline, the
validators, the retry/fallback logic and the token ledger work unchanged:

* the Pydantic output schema is sent in the system prompt and JSON mode is requested;
  the reply is parsed and validated against the same Pydantic model
* Anthropic-style content blocks (text + base64 images) are converted to the
  chat-completions format (text parts + data-URL image parts)
* rate limits (429) and server errors are retried a few times, honouring `retry-after`
* every failure becomes `ClaudeUnavailable` with the same status vocabulary
"""

from __future__ import annotations

import json
import re
import time
from typing import Any, List, Optional

import httpx
from pydantic import ValidationError

from app.ai.claude import ClaudeUnavailable, StructuredResult, Usage

_THINK = re.compile(r"<think>.*?</think>", re.S)
_FENCE = re.compile(r"^```(?:json)?\s*|\s*```$", re.S)
MAX_RETRIES = 4
MAX_RETRY_WAIT = 60.0  # Groq's per-minute limits ask for waits of up to about a minute
_OUTPUT_LIMIT = re.compile(r"output tokens per minute \(OTPM\): Limit (\d+)")
_DAILY = re.compile(r"per day|\(TPD\)|\(RPD\)")
_TRY_AGAIN = re.compile(r"try again in (?:(\d+)m)?(\d+(?:\.\d+)?)s")


def _retry_wait(r: httpx.Response, attempt: int) -> float:
    """Seconds to wait before retrying: the retry-after header, else the "try again in 1m2.5s"
    hint in Groq's error message, else exponential backoff."""
    try:
        return float(r.headers.get("retry-after", ""))
    except ValueError:
        pass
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


def parse_json(text: str) -> Any:
    cleaned = _FENCE.sub("", _THINK.sub("", text or "").strip()).strip()
    return json.loads(cleaned)


class OpenAICompatibleLLM:
    def __init__(self, *, api_key: str, model: str, base_url: str, max_tokens: int = 2048,
                 provider: str = "groq", client: Optional[httpx.Client] = None, sleep=time.sleep):
        self.model = model
        self.provider = provider
        self.max_tokens = max_tokens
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
                if r.status_code == 429 and "Request too large" in r.text:
                    limit = _OUTPUT_LIMIT.search(r.text)
                    # The reply limit (max_tokens) is above the per-minute output allowance: ask
                    # again once with a limit that fits, instead of failing every call.
                    if limit and int(limit.group(1)) - 50 >= 256 and body["max_tokens"] > int(limit.group(1)) - 50:
                        body = {**body, "max_tokens": int(limit.group(1)) - 50}
                        continue
                    return r  # waiting won't help: the request exceeds a limit
                if r.status_code == 429 and _DAILY.search(r.text):
                    return r  # the daily quota is spent; only a later run can succeed
                if attempt >= MAX_RETRIES:
                    return r
                self._sleep(min(MAX_RETRY_WAIT, max(0.5, _retry_wait(r, attempt))))
                attempt += 1
                continue
            self._sleep(min(MAX_RETRY_WAIT, 2.0 ** attempt))
            attempt += 1

    def structured(self, *, system, content, output_model, max_tokens=None, effort=None):
        schema = output_model.model_json_schema()
        instructions = (
            f"{system}\n\nRespond with one JSON object that matches this JSON Schema exactly: every listed "
            f"field, no extra fields, no prose outside the JSON.\n{json.dumps(schema, separators=(',', ':'))}"
        )
        body = {
            "model": self.model,
            "messages": [{"role": "system", "content": instructions},
                         {"role": "user", "content": convert_content(content)}],
            "response_format": {"type": "json_object"},
            "max_tokens": min(max_tokens or self.max_tokens, self.max_tokens),
            "temperature": 0.2,
        }
        started = time.perf_counter()
        r = self._post(body)
        if r.status_code != 200:
            detail = r.text[:400]
            if r.status_code in (401, 403, 404):
                raise ClaudeUnavailable(f"{self.provider} {r.status_code}: {detail}", fatal=True)
            if r.status_code == 429 and _DAILY.search(r.text):
                # Every further call today fails the same way: stop this run; a later run retries.
                raise ClaudeUnavailable(f"{self.provider} 429 (daily quota spent): {detail}", fatal=True)
            status = "invalid" if "json_validate_failed" in detail else "error"
            raise ClaudeUnavailable(f"{self.provider} {r.status_code}: {detail}", status=status)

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
        if finish == "length":
            raise ClaudeUnavailable("output truncated at max_tokens", status="truncated", usage=usage)
        if finish == "content_filter":
            raise ClaudeUnavailable("declined by the provider's content filter", status="refused", usage=usage)
        try:
            parsed = output_model.model_validate(parse_json((choice.get("message") or {}).get("content") or ""))
        except (ValueError, ValidationError) as exc:
            raise ClaudeUnavailable(f"invalid structured output: {exc}", status="invalid", usage=usage) from exc
        return StructuredResult(parsed, usage)
