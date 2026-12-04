"""AI extraction from scanned paper and answer-key pages (Phase 1).

One bounded, structured call per page (or per group of consecutive pages when the provider
reads several at once, e.g. Gemini: see ``read_batch``), through the same gateway as rough-work vision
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
from typing import Callable, Dict, List, Literal, Optional, Tuple

from pydantic import BaseModel, ConfigDict, Field, ValidationError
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


# Every field except the question text has a default, so a model may leave out what is empty
# (null / false / []): replies stay short enough for providers with small per-reply limits.


class Options(_Out):
    A: Optional[str] = None
    B: Optional[str] = None
    C: Optional[str] = None
    D: Optional[str] = None


class PageQuestion(_Out):
    printed_number: Optional[str] = Field(None, description="Question number exactly as printed, e.g. '14'")
    section: Optional[str] = Field(
        None, description="The section heading this question is under, exactly as printed (e.g. 'PHY_B', "
                          "'Section A', 'Chemistry Part II'), if a heading is visible above it on this page")
    subject: Optional[Subject] = Field(None, description="From the nearest section header above, if any")
    question_type: Optional[QuestionType] = None
    stem: str = Field(..., description="Question text; math in LaTeX between $...$")
    options: Optional[Options] = None
    has_diagram: bool = False
    bbox: Optional[List[float]] = Field(None, description="[x0, y0, x1, y1] of the whole question, page fractions")
    diagram_bbox: Optional[List[float]] = None
    continues_from_previous_page: bool = Field(False, description="Top of page continues a question started earlier")
    continues_on_next_page: bool = False
    printed_difficulty: Optional[Difficulty] = Field(None, description="Only if a difficulty label is printed")
    subtopic: Optional[str] = Field(None, description="One of the listed subtopics, or null")
    confidence: float = Field(0.9, ge=0, le=1)
    unclear: List[str] = Field(default_factory=list, description="Names of fields you could not read reliably")


class PrintedMarking(_Out):
    correct: Optional[float] = Field(None, description="Marks for a correct answer, as printed")
    incorrect: Optional[float] = Field(None, description="Marks for a wrong answer: negative, or 0 if the paper says "
                                                         "there is no negative marking")


class QuestionPageOutput(_Out):
    page_kind: Literal["questions", "instructions", "blank", "other"] = "questions"
    marking: Optional[PrintedMarking] = Field(None, description="Only if this page prints the marking scheme")
    section_header: Optional[Subject] = Field(None, description="Subject header printed on this page, if any")
    questions: List[PageQuestion] = Field(default_factory=list)
    more: bool = Field(False, description="True if you stopped at the requested limit and more questions "
                                          "follow on this page")


class KeyEntry(_Out):
    printed_number: str
    section: Optional[str] = Field(None, description="The key's section heading above this entry, exactly as printed")
    subject: Optional[Subject] = Field(None, description="From the key's section header, if the key has sections")
    answers: List[str] = Field(default_factory=list,
                               description="Answer(s) as printed: option letters or numbers. Empty if none")
    range_low: Optional[float] = Field(None, description="If a numerical range is printed, its lower end")
    range_high: Optional[float] = None
    marker: Optional[Literal["bonus", "dropped"]] = Field(None, description="Only if printed on the key")
    printed_difficulty: Optional[Difficulty] = None
    confidence: float = Field(0.95, ge=0, le=1)


class AnswerKeyPageOutput(_Out):
    page_kind: Literal["answer_key", "other", "blank"] = "answer_key"
    entries: List[KeyEntry] = Field(default_factory=list)
    more: bool = Field(False, description="True if you stopped at the requested limit and more entries "
                                          "follow on this page")


class QuestionPageResult(QuestionPageOutput):
    page_no: int = Field(..., description="N from the page's label \"Page N of M\"")


class QuestionBatchOutput(_Out):
    pages: List[QuestionPageResult] = Field(default_factory=list, description="One entry per page, in order")


class AnswerKeyPageResult(AnswerKeyPageOutput):
    page_no: int = Field(..., description="N from the page's label \"Page N of M\"")


class AnswerKeyBatchOutput(_Out):
    pages: List[AnswerKeyPageResult] = Field(default_factory=list, description="One entry per page, in order")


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

For each question, in reading order (top to bottom; a two-column page: left column first):
- printed_number: the number exactly as printed. Numbering may restart at 1 in each section; never
  renumber. If the page starts with the rest of a question from the previous page, include it first
  with continues_from_previous_page = true and the number if shown.
- section: the section heading the question sits under, copied exactly as printed (e.g. "PHY_B",
  "Section B", "Part II - Chemistry"), when a heading appears above it on this page; else omit it.
- subject: Physics / Chemistry / Mathematics from the nearest heading above it (a heading such as
  "PHY_B" or "CHEM_A" names the subject too), else null.
- question_type: mcq_single if it has options A-D (or 1-4 / a-d: map them to A-D), numerical if it
  asks for a numeric value, else null.
- options: the option texts, else null.
- has_diagram / diagram_bbox: any figure, graph or circuit belonging to the question.
- printed_difficulty: only if a difficulty label is printed next to the question. Never judge it.
- subtopic: choose exactly one from the list given, or null if none fits.
A page may hold instructions AND questions: list the questions. Set page_kind to instructions /
blank / other only for pages with no questions at all.
If the page prints the marking scheme (e.g. "Each question carries 1 mark. No negative marking",
"+4 for correct, -1 for wrong"), set marking: correct = marks for a right answer, incorrect = the
marks for a wrong one (0 when there is no negative marking, -1 for "minus one"). Omit it otherwise.
When the request limits how many questions to list, stop after that many and set more = true if
further questions follow on the page."""

