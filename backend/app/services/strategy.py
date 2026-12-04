"""Pre-exam strategy engine (roadmap Step 14).

Transparent rules over the student model; Python decides every number:
  * section order   — subjects by expected marks per minute (mastery × marking ÷ personal pace)
  * time boxes      — minutes per section ∝ questions × personal pace, plus a review buffer;
                      largest-remainder rounding so the boxes sum exactly to the duration
  * time caps       — per-difficulty personal limits (tighter when over-investment is a pattern)
  * two-pass rule   — first pass on strong topics / easy questions, weak topics deferred
  * selection rules — guessing rules derived from the blueprint's marking scheme and the
                      student's own accuracy on fast answers
  * prediction      — expected marks range; recommendations are labelled low-confidence when
                      the history is short
Claude only explains the plan (validated like feedback); a template explanation otherwise.
"""

from __future__ import annotations

import json
import math
from collections import defaultdict
from typing import Dict, List, Optional

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app import crud
from app import models as m
from app.ai import ledger
from app.ai.claude import Claude, ClaudeUnavailable
from app.core.config import Settings
from app.data.concepts import label_for_key
from app.schemas.assessment import Blueprint, QuestionType
from app.services.wording import tidy_numbers
from app.services.common import DEFAULT_EXPECTED_SECONDS, is_timed, skill_path, time_ratio
from app.services.context_builder import Context, build_strategy_context, prompt_overhead
from app.services.feedback import _NUMBER, _IDS, _fmt, time_issues, time_numbers  # same checker as feedback
from app.services import navigation
from app.services.memory import TRAIT_THRESHOLDS

DIFFICULTY_MIX = {"easy": 0.3, "medium": 0.5, "hard": 0.2}  # assumed paper mix for planning
PRIOR_MASTERY = 0.5


# ------------------------------------------------------------------------------- inputs


def _subject_states(db: Session, student_id: str) -> Dict[str, m.SkillState]:
    return {s.skill_key: s for s in db.scalars(
        select(m.SkillState).where(m.SkillState.student_id == student_id, m.SkillState.level == m.SkillLevel.SUBJECT))}


def _fast_answer_accuracy(db: Session, student_id: str, limit: int = 5) -> Optional[dict]:
    """Accuracy on answers given in under 35% of the benchmark time, over the last few sittings."""
    sittings = list(db.scalars(select(m.Sitting).where(m.Sitting.student_id == student_id)
                               .order_by(m.Sitting.taken_at.desc()).limit(limit)))
    fast = []
    for s in sittings:
        full = crud.get_sitting(db, s.id)
        if not is_timed(full):
            continue  # homework speed is not exam speed
        for a in full.attempts:
            if a.student_answer is not None and a.question.question_type == QuestionType.MCQ_SINGLE and time_ratio(a) < 0.35:
                fast.append(bool(a.is_correct))
    if len(fast) < 5:
        return None
    return {"answers": len(fast), "accuracy": round(sum(fast) / len(fast), 2)}


def _largest_remainder(weights: Dict[str, float], total: int, minimum: int = 1) -> Dict[str, int]:
    """Integer split of `total` proportional to weights, each ≥ minimum, summing exactly to total."""
    keys = list(weights)
    base_total = total - minimum * len(keys)
    wsum = sum(weights.values()) or 1.0
    raw = {k: base_total * weights[k] / wsum for k in keys}
    alloc = {k: minimum + int(math.floor(v)) for k, v in raw.items()}
    leftover = total - sum(alloc.values())
    for k in sorted(keys, key=lambda k: raw[k] - math.floor(raw[k]), reverse=True)[:leftover]:
        alloc[k] += 1
    return alloc


# --------------------------------------------------------------------------------- plan


def _recent_navigation(db: Session, student_id: str, limit: int = 5) -> List[dict]:
    """Navigation summaries of the student's latest timed tests, newest first."""
    rows = db.execute(
        select(m.SessionDigest.metrics, m.Assessment.blueprint)
        .join(m.Sitting, m.Sitting.id == m.SessionDigest.sitting_id)
        .join(m.Assessment, m.Assessment.id == m.Sitting.assessment_id)
        .where(m.Sitting.student_id == student_id)
        .order_by(m.Sitting.taken_at.desc())
    ).all()
    out = []
    for metrics, bp in rows:
        if (bp or {}).get("kind") == "homework":
            continue  # homework order is not exam navigation
        nav = (metrics or {}).get("navigation")
        if nav:
            out.append(nav)
        if len(out) >= limit:
            break
    return out


