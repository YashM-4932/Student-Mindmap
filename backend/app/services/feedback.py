"""Post-exam feedback (roadmap Step 13).

1. The deterministic pipeline (analytics + memory) has already run for the sitting.
2. A bounded context is built (Step 12).
3. Claude writes findings that must cite question ids / insight ids from that context.
4. The output is validated: shape (structured output), references (ids must exist in the
   context), evidence (non-positive findings must cite something) and numbers (only numbers
   present in the context, or simple conversions of them, may appear in the prose).
5. One retry with the validation errors; otherwise a deterministic template report.

All metrics in the final report are copied from Python-computed fields; Claude only explains.
"""

from __future__ import annotations

import json
import re
from typing import Dict, List, Literal, Optional, Set, Tuple

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import models as m
from app.ai import ledger
from app.ai.claude import Claude, ClaudeUnavailable
from app.core.config import Settings
from app.services.context_builder import Context, build_feedback_context, prompt_overhead
from app.services.wording import tidy_numbers

FindingType = Literal[
    "conceptual_gap", "computational_slip", "method_inefficiency", "time_management",
    "approach_thrashing", "risky_guess", "submission_error", "positive_pattern",
]


class Finding(BaseModel):
    model_config = ConfigDict(extra="forbid")

    type: FindingType
    question_ids: List[str]
    insight_ids: List[int]
    finding: str
    recommendation: str


class FeedbackOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    summary: str
    findings: List[Finding] = Field(..., max_length=5)
    next_steps: List[str] = Field(..., max_length=3)


SYSTEM = """You are an experienced JEE coach writing post-exam feedback for one student.

Use ONLY the facts in the context JSON you are given.
1. Every finding except positive_pattern and time_management must list at least one question_id
   or insight_id from the context. A finding about specific questions lists their question_ids;
   one that relies on a recurring pattern lists its insight_ids. Use only ids that appear in the
   context.
2. Do not calculate, round or invent numbers. Copy a number only exactly as it appears in the
   context (marks, accuracy, seconds, counts). Never write approximations such as "over 500
   seconds" or ratios such as "2x the time", and never state a subject's or section's maximum
   marks unless that exact figure is in the context. When unsure, describe it in words.
   Write accuracy and mastery as percentages (0.78 is "78%") and whole marks without decimals
   (197.0 is "197"); never show a raw fraction such as 0.779 to the student.
3. Cover, where the evidence supports it: conceptual mistakes, calculation slips, inefficient
   approaches, time management and positive patterns. Leave a category out rather than speculate.
4. tested_topics lists every topic in this test with the student's mastery so far; profile.weak_topics
   are weak topics this test did not cover. Prefer what this test showed: this_test gives the
   questions, answered and correct counts per topic. Never call a topic weak, a gap or something
   to revise when every question in it was answered correctly in this test, and never cite a
   correctly answered question as a conceptual gap, calculation slip or submission error.
   Recommendations must be specific to this student: what to practise and what to do
   differently in the next exam. When potential_time_savings names a better_approach for a
   question, say which method to use instead (by that name, in plain words).
5. At most 5 findings and 3 next steps. Keep the summary to 2 sentences and each finding and
   recommendation to 1-2 short sentences. Address the student as "you"."""

_NUMBER = re.compile(r"(?<![A-Za-z0-9_.])\d+(?:\.\d+)?")
_IDS = re.compile(r"\b[A-Za-z]+[_-]?\d+[A-Za-z0-9_-]*\b")  # Q14, MOCK_01, S101 — not numeric claims
# A number written with a time unit ("105 s", "90 seconds", "3 minutes", "2.5 min").
_TIMED = re.compile(r"(?<![A-Za-z0-9_.])(\d+(?:\.\d+)?)\s*(seconds?|secs?|s|minutes?|mins?)\b", re.I)
_TEXT_TIMES = re.compile(r"(\d+(?:\.\d+)?)\s*(seconds?|secs?|s|minutes?|mins?)\b", re.I)