KEY_SYSTEM = f"""You read ONE scanned page of an answer key for a JEE-style paper.

{COMMON_RULES}

List every question number and its answer exactly as printed. Copy only the answer, never the
explanation or working printed under it:
- printed_number: as printed; numbering may restart at 1 in each section.
- section: the section heading above the entry exactly as printed (e.g. "CHEM_B"), when the key
  is split into sections; omit it otherwise.
- answers: for a multiple-choice question, ONLY the option letter(s), e.g. ["C"] for "C - 5"
  (never the option's text or value; map 1-4 to A-D only if the key clearly uses 1-4 for
  options). For a numerical question, the number. Several answers only if the key lists several
  correct options.
- range_low / range_high: when a numerical answer is printed as a range, e.g. "2.5 to 2.6".
- marker: "bonus" or "dropped" only when printed (e.g. "Bonus", "Dropped", "*" explained as bonus).
- subject: when the key is split into Physics / Chemistry / Mathematics parts (a heading such as
  "PHY_B" names the subject).
Set page_kind to other / blank for pages without a key.
When the request limits how many entries to list, stop after that many and set more = true if
further entries follow on the page."""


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


def needs_reading(p: m.SourcePage) -> bool:
    """Never read, failed, or only partly read."""
    return p.extraction is None or bool((p.extraction or {}).get("incomplete"))


def pages_to_read(doc: m.SourceDocument, force: bool = False,
                  only_pages: Optional[List[int]] = None) -> List[m.SourcePage]:
    """The pages a run would send to the AI (for progress totals)."""
    if doc.kind == m.DocumentKind.SOLUTION_KEY:
        return []
    return [p for p in doc.pages if (force or needs_reading(p)) and p.quality != m.PageQuality.REJECTED
            and (only_pages is None or p.id in only_pages)]


# ----------------------------------------------------------------------- reading one page

MAX_CALLS_PER_PAGE = 10
PAGE_MAX_TOKENS = 6000  # reply limit for one page call (above the app's default GROQ_MAX_TOKENS)
QUESTION_TOKENS = 190  # rough output tokens for one question (stem, 4 options, box) as compact JSON
KEY_ENTRY_TOKENS = 22  # one answer-key entry
REPLY_OVERHEAD = 80


def batch_size(claude: Claude, is_key: bool) -> int:
    """How many questions (or key entries) to ask for in one reply, so the reply fits the reply
    limit (and a per-minute output cap the provider reported, e.g. Groq's 1,000 tokens/min)."""
    cap = getattr(claude, "output_cap", None)
    budget = min(PAGE_MAX_TOKENS, cap) if isinstance(cap, int) else PAGE_MAX_TOKENS
    per = KEY_ENTRY_TOKENS if is_key else QUESTION_TOKENS
    n = (budget - REPLY_OVERHEAD) // per
    return max(10, min(80, n)) if is_key else max(2, min(15, n))


def _complete_objects(text: str, list_key: str) -> List[str]:
    """The complete JSON objects in the ``list_key`` array of a reply that was cut off (or failed
    a JSON check) part-way: everything up to the first incomplete one."""
    start = text.find(f'"{list_key}"')
    if start < 0:
        return []
    start = text.find("[", start)
    if start < 0:
        return []
    out, depth, obj_start, in_str, esc = [], 0, None, False, False
    for i in range(start + 1, len(text)):
        ch = text[i]
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch == "{":
            if depth == 0:
                obj_start = i
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0 and obj_start is not None:
                out.append(text[obj_start:i + 1])
                obj_start = None
        elif ch == "]" and depth == 0:
            break
    return out


