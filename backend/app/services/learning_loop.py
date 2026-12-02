"""Close the learning loop (roadmap Step 15).

When a student's next sitting is processed, the most recent pending strategy (made before
that sitting was uploaded) is evaluated:

  adherence   section order followed? time per section vs the plan? share of questions
              kept within the personal time caps?
  outcome     actual marks vs the predicted range, and accuracy vs what the student's
              pre-sitting mastery predicted for *this* paper (a difficulty adjustment)
  weaknesses  did the topics the plan flagged as weak do better than prior mastery?

Runs before the memory update, so "prior mastery" really is prior. Results are stored on the
strategy and summarised into the student's strategy preferences for the next plan. This is
recorded as an observed association; it does not claim the plan caused the change.
"""

from __future__ import annotations

from collections import defaultdict
from typing import Dict, Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from app import models as m
from app.core.config import Settings
from app.data.concepts import key_for_path, label_for_key
from app.services.common import blueprint_of, marks_for, skill_path

OUTDATED = "outdated"  # plan built on, or evaluated against, a sitting that was later deleted


def _prior_mastery(db: Session, student_id: str) -> Dict[str, float]:
    return {s.skill_key: s.mastery for s in db.scalars(select(m.SkillState).where(m.SkillState.student_id == student_id))}


def evaluate(strategy: m.Strategy, sitting: m.Sitting, prior: Dict[str, float]) -> dict:
    plan = strategy.plan
    attempts = sitting.attempts
    bp = blueprint_of(sitting)

    # --- adherence ---------------------------------------------------------------------
    first_by_subject: Dict[str, int] = {}
    time_by_section: Dict[str, int] = defaultdict(int)
    for a in attempts:
        subj = a.question.subject.value
        if a.first_seen_order:
            first_by_subject[subj] = min(first_by_subject.get(subj, 10**6), a.first_seen_order)
        time_by_section[a.question.section_id] += a.time_spent_seconds
    actual_order = sorted(first_by_subject, key=first_by_subject.get)
    order_followed = actual_order == [s for s in plan["section_order"] if s in first_by_subject]

    deviations = []
    sections = []
    for sec in plan["sections"]:
        planned = sec["minutes"] * 60
        actual = time_by_section.get(sec["section_id"], 0)
        dev = abs(actual - planned) / planned
        deviations.append(min(1.0, dev))
        sections.append({"section_id": sec["section_id"], "planned_seconds": planned, "actual_seconds": actual,
                         "deviation": round(dev, 2)})
    time_adherence = round(1 - sum(deviations) / len(deviations), 2)

    caps = plan["time_caps_seconds"]
    visited = [a for a in attempts if a.visits]
    within = [a for a in visited if a.time_spent_seconds <= caps[a.question.difficulty.value]]
    cap_adherence = round(len(within) / len(visited), 2) if visited else None
    parts = [float(order_followed), time_adherence] + ([cap_adherence] if cap_adherence is not None else [])
    adherence = round(sum(parts) / len(parts), 2)

    # --- outcome -------------------------------------------------------------------------
    marks = sum(marks_for(a, bp) for a in attempts)
    pred = strategy.predicted
    if marks > pred["high"]:
        vs_prediction = "above"
    elif marks < pred["low"]:
        vs_prediction = "below"
    else:
        vs_prediction = "within"
    answered = [a for a in attempts if a.student_answer is not None]

    def p(a) -> float:
        q = a.question
        for level in ("subtopic", "topic", "chapter", "subject"):
            key = skill_path(q, level)
            if key in prior:
                return prior[key]
        return 0.5

    expected_acc = sum(p(a) for a in answered) / len(answered) if answered else None
    actual_acc = sum(1 for a in answered if a.is_correct) / len(answered) if answered else None

    # --- targeted weaknesses --------------------------------------------------------------
    weak = []
    for stored in plan.get("weak_topics", []):
        topic = key_for_path(stored)  # plans saved before concept ids hold name paths
        label = label_for_key(topic)
        in_topic = [a for a in answered if skill_path(a.question, "topic") == topic]
        if not in_topic:
            weak.append({"topic": label, "topic_key": topic, "attempted": 0, "result": "not tested"})
            continue
        acc = sum(1 for a in in_topic if a.is_correct) / len(in_topic)
        before = prior.get(topic, 0.5)
        weak.append({"topic": label, "topic_key": topic, "attempted": len(in_topic), "accuracy": round(acc, 2),
                     "prior_mastery": round(before, 2),
                     "result": "improved" if acc > before + 0.05 else ("worse" if acc < before - 0.05 else "about the same")})

    return {
        "assessment_id": sitting.assessment_id,
        "adherence": {"score": adherence, "section_order_followed": order_followed, "planned_order": plan["section_order"],
                      "actual_order": actual_order, "time_adherence": time_adherence,
                      "time_cap_adherence": cap_adherence, "sections": sections},
        "outcome": {"marks": round(marks, 2), "predicted": pred, "vs_prediction": vs_prediction,
                    "accuracy": round(actual_acc, 3) if actual_acc is not None else None,
                    "expected_accuracy_from_prior_mastery": round(expected_acc, 3) if expected_acc is not None else None,
                    "difficulty_adjusted_delta": round(actual_acc - expected_acc, 3)
                    if actual_acc is not None and expected_acc is not None else None},
        "targeted_weaknesses": weak,
        "interpretation": "Observed association only: this does not show the plan caused the result.",
    }