def time_numbers(*objs) -> Tuple[Set[str], Set[str]]:
    """(seconds, minutes) values present in the given JSON-like objects.

    A value counts as a time when its key (or an enclosing key) names seconds or minutes, or when
    it is written with a unit inside a string. Each is also converted to the other unit, so
    "546 s" and "9.1 minutes" are both accepted for a 546-second value."""
    secs: Set[str] = {str(n) for n in range(0, 11)}
    mins: Set[str] = {str(n) for n in range(0, 11)}

    def add_seconds(v: float) -> None:
        for x in (v, round(v), round(v, 1)):
            secs.add(_fmt(x))
        for x in (v / 60, round(v / 60), round(v / 60, 1), round(v / 60, 2)):
            mins.add(_fmt(x))

    def add_minutes(v: float) -> None:
        for x in (v, round(v), round(v, 1)):
            mins.add(_fmt(x))
        add_seconds_only(v * 60)

    def add_seconds_only(v: float) -> None:
        for x in (v, round(v)):
            secs.add(_fmt(x))

    def walk(o, unit: Optional[str]) -> None:
        if isinstance(o, bool) or o is None:
            return
        if isinstance(o, (int, float)):
            if unit == "s":
                add_seconds(float(o))
            elif unit == "m":
                add_minutes(float(o))
        elif isinstance(o, dict):
            for k, v in o.items():
                key = str(k).lower()
                walk(v, "s" if "second" in key else ("m" if "minute" in key else unit))
        elif isinstance(o, list):
            for v in o:
                walk(v, unit)
        elif isinstance(o, str):
            for n, u in _TEXT_TIMES.findall(o):
                (add_minutes if u.lower().startswith("m") else add_seconds)(float(n))

    for o in objs:
        walk(o, None)
    return secs, mins


def time_issues(text: str, secs: Set[str], mins: Set[str], label: str) -> List[str]:
    """Numbers quoted with a time unit must be times from the context, not any number that
    happens to appear elsewhere (e.g. "100 s" when the cap is 105 s and 100 is a mark total)."""
    issues = []
    for n, unit in _TIMED.findall(_IDS.sub(" ", text)):
        allowed = mins if unit.lower().startswith("m") else secs
        if _fmt(float(n)) not in allowed:
            issues.append(f"time {n} {unit} is not a time in the {label}: \"{text[:80]}\"")
    return issues


# ---------------------------------------------------------------------------- validation


def _context_numbers(ctx: Context) -> Set[str]:
    allowed: Set[str] = {str(n) for n in range(0, 11)}  # small counts ("two questions") are fine

    def add(x: float) -> None:
        for v in (x, round(x), round(x, 1), round(x, 2)):
            allowed.add(_fmt(v))

    def walk(o) -> None:
        if isinstance(o, bool) or o is None:
            return
        if isinstance(o, (int, float)):
            add(float(o))
            if 0 < o <= 1:  # accuracies → percentages
                add(o * 100)
            if o >= 60:  # seconds → minutes
                add(o / 60)
        elif isinstance(o, dict):
            for v in o.values():
                walk(v)
        elif isinstance(o, list):
            for v in o:
                walk(v)
        elif isinstance(o, str):
            for n in _NUMBER.findall(_IDS.sub(" ", o)):
                add(float(n))

    walk(ctx.blocks)
    return allowed


def _fmt(v: float) -> str:
    v = float(v)
    return str(int(v)) if v.is_integer() else f"{v:g}"


def _context_ids(ctx: Context) -> Tuple[Set[str], Set[int]]:
    text = json.dumps(ctx.blocks)
    qids = set(re.findall(r'"question_id":\s*"([^"]+)"', text))
    insight_ids = {i["insight_id"] for i in ctx.blocks.get("historical_insights", [])}
    return qids, insight_ids


def validate(out: FeedbackOutput, ctx: Context) -> List[str]:
    issues: List[str] = []
    qids, insight_ids = _context_ids(ctx)
    allowed = _context_numbers(ctx)
    prose = [out.summary, *out.next_steps]
    for i, f in enumerate(out.findings, start=1):
        unknown_q = sorted(set(f.question_ids) - qids)
        unknown_i = sorted(set(f.insight_ids) - insight_ids)
        if unknown_q:
            issues.append(f"finding {i}: question ids not in the context: {unknown_q}")
        if unknown_i:
            issues.append(f"finding {i}: insight ids not in the context: {unknown_i}")
        if f.type not in ("positive_pattern", "time_management") and not (f.question_ids or f.insight_ids):
            issues.append(f"finding {i} ({f.type}) cites no question_ids or insight_ids")
        prose += [f.finding, f.recommendation]
    secs, mins = time_numbers(ctx.blocks)
    for text in prose:
        for n in _NUMBER.findall(_IDS.sub(" ", text)):
            if _fmt(float(n)) not in allowed:
                issues.append(f"number {n} does not appear in the context: \"{text[:80]}\"")
        issues += time_issues(text, secs, mins, "context")
    issues += grounding_issues(out, ctx)
    return issues