def salvage(text: Optional[str], is_key: bool) -> List[BaseModel]:
    """Complete questions / entries from a partial reply; stops at the first one that does not
    validate."""
    if not text:
        return []
    from app.ai.openai_compat import parse_json  # the provider's lenient JSON reader

    item_model = KeyEntry if is_key else PageQuestion
    items = []
    for raw in _complete_objects(text, "entries" if is_key else "questions"):
        try:
            items.append(item_model.model_validate(parse_json(raw)))
        except (ValueError, ValidationError):
            break
    return items


def _item_key(item: dict, is_key: bool) -> tuple:
    if is_key:
        # The same entry may come back with its heading written differently ("CHEM_A" /
        # "CHEM_A (20 questions)") or without a subject in a later part: compare cleaned headings.
        from app.services.paper_import import _norm_label, clean_label  # local: paper_import imports this module
        section = _norm_label(clean_label(item.get("section"))) or _norm_label(item.get("subject"))
        return (section, str(item.get("printed_number") or "").strip().rstrip("."))
    stem = " ".join((item.get("stem") or "").split())[:40].lower()
    return (item.get("printed_number"), stem)


def _continue_note(items: List[dict], is_key: bool) -> str:
    last = items[-1]
    where = f" under the heading {last['section']!r}" if last.get("section") else ""
    if is_key:
        return (f"You have already listed {len(items)} entries from this page, the last being "
                f"{last.get('printed_number')!r}{where}. Continue with the entries AFTER it; do not repeat any.")
    start = " ".join((last.get("stem") or "").split())[:60]
    return (f"You have already listed {len(items)} question(s) from this page; the last was number "
            f"{last.get('printed_number')!r}{where}, starting {start!r}. Continue with the questions AFTER it, "
            "in reading order; do not repeat any. A question continuing from the previous page was already listed.")


class PageReadError(Exception):
    def __init__(self, exc: ClaudeUnavailable, items: List[dict]):
        super().__init__(exc.reason)
        self.exc = exc
        self.items = items


