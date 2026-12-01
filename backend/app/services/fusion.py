"""Fuse telemetry and rough-work evidence into one diagnosis per question (roadmap Step 7).

Deterministic rules, checked in order (first match wins), implementing the roadmap's table:

  incorrect + wrong principle/formula early        → conceptual_gap
  incorrect + right approach + arithmetic mistake  → computational_slip
  correct + excessive time + non-optimal approach  → method_inefficiency
  long dwell + several abandoned starts            → approach_thrashing
  fast incorrect + no visible work                 → risky_guess
  correct work but a different submitted answer    → submission_error

Rough work counts only when its analysis is trusted (status `analyzed`). Unreadable or
missing rough work leaves telemetry-only rules, with lower confidence. Raw evidence stays
on the attempt and rough-work rows; the diagnosis stores the rule id, the inputs it used
and a confidence, so every label can be audited. Diagnoses below
`memory_confidence_threshold` are kept but marked ineligible for long-term memory.
"""

from __future__ import annotations

import re
from typing import Dict, List, Optional, Tuple

from sqlalchemy import select
from sqlalchemy.orm import Session

from app import models as m
from app.core.config import Settings
from app.schemas.analysis import Diagnosis, ErrorType, EvidenceSource, QuestionDiagnosis, RoughWorkAnalysis
from app.schemas.assessment import QuestionType
from app.services.common import expected_seconds, time_ratio

D = Diagnosis
_NUMBER = re.compile(r"-?\d+(?:\.\d+)?")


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


def _rough_work(a: m.QuestionAttempt):
    """(trusted analysis or None, state) where state is analyzed|unreadable|pending|none."""
    pages = sorted(a.rough_work, key=lambda r: r.page)
    analysed = [p for p in pages if p.status == m.RoughWorkStatus.ANALYZED and p.analysis]
    if analysed:
        return RoughWorkAnalysis.model_validate(analysed[0].analysis), "analyzed"
    if any(p.status == m.RoughWorkStatus.UNREADABLE for p in pages):
        return None, "unreadable"
    if pages:
        return None, "pending"
    return None, "none"


def diagnose(a: m.QuestionAttempt, settings: Settings) -> QuestionDiagnosis:
    return diagnose_with_inputs(a, settings)[0]