def _feedback_summary(strategy_id: int, result: dict) -> dict:
    return {
        "strategy_id": strategy_id,
        "adherence": result["adherence"]["score"],
        "section_order_followed": result["adherence"]["section_order_followed"],
        "time_cap_adherence": result["adherence"]["time_cap_adherence"],
        "vs_prediction": result["outcome"]["vs_prediction"],
        "difficulty_adjusted_delta": result["outcome"]["difficulty_adjusted_delta"],
    }


def evaluate_pending(db: Session, sitting: m.Sitting, settings: Settings) -> Optional[dict]:
    strategy = db.scalar(
        select(m.Strategy)
        .where(m.Strategy.student_id == sitting.student_id, m.Strategy.status == "pending",
               m.Strategy.created_at <= sitting.created_at)
        .order_by(m.Strategy.created_at.desc())
    )
    if strategy is None:
        return None
    result = evaluate(strategy, sitting, _prior_mastery(db, sitting.student_id))
    strategy.evaluation = result
    strategy.status = "evaluated"
    strategy.evaluated_sitting_id = sitting.id

    student = db.get(m.Student, sitting.student_id)
    student.profile = {**(student.profile or {}), "strategy_feedback": _feedback_summary(strategy.id, result)}
    db.flush()
    return {"strategy_id": strategy.id, "adherence": result["adherence"]["score"],
            "vs_prediction": result["outcome"]["vs_prediction"]}


def forget_sitting(db: Session, sitting: m.Sitting) -> Dict[str, int]:
    """Call *before* deleting a sitting: retire the plans that depended on it.

    * a plan evaluated against this sitting loses that evaluation (the test no longer exists)
    * a plan still pending that was made after this sitting reached memory was built on data
      that is being removed
    Both are marked ``outdated`` (never deleted, never re-evaluated), and the student's
    ``strategy_feedback`` is re-derived from the newest evaluation that still stands.
    """
    outdated = 0
    for s in db.scalars(select(m.Strategy).where(m.Strategy.evaluated_sitting_id == sitting.id)):
        s.status, s.evaluation, s.evaluated_sitting_id = OUTDATED, None, None
        outdated += 1
    if sitting.memory_applied_at is not None:
        for s in db.scalars(select(m.Strategy).where(
                m.Strategy.student_id == sitting.student_id, m.Strategy.status == "pending",
                m.Strategy.created_at >= sitting.memory_applied_at)):
            s.status = OUTDATED
            outdated += 1
    db.flush()

    student = db.get(m.Student, sitting.student_id)
    latest = db.scalar(
        select(m.Strategy)
        .where(m.Strategy.student_id == sitting.student_id, m.Strategy.status == "evaluated",
               m.Strategy.evaluation.is_not(None))
        .order_by(m.Strategy.created_at.desc(), m.Strategy.id.desc())
    )
    profile = dict(student.profile or {})
    if latest is not None:
        profile["strategy_feedback"] = _feedback_summary(latest.id, latest.evaluation)
    else:
        profile.pop("strategy_feedback", None)
    if profile != (student.profile or {}):
        student.profile = profile
    db.flush()
    return {"strategies_outdated": outdated}