def _question_picks(db: Session, student_id: str, paper: m.Assessment, section_order: List[str]) -> dict:
    """Per-question first/second-pass picks for an upcoming paper, from the student's mastery.

    Mastery is read at the most specific level with enough evidence (subtopic, then topic, then
    subject, each needing 3+ attempts); otherwise the prior. Every number here is Python's."""
    states = {s.skill_key: s for s in db.scalars(select(m.SkillState).where(m.SkillState.student_id == student_id))}

    def mastery(q: m.Question):
        for level in ("subtopic", "topic", "subject"):
            st = states.get(skill_path(q, level))
            if st and st.attempts >= 3:
                return st.mastery, level
        return PRIOR_MASTERY, "prior"

    rank = {sec: i for i, sec in enumerate(section_order)}
    first, second = [], []
    for q in sorted(paper.questions, key=lambda q: (rank.get(q.section_id, 99), q.question_id)):
        mval, level = mastery(q)
        diff = q.difficulty.value
        if diff == "hard" or mval < 0.45:
            second.append(q.question_id)
        elif (diff == "easy" and mval >= 0.45) or mval >= 0.6:
            first.append(q.question_id)
    return {"assessment_id": paper.id, "first_pass": first, "second_pass": second,
            "rule": "First pass: easy questions, and medium ones from topics you get right at least 60% of the "
                    "time. Second pass: hard questions and topics below 45%. Everything else in between."}


