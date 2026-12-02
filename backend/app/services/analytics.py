"""Assessment analytics (roadmap Step 8): a complete performance digest computed in Python.

No LLM is involved: marks come from the blueprint's marking scheme; time benchmarks come from
each question's expected time, falling back to difficulty defaults when no cohort benchmark
exists. Potential time savings are estimated for questions whose rough work was rated
"inefficient" and that took at least 1.3x the benchmark: correct answers (fusion rule R10) and
also wrong or abandoned ones. The saving is the time above the benchmark; the faster method is
named from the rough-work analysis or, failing that, the curated list in data/approaches.py.
"""

from __future__ import annotations

from collections import defaultdict
from typing import Dict, List, Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from app import models as m
from app.data.approaches import better_approach
from app.schemas.analysis import Diagnosis
from app.services.common import (
    blueprint_of,
    expected_seconds,
    final_quarter_split,
    marks_for,
    skill_label,
    time_ratio,
)

DIGEST_VERSION = "1"


def _acc(correct: int, attempted: int) -> Optional[float]:
    return round(correct / attempted, 3) if attempted else None


def _bucket() -> dict:
    return {"questions": 0, "attempted": 0, "correct": 0, "marks": 0.0, "time_seconds": 0, "ratio_sum": 0.0}


def _finish(b: dict) -> dict:
    out = {k: v for k, v in b.items() if k != "ratio_sum"}
    out["marks"] = round(b["marks"], 2)
    out["accuracy"] = _acc(b["correct"], b["attempted"])
    out["avg_time_ratio"] = round(b["ratio_sum"] / b["attempted"], 2) if b["attempted"] else None
    return out


