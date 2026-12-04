"""Claude Vision analysis of rough work (roadmap Step 6).

For each selected question: one bounded call with the question statement, answer key, the
student's submitted answer, an optional list of known approaches and the rough-work page
images. Claude returns a structured analysis, which is validated against the Step 1 output
contract (`RoughWorkAnalysis`) before it is stored on the rough-work rows.

* Bounded: at most `vision_max_per_sitting` questions per run, worst evidence first
  (wrong answers, then very slow correct ones, then skipped, then the rest).
* Idempotent: only images in status `uploaded` are analysed (new or replaced images).
* Unreadable or low-confidence results are stored as `unreadable`: kept as uncertain
  evidence, never used to update long-term memory.
* No AI configured, or an API failure, leaves images `uploaded` for a later run; the
  telemetry-based pipeline carries on regardless.
"""

from __future__ import annotations

import base64
import io
import logging
from dataclasses import dataclass, field
from typing import List, Optional, Tuple

from PIL import Image
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy.orm import Session

from app import models as m
from app.ai import ledger
from app.ai.claude import Claude, ClaudeUnavailable
from app.core.config import Settings
from app.data.approaches import approaches_for
from app.schemas.analysis import Efficiency, ErrorType, RoughWorkAnalysis
from app.services.common import expected_seconds, time_ratio
from app.storage import Storage, StorageError

log = logging.getLogger(__name__)

VISION_SYSTEM = """You analyse a JEE student's handwritten rough work for ONE exam question.

Report only what is visible in the images. Never add steps that are not written down, and
never solve the problem yourself to fill gaps. If the work is unreadable, blank or unrelated,
say so through low legibility and confidence instead of guessing.

Fields:
- legibility: 0 (unreadable) to 1 (fully legible).
- approach_used: short snake_case name of the method; use one of the known approaches when one
  fits; null if the method cannot be identified.
- solution_steps: the steps actually written, in order, each a short phrase (at most 15).
- first_wrong_step: 0-based index into solution_steps of the first incorrect step; null if no
  step is wrong or you cannot tell.
- error_type: none | conceptual (wrong principle or formula) | computational (arithmetic or
  algebra slip) | procedural (right idea, wrong execution or a missed case) | misread (misread
  the question or data) | incomplete (work stops before an answer) | submission (the work
  reaches one answer but a different one was submitted) | undetermined.
- efficiency: optimal | acceptable | inefficient | unknown, compared with the known approaches.
- abandoned_attempts: number of visibly crossed-out or restarted approaches.
- better_approach: when efficiency is acceptable or inefficient, the known approach that would
  have reached the answer faster for this question (one of the known approaches); otherwise null.
- final_answer_in_work: the answer the work arrives at, as written; null if none.
- confidence: how sure you are of this analysis overall, 0 to 1.
- notes: one short sentence if something important is not captured above, else null."""


class VisionOutput(BaseModel):
    """Exactly what Claude must return (structured output)."""

    model_config = ConfigDict(extra="forbid")

    legibility: float = Field(..., ge=0, le=1)
    approach_used: Optional[str]
    solution_steps: List[str] = Field(..., max_length=15)
    first_wrong_step: Optional[int]
    error_type: ErrorType
    efficiency: Efficiency
    abandoned_attempts: int = Field(..., ge=0)
    better_approach: Optional[str] = None  # optional so older fakes / providers that omit it still validate
    final_answer_in_work: Optional[str]
    confidence: float = Field(..., ge=0, le=1)
    notes: Optional[str]


@dataclass
class VisionRunResult:
    analysed: int = 0
    unreadable: int = 0
    failed: int = 0
    waiting: int = 0  # images left for a later run (AI unavailable or run bound reached)
    errors: List[str] = field(default_factory=list)

    def as_dict(self) -> dict:
        return self.__dict__.copy()


def _priority(a: m.QuestionAttempt) -> Tuple[int, float]:
    if a.is_correct is False:
        rank = 0
    elif a.is_correct and time_ratio(a) >= 1.5:
        rank = 1
    elif a.student_answer is None:
        rank = 2
    else:
        rank = 3
    return rank, -time_ratio(a)


def select_targets(sitting: m.Sitting, *, force: bool = False) -> List[Tuple[m.QuestionAttempt, List[m.RoughWork]]]:
    ready = {m.RoughWorkStatus.UPLOADED}
    if force:
        ready |= {m.RoughWorkStatus.ANALYZED, m.RoughWorkStatus.UNREADABLE}
    targets = []
    for a in sitting.attempts:
        pages = [r for r in sorted(a.rough_work, key=lambda r: r.page) if r.uri and r.status in ready]
        if pages:
            targets.append((a, pages))
    targets.sort(key=lambda t: _priority(t[0]))
    return targets


