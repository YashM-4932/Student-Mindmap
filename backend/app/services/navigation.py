"""How a student moved through one paper, for memory and the next plan (deterministic, no LLM).

Two sources, best first:

* ``events``: tests taken in the exam player store every question view (``exam_events``).
  Replaying them gives every jump and return, and which returns were abandoned quickly for
  another subject (a "rapid switch", the same definition the Test overview uses).
* ``first_pass_only``: uploaded results carry only the order questions were first opened and
  a visit count, so returns cannot be placed in time; switches are counted on the first pass.

The summary is stored in the sitting's digest (``metrics.navigation``), feeds the
``subject_switching`` behaviour trait (events only), and the strategy reads the subject the
student usually starts with.
"""

from __future__ import annotations

from typing import Dict, List, Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from app import models as m
from app.services.event_replay import replay
from app.services.exam_analytics import DEFAULT_THRESHOLDS

MIN_VISITS_FOR_TRAIT = 10  # below this a switching share is noise


def _events(db: Session, sitting: m.Sitting) -> List[m.ExamEvent]:
    return list(db.scalars(
        select(m.ExamEvent)
        .where(m.ExamEvent.student_id == sitting.student_id, m.ExamEvent.assessment_id == sitting.assessment_id)
        .order_by(m.ExamEvent.client_seq)
    ))


def _subject_order(seq: List[str]) -> List[str]:
    order: List[str] = []
    for s in seq:
        if s not in order:
            order.append(s)
    return order


def summarise(db: Session, sitting: m.Sitting) -> dict:
    subject_of: Dict[str, str] = {a.question.question_id: a.question.subject.value for a in sitting.attempts}
    events = _events(db, sitting)
    if events:
        tl = replay(events, known_questions=list(subject_of))
        visits = [v for v in tl.visits if v.question_id in subject_of]
        seq = [subject_of[v.question_id] for v in visits]
        switches = sum(1 for a, b in zip(seq, seq[1:]) if a != b)
        rapid: List[str] = []
        for prev, nxt in zip(visits, visits[1:]):
            if (subject_of[prev.question_id] != subject_of[nxt.question_id] and prev.is_revisit and not prev.saved
                    and prev.active_seconds < DEFAULT_THRESHOLDS.rapid_switch_seconds):
                rapid.append(prev.question_id)
        return {
            "source": "events",
            "subject_order": _subject_order(seq),
            "visits": len(visits),
            "returns": sum(1 for v in visits if v.is_revisit),
            "subject_switches": switches,
            "rapid_switches": len(rapid),
            "rapid_switch_questions": rapid[:10],
        }

    first = sorted((a for a in sitting.attempts if a.visits and a.first_seen_order), key=lambda a: a.first_seen_order)
    seq = [a.question.subject.value for a in first]
    return {
        "source": "first_pass_only",
        "subject_order": _subject_order(seq),
        "visits": sum(a.visits for a in sitting.attempts),
        "returns": sum(max(0, a.visits - 1) for a in sitting.attempts),
        "subject_switches": sum(1 for a, b in zip(seq, seq[1:]) if a != b),
        "rapid_switches": None,
        "rapid_switch_questions": [],
    }


def switching_trait(nav: dict) -> dict:
    """Raw score for the ``subject_switching`` trait: share of question visits that were a quick,
    unanswered return abandoned for another subject. Only measurable from exam events."""
    score: Optional[float] = None
    if nav["source"] == "events" and nav["visits"] >= MIN_VISITS_FOR_TRAIT:
        score = nav["rapid_switches"] / nav["visits"]
    return {"score": score, "support": nav["visits"], "evidence": list(nav["rapid_switch_questions"])}


def usual_start(digests: List[dict]) -> Optional[str]:
    """The subject the student most often opened first, over the given digests' navigation
    summaries (newest first; ties go to the most recent)."""
    firsts = [d["subject_order"][0] for d in digests if d and d.get("subject_order")]
    if not firsts:
        return None
    return max(dict.fromkeys(firsts), key=firsts.count)