def build_plan(db: Session, student_id: str, blueprint: Blueprint, paper: Optional[m.Assessment] = None) -> dict:
    states = _subject_states(db, student_id)
    behaviour = db.get(m.BehaviorProfile, student_id)
    traits = {k: (v or {}).get("score") for k, v in (behaviour.traits if behaviour else {}).items()}
    sittings = behaviour.sittings_count if behaviour else 0
    student = crud.get_student(db, student_id)
    previous = (student.profile or {}).get("strategy_feedback")

    def high(trait: str) -> bool:
        return (traits.get(trait) or 0) >= TRAIT_THRESHOLDS[trait]

    # Per-subject numbers.
    subjects: Dict[str, dict] = {}
    for sec in blueprint.sections:
        subj = sec.subject.value
        st = states.get(subj)
        mastery = st.mastery if st and st.attempts >= 5 else PRIOR_MASTERY
        pace = (st.avg_time_ratio if st and st.avg_time_ratio else 1.0)
        benchmark = sum(DEFAULT_EXPECTED_SECONDS[d] * w for d, w in DIFFICULTY_MIX.items()) + (
            30 if sec.question_type == QuestionType.NUMERICAL else 0)
        s = subjects.setdefault(subj, {"mastery": round(mastery, 3), "pace": round(pace, 2), "questions": 0,
                                       "seconds_per_question": 0.0, "sections": []})
        s["questions"] += sec.num_questions
        s["seconds_per_question"] += benchmark * pace * sec.num_questions
        s["sections"].append(sec)
    for s in subjects.values():
        s["seconds_per_question"] = round(s["seconds_per_question"] / s["questions"])
        correct, wrong = s["sections"][0].marking.correct, -s["sections"][0].marking.incorrect
        s["marks_per_question"] = round(s["mastery"] * correct - (1 - s["mastery"]) * wrong, 2)
        s["marks_per_minute"] = round(60 * s["marks_per_question"] / s["seconds_per_question"], 3)

    order = sorted(subjects, key=lambda k: (-subjects[k]["marks_per_minute"], k))

    # Time boxes (minutes), summing exactly to the duration.
    review = 5 if high("negative_review") else 10
    work = blueprint.duration_minutes - review
    section_weights = {}
    for subj in order:
        for sec in subjects[subj]["sections"]:
            factor = 1.2 if sec.question_type == QuestionType.NUMERICAL else 1.0
            section_weights[sec.section_id] = sec.num_questions * subjects[subj]["seconds_per_question"] * factor
    minutes = _largest_remainder(section_weights, work)
    section_plan = []
    for subj in order:
        for sec in subjects[subj]["sections"]:
            section_plan.append({"section_id": sec.section_id, "subject": subj, "question_type": sec.question_type.value,
                                 "questions": sec.num_questions, "minutes": minutes[sec.section_id]})

    # Personal time caps per difficulty (seconds, rounded to 10 s).
    pace_all = sum(subjects[s]["pace"] * subjects[s]["questions"] for s in subjects) / sum(
        subjects[s]["questions"] for s in subjects)
    factor = min(1.8, max(1.2, 1.3 * pace_all))
    if high("overinvestment"):
        factor = max(1.1, factor * 0.85)
    caps = {d: int(round(DEFAULT_EXPECTED_SECONDS[d] * factor, -1)) for d in DEFAULT_EXPECTED_SECONDS}

    # Weak / strong topics for the two-pass rule.
    topics = list(db.scalars(select(m.SkillState).where(
        m.SkillState.student_id == student_id, m.SkillState.level == m.SkillLevel.TOPIC, m.SkillState.attempts >= 3)))
    weak = [t.skill_key for t in sorted(topics, key=lambda t: t.mastery) if t.mastery < 0.45][:6]
    strong = [t.skill_key for t in sorted(topics, key=lambda t: -t.mastery) if t.mastery >= 0.7][:6]

    # Guessing rules from the marking scheme (+correct / −incorrect) and the student's own data.
    mcq = next((s for s in blueprint.sections if s.question_type == QuestionType.MCQ_SINGLE), None)
    num = next((s for s in blueprint.sections if s.question_type == QuestionType.NUMERICAL), None)
    rules: List[dict] = []
    if mcq:
        c, w = mcq.marking.correct, -mcq.marking.incorrect
        ev = {k: round((c - w * (3 - k)) / (4 - k), 2) for k in (0, 1, 2)}  # eliminate k of 4 options
        fast = _fast_answer_accuracy(db, student_id)
        own_ev = round(fast["accuracy"] * c - (1 - fast["accuracy"]) * w, 2) if fast else None
        rules.append({"id": "mcq_guessing", "rule": "Answer an MCQ you cannot solve only after ruling out at least one option.",
                      "numbers": {"expected_marks_random_guess": ev[0], "after_eliminating_one": ev[1],
                                  "after_eliminating_two": ev[2], "your_fast_answer_accuracy": fast and fast["accuracy"],
                                  "your_fast_answer_expected_marks": own_ev}})
    if num:
        rules.append({"id": "numerical_no_blind_guess",
                      "rule": ("Never enter a numerical answer you have not worked out"
                               + (f": a wrong one costs {-num.marking.incorrect:g} mark." if num.marking.incorrect else ".")),
                      "numbers": {"penalty": -num.marking.incorrect}})
    rules.append({"id": "two_pass", "rule": "First pass: easy questions and strong topics. Mark anything that stalls at half your cap; return in the second pass.",
                  "numbers": {"stall_after_seconds": {d: caps[d] // 2 for d in caps}}})
    if weak:
        rules.append({"id": "defer_weak_topics", "rule": "Leave questions from your weakest topics for the second pass.",
                      "numbers": {"topics": len(weak)}, "topics": [label_for_key(k) for k in weak]})

    warnings = []
    trait_warnings = {
        "overinvestment": "You often sink long stretches into questions that end wrong or blank — respect your caps.",
        "premature_skipping": "You drop easy questions too quickly — give each at least a full read and a first step.",
        "repeated_revisiting": "You reopen many questions — decide on the second visit, not the fifth.",
        "negative_review": "You have changed correct answers to wrong ones — only change an answer if you find a concrete error.",
        "fatigue": "Your accuracy drops late in the paper — take a 30-second reset at each section change.",
        "subject_switching": "You often leave a question quickly, unanswered, to jump subjects — finish a section block before switching.",
    }
    for trait, text in trait_warnings.items():
        if high(trait):
            warnings.append({"trait": trait, "score": round(traits[trait], 2), "warning": text})
    if previous and previous.get("time_cap_adherence") is not None and previous["time_cap_adherence"] < 0.7:
        warnings.append({"trait": "previous_plan", "score": previous["time_cap_adherence"],
                         "warning": "Last time you stayed within your time caps on too few questions — this plan's caps matter most."})

    # Prediction: questions reachable in the time box × expected marks per question.
    expected, attempted = 0.0, 0
    for sec in section_plan:
        s = subjects[sec["subject"]]
        reach = min(sec["questions"], int(sec["minutes"] * 60 / s["seconds_per_question"]))
        attempted += reach
        expected += reach * s["marks_per_question"]
    confidence = "low" if sittings < 2 else ("medium" if sittings < 4 else "high")
    margin = {"low": 0.2, "medium": 0.12, "high": 0.08}[confidence] * blueprint.max_marks
    predicted = {"marks": round(expected), "low": max(-blueprint.max_marks, round(expected - margin)),
                 "high": min(blueprint.max_marks, round(expected + margin)), "questions_attempted": attempted,
                 "max_marks": blueprint.max_marks}

    plan = {
        "duration_minutes": blueprint.duration_minutes,
        "section_order": order,
        "sections": section_plan,
        "review_minutes": review,
        "time_caps_seconds": caps,
        "rules": rules,
        "warnings": warnings,
        "weak_topics": weak,
        "strong_topics": strong,
        "subjects": {k: {kk: v[kk] for kk in ("mastery", "pace", "seconds_per_question", "marks_per_question", "marks_per_minute")}
                     for k, v in subjects.items()},
    }
    nav = _recent_navigation(db, student_id)
    usual = navigation.usual_start(nav)
    if usual:
        plan["usual_start"] = usual
    if paper is not None:
        plan["question_picks"] = _question_picks(db, student_id, paper, [s["section_id"] for s in section_plan])
    check_plan(plan, blueprint)
    rationale = [
        f"Order: {', '.join(order)} — by expected marks per minute from your mastery and pace.",
        f"{work} minutes split across sections in proportion to questions × your pace; {review} minutes kept for review.",
        f"Caps are {factor:.2f}x the benchmark times" + (" (tightened for over-investment)." if high("overinvestment") else "."),
    ]
    if usual and usual != order[0]:
        rationale.append(f"You usually start with {usual}; this plan starts with {order[0]} because it earns you "
                         f"more marks per minute.")
    return {"plan": plan, "predicted": predicted, "confidence": confidence, "based_on": sittings, "rationale": rationale}


def check_plan(plan: dict, blueprint: Blueprint) -> None:
    """Hard constraints: the time boxes add up to the duration and match the blueprint."""
    total = sum(s["minutes"] for s in plan["sections"]) + plan["review_minutes"]
    if total != blueprint.duration_minutes:
        raise ValueError(f"time boxes sum to {total}, not {blueprint.duration_minutes}")
    if sorted(s["section_id"] for s in plan["sections"]) != sorted(s.section_id for s in blueprint.sections):
        raise ValueError("plan sections do not match the blueprint")
    if any(s["minutes"] < 1 for s in plan["sections"]):
        raise ValueError("every section needs at least one minute")


# --------------------------------------------------------------------------- explanation


class RuleExplanation(BaseModel):
    model_config = ConfigDict(extra="forbid")
    rule_id: str
    why: str


class StrategyExplanation(BaseModel):
    model_config = ConfigDict(extra="forbid")
    overview: str
    rules: List[RuleExplanation] = Field(..., max_length=8)
    closing: str


SYSTEM = """You are a JEE coach explaining a pre-exam plan to a student.
The plan was computed from the student's own history; do not change it or add new numbers.
Explain why each rule fits this student, quoting only numbers that appear in the plan or
context. Write accuracy as a percentage (0.78 is "78%") and marks as whole numbers (197.0 is
"197"); never show a raw fraction such as 0.779. Use the rule ids given. Be brief, concrete and
encouraging; address the student as "you"."""


def _allowed_numbers(*objs) -> set:
    allowed = {str(n) for n in range(0, 11)}

    def walk(o):
        if isinstance(o, bool) or o is None:
            return
        if isinstance(o, (int, float)):
            for v in (o, round(o), round(o, 1), round(o, 2), o * 100 if 0 < abs(o) <= 1 else o, o / 60 if o >= 60 else o):
                allowed.add(_fmt(v))
                allowed.add(_fmt(round(v)))
        elif isinstance(o, dict):
            [walk(v) for v in o.values()]
        elif isinstance(o, list):
            [walk(v) for v in o]
        elif isinstance(o, str):
            [walk(float(n)) for n in _NUMBER.findall(_IDS.sub(" ", o))]

    for o in objs:
        walk(o)
    return allowed


def validate_explanation(out: StrategyExplanation, plan: dict, ctx: Context,
                         shown: Optional[dict] = None) -> List[str]:
    """`shown` holds the other parts of the prompt (predicted, rationale, confidence): the model
    may quote any number it was given, so those count as allowed too."""
    issues = []
    rule_ids = {r["id"] for r in plan["rules"]}
    unknown = sorted({r.rule_id for r in out.rules} - rule_ids)
    if unknown:
        issues.append(f"unknown rule ids: {unknown}")
    allowed = _allowed_numbers(plan, ctx.blocks, shown or {})
    secs, mins = time_numbers(plan, ctx.blocks, shown or {})
    for text in [out.overview, out.closing, *[r.why for r in out.rules]]:
        for n in _NUMBER.findall(_IDS.sub(" ", text)):
            if _fmt(float(n)) not in allowed:
                issues.append(f"number {n} is not in the plan: \"{text[:80]}\"")
        issues += time_issues(text, secs, mins, "plan")
    return issues


def tidy_explanation(e: dict) -> dict:
    """0.779 → 78%, 197.0 → 197 in what the student reads (checked numbers stay the same)."""
    return {"overview": tidy_numbers(e["overview"]),
            "rules": [{**r, "why": tidy_numbers(r["why"])} for r in e["rules"]],
            "closing": tidy_numbers(e["closing"])}


def template_explanation(result: dict) -> dict:
    plan = result["plan"]
    return {
        "overview": (f"Start with {plan['section_order'][0]}, keep {plan['review_minutes']} minutes for review, "
                     f"and stick to your personal time caps."),
        "rules": [{"rule_id": r["id"], "why": r["rule"]} for r in plan["rules"]],
        "closing": " ".join(result["rationale"]),
    }


def _shown(result: dict) -> dict:
    return {k: result[k] for k in ("plan", "predicted", "confidence", "rationale")}


def _plan_text(result: dict) -> str:
    return "Plan (JSON):\n" + json.dumps(_shown(result), separators=(",", ":"), default=str)


CONTEXT_HEADER = "\n\nStudent context (JSON):\n"


def build_context(db: Session, settings: Settings, student_id: str, blueprint: Blueprint, result: dict) -> Context:
    """Strategy context sized so the WHOLE prompt (system text, output schema, the plan JSON and
    the context) stays within ``prompt_token_budget``."""
    reserved = prompt_overhead(SYSTEM, StrategyExplanation, _plan_text(result), CONTEXT_HEADER)
    return build_strategy_context(db, student_id, blueprint, settings.prompt_token_budget, reserved)


def generate(db: Session, claude: Optional[Claude], settings: Settings, student_id: str, blueprint: Blueprint,
             exam_label: Optional[str] = None, paper: Optional[m.Assessment] = None) -> m.Strategy:
    crud.get_student(db, student_id)
    result = build_plan(db, student_id, blueprint, paper)
    ctx = build_context(db, settings, student_id, blueprint, result)
    explanation, source = None, "template"
    if claude is not None:
        problems = None
        shown = _shown(result)
        for attempt in (1, 2):
            text = _plan_text(result) + CONTEXT_HEADER + json.dumps(ctx.blocks, separators=(",", ":"), default=str)
            if problems:
                text += "\n\nYour previous answer was rejected:\n- " + "\n- ".join(problems)
            try:
                res = claude.structured(system=SYSTEM, content=[{"type": "text", "text": text}], output_model=StrategyExplanation)
            except ClaudeUnavailable as exc:
                ledger.record_failure(db, "strategy", exc, model=claude.model, student_id=student_id, context_tokens=ctx.tokens)
                if exc.fatal:
                    break
                continue
            problems = validate_explanation(res.output, result["plan"], ctx, shown)
            ledger.record(db, "strategy", usage=res.usage, model=claude.model, student_id=student_id,
                          context_tokens=ctx.tokens, status="ok" if not problems else "invalid",
                          detail="; ".join(problems)[:1000] or None)
            if not problems:
                explanation, source = res.output.model_dump(), "ai"
                break
    if explanation is None:
        explanation = template_explanation(result)
    explanation = tidy_explanation(explanation)

    db.execute(update(m.Strategy).where(m.Strategy.student_id == student_id, m.Strategy.status == "pending")
               .values(status="superseded"))
    row = m.Strategy(
        student_id=student_id, exam_label=exam_label, blueprint=blueprint.model_dump(mode="json"),
        plan=result["plan"], rationale=result["rationale"], predicted=result["predicted"],
        explanation=explanation, confidence=result["confidence"], source=source, status="pending",
        based_on_sittings=result["based_on"],
    )
    db.add(row)
    db.flush()
    return row


def strategy_dict(s: m.Strategy) -> dict:
    return {
        "id": s.id, "exam_label": s.exam_label, "created_at": s.created_at.isoformat(), "status": s.status,
        "confidence": s.confidence, "source": s.source, "based_on_sittings": s.based_on_sittings,
        "plan": s.plan, "predicted": s.predicted, "rationale": s.rationale, "explanation": s.explanation,
        "evaluation": s.evaluation,
    }
