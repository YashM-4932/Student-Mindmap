"""Fuse telemetry and rough-work evidence into one diagnosis per question (roadmap Step 7).

Deterministic rules, checked in order (first match wins). Labels are the fixed ``Diagnosis``
set; finer distinctions live in ``rule_id`` (and ``inputs["skip_kind"]`` for blanks), so
downstream consumers (memory, learning loop, frontend) need no new labels.

  blank, never opened, nothing later opened, time ran out  → skipped (R03 out of time)
  blank, never opened, nothing later opened                → skipped (R02 never reached)
  blank, never opened, later questions opened              → skipped (R04 passed over)
  blank, opened among the last with the time run out       → skipped (R06 out of time)
  blank, opened only briefly                               → skipped (R05 deliberate)
  blank after a real attempt                               → skipped (R01 gave up)
  correct + rough work shows a wrong principle             → conceptual_gap (R14)
  correct + very fast + rough work shows no steps          → risky_guess (R13 lucky guess)
  correct + excessive time + non-optimal approach          → method_inefficiency (R10/R11)
  correct + near-benchmark time + non-optimal approach     → method_inefficiency (R15, low confidence)
  incorrect + work reaches the key                         → submission_error (R20)
  incorrect + a correct answer was saved earlier           → submission_error (R32)
  incorrect + long dwell + several abandoned starts        → approach_thrashing (R21)
  incorrect + wrong principle/formula                      → conceptual_gap (R22/R24)
  incorrect + right approach + execution mistake           → computational_slip (R23)
  incorrect + fast + no visible work                       → risky_guess (R25/R30)
  incorrect + long dwell + revisits                        → approach_thrashing (R31)
  incorrect + switched between several wrong answers       → approach_thrashing / risky_guess (R33)
  incorrect + readable work, error type undetermined       → insufficient_evidence (R26)
  otherwise                                                → insufficient_evidence (R39)

Rough work counts only when its analysis is trusted (status `analyzed`); every analysed page
of a question is merged, not just the first. Unreadable or missing rough work leaves
telemetry-only rules, with lower confidence. Raw evidence stays on the attempt and rough-work
rows; the diagnosis stores the rule id, the inputs it used and a confidence, so every label
can be audited. Diagnoses below `memory_confidence_threshold` are kept but marked ineligible
for long-term memory.

Out of scope: marking schemes (partial / negative marks) do not change the label; exam
analytics applies them when it counts marks.
"""

from __future__ import annotations

import math
import re
from statistics import mean
from typing import Dict, List, Optional, Tuple

from sqlalchemy import select
from sqlalchemy.orm import Session

from app import models as m
from app.core.config import Settings
from app.schemas.analysis import (
    Diagnosis, Efficiency, ErrorType, EvidenceSource, QuestionDiagnosis, RoughWorkAnalysis,
)
from app.schemas.assessment import QuestionType
from app.services.common import expected_seconds, time_ratio

D = Diagnosis
_NUMBER = re.compile(r"-?\d+(?:\.\d+)?")

FAST = 0.35  # a wrong answer this fast with no work is a guess
LUCKY_FAST = 0.25  # stricter for correct answers: some students solve easy items in their head
TIME_OUT_SHARE = 0.9  # question time summing to this share of the duration = ran out of time
_EFFICIENCY_RANK = {Efficiency.INEFFICIENT: 3, Efficiency.ACCEPTABLE: 2, Efficiency.OPTIMAL: 1, Efficiency.UNKNOWN: 0}


def answers_match(given: Optional[str], q: m.Question) -> bool:
    """Lenient match of free-text answers (e.g. from rough work) against the key."""
    if given is None:
        return False
    text = str(given).strip()
    if q.question_type == QuestionType.MCQ_SINGLE:
        letter = re.sub(r"(?i)^\(?\s*(option\s*)?", "", text).strip(" ().").upper()
        return letter[:1] == q.correct_answer and (len(letter) == 1 or not letter[1].isalpha())
    numbers = _NUMBER.findall(text)
    if not numbers:
        return False
    try:
        return abs(float(numbers[-1]) - float(q.correct_answer)) <= max(q.numerical_tolerance, 1e-9)
    except ValueError:
        return False