# Finding types that say something went wrong with the cited questions.
_FAULT_TYPES = ("conceptual_gap", "computational_slip", "submission_error")
_NEGATIVE_TYPES = _FAULT_TYPES + ("approach_thrashing", "risky_guess")
_WEAK_WORDS = re.compile(r"\b(weak\w*|revis\w*|gaps?|struggl\w*|work on|brush up|shaky)\b", re.I)


def _outcomes(ctx: Context) -> Dict[str, str]:
    """question_id → correct | wrong | blank, from every block that states it."""
    found: Dict[str, str] = {}

    def walk(o) -> None:
        if isinstance(o, dict):
            if isinstance(o.get("question_id"), str) and o.get("outcome") in ("correct", "wrong", "blank"):
                found.setdefault(o["question_id"], o["outcome"])
            for v in o.values():
                walk(v)
        elif isinstance(o, list):
            for v in o:
                walk(v)

    walk(ctx.blocks)
    return found


def perfect_topics(ctx: Context) -> List[str]:
    """Names of the topics where every question of this test was answered and correct."""
    names = []
    for t in ctx.blocks.get("tested_topics", []):
        c = t.get("this_test") or {}
        if c.get("questions") and c.get("answered") == c["questions"] and c.get("correct") == c["questions"]:
            names.append(t["topic"].split("/")[-1].strip())
    return [n for n in names if len(n) > 3]


def _sentences(text: str) -> List[str]:
    return [s for s in re.split(r"(?<=[.!?;])\s+", text) if s.strip()]


def grounding_issues(out: FeedbackOutput, ctx: Context) -> List[str]:
    """Claims that contradict this test: a fully correct topic called weak, or a correctly answered
    question cited as a mistake."""
    issues: List[str] = []
    outcomes = _outcomes(ctx)
    perfect = perfect_topics(ctx)

    def mentions(text: str) -> List[str]:
        return [n for n in perfect if re.search(rf"\b{re.escape(n)}\b", text, re.I)]

    for i, f in enumerate(out.findings, start=1):
        if f.type in _FAULT_TYPES:
            right = [q for q in f.question_ids if outcomes.get(q) == "correct"]
            if right:
                issues.append(f"finding {i} ({f.type}) cites {right}, answered correctly in this test")
        if f.type in _NEGATIVE_TYPES:
            for n in mentions(f.finding + " " + f.recommendation):
                issues.append(f"finding {i} ({f.type}) is about {n}, but every {n} question in this test "
                              "was answered correctly")
    for text in [out.summary, *out.next_steps]:
        for sentence in _sentences(text):
            if _WEAK_WORDS.search(sentence):
                for n in mentions(sentence):
                    issues.append(f"calls {n} weak or something to revise, but every {n} question in this test "
                                  f"was answered correctly: \"{sentence[:80]}\"")
    return issues


# ------------------------------------------------------------------------------ assembly


def _metrics(ctx: Context) -> dict:
    a = ctx.blocks["assessment"]
    return {k: a[k] for k in ("score", "subjects", "time_sinks", "first_pass", "final_segment", "potential_time_savings")}


def _saving_rows(ctx: Context) -> Dict[str, dict]:
    return {s["question_id"]: s for s in ctx.blocks["assessment"]["potential_time_savings"]["questions"]}


def _savings(ctx: Context) -> Dict[str, int]:
    return {q: s["estimated_time_saved_seconds"] for q, s in _saving_rows(ctx).items()}


