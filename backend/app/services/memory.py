"""Persistent student memory (roadmap Steps 9-11).

Four layers:
  L0 raw      payload archive + rough-work originals (storage; never put in prompts)
  L1 facts    question_attempts + question_diagnoses (one structured record per question)
  L2 digest   session_digests (assessment-level analytics + the skill deltas it caused)
  L3 model    skill_states, behavior_profiles, insight_cards (bounded, updated in place)

`apply_sitting` folds ONE processed sitting into L3 incrementally — it never rereads older
sittings — and is idempotent (guarded by `sittings.memory_applied_at`). `rebuild_student`
replays a student's sittings in date order; it is only used when late evidence (e.g. rough
work analysed after memory was applied) changes a sitting's diagnoses.

Step 10 mastery: per taxonomy node, mastery = (correct + 1) / (attempts + 2); conceptual and
computational errors are counted separately (only from diagnoses eligible for memory);
speed (time ratio) is tracked separately from mastery.

Step 11 behaviour: five traits computed deterministically per sitting and smoothed with an
exponential moving average; recurring patterns become insight cards with a lifecycle:
candidate (seen once) → open (seen in ≥2 sittings) → improving (absent next time) →
resolved (absent twice running). Recurrence re-opens a card.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime
from typing import Dict, Iterable, List, Optional, Tuple

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app import crud
from app import models as m
from app.core.config import Settings
from app.data import concepts
from app.schemas.analysis import Diagnosis
from app.schemas.assessment import Difficulty
from app.services.common import final_quarter_split, is_timed, skill_path, time_ratio
from app.services import navigation
from app.services.fusion import answers_match, diagnoses_for
from app.models.types import utcnow

LEVELS = ("subject", "chapter", "topic", "subtopic")
TRAITS = ("overinvestment", "premature_skipping", "repeated_revisiting", "negative_review", "fatigue",
          "subject_switching")
TRAIT_THRESHOLDS = {
    "overinvestment": 0.15,  # share of exam time sunk into ≥2x-benchmark questions that ended wrong/blank
    "premature_skipping": 0.25,  # share of visited easy/medium questions dropped after <30% of benchmark
    "repeated_revisiting": 0.20,  # share of visited questions opened 3+ times
    "negative_review": 0.34,  # share of answer changes that turned a correct answer wrong
    "fatigue": 0.15,  # accuracy drop in the final quarter of the student's own question order
    "subject_switching": 0.10,  # share of visits that were quick unanswered returns left for another subject
}
EMA_ALPHA = 0.5
TREND_WINDOW = 3  # sittings: trend = mastery change across the last 3 tests that touched the skill
CANDIDATE_MAX_MISSES = 2  # a card seen once expires after 2 later tests that showed no sign of it
CANDIDATE_MAX_AGE_DAYS = 60  # ...or when not seen again within this many days
MAX_EVIDENCE_REFS = 10
TRAIT_HISTORY = 5


# ----------------------------------------------------------------------------- Step 10


def _earlier_deltas(db: Session, sitting: m.Sitting) -> Dict[str, List[dict]]:
    """Per skill key, the skill deltas of this student's earlier sittings already in memory,
    oldest first (from the L2 digests). Used for the recent-window trend."""
    rows = db.execute(
        select(m.Sitting.taken_at, m.Sitting.id, m.SessionDigest.skill_deltas)
        .join(m.SessionDigest, m.SessionDigest.sitting_id == m.Sitting.id)
        .where(m.Sitting.student_id == sitting.student_id, m.Sitting.id != sitting.id,
               m.Sitting.memory_applied_at.is_not(None))
    ).all()
    out: Dict[str, List[dict]] = defaultdict(list)
    for taken, sid, deltas in sorted(rows, key=lambda r: (r[0], r[1])):
        if (taken, sid) >= (sitting.taken_at, sitting.id):
            continue  # only sittings before this one count
        for key, d in (deltas or {}).items():
            out[key].append(d)
    return out


def _update_skills(db: Session, sitting: m.Sitting, diagnoses) -> dict:
    timed = is_timed(sitting)  # homework counts for mastery, not for pace
    agg: Dict[Tuple[str, str], dict] = defaultdict(lambda: {"n": 0, "c": 0, "ratio": 0.0, "concept": 0, "comp": 0})
    for a in sitting.attempts:
        if a.student_answer is None:
            continue  # mastery evidence = attempted questions only
        d = diagnoses.get(a.id)
        eligible = d is not None and d.eligible_for_memory
        for level in LEVELS:
            s = agg[(skill_path(a.question, level), level)]
            s["n"] += 1
            s["c"] += int(bool(a.is_correct))
            s["ratio"] += time_ratio(a)
            if eligible and d.diagnosis == Diagnosis.CONCEPTUAL_GAP:
                s["concept"] += 1
            if eligible and d.diagnosis in (Diagnosis.COMPUTATIONAL_SLIP, Diagnosis.SUBMISSION_ERROR):
                s["comp"] += 1

    existing = {
        r.skill_key: r
        for r in db.scalars(select(m.SkillState).where(m.SkillState.student_id == sitting.student_id))
    }
    history = _earlier_deltas(db, sitting)
    deltas = {}
    for (key, level), s in agg.items():
        row = existing.get(key)
        if row is None:
            row = m.SkillState(student_id=sitting.student_id, skill_key=key, level=level, attempts=0, correct=0,
                               conceptual_errors=0, computational_errors=0, mastery=0.5, confidence=0.0)
            db.add(row)
        before = row.mastery
        prior_n = row.attempts
        if timed:
            row.avg_time_ratio = round(((row.avg_time_ratio or 0.0) * prior_n + s["ratio"]) / (prior_n + s["n"]), 3)
        row.attempts = prior_n + s["n"]
        row.correct += s["c"]
        row.conceptual_errors += s["concept"]
        row.computational_errors += s["comp"]
        row.mastery = round((row.correct + 1) / (row.attempts + 2), 4)
        row.confidence = round(row.attempts / (row.attempts + 5), 3)
        # Trend over a recent window: mastery now minus mastery before the oldest of the last
        # TREND_WINDOW sittings that touched this skill (this one included).
        window = history.get(key, [])[-(TREND_WINDOW - 1):] if TREND_WINDOW > 1 else []
        start = window[0]["mastery_before"] if window else before
        row.trend = round(row.mastery - start, 4)
        row.last_attempt_at = sitting.taken_at
        deltas[key] = {"level": level, "attempts": s["n"], "correct": s["c"],
                       "mastery_before": round(before, 4), "mastery_after": row.mastery}
    db.flush()
    return deltas


# ----------------------------------------------------------------------------- Step 11


def sitting_traits(db: Session, sitting: m.Sitting) -> Dict[str, dict]:
    """Raw trait scores for one sitting, each with the question ids that support it.

    Also returns the sitting's navigation summary under ``_navigation`` (see services/navigation);
    ``subject_switching`` is scored only when exam-player events exist."""
    attempts = sitting.attempts
    qid = lambda a: a.question.question_id  # noqa: E731
    total_time = sum(a.time_spent_seconds for a in attempts) or 1

    sunk = [a for a in attempts if a.visits and time_ratio(a) >= 2.0 and not a.is_correct]
    visited = [a for a in attempts if a.visits]
    easy_medium = [a for a in visited if a.question.difficulty in (Difficulty.EASY, Difficulty.MEDIUM)]
    quick_skips = [a for a in easy_medium if a.student_answer is None and time_ratio(a) < 0.3]
    revisited = [a for a in visited if a.visits >= 3]
    changes = sum(a.answer_changes for a in attempts)
    flipped = [
        a for a in attempts
        if a.student_answer is not None and not a.is_correct
        and any(answers_match(h.get("answer"), a.question) for h in (a.answer_history or [])[:-1])
    ]
    early, late = final_quarter_split(attempts)
    nav = navigation.summarise(db, sitting)

    def acc(xs):
        return sum(1 for a in xs if a.is_correct) / len(xs)

    fatigue = None
    if len(late) >= 3 and len(early) >= 3:
        fatigue = max(0.0, acc(early) - acc(late))

    return {
        "overinvestment": {"score": sum(a.time_spent_seconds for a in sunk) / total_time, "support": len(sunk),
                           "not_visited": sum(1 for a in attempts if not a.visits),
                           "evidence": [qid(a) for a in sunk]},
        "premature_skipping": {"score": len(quick_skips) / len(easy_medium) if easy_medium else None,
                               "support": len(easy_medium), "evidence": [qid(a) for a in quick_skips]},
        "repeated_revisiting": {"score": len(revisited) / len(visited) if visited else None, "support": len(visited),
                                "evidence": [qid(a) for a in revisited]},
        "negative_review": {"score": len(flipped) / changes if changes >= 2 else None, "support": changes,
                            "evidence": [qid(a) for a in flipped]},
        "fatigue": {"score": fatigue, "support": len(late),
                    "evidence": [qid(a) for a in late if not a.is_correct] if fatigue else []},
        "subject_switching": navigation.switching_trait(nav),
        "_navigation": nav,
    }


def _update_behavior(db: Session, sitting: m.Sitting, raw: Dict[str, dict]) -> dict:
    profile = db.get(m.BehaviorProfile, sitting.student_id)
    if profile is None:
        profile = m.BehaviorProfile(student_id=sitting.student_id, sittings_count=0, traits={})
        db.add(profile)
    traits = {k: dict(v) for k, v in (profile.traits or {}).items()}
    for name in TRAITS:
        score = raw[name]["score"]
        if score is None:
            continue  # not enough evidence in this sitting
        t = traits.get(name, {"score": None, "sittings": 0, "history": []})
        t["score"] = round(score if t["score"] is None else EMA_ALPHA * score + (1 - EMA_ALPHA) * t["score"], 3)
        t["last"] = round(score, 3)
        t["sittings"] = t.get("sittings", 0) + 1
        t["history"] = (t.get("history", []) + [round(score, 3)])[-TRAIT_HISTORY:]
        traits[name] = t
    profile.traits = traits
    profile.sittings_count += 1
    db.flush()
    return traits


def _detected_patterns(sitting: m.Sitting, diagnoses, raw: Dict[str, dict]) -> List[dict]:
    """Patterns present in this sitting: (pattern_id, scope, severity, evidence question ids)."""
    found = []
    for name in TRAITS:
        score = raw[name]["score"]
        if score is None or not raw[name]["evidence"]:
            continue
        severity = score
        detected = score >= TRAIT_THRESHOLDS[name]
        if name == "overinvestment":
            # A smaller time sink still counts when it cost the student questions they never saw.
            unseen = raw[name]["not_visited"] / max(1, len(sitting.attempts))
            detected = detected or (score >= 0.08 and raw[name]["not_visited"] >= 5)
            severity = max(score, unseen)
        if detected:
            found.append({"pattern_id": name, "scope": "global", "severity": min(1.0, severity),
                          "evidence": raw[name]["evidence"]})

    by_topic: Dict[Tuple[str, str], List[str]] = defaultdict(list)
    for a in sitting.attempts:
        d = diagnoses.get(a.id)
        if d is None:
            continue
        q = a.question
        if d.eligible_for_memory and d.diagnosis == Diagnosis.CONCEPTUAL_GAP:
            by_topic[("conceptual_gap", skill_path(q, "topic"))].append(q.question_id)
        elif d.eligible_for_memory and d.diagnosis == Diagnosis.METHOD_INEFFICIENCY:
            by_topic[("method_inefficiency", skill_path(q, "topic"))].append(q.question_id)
        elif d.eligible_for_memory and d.diagnosis in (Diagnosis.COMPUTATIONAL_SLIP,):
            by_topic[("computational_slips", q.subject.value)].append(q.question_id)
        elif d.eligible_for_memory and d.diagnosis == Diagnosis.SUBMISSION_ERROR:
            by_topic[("submission_errors", "global")].append(q.question_id)
        elif d.diagnosis == Diagnosis.RISKY_GUESS:
            by_topic[("risky_guessing", "global")].append(q.question_id)
    answered = sum(1 for a in sitting.attempts if a.student_answer is not None) or 1
    minimum = {"computational_slips": 2, "risky_guessing": 3}
    for (pattern, scope), qids in by_topic.items():
        if len(qids) >= minimum.get(pattern, 1):
            found.append({"pattern_id": pattern, "scope": scope,
                          "severity": min(1.0, len(qids) / (answered if pattern == "risky_guessing" else 3)),
                          "evidence": qids})
    return found


SUMMARIES = {
    "overinvestment": "Spends long stretches on questions that end wrong or blank, leaving others unseen.",
    "premature_skipping": "Drops easy/medium questions after very little time.",
    "repeated_revisiting": "Reopens many questions three or more times.",
    "negative_review": "Changes correct answers to wrong ones while reviewing.",
    "fatigue": "Accuracy drops in the last quarter of the exam.",
    "subject_switching": "Leaves questions quickly, unanswered, to jump to another subject.",
    "conceptual_gap": "Recurring wrong principle/formula in {scope}.",
    "method_inefficiency": "Correct but slow, non-optimal methods in {scope}.",
    "computational_slips": "Repeated arithmetic/algebra slips in {scope}.",
    "submission_errors": "Right work, wrong submitted answer (or a correct answer changed).",
    "risky_guessing": "Fast answers with no visible work (wrong, or right by luck).",
}


def _topic_present(sitting: m.Sitting, scope: str) -> bool:
    if scope == "global":
        return True
    return any(
        a.student_answer is not None and skill_path(a.question, "topic" if scope.count("/") == 2 else "subject") == scope
        for a in sitting.attempts
    )


def _too_old(card: m.InsightCard, sitting: m.Sitting) -> bool:
    if card.last_seen_at is None or sitting.taken_at is None:
        return False
    last, now = card.last_seen_at, sitting.taken_at
    if (last.tzinfo is None) != (now.tzinfo is None):
        last, now = last.replace(tzinfo=None), now.replace(tzinfo=None)
    return (now - last).days > CANDIDATE_MAX_AGE_DAYS


def _update_insights(db: Session, sitting: m.Sitting, detected: List[dict], timed: bool = True) -> Dict[str, int]:
    cards = {
        (c.pattern_id, c.scope): c
        for c in db.scalars(select(m.InsightCard).where(m.InsightCard.student_id == sitting.student_id))
    }
    stats = defaultdict(int)
    seen = set()
    for p in detected:
        key = (p["pattern_id"], p["scope"])
        seen.add(key)
        refs = [{"assessment_id": sitting.assessment_id, "question_id": q} for q in p["evidence"]]
        card = cards.get(key)
        if card is None:
            card = m.InsightCard(
                student_id=sitting.student_id, pattern_id=p["pattern_id"], scope=p["scope"],
                status=m.InsightStatus.CANDIDATE, frequency=1, misses=0, severity=round(p["severity"], 3),
                summary=SUMMARIES[p["pattern_id"]].format(scope=concepts.label_for_key(p["scope"])), evidence_refs=refs[:MAX_EVIDENCE_REFS],
                first_seen_at=sitting.taken_at, last_seen_at=sitting.taken_at,
            )
            db.add(card)
            stats["new"] += 1
        else:
            card.frequency += 1
            card.severity = round(EMA_ALPHA * p["severity"] + (1 - EMA_ALPHA) * card.severity, 3)
            card.evidence_refs = (refs + list(card.evidence_refs or []))[:MAX_EVIDENCE_REFS]
            card.misses = 0
            card.last_seen_at = sitting.taken_at
            if card.status != m.InsightStatus.OPEN and card.frequency >= 2:
                card.status = m.InsightStatus.OPEN
                stats["opened"] += 1
        card.confidence = round(min(1.0, card.frequency / 3), 3)

    for key, card in cards.items():
        if key in seen:
            continue
        if card.status == m.InsightStatus.CANDIDATE and _too_old(card, sitting):
            # Seen once, long ago, never confirmed: it no longer describes the student.
            card.status = m.InsightStatus.RESOLVED
            stats["expired"] += 1
            continue
        if not _topic_present(sitting, card.scope):
            continue  # no new evidence either way
        if not timed and card.pattern_id in TRAITS:
            continue  # homework says nothing about exam-time behaviour
        if card.status == m.InsightStatus.CANDIDATE:
            card.misses = (card.misses or 0) + 1
            if card.misses >= CANDIDATE_MAX_MISSES:
                card.status = m.InsightStatus.RESOLVED
                stats["expired"] += 1
        elif card.status == m.InsightStatus.OPEN:
            card.status = m.InsightStatus.IMPROVING
            stats["improving"] += 1
        elif card.status == m.InsightStatus.IMPROVING:
            card.status = m.InsightStatus.RESOLVED
            stats["resolved"] += 1
    db.flush()
    return dict(stats)


# ------------------------------------------------------------------------ orchestration


def apply_sitting(db: Session, sitting: m.Sitting, settings: Settings) -> dict:
    """Fold one processed sitting into L3. Safe to call repeatedly."""
    if sitting.memory_applied_at is not None:
        return {"applied": False, "reason": "already applied"}
    diagnoses = diagnoses_for(db, sitting)
    digest = db.scalar(select(m.SessionDigest).where(m.SessionDigest.sitting_id == sitting.id))
    if digest is None:
        raise ValueError("sitting has no digest yet; run analytics first")

    deltas = _update_skills(db, sitting, diagnoses)
    raw = sitting_traits(db, sitting)
    nav = raw.pop("_navigation")
    if is_timed(sitting):
        traits = _update_behavior(db, sitting, raw)
        detected = _detected_patterns(sitting, diagnoses, raw)
    else:
        # Homework: timing and order are not exam behaviour, so traits and trait-based insight
        # cards are left alone; diagnosis-based patterns (concept gaps, slips) still count.
        profile_row = db.get(m.BehaviorProfile, sitting.student_id)
        traits = (profile_row.traits if profile_row else {}) or {}
        detected = [p for p in _detected_patterns(sitting, diagnoses, raw) if p["pattern_id"] not in TRAITS]
    insight_stats = _update_insights(db, sitting, detected, timed=is_timed(sitting))

    digest.skill_deltas = deltas
    digest.metrics = {**digest.metrics, "navigation": nav,
                      "behavior": {k: {"score": v["score"], "evidence": v["evidence"]} for k, v in raw.items()}}
    sitting.memory_applied_at = utcnow()
    db.flush()
    return {"applied": True, "skills_updated": len(deltas), "insights": insight_stats,
            "traits": {k: v["score"] for k, v in traits.items()}}


def rebuild_student(db: Session, student_id: str, settings: Settings) -> dict:
    """Recompute L3 from L1/L2 by replaying the student's sittings in date order."""
    db.execute(delete(m.SkillState).where(m.SkillState.student_id == student_id))
    db.execute(delete(m.InsightCard).where(m.InsightCard.student_id == student_id))
    db.execute(delete(m.BehaviorProfile).where(m.BehaviorProfile.student_id == student_id))
    db.flush()
    replayed = 0
    for s in crud.list_sittings_for_student(db, student_id):
        full = crud.get_sitting(db, s.id)
        has_digest = db.scalar(select(m.SessionDigest.id).where(m.SessionDigest.sitting_id == full.id))
        full.memory_applied_at = None
        if has_digest:
            apply_sitting(db, full, settings)
            replayed += 1
    db.flush()
    return {"rebuilt": True, "sittings_replayed": replayed}


