"""Token-efficient context retrieval (roadmap Step 12).

Storage may grow with history; the context placed in any single prompt may not. Each recipe
selects a few compact blocks with SQL filters and simple ranking (skill relevance, severity,
recency) — no vector search — then enforces a token budget: lists in the lowest-priority
blocks are trimmed first, then whole blocks are dropped, until the estimate fits.

Recipes:
  feedback(student, sitting)  → assessment digest, top problem attempts, relevant insights, profile
  strategy(student, blueprint) → profile, recent performance (≤5 digests), insights, exam blueprint
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Set

from sqlalchemy import select
from sqlalchemy.orm import Session

from app import crud
from app import models as m
from app.schemas.analysis import Diagnosis
from app.schemas.assessment import Blueprint
from app.services.common import expected_seconds, skill_path, time_ratio
from app.services.fusion import diagnoses_for

CHARS_PER_TOKEN = 3.5  # conservative for compact JSON

SEVERITY = {
    Diagnosis.CONCEPTUAL_GAP: 5, Diagnosis.SUBMISSION_ERROR: 4, Diagnosis.COMPUTATIONAL_SLIP: 4,
    Diagnosis.APPROACH_THRASHING: 3, Diagnosis.METHOD_INEFFICIENCY: 3, Diagnosis.RISKY_GUESS: 2,
    Diagnosis.INSUFFICIENT_EVIDENCE: 1, Diagnosis.SKIPPED: 1, Diagnosis.CORRECT_EFFICIENT: 0,
}
STATUS_RANK = {m.InsightStatus.OPEN: 0, m.InsightStatus.CANDIDATE: 1, m.InsightStatus.IMPROVING: 2}


def estimate_tokens(obj: Any) -> int:
    return math.ceil(len(json.dumps(obj, separators=(",", ":"), default=str)) / CHARS_PER_TOKEN)


@dataclass
class Context:
    blocks: Dict[str, Any]
    stats: Dict[str, Any] = field(default_factory=dict)

    @property
    def tokens(self) -> int:
        return self.stats["tokens_estimate"]


def _fit(blocks: Dict[str, Any], priority: List[str], budget: int) -> Context:
    """Trim lists from the least important block upwards, then drop blocks, until under budget."""
    blocks = {k: v for k, v in blocks.items()}
    trimmed, dropped = [], []
    for name in reversed(priority):
        while estimate_tokens(blocks) > budget and isinstance(blocks.get(name), list) and len(blocks[name]) > 1:
            blocks[name] = blocks[name][:-1]
            if name not in trimmed:
                trimmed.append(name)
        if estimate_tokens(blocks) <= budget:
            break
    for name in reversed(priority[1:]):  # never drop the most important block
        if estimate_tokens(blocks) <= budget:
            break
        blocks.pop(name, None)
        dropped.append(name)
    stats = {
        "tokens_estimate": estimate_tokens(blocks),
        "budget": budget,
        "per_block": {k: estimate_tokens(v) for k, v in blocks.items()},
        "trimmed": trimmed,
        "dropped": dropped,
    }
    return Context(blocks, stats)


# ---------------------------------------------------------------------------- retrieval


def get_compact_profile(db: Session, student_id: str, *, focus_topics: Optional[Set[str]] = None,
                        weak: int = 6, strong: int = 3) -> dict:
    states = list(db.scalars(select(m.SkillState).where(m.SkillState.student_id == student_id)))
    topics = [s for s in states if s.level == m.SkillLevel.TOPIC and s.attempts >= 2]
    focus_topics = focus_topics or set()
    # Weakest first; topics in this exam break ties ahead of others.
    weakest = sorted(topics, key=lambda s: (s.mastery, s.skill_key not in focus_topics))[:weak]
    strongest = sorted(topics, key=lambda s: -s.mastery)[:strong]
    behaviour = db.get(m.BehaviorProfile, student_id)

    def topic(s: m.SkillState) -> dict:
        return {"topic": s.skill_key, "mastery": round(s.mastery, 2), "attempts": s.attempts,
                "conceptual_errors": s.conceptual_errors, "computational_errors": s.computational_errors,
                "time_ratio": s.avg_time_ratio}

    return {
        "assessments_seen": behaviour.sittings_count if behaviour else 0,
        "subjects": {
            s.skill_key: {"mastery": round(s.mastery, 2), "attempts": s.attempts, "time_ratio": s.avg_time_ratio,
                          "trend": s.trend}
            for s in sorted(states, key=lambda s: s.skill_key) if s.level == m.SkillLevel.SUBJECT
        },
        "weak_topics": [topic(s) for s in weakest],
        "strong_topics": [topic(s) for s in strongest if s not in weakest],
        "behaviour": {k: v.get("score") for k, v in (behaviour.traits if behaviour else {}).items()},
    }


def get_session_digest(db: Session, sitting: m.Sitting) -> dict:
    digest = db.scalar(select(m.SessionDigest).where(m.SessionDigest.sitting_id == sitting.id))
    if digest is None:
        raise crud.NotFound(f"{sitting.assessment_id} has not been processed yet")
    d = digest.metrics
    return {
        "assessment_id": sitting.assessment_id,
        "score": d["score"],
        "subjects": {k: {kk: v[kk] for kk in ("marks", "attempted", "correct", "accuracy", "avg_time_ratio")}
                     for k, v in d["subjects"].items()},
        "time_sinks": [{k: s[k] for k in ("question_id", "topic", "time_spent_seconds", "expected_seconds",
                                          "excess_seconds", "outcome", "diagnosis")} for s in d["time_sinks"][:5]],
        "first_pass": d["first_pass"],
        "final_segment": {k: d["final_segment"][k] for k in ("attempted", "correct", "accuracy", "earlier_accuracy", "not_visited")},
        "potential_time_savings": d["potential_time_savings"],
        "diagnosis_counts": d["diagnoses"],
    }


def get_top_problem_attempts(db: Session, sitting: m.Sitting, limit: int = 8) -> List[dict]:
    diagnoses = diagnoses_for(db, sitting)
    scored = []
    for a in sitting.attempts:
        d = diagnoses.get(a.id)
        if d is None or d.diagnosis == Diagnosis.CORRECT_EFFICIENT or (d.diagnosis == Diagnosis.SKIPPED and not a.visits):
            continue
        weight = SEVERITY[d.diagnosis] * (1.0 if d.eligible_for_memory else 0.6) + min(2.0, max(0.0, time_ratio(a) - 1.0))
        scored.append((weight, a, d))
    scored.sort(key=lambda t: (-t[0], t[1].question_pk))
    out = []
    for _, a, d in scored[:limit]:
        q = a.question
        item = {
            "question_id": q.question_id, "topic": skill_path(q, "subtopic"), "difficulty": q.difficulty.value,
            "outcome": "correct" if a.is_correct else ("wrong" if a.student_answer is not None else "blank"),
            "diagnosis": d.diagnosis.value, "confidence": d.confidence, "time_spent_seconds": a.time_spent_seconds,
            "expected_seconds": expected_seconds(q), "rationale": d.rationale[:200],
        }
        analysed = [r for r in a.rough_work if r.analysis and r.status == m.RoughWorkStatus.ANALYZED]
        if analysed:
            an = analysed[0].analysis
            step = an.get("first_wrong_step")
            item["rough_work"] = {
                "approach": an.get("approach_used"), "error_type": an.get("error_type"),
                "efficiency": an.get("efficiency"),
                "first_wrong_step": an["solution_steps"][step] if step is not None and step < len(an["solution_steps"]) else None,
            }
        out.append(item)
    return out


def get_relevant_insights(db: Session, student_id: str, sitting: Optional[m.Sitting] = None, limit: int = 6) -> List[dict]:
    cards = db.scalars(
        select(m.InsightCard).where(
            m.InsightCard.student_id == student_id, m.InsightCard.status != m.InsightStatus.RESOLVED
        )
    ).all()
    scopes: Set[str] = set()
    if sitting is not None:
        for a in sitting.attempts:
            scopes |= {skill_path(a.question, "topic"), a.question.subject.value}

    def rank(c: m.InsightCard):
        relevant = c.scope == "global" or c.scope in scopes
        return (not relevant, STATUS_RANK.get(c.status, 3), -c.severity,
                -(c.last_seen_at.timestamp() if c.last_seen_at else 0))

    return [
        {"insight_id": c.id, "pattern": c.pattern_id, "scope": c.scope, "status": c.status.value,
         "seen_in_assessments": c.frequency, "severity": round(c.severity, 2), "summary": c.summary}
        for c in sorted(cards, key=rank)[:limit]
    ]


def get_recent_performance(db: Session, student_id: str, limit: int = 5) -> List[dict]:
    rows = db.execute(
        select(m.Sitting.assessment_id, m.Sitting.taken_at, m.SessionDigest.metrics)
        .join(m.SessionDigest, m.SessionDigest.sitting_id == m.Sitting.id)
        .where(m.Sitting.student_id == student_id)
        .order_by(m.Sitting.taken_at.desc())
        .limit(limit)
    ).all()
    return [
        {"assessment_id": aid, "date": taken.date().isoformat(), "marks": d["score"]["marks"],
         "accuracy": d["score"]["accuracy"], "attempted": d["score"]["attempted"],
         "not_visited": d["score"]["not_visited"],
         "subjects": {k: v["accuracy"] for k, v in d["subjects"].items()},
         "difficulty_accuracy": {k: v["accuracy"] for k, v in d["difficulty"].items()}}
        for aid, taken, d in rows
    ]


# ------------------------------------------------------------------------------ recipes


def build_feedback_context(db: Session, sitting: m.Sitting, budget: int) -> Context:
    focus = {skill_path(a.question, "topic") for a in sitting.attempts}
    blocks = {
        "assessment": get_session_digest(db, sitting),
        "problem_attempts": get_top_problem_attempts(db, sitting, limit=8),
        "historical_insights": get_relevant_insights(db, sitting.student_id, sitting, limit=6),
        "profile": get_compact_profile(db, sitting.student_id, focus_topics=focus),
    }
    return _fit(blocks, ["assessment", "problem_attempts", "historical_insights", "profile"], budget)


def build_strategy_context(db: Session, student_id: str, blueprint: Blueprint, budget: int) -> Context:
    blocks = {
        "exam": {"duration_minutes": blueprint.duration_minutes,
                 "sections": [{"section": s.section_id, "subject": s.subject.value, "type": s.question_type.value,
                               "questions": s.num_questions, "marking": s.marking.model_dump()} for s in blueprint.sections]},
        "profile": get_compact_profile(db, student_id),
        "recent_performance": get_recent_performance(db, student_id, limit=5),
        "insights": get_relevant_insights(db, student_id, None, limit=6),
    }
    return _fit(blocks, ["exam", "profile", "recent_performance", "insights"], budget)