def _better_approaches(rows: Dict[str, dict], question_ids: List[str]) -> List[dict]:
    """The named faster method for each question that has one (from rough work + approaches.py)."""
    out = []
    for q in question_ids:
        s = rows.get(q)
        if s and s.get("better_approach"):
            out.append({"question_id": q, "approach_used": s.get("approach_used"),
                        "better_approach": s["better_approach"]})
    return out


def assemble(out: FeedbackOutput, ctx: Context) -> dict:
    rows = _saving_rows(ctx)
    findings = []
    for f in out.findings:
        item = f.model_dump()
        saved = sum(rows[q]["estimated_time_saved_seconds"] for q in f.question_ids if q in rows)
        if f.type in ("method_inefficiency", "time_management") and saved:
            item["estimated_time_saved_seconds"] = saved  # Python's number, not the model's
            better = _better_approaches(rows, f.question_ids)
            if better:
                item["better_approaches"] = better
        findings.append(item)
    for item in findings:
        item["finding"], item["recommendation"] = tidy_numbers(item["finding"]), tidy_numbers(item["recommendation"])
    return {"summary": tidy_numbers(out.summary), "metrics": _metrics(ctx), "findings": findings,
            "next_steps": [tidy_numbers(s) for s in out.next_steps]}


TEMPLATES = {
    "conceptual_gap": ("A wrong principle or formula in {topics}.",
                       "Revise the underlying concept in {topics} and redo these questions without a time limit."),
    "computational_slip": ("The approach was right but a calculation went wrong.",
                           "Re-check arithmetic and signs in the last steps before submitting."),
    "submission_error": ("Your work (or an earlier answer) was right, but a different answer was submitted.",
                         "Re-read the option or value you enter against your final line before moving on."),
    "method_inefficiency": ("Correct, but far slower than needed.",
                            "Learn the shortcut methods for {topics} so these take less time."),
    "approach_thrashing": ("Several restarts or revisits before a wrong or blank result.",
                           "Commit to one method; if it stalls, mark the question and move on."),
    "risky_guess": ("Fast answers with no visible work, wrong or right by luck.",
                    "With negative marking, only answer when you can eliminate options or have worked it out."),
}


def template_report(ctx: Context) -> dict:
    """Deterministic, evidence-linked fallback built only from Python-computed facts."""
    a = ctx.blocks["assessment"]
    insights = ctx.blocks.get("historical_insights", [])
    pattern_ids = {
        "conceptual_gap": "conceptual_gap", "computational_slip": "computational_slips",
        "method_inefficiency": "method_inefficiency", "risky_guess": "risky_guessing",
        "submission_error": "submission_errors", "approach_thrashing": "overinvestment",
    }
    by_type: Dict[str, List[dict]] = {}
    for p in ctx.blocks.get("problem_attempts", []):
        by_type.setdefault(p["diagnosis"], []).append(p)

    findings = []
    for kind, (finding, rec) in TEMPLATES.items():
        items = by_type.get(kind, [])
        if not items:
            continue
        topics = ", ".join(sorted({p["topic"].split("/")[-1] for p in items}))
        related = [i["insight_id"] for i in insights if i["pattern"] == pattern_ids[kind]]
        rec_text = rec.format(topics=topics)
        if kind == "method_inefficiency":
            better = _better_approaches(_saving_rows(ctx), [p["question_id"] for p in items])
            if better:
                rec_text += " Faster methods: " + "; ".join(
                    f"{b['question_id']}: {b['better_approach'].replace('_', ' ')}" for b in better[:3]) + "."
        findings.append({"type": kind, "question_ids": [p["question_id"] for p in items], "insight_ids": related,
                         "finding": finding.format(topics=topics), "recommendation": rec_text})

    extras: List[dict] = []  # time management and one positive pattern always fit in the 5 findings
    sinks = a["time_sinks"]
    not_visited = a["score"]["not_visited"]
    if sinks or not_visited:
        related = [i["insight_id"] for i in insights if i["pattern"] in ("overinvestment", "fatigue", "repeated_revisiting")]
        extras.append({
            "type": "time_management", "question_ids": [s["question_id"] for s in sinks[:5]], "insight_ids": related,
            "finding": "Time went into a few long questions"
                       + (f" and {not_visited} questions were never opened." if not_visited else "."),
            "recommendation": "Set a personal time cap per question and do a quick first pass over every section.",
        })
    best = max(a["subjects"].items(), key=lambda kv: kv[1]["accuracy"] or 0, default=None)
    if best and best[1]["accuracy"]:
        extras.append({"type": "positive_pattern", "question_ids": [], "insight_ids": [],
                       "finding": f"{best[0]} was your most accurate subject.",
                       "recommendation": f"Start with {best[0]} to bank marks early."})

    # Weak topics from this test first (practice where the student just lost marks), then others.
    # A topic answered fully correctly in this test is never listed as weak, whatever its history.
    perfect = set(perfect_topics(ctx))
    tested = [t for t in ctx.blocks.get("tested_topics", []) if t["mastery"] is not None and t["mastery"] < 0.5]
    others = ctx.blocks.get("profile", {}).get("weak_topics", [])
    weak = [n for n in (t["topic"].split("/")[-1].strip() for t in tested + others) if n not in perfect][:3]
    out = FeedbackOutput(
        summary=(f"You scored {_fmt(a['score']['marks'])} out of {_fmt(a['score']['max_marks'])}, answering "
                 f"{a['score']['attempted']} questions with {a['score']['correct']} correct."),
        findings=[Finding(**f) for f in findings[: 5 - len(extras)] + extras],  # same limits as the AI output
        next_steps=([f"Practise {t}." for t in weak] or ["Keep practising full mocks under exam timing."])[:3],
    )
    return assemble(out, ctx)