# --------------------------------------------------------------------------- read side


def profile(db: Session, student_id: str) -> dict:
    skills = list(db.scalars(select(m.SkillState).where(m.SkillState.student_id == student_id)))
    behaviour = db.get(m.BehaviorProfile, student_id)
    cards = list(db.scalars(select(m.InsightCard).where(m.InsightCard.student_id == student_id)))
    order = {m.InsightStatus.OPEN: 0, m.InsightStatus.CANDIDATE: 1, m.InsightStatus.IMPROVING: 2, m.InsightStatus.RESOLVED: 3}
    return {
        "student_id": student_id,
        "sittings": behaviour.sittings_count if behaviour else 0,
        "skills": [skill_dict(s) for s in sorted(skills, key=lambda s: s.skill_key)],
        "behavior": behaviour.traits if behaviour else {},
        "insights": [insight_dict(c) for c in sorted(cards, key=lambda c: (order[c.status], -c.severity))],
    }


def skill_dict(s: m.SkillState) -> dict:
    label = concepts.label_for_key(s.skill_key)
    return {
        "skill_key": s.skill_key, "name": label.split("/")[-1], "label": label,
        "mapped": concepts.UNMAPPED_PREFIX not in s.skill_key, "level": s.level.value, "attempts": s.attempts, "correct": s.correct,
        "mastery": s.mastery, "confidence": s.confidence, "trend": s.trend, "avg_time_ratio": s.avg_time_ratio,
        "conceptual_errors": s.conceptual_errors, "computational_errors": s.computational_errors,
        "last_attempt_at": s.last_attempt_at.isoformat() if s.last_attempt_at else None,
    }