def merge_analyses(analyses: List[RoughWorkAnalysis]) -> RoughWorkAnalysis:
    """One analysis for a question whose rough work spans several pages, in page order.

    Steps are concatenated (first_wrong_step re-indexed); the error is the earliest definite
    one (else the earliest undetermined one); efficiency is the worst seen; abandoned starts
    add up; the final answer is the last one any page reaches."""
    if len(analyses) == 1:
        return analyses[0]
    steps: List[str] = []
    offsets: List[int] = []
    for an in analyses:
        offsets.append(len(steps))
        steps.extend(an.solution_steps)

    def at(i: int) -> Optional[int]:
        fws = analyses[i].first_wrong_step
        return None if fws is None else offsets[i] + fws

    definite = [i for i, an in enumerate(analyses) if an.error_type not in (ErrorType.NONE, ErrorType.UNDETERMINED)]
    undetermined = [i for i, an in enumerate(analyses) if an.error_type == ErrorType.UNDETERMINED]
    pool = definite or undetermined
    if pool:
        pick = min(pool, key=lambda i: (at(i) is None, at(i) or 0, i))
        error, first_wrong = analyses[pick].error_type, at(pick)
    else:
        error, first_wrong = ErrorType.NONE, None
    return RoughWorkAnalysis(
        question_id=analyses[0].question_id,
        legibility=round(mean(an.legibility for an in analyses), 3),
        approach_used=next((an.approach_used for an in analyses if an.approach_used), None),
        solution_steps=steps,
        first_wrong_step=first_wrong,
        error_type=error,
        efficiency=max((an.efficiency for an in analyses), key=_EFFICIENCY_RANK.__getitem__),
        abandoned_attempts=sum(an.abandoned_attempts for an in analyses),
        better_approach=next((an.better_approach for an in analyses if an.better_approach), None),
        final_answer_in_work=next(
            (an.final_answer_in_work for an in reversed(analyses) if an.final_answer_in_work), None),
        confidence=round(mean(an.confidence for an in analyses), 3),
        notes=None,
    )


def _rough_work(a: m.QuestionAttempt):
    """(trusted merged analysis or None, state, analysed pages); state is analyzed|unreadable|pending|none."""
    pages = sorted(a.rough_work, key=lambda r: r.page)
    analysed = [p for p in pages if p.status == m.RoughWorkStatus.ANALYZED and p.analysis]
    if analysed:
        merged = merge_analyses([RoughWorkAnalysis.model_validate(p.analysis) for p in analysed])
        return merged, "analyzed", len(analysed)
    if any(p.status == m.RoughWorkStatus.UNREADABLE for p in pages):
        return None, "unreadable", 0
    if pages:
        return None, "pending", 0
    return None, "none", 0


def _paper_context(a: m.QuestionAttempt) -> Optional[dict]:
    """Where this question sits in the student's navigation, or None without sitting data."""
    sitting = getattr(a, "sitting", None)
    attempts = list(getattr(sitting, "attempts", None) or [])
    if not any(x is a for x in attempts):
        return None
    assessment = getattr(sitting, "assessment", None)
    duration = getattr(assessment, "duration_minutes", None)
    timed = ((getattr(assessment, "blueprint", None) or {}).get("kind", "mock")) != "homework"
    used = sum(x.time_spent_seconds or 0 for x in attempts)
    limit = duration * 60 if (duration and timed) else None
    paper = sorted(attempts, key=lambda x: x.question_pk)
    pos = next(i for i, x in enumerate(paper) if x is a)
    opened = sorted((x for x in attempts if x.visits and x.first_seen_order), key=lambda x: x.first_seen_order)
    tail = opened[-max(1, math.ceil(0.1 * len(opened))):] if opened else []
    return {
        "time_out": bool(limit and used >= TIME_OUT_SHARE * limit),
        "time_used_seconds": used,
        "time_limit_seconds": limit,
        "later_opened": any(x.visits for x in paper[pos + 1:]),
        "among_last_opened": any(x is a for x in tail),
    }


def _norm_answer(x) -> Optional[str]:
    return None if x is None else (str(x).strip().upper() or None)


def diagnose(a: m.QuestionAttempt, settings: Settings) -> QuestionDiagnosis:
    return diagnose_with_inputs(a, settings)[0]


