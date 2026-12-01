"""Test doubles for the Claude gateway. Behaves like AnthropicClaude: validates against the
requested output model and turns invalid output into ClaudeUnavailable(status="invalid")."""

from __future__ import annotations

from typing import Callable, List, Optional

from pydantic import ValidationError

from app.ai.claude import ClaudeUnavailable, StructuredResult, Usage


class FakeClaude:
    model = "fake-claude"

    def __init__(self, responder: Optional[Callable] = None):
        # responder(output_model, content, call_number) -> dict | model instance | ClaudeUnavailable
        self.responder = responder or (lambda output_model, content, n: {})
        self.calls: List[dict] = []

    def structured(self, *, system, content, output_model, max_tokens=None, effort=None):
        self.calls.append({"system": system, "content": content, "output_model": output_model})
        out = self.responder(output_model, content, len(self.calls))
        if isinstance(out, ClaudeUnavailable):
            raise out
        usage = Usage(model=self.model, input_tokens=1200, output_tokens=180, latency_ms=5)
        try:
            parsed = out if isinstance(out, output_model) else output_model.model_validate(out)
        except ValidationError as exc:
            raise ClaudeUnavailable(f"invalid structured output: {exc}", status="invalid", usage=usage) from exc
        return StructuredResult(parsed, usage)

    def texts(self, call: int = -1) -> str:
        return "\n".join(b["text"] for b in self.calls[call]["content"] if b.get("type") == "text")


def vision_answer(**overrides) -> dict:
    answer = {
        "legibility": 0.9,
        "approach_used": "integration_by_parts",
        "solution_steps": ["Selected u and dv", "Applied integration by parts", "Simplified"],
        "first_wrong_step": None,
        "error_type": "none",
        "efficiency": "optimal",
        "abandoned_attempts": 0,
        "final_answer_in_work": None,
        "confidence": 0.85,
        "notes": None,
    }
    answer.update(overrides)
    return answer