def insight_dict(c: m.InsightCard) -> dict:
    return {
        "id": c.id, "pattern_id": c.pattern_id, "scope": c.scope,
        "scope_label": concepts.label_for_key(c.scope) if c.scope != "global" else "global", "status": c.status.value,
        "frequency": c.frequency, "misses": c.misses, "confidence": c.confidence, "severity": c.severity, "summary": c.summary,
        "evidence_refs": c.evidence_refs,
        "first_seen_at": c.first_seen_at.isoformat() if c.first_seen_at else None,
        "last_seen_at": c.last_seen_at.isoformat() if c.last_seen_at else None,
    }


def mindmap(db: Session, student_id: str, taxonomy: Optional[list] = None) -> dict:
    """Subject → chapter → topic → subtopic tree with mastery where the student has evidence.

    Nodes are keyed by concept id path (the same keys as skill_states) and named with canonical
    names. ``taxonomy`` is ``concepts.tree()`` (or None for only the student's own evidence).
    Evidence for nodes outside the taxonomy (provisional ``x:`` ids) is never hidden: it is added
    under its nearest known parent, flagged ``mapped: false``."""
    states = {s.skill_key: s for s in db.scalars(select(m.SkillState).where(m.SkillState.student_id == student_id))}

    def node(key: str, name: str, level: str) -> dict:
        s = states.get(key)
        return {"key": key, "name": name, "level": level, "children": [],
                "mapped": concepts.UNMAPPED_PREFIX not in key,
                "mastery": s.mastery if s else None, "attempts": s.attempts if s else 0,
                "confidence": s.confidence if s else 0.0, "trend": s.trend if s else None}

    by_key: Dict[str, dict] = {}
    roots: List[dict] = []

    def build(tnode: dict, depth: int, parent: Optional[dict]) -> None:
        n = node(tnode["key"], tnode["name"], LEVELS[depth])
        by_key[n["key"]] = n
        (parent["children"] if parent else roots).append(n)
        for child in tnode["children"]:
            build(child, depth + 1, n)

    for t in taxonomy or []:
        build(t, 0, None)
    # Evidence not in the layout (unmapped names, or everything when no taxonomy is given),
    # parents before children so each lands under its nearest known parent.
    for key in sorted(states, key=lambda k: (k.count("/"), k)):
        if key in by_key:
            continue
        parts = key.split("/")
        parent = by_key.get("/".join(parts[:-1])) if len(parts) > 1 else None
        if len(parts) > 1 and parent is None:
            continue  # parent level had no evidence of its own; cannot happen for memory rows
        n = node(key, concepts.name_for_key(key), LEVELS[len(parts) - 1])
        by_key[key] = n
        (parent["children"] if parent else roots).append(n)
    return {"student_id": student_id, "tree": roots}