def diagnose_with_inputs(a: m.QuestionAttempt, settings: Settings) -> Tuple[QuestionDiagnosis, dict]:
    q = a.question
    ratio = time_ratio(a)
    an, rw_state, rw_pages = _rough_work(a)
    history = [h.get("answer") for h in (a.answer_history or [])]
    inputs = {
        "is_correct": a.is_correct,
        "status": a.status.value,
        "time_spent_seconds": a.time_spent_seconds,
        "expected_seconds": expected_seconds(q),
        "time_ratio": round(ratio, 2),
        "visits": a.visits,
        "answer_changes": a.answer_changes,
        "rough_work": rw_state,
    }
    if an:
        inputs.update(
            approach=an.approach_used, better_approach=an.better_approach,
            error_type=an.error_type.value, efficiency=an.efficiency.value,
            abandoned_attempts=an.abandoned_attempts, steps=len(an.solution_steps),
            first_wrong_step=an.first_wrong_step, rw_confidence=an.confidence, rough_work_pages=rw_pages,
        )
    sources = [EvidenceSource.TELEMETRY] + ([EvidenceSource.ROUGH_WORK] if an else [])
    note = {"unreadable": " Rough work was unreadable, so only telemetry was used.",
            "pending": " Rough work has not been analysed yet."}.get(rw_state, "")

    def out(diagnosis, rule, confidence, rationale, secondary=None, srcs=None):
        confidence = round(max(0.0, min(1.0, confidence)), 2)
        secondary = [s for s in dict.fromkeys(secondary or []) if s != diagnosis]
        return QuestionDiagnosis(
            assessment_id=a.sitting.assessment_id, question_id=q.question_id, diagnosis=diagnosis,
            secondary=secondary, is_correct=a.is_correct, rule_id=rule,
            evidence_sources=srcs or sources, confidence=confidence,
            eligible_for_memory=confidence >= settings.memory_confidence_threshold,
            rationale=(rationale + note)[:500],
        ), inputs

    # ---- not attempted --------------------------------------------------------------
    if a.student_answer is None:
        ctx = _paper_context(a)
        if ctx:
            inputs.update({k: ctx[k] for k in ("time_out", "time_used_seconds", "time_limit_seconds")})
        tele = [EvidenceSource.TELEMETRY]
        if a.visits == 0:
            if ctx is None:
                return out(D.SKIPPED, "R00_not_visited", 1.0, "Never opened.", srcs=tele)
            if not ctx["later_opened"] and ctx["time_out"]:
                inputs["skip_kind"] = "out_of_time"
                return out(D.SKIPPED, "R03_out_of_time_unseen", 0.9,
                           "Never opened: no later question was opened either and the time ran out.", srcs=tele)
            if not ctx["later_opened"]:
                inputs["skip_kind"] = "never_reached"
                return out(D.SKIPPED, "R02_never_reached", 0.9,
                           "Never opened: the student stopped before reaching this part of the paper.", srcs=tele)
            inputs["skip_kind"] = "deliberate"
            return out(D.SKIPPED, "R04_passed_over", 0.9,
                       "Never opened, although later questions were: passed over.", srcs=tele)
        secondary = []
        if ratio >= 1.5 and (a.visits >= 3 or (an and an.abandoned_attempts >= 2)):
            secondary.append(D.APPROACH_THRASHING)
        if ctx and ctx["time_out"] and ctx["among_last_opened"]:
            inputs["skip_kind"] = "out_of_time"
            return out(D.SKIPPED, "R06_out_of_time_blank", 0.9,
                       f"Opened among the last questions as the time ran out ({a.time_spent_seconds}s spent), "
                       "left blank.", secondary)
        if ratio < 0.25 and not secondary:
            inputs["skip_kind"] = "deliberate"
            return out(D.SKIPPED, "R05_skipped_after_glance", 0.9,
                       f"Opened briefly ({a.time_spent_seconds}s, {ratio:.1f}x benchmark) and left blank: "
                       "a deliberate skip.")
        inputs["skip_kind"] = "gave_up"
        return out(D.SKIPPED, "R01_left_blank", 0.95,
                   f"Opened {a.visits} time(s), {a.time_spent_seconds}s spent ({ratio:.1f}x benchmark), left blank.",
                   secondary)

    # ---- correct --------------------------------------------------------------------
    if a.is_correct:
        if an and an.error_type == ErrorType.CONCEPTUAL:
            return out(D.CONCEPTUAL_GAP, "R14_correct_despite_wrong_principle", an.confidence * 0.8,
                       "Correct answer, but the rough work uses a wrong principle or formula"
                       + (f" at step {an.first_wrong_step + 1}." if an.first_wrong_step is not None else "."))
        if an and ratio < LUCKY_FAST and not an.solution_steps:
            return out(D.RISKY_GUESS, "R13_fast_correct_no_work", 0.55,
                       f"Correct, but in {ratio:.2f}x the benchmark time with no written work: likely a guess.")
        secondary = []
        if an and an.error_type in (ErrorType.COMPUTATIONAL, ErrorType.PROCEDURAL, ErrorType.MISREAD):
            secondary.append(D.COMPUTATIONAL_SLIP)
        inefficient = bool(an and an.efficiency == Efficiency.INEFFICIENT)
        if inefficient and ratio >= 1.3:
            return out(D.METHOD_INEFFICIENCY, "R10_correct_slow_nonoptimal", an.confidence,
                       f"Correct, but {ratio:.1f}x the benchmark time using {an.approach_used or 'a non-optimal method'}.",
                       secondary)
        if ratio >= 2.0:
            return out(D.METHOD_INEFFICIENCY, "R11_correct_very_slow", 0.45,
                       f"Correct, but {ratio:.1f}x the benchmark time; no readable rough work to confirm the method.",
                       secondary)
        if inefficient and ratio >= 1.0:
            faster = f" ({an.better_approach} is faster)" if an.better_approach else ""
            return out(D.METHOD_INEFFICIENCY, "R15_correct_nonoptimal_near_benchmark", an.confidence * 0.65,
                       f"Correct in {ratio:.1f}x the benchmark time, but "
                       f"{an.approach_used or 'the method'} is not the quickest route{faster}.", secondary)
        if inefficient:
            secondary.append(D.METHOD_INEFFICIENCY)
        if an is None and q.question_type == QuestionType.MCQ_SINGLE and ratio < 0.2:
            secondary.append(D.RISKY_GUESS)
        return out(D.CORRECT_EFFICIENT, "R12_correct", max(0.9, an.confidence if an else 0.0),
                   f"Correct in {ratio:.1f}x the benchmark time.", secondary)

    # ---- incorrect: evidence that the student had the right answer ---------------------
    distinct = list(dict.fromkeys(x for x in map(_norm_answer, history) if x))
    flips = max(a.answer_changes or 0, len(history) - 1, 0)
    flip_flop = flips >= 2 and len(distinct) >= 2
    inputs["distinct_answers"] = len(distinct)
    base_secondary = [D.APPROACH_THRASHING] if flip_flop else []

    if an and ((an.final_answer_in_work and answers_match(an.final_answer_in_work, q))
               or an.error_type == ErrorType.SUBMISSION):
        return out(D.SUBMISSION_ERROR, "R20_work_right_submission_wrong", an.confidence,
                   f"The work reaches {an.final_answer_in_work or 'the right answer'} but {a.student_answer} was submitted.")
    if any(answers_match(x, q) for x in history[:-1]):
        secondary = [D.CONCEPTUAL_GAP] if an and an.error_type == ErrorType.CONCEPTUAL else []
        return out(D.SUBMISSION_ERROR, "R32_changed_from_correct", 0.6 if secondary else 0.7,
                   f"Had the correct answer ({q.correct_answer}) saved, then changed it to {a.student_answer}.",
                   secondary)

    # ---- incorrect, with trusted rough work ----------------------------------------
    if an:
        if an.abandoned_attempts >= 2 and ratio >= 1.5:
            return out(D.APPROACH_THRASHING, "R21_abandoned_starts", an.confidence,
                       f"{an.abandoned_attempts} abandoned starts and {ratio:.1f}x the benchmark time.")
        if an.error_type == ErrorType.CONCEPTUAL:
            early = an.first_wrong_step is not None and an.first_wrong_step <= max(1, len(an.solution_steps) // 3)
            return out(D.CONCEPTUAL_GAP, "R22_wrong_principle", an.confidence * (1.0 if early else 0.85),
                       f"Wrong principle or formula at step {(an.first_wrong_step or 0) + 1}.", base_secondary)
        if an.error_type in (ErrorType.COMPUTATIONAL, ErrorType.PROCEDURAL, ErrorType.MISREAD):
            return out(D.COMPUTATIONAL_SLIP, "R23_execution_slip", an.confidence,
                       f"Right approach ({an.approach_used or 'unnamed'}) but a {an.error_type.value} error"
                       + (f" at step {an.first_wrong_step + 1}." if an.first_wrong_step is not None else "."),
                       base_secondary)
        if an.error_type == ErrorType.INCOMPLETE:
            return out(D.CONCEPTUAL_GAP, "R24_incomplete_work", an.confidence * 0.7,
                       "The work stops before reaching an answer.", base_secondary)
        if ratio < FAST and not an.solution_steps:
            return out(D.RISKY_GUESS, "R25_fast_no_work", 0.8,
                       f"Answered in {ratio:.1f}x the benchmark time with no written work.")
        # error type undetermined (or "none" on a wrong answer): telemetry next, then R26

    # ---- incorrect, telemetry rules ---------------------------------------------------
    visible_work = bool(an and an.solution_steps)
    if ratio < FAST and not visible_work:
        return out(D.RISKY_GUESS, "R30_fast_wrong", 0.55,
                   f"Wrong answer after only {a.time_spent_seconds}s ({ratio:.1f}x the benchmark).")
    if ratio >= 1.5 and a.visits >= 3:
        return out(D.APPROACH_THRASHING, "R31_long_dwell_revisits", 0.5,
                   f"{a.visits} visits and {ratio:.1f}x the benchmark time before a wrong answer.")
    if flip_flop:
        label = D.APPROACH_THRASHING if ratio >= 1.0 else D.RISKY_GUESS
        return out(label, "R33_flip_flop_wrong", 0.5,
                   f"Switched between {len(distinct)} different wrong answers ({flips} changes) "
                   f"in {ratio:.1f}x the benchmark time.")
    if visible_work:
        where = f" goes wrong at step {an.first_wrong_step + 1}" if an.first_wrong_step is not None else " was read"
        why = ("the analysis found no error, yet the answer is wrong" if an.error_type == ErrorType.NONE
               else "the kind of error could not be determined")
        return out(D.INSUFFICIENT_EVIDENCE, "R26_work_read_cause_unclear", min(0.45, an.confidence),
                   f"The rough work ({an.approach_used or 'unnamed approach'}, {len(an.solution_steps)} steps){where}, "
                   f"but {why}.")
    return out(D.INSUFFICIENT_EVIDENCE, "R39_wrong_unexplained", 0.3,
               "Wrong answer; telemetry alone cannot say why.")


def run(db: Session, sitting: m.Sitting, settings: Settings) -> Dict[str, object]:
    """Upsert one diagnosis per attempt. Returns counts and how many labels changed."""
    existing = {
        r.attempt_id: r
        for r in db.scalars(
            select(m.QuestionDiagnosisRecord).where(
                m.QuestionDiagnosisRecord.attempt_id.in_([a.id for a in sitting.attempts])
            )
        )
    }
    counts: Dict[str, int] = {}
    changed = 0
    for a in sitting.attempts:
        d, inputs = diagnose_with_inputs(a, settings)
        row = existing.get(a.id)
        if row is None:
            row = m.QuestionDiagnosisRecord(attempt_id=a.id)
            db.add(row)
        elif (row.diagnosis, row.eligible_for_memory) != (d.diagnosis, d.eligible_for_memory):
            changed += 1
        row.diagnosis = d.diagnosis
        row.secondary = [s.value for s in d.secondary]
        row.rule_id = d.rule_id
        row.evidence_sources = [s.value for s in d.evidence_sources]
        row.confidence = d.confidence
        row.eligible_for_memory = d.eligible_for_memory
        row.rationale = d.rationale
        row.inputs = inputs
        counts[d.diagnosis.value] = counts.get(d.diagnosis.value, 0) + 1
    db.flush()
    return {"counts": counts, "changed": changed}


def diagnoses_for(db: Session, sitting: m.Sitting) -> Dict[int, m.QuestionDiagnosisRecord]:
    rows = db.scalars(
        select(m.QuestionDiagnosisRecord).where(
            m.QuestionDiagnosisRecord.attempt_id.in_([a.id for a in sitting.attempts])
        )
    )
    return {r.attempt_id: r for r in rows}


def as_list(records: List[m.QuestionDiagnosisRecord]) -> List[dict]:
    return [
        {
            "question_id": r.attempt.question.question_id, "diagnosis": r.diagnosis.value,
            "secondary": r.secondary, "rule_id": r.rule_id, "confidence": r.confidence,
            "eligible_for_memory": r.eligible_for_memory, "evidence_sources": r.evidence_sources,
            "rationale": r.rationale,
        }
        for r in records
    ]
