"""AI extraction from scanned paper and answer-key pages (Phase 1).

One bounded, structured call per page, through the same gateway as rough-work vision
(``Claude.structured``), with every call written to the token ledger.

Rules the prompts enforce, and the output models make structural:
  * Transcribe only what is printed. Never solve a question, never invent an option or answer.
  * Subtopic is chosen from the given taxonomy list or left null (checked again after parsing).
  * Difficulty is read only when printed on the page. There is no field for an AI opinion.
  * Positions are boxes in page fractions (0..1), so the review screen can highlight them.
"""

from __future__ import annotations

import base64
import logging
from dataclasses import dataclass, field
from typing import Callable, List, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from app import models as m
from app.ai import ledger
from app.ai.claude import Claude, ClaudeUnavailable
from app.data.taxonomy import TAXONOMY
from app.schemas.assessment import Difficulty, QuestionType, Subject
from app.storage import Storage, StorageError

log = logging.getLogger(__name__)


def subtopic_index() -> dict:
    """subtopic → (subject, chapter, topic) from the curated taxonomy."""
    out = {}
    for subject, chapters in TAXONOMY.items():
        for chapter, topics in chapters.items():
            for topic, subtopics in topics.items():
                for sub in subtopics:
                    out[sub] = (subject, chapter, topic)
    return out


# ----------------------------------------------------------------------------- output models