# ---------------------------------------------------------------------------- generation


PROMPT_HEADER = "Context for this student's assessment (JSON):\n"


def build_context(db: Session, sitting: m.Sitting, settings: Settings) -> Context:
    """Feedback context sized so the WHOLE prompt (system text, output schema, header and
    context) stays within ``prompt_token_budget``."""
    reserved = prompt_overhead(SYSTEM, FeedbackOutput, PROMPT_HEADER)
    return build_feedback_context(db, sitting, settings.prompt_token_budget, reserved)


def _prompt(ctx: Context, problems: Optional[List[str]]) -> List[dict]:
    # Compact JSON: the context budget is estimated on compact JSON, and indenting added ~40%.
    text = PROMPT_HEADER + json.dumps(ctx.blocks, separators=(",", ":"), default=str)
    if problems:
        text += ("\n\nYour previous answer was rejected for these reasons. Fix them:\n- " + "\n- ".join(problems[:10]))
    return [{"type": "text", "text": text}]


def generate(db: Session, claude: Optional[Claude], settings: Settings, sitting: m.Sitting) -> m.FeedbackReport:
    ctx = build_context(db, sitting, settings)
    ids = {"student_id": sitting.student_id, "assessment_id": sitting.assessment_id}
    report, source, model = None, "template", None
    validation: dict = {"attempts": []}

    if claude is None:
        validation["reason"] = "AI not configured"
    else:
        problems: Optional[List[str]] = None
        for attempt in (1, 2):
            try:
                res = claude.structured(system=SYSTEM, content=_prompt(ctx, problems), output_model=FeedbackOutput)
            except ClaudeUnavailable as exc:
                ledger.record_failure(db, "feedback", exc, model=claude.model, context_tokens=ctx.tokens, **ids)
                validation["attempts"].append({"attempt": attempt, "error": exc.reason})
                if exc.fatal:
                    break
                continue
            problems = validate(res.output, ctx)
            ledger.record(db, "feedback", usage=res.usage, model=claude.model, context_tokens=ctx.tokens,
                          status="ok" if not problems else "invalid", detail="; ".join(problems)[:1000] or None, **ids)
            validation["attempts"].append({"attempt": attempt, "issues": problems})
            if not problems:
                report, source, model = assemble(res.output, ctx), "ai", res.usage.model
                break
        if report is None:
            validation["reason"] = "model output unavailable or invalid after retry"

    if report is None:
        report = template_report(ctx)
    row = db.scalar(select(m.FeedbackReport).where(m.FeedbackReport.sitting_id == sitting.id))
    if row is None:
        row = m.FeedbackReport(sitting_id=sitting.id, student_id=sitting.student_id)
        db.add(row)
    row.source, row.model, row.report = source, model, report
    row.context_stats, row.validation = ctx.stats, validation
    db.flush()
    return row