def read_page(db: Session, claude: Claude, *, system: str, image: dict, prompt: str, is_key: bool,
              ids: dict, on_part: Optional[Callable[[int], None]] = None) -> dict:
    """Read one page, in as many replies as it takes: each reply lists at most ``batch_size``
    items and the next one continues after the last. A reply cut off at the token limit keeps its
    complete items (and the next asks for fewer). Returns the page's extraction dict; raises
    PageReadError when the page could not be read at all."""
    model = AnswerKeyPageOutput if is_key else QuestionPageOutput
    list_key = "entries" if is_key else "questions"
    task = "paper_key" if is_key else "paper_page"
    limit = batch_size(claude, is_key)
    items: List[dict] = []
    seen: set = set()
    page_kind, header, calls, salvaged = None, None, 0, 0
    marking: Optional[dict] = None
    last_exc: Optional[ClaudeUnavailable] = None
    while calls < MAX_CALLS_PER_PAGE:
        calls += 1
        if on_part is not None and calls > 1:
            on_part(calls)
        text = prompt + f"\nList at most {limit} {list_key} in this reply."
        if items:
            text += "\n" + _continue_note(items, is_key)
        try:
            out = claude.structured(system=system, content=[image, {"type": "text", "text": text}],
                                    output_model=model, max_tokens=PAGE_MAX_TOKENS)
        except ClaudeUnavailable as exc:
            ledger.record_failure(db, task, exc, model=claude.model, **ids)
            last_exc = exc
            if exc.fatal:
                raise PageReadError(exc, items)
            got = salvage(exc.partial, is_key)
            if not got:
                if exc.status in ("truncated", "invalid") and limit > 1:
                    limit = max(1, limit // 2)  # ask for fewer items per reply and try again
                    continue
                raise PageReadError(exc, items)
            new, more = got, True
            salvaged += len(got)
            limit = max(1, min(limit, len(got)))  # that many fitted: ask for no more next time
        else:
            ledger.record(db, task, usage=out.usage, model=claude.model, **ids)
            page_kind = page_kind or out.output.page_kind
            if not is_key and header is None:
                header = out.output.section_header
            if not is_key and marking is None and getattr(out.output, "marking", None) is not None:
                marking = out.output.marking.model_dump()
            new, more = getattr(out.output, list_key), out.output.more
        fresh = []
        for it in new:
            d = it.model_dump(mode="json")
            k = _item_key(d, is_key)
            if k not in seen:
                seen.add(k)
                fresh.append(d)
        items += fresh
        if not fresh or not more:
            break
    else:
        if last_exc is not None and not items:
            raise PageReadError(last_exc, items)
    result = {"page_kind": page_kind or (("answer_key" if is_key else "questions") if items else "other"),
              list_key: items, "calls": calls}
    if not is_key:
        result["section_header"] = header.value if hasattr(header, "value") else header
        if marking and marking.get("correct") is not None:
            result["marking"] = marking
    if salvaged:
        result["salvaged"] = salvaged
    return result


# --------------------------------------------------------------- several pages in one call

BATCH_NOTE = """

THIS REQUEST HOLDS {n} CONSECUTIVE PAGES. Each page image comes right after its label "Page N of M".
Read every page exactly as if it had been sent alone, applying all of the rules above to each page
separately: boxes are fractions of THAT page; a question that runs from one page onto the next is
listed on both pages, with continues_on_next_page on the first and continues_from_previous_page on
the second, exactly as for single pages. Reply with {{"pages": [...]}}: one object per page, in page
order, each with page_no = N from its label plus that page's own fields."""

ReadyPage = Tuple[m.SourcePage, dict]  # (page, image block)


def _page_extraction(out: BaseModel, is_key: bool, batched: int) -> dict:
    """One page's result from a batched reply, in the same shape ``read_page`` returns."""
    list_key = "entries" if is_key else "questions"
    items, seen = [], set()
    for it in getattr(out, list_key):
        d = it.model_dump(mode="json")
        k = _item_key(d, is_key)
        if k not in seen:
            seen.add(k)
            items.append(d)
    result = {"page_kind": out.page_kind or (("answer_key" if is_key else "questions") if items else "other"),
              list_key: items, "calls": 1, "batched": batched}
    if not is_key:
        header = out.section_header
        result["section_header"] = header.value if hasattr(header, "value") else header
        if out.marking is not None and out.marking.correct is not None:
            result["marking"] = out.marking.model_dump()
    return result


def read_batch(db: Session, claude: Claude, *, system: str, group: List[ReadyPage], doc: m.SourceDocument,
               is_key: bool, subtopics: List[str], ids: dict) -> Dict[int, dict]:
    """Read several consecutive pages in ONE call. Returns {page id: extraction} for the pages that
    came back complete: listed, not cut off and not stopped at the per-page limit (``more``). The
    caller reads any other page of the group on its own. A cut-off reply keeps the pages that were
    complete before the cut. Raises PageReadError only for a fatal error (e.g. daily quota)."""
    n = len(group)
    page_model = AnswerKeyPageResult if is_key else QuestionPageResult
    model = AnswerKeyBatchOutput if is_key else QuestionBatchOutput
    list_key = "entries" if is_key else "questions"
    what = "answer key" if is_key else "question paper"
    content: List[dict] = []
    for page, image in group:
        content += [{"type": "text", "text": f"Page {page.page_no} of {doc.page_count} of the {what}:"}, image]
    tail = [] if is_key else ["Subtopics to choose from: " + "; ".join(subtopics)]
    tail.append(f"List at most {batch_size(claude, is_key)} {list_key} per page; on a page where you stop "
                "early, set more = true for that page.")
    content.append({"type": "text", "text": "\n".join(tail)})
    task = "paper_key" if is_key else "paper_page"
    try:
        out = claude.structured(system=system + BATCH_NOTE.format(n=n), content=content, output_model=model,
                                max_tokens=PAGE_MAX_TOKENS * n)
    except ClaudeUnavailable as exc:
        ledger.record_failure(db, task, exc, model=claude.model, **ids)
        if exc.fatal:
            raise PageReadError(exc, [])
        results = []
        if exc.partial:  # keep the pages that were complete before the reply was cut off
            from app.ai.openai_compat import parse_json

            for raw in _complete_objects(exc.partial, "pages"):
                try:
                    results.append(page_model.model_validate(parse_json(raw)))
                except (ValueError, ValidationError):
                    break
        log.info("batched read of %d pages failed (%s); %d page(s) kept", n, exc.status, len(results))
    else:
        ledger.record(db, task, usage=out.usage, model=claude.model, **ids)
        results = out.output.pages
    by_no = {page.page_no: page for page, _ in group}
    done: Dict[int, dict] = {}
    for r in results:
        page = by_no.get(r.page_no)
        if page is None or page.id in done or r.more:
            continue  # unknown page, a repeat, or not finished: read that page on its own
        done[page.id] = _page_extraction(r, is_key, n)
    return done


def extract_document(
    db: Session, storage: Storage, claude: Optional[Claude], doc: m.SourceDocument, *, force: bool = False,
    on_page: Optional[Callable[[m.SourcePage], None]] = None,
    on_part: Optional[Callable[[m.SourcePage, int], None]] = None,
    commit: Optional[Callable[[], None]] = None,
    only_pages: Optional[List[int]] = None,
) -> ExtractionResult:
    """Extract every not-yet-extracted, not-rejected page of one document.

    ``on_page`` is told about each page just before it is sent to the AI (live progress).
    ``commit`` is called after every page, so no database transaction stays open while the AI
    is working (a long read must not lock other writers out); without it the session is flushed.
    ``only_pages``: page ids to read (a retry of failed pages)."""
    res = ExtractionResult()
    if doc.kind == m.DocumentKind.SOLUTION_KEY:
        return res  # Phase 2
    save = commit or db.flush
    is_key = doc.kind == m.DocumentKind.ANSWER_KEY
    system = KEY_SYSTEM if is_key else QUESTION_SYSTEM
    subtopics = sorted(subtopic_index())
    todo = [p for p in doc.pages if (force or needs_reading(p)) and (only_pages is None or p.id in only_pages)]
    ids = {"assessment_id": doc.paper_import.assessment_id}

    # Pages ready to send, in order: rejected pages are skipped, a missing image fails its page.
    ready: List[ReadyPage] = []
    for page in todo:
        if page.quality == m.PageQuality.REJECTED:
            res.pages_skipped += 1
            continue
        if claude is None:
            res.waiting += 1
            continue
        try:
            image = _image_block(storage, page.image_uri)
        except (StorageError, FileNotFoundError, OSError) as exc:
            page.error = f"page image could not be read: {exc}"
            res.pages_failed += 1
            save()
            continue
        ready.append((page, image))

    per_call = max(1, int(getattr(claude, "pages_per_call", 1) or 1)) if claude is not None else 1
    announced: set = set()

    def announce(page: m.SourcePage) -> None:
        if on_page is not None and page.id not in announced:
            on_page(page)
        announced.add(page.id)

    def read_one(page: m.SourcePage, image: dict) -> Optional[ClaudeUnavailable]:
        """Read one page on its own; returns the error when it means stop (fatal)."""
        prompt = key_prompt(page, doc) if is_key else question_prompt(page, doc, subtopics)
        announce(page)
        save()  # nothing pending while the AI works
        try:
            page.extraction = read_page(
                db, claude, system=system, image=image, prompt=prompt, is_key=is_key, ids=ids,
                on_part=(lambda n, p=page: on_part(p, n)) if on_part else None)
            page.error = None
            res.pages_done += 1
        except PageReadError as err:
            exc = err.exc
            if err.items:  # part of the page was read: keep it, and say the rest is missing
                page.extraction = {"page_kind": "answer_key" if is_key else "questions",
                                   ("entries" if is_key else "questions"): err.items, "incomplete": True}
                page.error = f"only part of the page was read ({len(err.items)} found): {exc.reason}"
                res.pages_done += 1
            else:
                page.error = f"extraction failed: {exc.reason}"
                res.pages_failed += 1
            if exc.fatal:
                return exc
        save()
        return None

    def stop(exc: ClaudeUnavailable, page: m.SourcePage, rest: List[m.SourcePage]) -> None:
        res.waiting += len(rest)
        res.errors.append(f"stopped: {exc.reason}")
        # The pages after this one were not tried: show them as unread, not as fine.
        for other in rest:
            if not other.extraction:
                other.error = f"not read yet (reading stopped at page {page.page_no}: {exc.reason})"
        save()

    for start in range(0, len(ready), per_call):
        group = ready[start:start + per_call]
        later = [p for p, _ in ready[start + per_call:]]
        singles = group
        if len(group) > 1:
            announce(group[0][0])
            save()
            try:
                got = read_batch(db, claude, system=system, group=group, doc=doc, is_key=is_key,
                                 subtopics=subtopics, ids=ids)
            except PageReadError as err:
                first = group[0][0]
                first.error = f"extraction failed: {err.exc.reason}"
                res.pages_failed += 1
                stop(err.exc, first, [p for p, _ in group[1:]] + later)
                break
            for page, _ in group:
                if page.id in got:
                    announce(page)
                    page.extraction = got[page.id]
                    page.error = None
                    res.pages_done += 1
            save()
            singles = [(p, img) for p, img in group if p.id not in got]
        fatal = None
        for k, (page, image) in enumerate(singles):
            fatal = read_one(page, image)
            if fatal is not None:
                stop(fatal, page, [p for p, _ in singles[k + 1:]] + later)
                break
        if fatal is not None:
            break
    if claude is None and res.waiting:
        res.errors.append("AI not configured: pages left for a later run")
    save()
    return res