def _image_block(storage: Storage, uri: str, max_edge: int) -> dict:
    data = storage.get(uri)
    with Image.open(io.BytesIO(data)) as im:
        if max(im.size) > max_edge:
            s = max_edge / max(im.size)
            im = im.resize((max(1, int(im.width * s)), max(1, int(im.height * s))), Image.Resampling.LANCZOS)
            buf = io.BytesIO()
            im.save(buf, "PNG")
            data = buf.getvalue()
    return {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": base64.b64encode(data).decode()}}


def question_prompt(a: m.QuestionAttempt) -> str:
    q = a.question
    approaches = approaches_for(q.subtopic)
    lines = [
        f"Question {q.question_id} — {q.subject.value} / {q.chapter} / {q.topic} / {q.subtopic}",
        f"Difficulty: {q.difficulty.value}. Answer type: {q.question_type.value}.",
        f"Statement: {q.question_text or '(not provided; judge from the work shown)'}",
        f"Answer key: {q.correct_answer}",
        f"Student's submitted answer: {a.student_answer if a.student_answer is not None else '(left blank)'}",
        f"Known approaches (fastest first): {', '.join(approaches) if approaches else '(none listed)'}",
        f"The image(s) above are the student's rough work for this question ({len(a.rough_work)} page(s)).",
    ]
    return "\n".join(lines)


def analyse_sitting(
    db: Session,
    storage: Storage,
    claude: Optional[Claude],
    settings: Settings,
    sitting: m.Sitting,
    *,
    force: bool = False,
    ai_blocked: Optional[str] = None,
) -> VisionRunResult:
    """``ai_blocked`` is why the AI is off for this student (no consent, token cap), when it is."""
    result = VisionRunResult()
    targets = select_targets(sitting, force=force)
    if len(targets) > settings.vision_max_per_sitting:
        result.waiting += len(targets) - settings.vision_max_per_sitting
        targets = targets[: settings.vision_max_per_sitting]
    if not targets:
        return result
    if claude is None:
        result.waiting += len(targets)
        result.errors.append(f"AI is off for this student ({ai_blocked}): rough work left for a later run"
                             if ai_blocked else "AI not configured: rough work left for a later run")
        return result

    ids = {"student_id": sitting.student_id, "assessment_id": sitting.assessment_id}
    for index, (attempt, pages) in enumerate(targets):
        try:
            blocks = [_image_block(storage, p.uri, settings.vision_max_edge) for p in pages]
        except (StorageError, FileNotFoundError, OSError) as exc:
            for p in pages:
                p.error = f"image could not be read for analysis: {exc}"
            result.failed += 1
            continue

        content = blocks + [{"type": "text", "text": question_prompt(attempt)}]
        try:
            res = claude.structured(system=VISION_SYSTEM, content=content, output_model=VisionOutput)
            analysis = RoughWorkAnalysis(question_id=attempt.question.question_id, **res.output.model_dump())
        except ClaudeUnavailable as exc:
            ledger.record_failure(db, "vision", exc, model=claude.model, **ids)
            for p in pages:
                p.error = f"analysis failed: {exc.reason}"
            result.failed += 1
            if exc.fatal:
                result.waiting += len(targets) - index - 1
                result.errors.append(f"stopped: {exc.reason}")
                break
            continue
        except ValidationError as exc:  # output broke the contract, e.g. step index out of range
            ledger.record(db, "vision", usage=res.usage, model=claude.model, status="invalid", detail=str(exc), **ids)
            for p in pages:
                p.error = "analysis rejected: output failed validation"
            result.failed += 1
            continue

        ledger.record(db, "vision", usage=res.usage, model=claude.model, **ids)
        usable = (
            analysis.legibility >= settings.vision_min_legibility
            and analysis.confidence >= settings.vision_min_confidence
        )
        for p in pages:
            p.analysis = analysis.model_dump(mode="json")
            p.legibility = analysis.legibility
            p.confidence = analysis.confidence
            p.model = res.usage.model
            p.status = m.RoughWorkStatus.ANALYZED if usable else m.RoughWorkStatus.UNREADABLE
            p.error = None
        if usable:
            result.analysed += 1
        else:
            result.unreadable += 1
    db.flush()
    return result