def compute_digest(sitting: m.Sitting, diagnoses: Dict[int, m.QuestionDiagnosisRecord]) -> dict:
    bp = blueprint_of(sitting)
    duration = bp.duration_minutes * 60
    attempts = sorted(sitting.attempts, key=lambda a: a.question_pk)

    by_section: Dict[str, dict] = defaultdict(_bucket)
    by_subject: Dict[str, dict] = defaultdict(_bucket)
    by_difficulty: Dict[str, dict] = defaultdict(_bucket)
    by_topic: Dict[str, dict] = defaultdict(_bucket)
    total = _bucket()
    sinks: List[dict] = []
    savings: List[dict] = []
    benchmark_sources = {"question": 0, "difficulty_default": 0}

    for a in attempts:
        q = a.question
        marks = marks_for(a, bp)
        ratio = time_ratio(a)
        attempted = a.student_answer is not None
        benchmark_sources["question" if q.expected_time_seconds else "difficulty_default"] += 1
        for key, bucket in (
            (q.section_id, by_section), (q.subject.value, by_subject),
            (q.difficulty.value, by_difficulty), (skill_label(q, "topic"), by_topic),
        ):
            b = bucket[key]
            b["questions"] += 1
            b["marks"] += marks
            b["time_seconds"] += a.time_spent_seconds
            if attempted:
                b["attempted"] += 1
                b["correct"] += int(bool(a.is_correct))
                b["ratio_sum"] += ratio
        total["questions"] += 1
        total["marks"] += marks
        total["time_seconds"] += a.time_spent_seconds
        if attempted:
            total["attempted"] += 1
            total["correct"] += int(bool(a.is_correct))
            total["ratio_sum"] += ratio

        d = diagnoses.get(a.id)
        excess = a.time_spent_seconds - expected_seconds(q)
        if a.visits and (ratio >= 2.0 or (ratio >= 1.5 and not a.is_correct)):
            sinks.append({
                "question_id": q.question_id, "topic": skill_label(q, "topic"), "difficulty": q.difficulty.value,
                "time_spent_seconds": a.time_spent_seconds, "expected_seconds": expected_seconds(q),
                "excess_seconds": excess, "time_ratio": round(ratio, 2),
                "outcome": "correct" if a.is_correct else ("wrong" if attempted else "blank"),
                "diagnosis": d.diagnosis.value if d else None,
            })
        inputs = (d.inputs or {}) if d else {}
        slow_method = (d is not None and d.diagnosis == Diagnosis.METHOD_INEFFICIENCY and d.rule_id.startswith("R10")) or (
            d is not None and d.eligible_for_memory and inputs.get("efficiency") == "inefficient" and ratio >= 1.3)
        if slow_method and excess > 0:
            used = inputs.get("approach")
            savings.append({
                "question_id": q.question_id, "estimated_time_saved_seconds": excess,
                "outcome": "correct" if a.is_correct else ("wrong" if attempted else "blank"),
                "approach_used": used,
                "better_approach": better_approach(q.subtopic, used, inputs.get("better_approach")),
                "basis": "time above benchmark with a non-optimal method shown in rough work",
            })

    visited = [a for a in attempts if a.visits]
    answered = [a for a in attempts if a.student_answer is not None]
    early, late = final_quarter_split(attempts)
    late_starts = min((a.first_seen_at_seconds for a in late if a.first_seen_at_seconds is not None), default=None)
    first_seen = [a.first_seen_at_seconds for a in visited if a.first_seen_at_seconds is not None]

    counts: Dict[str, int] = defaultdict(int)
    for d in diagnoses.values():
        counts[d.diagnosis.value] += 1

    sinks.sort(key=lambda s: -s["excess_seconds"])
    summary = _finish(total)
    return {
        "digest_version": DIGEST_VERSION,
        "assessment_id": sitting.assessment_id,
        "taken_at": sitting.taken_at.isoformat(),
        "score": {
            "marks": summary["marks"], "max_marks": bp.max_marks,
            "percent": round(100 * summary["marks"] / bp.max_marks, 1) if bp.max_marks else None,
            "attempted": summary["attempted"], "correct": summary["correct"],
            "incorrect": summary["attempted"] - summary["correct"],
            "unanswered": summary["questions"] - summary["attempted"],
            "not_visited": sum(1 for a in attempts if not a.visits),
            "accuracy": summary["accuracy"], "questions": summary["questions"],
        },
        "sections": {k: _finish(v) for k, v in by_section.items()},
        "subjects": {k: _finish(v) for k, v in by_subject.items()},
        "difficulty": {k: _finish(v) for k, v in by_difficulty.items()},
        "topics": dict(sorted(((k, _finish(v)) for k, v in by_topic.items()), key=lambda kv: kv[0])),
        "time": {
            "duration_seconds": duration,
            "time_used_seconds": summary["time_seconds"],
            "avg_solving_seconds": round(sum(a.time_spent_seconds for a in answered) / len(answered)) if answered else None,
            "avg_time_ratio": summary["avg_time_ratio"],
            "revisit_frequency": round(sum(a.visits - 1 for a in visited) / len(visited), 2) if visited else None,
            "questions_revisited": sum(1 for a in visited if a.visits > 1),
            "benchmark_sources": benchmark_sources,
        },
        "time_sinks": sinks[:10],
        "first_pass": {
            "coverage": round(len(visited) / len(attempts), 3) if attempts else None,
            "answered_on_first_visit": round(sum(1 for a in answered if a.visits == 1) / len(answered), 3) if answered else None,
            "all_seen_by_seconds": max(first_seen) if first_seen and len(visited) == len(attempts) else None,
        },
        "final_segment": {  # last quarter of the questions, in the order the student opened them
            "starts_at_seconds": late_starts,
            "attempted": len(late), "correct": sum(1 for a in late if a.is_correct),
            "accuracy": _acc(sum(1 for a in late if a.is_correct), len(late)),
            "earlier_accuracy": _acc(sum(1 for a in early if a.is_correct), len(early)),
            "not_visited": sum(1 for a in attempts if not a.visits),
        },
        "potential_time_savings": {
            "total_seconds": sum(s["estimated_time_saved_seconds"] for s in savings),
            "questions": savings,
        },
        "diagnoses": dict(counts),
    }


def store_digest(db: Session, sitting: m.Sitting, digest: dict) -> m.SessionDigest:
    """L2: upsert the sitting's digest (skill_deltas are filled in by the memory update)."""
    row = db.scalar(select(m.SessionDigest).where(m.SessionDigest.sitting_id == sitting.id))
    if row is None:
        row = m.SessionDigest(sitting_id=sitting.id, student_id=sitting.student_id, skill_deltas={})
        db.add(row)
    row.digest_version = DIGEST_VERSION
    row.total_marks = digest["score"]["marks"]
    row.max_marks = digest["score"]["max_marks"]
    row.accuracy = digest["score"]["accuracy"]
    row.metrics = digest
    db.flush()
    return row
