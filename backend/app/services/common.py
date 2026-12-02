"""Small helpers shared by the pipeline services."""

from __future__ import annotations

from typing import Optional, Tuple

from app import models as m
from app.data.concepts import resolve_question
from app.schemas.assessment import Blueprint, QuestionType

# Fallback benchmark solving times when a question has no expected_time_seconds
# (no cohort data yet): by difficulty, +30 s for numerical answers.
DEFAULT_EXPECTED_SECONDS = {"easy": 90, "medium": 150, "hard": 240}


def expected_seconds(q: m.Question) -> int:
    if q.expected_time_seconds:
        return int(q.expected_time_seconds)
    base = DEFAULT_EXPECTED_SECONDS[q.difficulty.value]
    return base + (30 if q.question_type == QuestionType.NUMERICAL else 0)


def time_ratio(a: m.QuestionAttempt) -> float:
    return a.time_spent_seconds / max(1, expected_seconds(a.question))


def skill_path(q: m.Question, level: str) -> str:
    """Memory key: the question's canonical concept id path (subject/chapter/topic/subtopic ids)
    truncated to the given level. Aliases and renamed names resolve to the same key; names not in
    the taxonomy get provisional ``x:`` ids (see app.data.concepts)."""
    return resolve_question(q).key(level)


def skill_label(q: m.Question, level: str) -> str:
    """Display path for the same node: canonical names, e.g. Mathematics/Integral Calculus/Integration."""
    return resolve_question(q).label(level)


def marks_for(a: m.QuestionAttempt, bp: Blueprint) -> float:
    sec = bp.section(a.question.section_id)
    if sec is None:
        return 0.0
    if a.student_answer is None:
        return float(sec.marking.unattempted)
    return float(sec.marking.correct if a.is_correct else sec.marking.incorrect)


def blueprint_of(sitting: m.Sitting) -> Blueprint:
    return Blueprint.model_validate(sitting.assessment.blueprint)


def is_timed(sitting: m.Sitting) -> bool:
    """False for homework: its time data is not exam behaviour (see AssessmentKind)."""
    return (sitting.assessment.blueprint or {}).get("kind", "mock") != "homework"


def final_quarter_split(attempts) -> Tuple[list, list]:
    """Answered questions split into (first 75%, last 25%) of the order the student opened them.

    Sequence-based rather than clock-based so it adapts to pace: a fast student who finishes
    early still has a 'final part' of their exam."""
    visited = sorted((a for a in attempts if a.visits and a.first_seen_order), key=lambda a: a.first_seen_order)
    cut = int(round(0.75 * len(visited)))
    early = [a for a in visited[:cut] if a.student_answer is not None]
    late = [a for a in visited[cut:] if a.student_answer is not None]
    return early, late


def first_rough_work(a: m.QuestionAttempt) -> Optional[m.RoughWork]:
    pages = sorted(a.rough_work, key=lambda r: r.page)
    return pages[0] if pages else None