def diagnose_with_inputs(a: m.QuestionAttempt, settings: Settings) -> Tuple[QuestionDiagnosis, dict]:
    q = a.question
    ratio = time_ratio(a)
    an, rw_state = _rough_work(a)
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
            first_wrong_step=an.first_wrong_step, rw_confidence=an.confidence,
        )
    sources = [EvidenceSource.TELEMETRY] + ([EvidenceSource.ROUGH_WORK] if an else [])
    note = {"unreadable": " Rough work was unreadable, so only telemetry was used.",
            "pending": " Rough work has not been analysed yet."}.get(rw_state, "")

    def out(diagnosis, rule, confidence, rationale, secondary=None, srcs=None):
        confidence = round(max(0.0, min(1.0, confidence)), 2)
        return QuestionDiagnosis(
            assessment_id=a.sitting.assessment_id, question_id=q.question_id, diagnosis=diagnosis,
            secondary=secondary or [], is_correct=a.is_correct, rule_id=rule,
            evidence_sources=srcs or sources, confidence=confidence,
            eligible_for_memory=confidence >= settings.memory_confidence_threshold,
            rationale=(rationale + note)[:500],
        ), inputs

    # ---- not attempted --------------------------------------------------------------
    if a.student_answer is None:
        if a.visits == 0:
            return out(D.SKIPPED, "R00_not_visited", 1.0, "Never opened.", srcs=[EvidenceSource.TELEMETRY])
        secondary = []
        if ratio >= 1.5 and (a.visits >= 3 or (an and an.abandoned_attempts >= 2)):
            secondary.append(D.APPROACH_THRASHING)
        return out(D.SKIPPED, "R01_left_blank", 0.95,
                   f"Opened {a.visits} time(s), {a.time_spent_seconds}s spent ({ratio:.1f}x benchmark), left blank.",
                   secondary)

    # ---- correct --------------------------------------------------------------------
    if a.is_correct:
        if an and an.efficiency.value == "inefficient" and ratio >= 1.3:
            return out(D.METHOD_INEFFICIENCY, "R10_correct_slow_nonoptimal", an.confidence,
                       f"Correct, but {ratio:.1f}x the benchmark time using {an.approach_used or 'a non-optimal method'}.")
        if ratio >= 2.0:
            return out(D.METHOD_INEFFICIENCY, "R11_correct_very_slow", 0.45,
                       f"Correct, but {ratio:.1f}x the benchmark time; no readable rough work to confirm the method.")
        return out(D.CORRECT_EFFICIENT, "R12_correct", max(0.9, an.confidence if an else 0.0),
                   f"Correct in {ratio:.1f}x the benchmark time.")

    # ---- incorrect, with trusted rough work ----------------------------------------
    if an:
        if (an.final_answer_in_work and answers_match(an.final_answer_in_work, q)) or an.error_type == ErrorType.SUBMISSION:
            return out(D.SUBMISSION_ERROR, "R20_work_right_submission_wrong", an.confidence,
                       f"The work reaches {an.final_answer_in_work or 'the right answer'} but {a.student_answer} was submitted.")
        if an.abandoned_attempts >= 2 and ratio >= 1.5:
            return out(D.APPROACH_THRASHING, "R21_abandoned_starts", an.confidence,
                       f"{an.abandoned_attempts} abandoned starts and {ratio:.1f}x the benchmark time.")
        if an.error_type == ErrorType.CONCEPTUAL:
            early = an.first_wrong_step is not None and an.first_wrong_step <= max(1, len(an.solution_steps) // 3)
            return out(D.CONCEPTUAL_GAP, "R22_wrong_principle", an.confidence * (1.0 if early else 0.85),
                       f"Wrong principle or formula at step {(an.first_wrong_step or 0) + 1}.")
        if an.error_type in (ErrorType.COMPUTATIONAL, ErrorType.PROCEDURAL, ErrorType.MISREAD):
            return out(D.COMPUTATIONAL_SLIP, "R23_execution_slip", an.confidence,
                       f"Right approach ({an.approach_used or 'unnamed'}) but a {an.error_type.value} error"
                       + (f" at step {an.first_wrong_step + 1}." if an.first_wrong_step is not None else "."))
        if an.error_type == ErrorType.INCOMPLETE:
            return out(D.CONCEPTUAL_GAP, "R24_incomplete_work", an.confidence * 0.7,
                       "The work stops before reaching an answer.")
        if ratio < 0.35 and not an.solution_steps:
            return out(D.RISKY_GUESS, "R25_fast_no_work", 0.8,
                       f"Answered in {ratio:.1f}x the benchmark time with no written work.")
        # error type undetermined: fall through to telemetry rules

    # ---- incorrect, telemetry rules ---------------------------------------------------
    visible_work = bool(an and an.solution_steps)
    if ratio < 0.35 and not visible_work:
        return out(D.RISKY_GUESS, "R30_fast_wrong", 0.55,
                   f"Wrong answer after only {a.time_spent_seconds}s ({ratio:.1f}x the benchmark).")
    if ratio >= 1.5 and a.visits >= 3:
        return out(D.APPROACH_THRASHING, "R31_long_dwell_revisits", 0.5,
                   f"{a.visits} visits and {ratio:.1f}x the benchmark time before a wrong answer.")
    earlier = [h.get("answer") for h in (a.answer_history or [])[:-1]]
    if any(answers_match(x, q) for x in earlier):
        return out(D.SUBMISSION_ERROR, "R32_changed_from_correct", 0.7,
                   f"Had the correct answer ({q.correct_answer}) saved, then changed it to {a.student_answer}.")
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
