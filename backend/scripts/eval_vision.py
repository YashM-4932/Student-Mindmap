"""Measure Claude's rough-work extraction against a manually reviewed set (roadmap Step 18).

Needs real data and credentials, so it is not part of the test suite:

    1. Put 30-50 reviewed examples in evaluation/reviewed_set.json (format:
       evaluation/reviewed_set.example.json) with their images under evaluation/images/.
    2. Set ANTHROPIC_API_KEY (or log in with `ant auth login`).
    3. From backend/:  python -m scripts.eval_vision [--limit N]

Each example goes through exactly the production path: preprocessing → the same prompt and
output schema as `app.services.vision` → contract validation. Reports approach agreement,
error-type accuracy with a confusion matrix, first-wrong-step agreement, legibility
agreement, whether confidence separates right from wrong answers, and token usage.
Writes evaluation/vision_results.json.
"""

from __future__ import annotations

import argparse
import base64
import json
import statistics
import sys
from collections import Counter, defaultdict
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[2]
EVAL_DIR = ROOT / "evaluation"

from app.ai.claude import AnthropicClaude, ClaudeUnavailable, credentials_available  # noqa: E402
from app.core.config import get_settings  # noqa: E402
from app.schemas.analysis import RoughWorkAnalysis  # noqa: E402
from app.schemas.assessment import Difficulty, QuestionType, Subject  # noqa: E402
from app.services.image_preprocessing import inspect_upload, preprocess  # noqa: E402
from app.services.vision import VISION_SYSTEM, VisionOutput, question_prompt  # noqa: E402


def as_attempt(ex: dict) -> SimpleNamespace:
    q = ex["question"]
    question = SimpleNamespace(
        question_id=q["question_id"], subject=Subject(q["subject"]), chapter=q["chapter"], topic=q["topic"],
        subtopic=q["subtopic"], difficulty=Difficulty(q["difficulty"]), question_type=QuestionType(q["question_type"]),
        question_text=q.get("question_text"), correct_answer=q["correct_answer"],
    )
    return SimpleNamespace(question=question, student_answer=ex.get("student_answer"), rough_work=[None])


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--set", default=str(EVAL_DIR / "reviewed_set.json"))
    ap.add_argument("--limit", type=int, default=None)
    args = ap.parse_args()

    settings = get_settings()
    if not credentials_available(settings):
        sys.exit("No Anthropic credentials: set ANTHROPIC_API_KEY or run `ant auth login`.")
    path = Path(args.set)
    if not path.exists():
        sys.exit(f"{path} not found. Copy evaluation/reviewed_set.example.json and fill it with reviewed examples.")
    examples = json.loads(path.read_text(encoding="utf-8"))[: args.limit]
    claude = AnthropicClaude(settings)

    rows, tokens = [], Counter()
    for ex in examples:
        data = (path.parent / ex["image"]).read_bytes()
        inspect_upload(data, max_bytes=settings.rough_work_max_bytes, max_pixels=settings.rough_work_max_upload_pixels,
                       min_side=settings.rough_work_min_side)
        img = preprocess(data, max_edge=settings.vision_max_edge, max_pixels=settings.rough_work_max_pixels)
        content = [
            {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": base64.b64encode(img.data).decode()}},
            {"type": "text", "text": question_prompt(as_attempt(ex))},
        ]
        try:
            res = claude.structured(system=VISION_SYSTEM, content=content, output_model=VisionOutput)
            got = RoughWorkAnalysis(question_id=ex["question"]["question_id"], **res.output.model_dump())
            tokens["input"] += res.usage.input_tokens
            tokens["output"] += res.usage.output_tokens
        except (ClaudeUnavailable, ValueError) as exc:
            rows.append({"id": ex["id"], "error": str(exc)})
            continue
        want = ex["reviewed"]
        step_text = got.solution_steps[got.first_wrong_step] if got.first_wrong_step is not None else None
        rows.append({
            "id": ex["id"],
            "approach_ok": got.approach_used in ([want.get("approach_used")] + want.get("approach_alternates", [])),
            "error_type": (want["error_type"], got.error_type.value),
            "error_ok": got.error_type.value == want["error_type"],
            "first_wrong_step_ok": (want.get("first_wrong_step_text") is None) == (step_text is None),
            "legible_ok": (got.legibility >= settings.vision_min_legibility) == bool(want.get("legible", True)),
            "confidence": got.confidence,
            "predicted": got.model_dump(mode="json"),
        })

    ok = [r for r in rows if "error" not in r]
    confusion = defaultdict(Counter)
    for r in ok:
        confusion[r["error_type"][0]][r["error_type"][1]] += 1

    def rate(key):
        return round(sum(r[key] for r in ok) / len(ok), 3) if ok else None

    right = [r["confidence"] for r in ok if r["error_ok"]]
    wrong = [r["confidence"] for r in ok if not r["error_ok"]]
    summary = {
        "examples": len(examples), "scored": len(ok), "failed_calls": len(rows) - len(ok),
        "approach_agreement": rate("approach_ok"), "error_type_accuracy": rate("error_ok"),
        "first_wrong_step_agreement": rate("first_wrong_step_ok"), "legibility_agreement": rate("legible_ok"),
        "mean_confidence_when_right": round(statistics.mean(right), 3) if right else None,
        "mean_confidence_when_wrong": round(statistics.mean(wrong), 3) if wrong else None,
        "confusion_matrix": {k: dict(v) for k, v in confusion.items()},
        "tokens": dict(tokens), "model": settings.claude_model,
    }
    (EVAL_DIR / "vision_results.json").write_text(json.dumps({"summary": summary, "rows": rows}, indent=2), encoding="utf-8")
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