class _Out(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Options(_Out):
    A: Optional[str]
    B: Optional[str]
    C: Optional[str]
    D: Optional[str]


class PageQuestion(_Out):
    printed_number: Optional[str] = Field(..., description="Question number exactly as printed, e.g. '14'")
    subject: Optional[Subject] = Field(..., description="From the nearest section header above, if any")
    question_type: Optional[QuestionType]
    stem: str = Field(..., description="Question text; math in LaTeX between $...$")
    options: Optional[Options]
    has_diagram: bool
    bbox: Optional[List[float]] = Field(..., description="[x0, y0, x1, y1] of the whole question, page fractions")
    diagram_bbox: Optional[List[float]]
    continues_from_previous_page: bool = Field(..., description="Top of page continues a question started earlier")
    continues_on_next_page: bool
    printed_difficulty: Optional[Difficulty] = Field(..., description="Only if a difficulty label is printed")
    subtopic: Optional[str] = Field(..., description="One of the listed subtopics, or null")
    confidence: float = Field(..., ge=0, le=1)
    unclear: List[str] = Field(..., description="Names of fields you could not read reliably")


class QuestionPageOutput(_Out):
    page_kind: Literal["questions", "instructions", "blank", "other"]
    section_header: Optional[Subject] = Field(..., description="Subject header printed on this page, if any")
    questions: List[PageQuestion]


class KeyEntry(_Out):
    printed_number: str
    subject: Optional[Subject] = Field(..., description="From the key's section header, if the key has sections")
    answers: List[str] = Field(..., description="Answer(s) as printed: option letters or numbers. Empty if none")
    range_low: Optional[float] = Field(..., description="If a numerical range is printed, its lower end")
    range_high: Optional[float]
    marker: Optional[Literal["bonus", "dropped"]] = Field(..., description="Only if printed on the key")
    printed_difficulty: Optional[Difficulty]
    confidence: float = Field(..., ge=0, le=1)


class AnswerKeyPageOutput(_Out):
    page_kind: Literal["answer_key", "other", "blank"]
    entries: List[KeyEntry]


COMMON_RULES = """Transcribe only what is printed on the page. Never solve a question, never invent
text, options or answers, and never guess a value you cannot read: use null and list the field
in `unclear` (or give a low confidence). Write math in LaTeX between $...$.
Write a number and its unit as ONE LaTeX span with the unit in \\text{}: $10\\,\\text{N}$,
$2\\,\\text{m/s}^{2}$, $3 \\times 10^{8}\\,\\text{m/s}$. Never leave part of a unit in plain text and
part in LaTeX (not "m/s$^2$").
Never stand in for a word or symbol you cannot read with a placeholder such as a box,
$\\blacksquare$, $\\square$, "?" or the replacement character: read it from the page image. If you
still cannot read it, write [unreadable] there, list the field in `unclear` and give a confidence
below 0.5.
Boxes are [x0, y0, x1, y1] as fractions of the page width and height (0 = left/top)."""

QUESTION_SYSTEM = f"""You read ONE scanned page of a JEE-style question paper and list every question on it.

{COMMON_RULES}

For each question, in reading order:
- printed_number: the number as printed. If the page starts with the rest of a question from the
  previous page, include it first with continues_from_previous_page = true and the number if shown.
- subject: from the nearest Physics / Chemistry / Mathematics header above it, else null.
- question_type: mcq_single if it has options A-D (or 1-4: map 1-4 to A-D), numerical if it asks
  for a numeric value, else null.
- options: the option texts, else null.
- has_diagram / diagram_bbox: any figure, graph or circuit belonging to the question.
- printed_difficulty: only if a difficulty label is printed next to the question. Never judge it.
- subtopic: choose exactly one from the list given, or null if none fits.
Set page_kind to instructions / blank / other for pages without questions."""

KEY_SYSTEM = f"""You read ONE scanned page of an answer key for a JEE-style paper.

{COMMON_RULES}

List every question number and its answer exactly as printed:
- answers: option letters (map 1-4 to A-D only if the key clearly uses 1-4 for options) or
  numbers. Several answers if the key lists several correct options.
- range_low / range_high: when a numerical answer is printed as a range, e.g. "2.5 to 2.6".
- marker: "bonus" or "dropped" only when printed (e.g. "Bonus", "Dropped", "*" explained as bonus).
- subject: when the key is split into Physics / Chemistry / Mathematics parts.
Set page_kind to other / blank for pages without a key."""


def _image_block(storage: Storage, uri: str) -> dict:
    data = storage.get(uri)
    return {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": base64.b64encode(data).decode()}}


def question_prompt(page: m.SourcePage, doc: m.SourceDocument, subtopics: List[str]) -> str:
    return "\n".join([
        f"Page {page.page_no} of {doc.page_count} of the question paper.",
        "Subtopics to choose from: " + "; ".join(subtopics),
    ])


def key_prompt(page: m.SourcePage, doc: m.SourceDocument) -> str:
    return f"Page {page.page_no} of {doc.page_count} of the answer key."


@dataclass
class ExtractionResult:
    pages_done: int = 0
    pages_failed: int = 0
    pages_skipped: int = 0  # rejected by the quality gate
    waiting: int = 0  # not attempted (AI unavailable or stopped)
    errors: List[str] = field(default_factory=list)

    def as_dict(self) -> dict:
        return self.__dict__.copy()


def pages_to_read(doc: m.SourceDocument, force: bool = False) -> List[m.SourcePage]:
    """The pages a run would send to the AI (for progress totals)."""
    if doc.kind == m.DocumentKind.SOLUTION_KEY:
        return []
    return [p for p in doc.pages if (force or p.extraction is None) and p.quality != m.PageQuality.REJECTED]


def extract_document(
    db: Session, storage: Storage, claude: Optional[Claude], doc: m.SourceDocument, *, force: bool = False,
    on_page: Optional[Callable[[m.SourcePage], None]] = None,
) -> ExtractionResult:
    """Extract every not-yet-extracted, not-rejected page of one document.

    ``on_page`` is told about each page just before it is sent to the AI (live progress)."""
    res = ExtractionResult()
    if doc.kind == m.DocumentKind.SOLUTION_KEY:
        return res  # Phase 2
    is_key = doc.kind == m.DocumentKind.ANSWER_KEY
    system, model = (KEY_SYSTEM, AnswerKeyPageOutput) if is_key else (QUESTION_SYSTEM, QuestionPageOutput)
    subtopics = sorted(subtopic_index())
    todo = [p for p in doc.pages if force or p.extraction is None]
    ids = {"assessment_id": doc.paper_import.assessment_id}

    for index, page in enumerate(todo):
        if page.quality == m.PageQuality.REJECTED:
            res.pages_skipped += 1
            continue
        if claude is None:
            res.waiting += 1
            continue
        try:
            text = key_prompt(page, doc) if is_key else question_prompt(page, doc, subtopics)
            content = [_image_block(storage, page.image_uri), {"type": "text", "text": text}]
        except (StorageError, FileNotFoundError, OSError) as exc:
            page.error = f"page image could not be read: {exc}"
            res.pages_failed += 1
            continue
        if on_page is not None:
            on_page(page)
        try:
            out = claude.structured(system=system, content=content, output_model=model)
        except ClaudeUnavailable as exc:
            ledger.record_failure(db, "paper_key" if is_key else "paper_page", exc, model=claude.model, **ids)
            page.error = f"extraction failed: {exc.reason}"
            res.pages_failed += 1
            if exc.fatal:
                res.waiting += len(todo) - index - 1
                res.errors.append(f"stopped: {exc.reason}")
                break
            continue
        ledger.record(db, "paper_key" if is_key else "paper_page", usage=out.usage, model=claude.model, **ids)
        page.extraction = out.output.model_dump(mode="json")
        page.error = None
        res.pages_done += 1
    if claude is None and res.waiting:
        res.errors.append("AI not configured: pages left for a later run")
    db.flush()
    return res
