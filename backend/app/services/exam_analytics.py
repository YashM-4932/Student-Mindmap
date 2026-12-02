"""Exam-taking analytics for the student dashboard (deterministic Python, no LLM).

Everything here is reproducible from stored evidence:

* final answers + answer key (QuestionAttempt),
* question-bank metadata: subject, chapter, difficulty, allotted time (Question),
* exam-player events when the test was taken online (ExamEvent) — otherwise the summary
  telemetry in the upload (time_spent_seconds, first_seen_*, visits, answer_history),
* the fused Step 7 diagnoses for the AI-backed parts (slips vs concept gaps), used only with
  their stored confidence.

Two stored dimensions per question, with the student-facing label derived from both:

    outcome:          correct | incorrect | unattempted | not_visited
    time_efficiency:  fast | within_time | overtime        (spent / allotted)

Estimated numbers (slip recovery, unvisited Easy questions) are always kept apart from exact
ones (score, negative-review loss), and each question is counted once.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from typing import Dict, Iterable, List, Optional, Tuple

from app import models as m
from app.schemas.analysis import Diagnosis
from app.schemas.assessment import Blueprint, _normalize_answer
from app.data.concepts import resolve_question
from app.services.common import blueprint_of, expected_seconds
from app.services.event_replay import Timeline, replay
from app.services.fusion import answers_match

ANALYTICS_VERSION = "1"


# ----------------------------------------------------------------------------- configuration


@dataclass(frozen=True)
class Thresholds:
    """All cut-offs in one place. Calibrate on pilot data; nothing here is a universal truth."""

    # spent / allotted below this counts as "fast" (per difficulty; hard questions are rarely fast)
    fast_ratio: Dict[str, float] = field(default_factory=lambda: {"easy": 0.3, "medium": 0.25, "hard": 0.2})
    overtime_ratio: float = 1.0  # spent / allotted above this counts as "overtime"
    interval_seconds: int = 30 * 60  # performance-curve bucket
    rapid_switch_seconds: int = 120  # leaving a revisited question this fast, unanswered, for another subject
    min_sample: int = 5  # below this many attempts an accuracy is flagged as a small sample
    min_diagnosis_confidence: float = 0.6  # AI-backed diagnoses below this are not counted as slips
    accuracy_drop_points: float = 0.2  # curve drop worth mentioning (never labelled "fatigue")
    harder_mix_points: float = 0.15  # late share of Hard questions above this explains a drop


DEFAULT_THRESHOLDS = Thresholds()

# Student-facing labels from (outcome, time_efficiency).
CATEGORIES = {
    "perfect": "Perfect",  # correct, not overtime
    "slow_correct": "Slow but correct",  # correct, overtime
    "wasted": "Too fast, incorrect",  # incorrect, fast
    "incorrect": "Incorrect",  # incorrect, within time
    "overtimed": "Overtimed, incorrect",  # incorrect, overtime
    "confused": "Confused",  # unattempted, overtime
    "skipped": "Skipped",  # unattempted, not overtime
    "not_visited": "Not visited",
}

SLIP_DIAGNOSES = {Diagnosis.COMPUTATIONAL_SLIP, Diagnosis.SUBMISSION_ERROR}
CAUSE_OF = {
    Diagnosis.CONCEPTUAL_GAP: "conceptual",
    Diagnosis.COMPUTATIONAL_SLIP: "computational",
    Diagnosis.SUBMISSION_ERROR: "computational",
}
CAUSE_LABELS = {
    "negative_review": "Changed a correct answer",
    "conceptual": "Conceptual errors",
    "computational": "Computational slips",
    "unclear": "Cause not identified yet",
}


# ----------------------------------------------------------------------------- helpers


def _acc(correct: int, attempted: int) -> Optional[float]:
    return round(correct / attempted, 3) if attempted else None


def _norm(answer: Optional[str], q: m.Question) -> Optional[str]:
    """Event answers arrive raw from the player; compare them in the stored canonical form."""
    try:
        return _normalize_answer(answer, q.question_type)
    except ValueError:
        return answer.strip() if answer else None


def _category(outcome: str, eff: Optional[str]) -> str:
    if outcome == "not_visited":
        return "not_visited"
    if outcome == "correct":
        return "slow_correct" if eff == "overtime" else "perfect"
    if outcome == "incorrect":
        return {"fast": "wasted", "overtime": "overtimed"}.get(eff, "incorrect")
    return "confused" if eff == "overtime" else "skipped"


def _marking(bp: Blueprint, q: m.Question) -> Tuple[float, float, float]:
    sec = bp.section(q.section_id)
    if sec is None:
        return 0.0, 0.0, 0.0
    return float(sec.marking.correct), float(sec.marking.incorrect), float(sec.marking.unattempted)


def score_of(answer: Optional[str], q: m.Question, bp: Blueprint) -> float:
    right, wrong, blank = _marking(bp, q)
    if answer is None:
        return blank
    return right if answers_match(answer, q) else wrong


def _bucket() -> dict:
    return {"questions": 0, "attempted": 0, "correct": 0, "incorrect": 0, "unattempted": 0,
            "not_visited": 0, "marks": 0.0, "time_seconds": 0.0}


def _finish(name: str, b: dict, th: Thresholds) -> dict:
    return {
        "name": name, **{k: v for k, v in b.items() if k not in ("marks", "time_seconds")},
        "marks": round(b["marks"], 2), "time_seconds": round(b["time_seconds"]),
        "accuracy": _acc(b["correct"], b["attempted"]),
        "small_sample": b["attempted"] < th.min_sample,
    }


# ----------------------------------------------------------------------------- per question


@dataclass
class Row:
    attempt: m.QuestionAttempt
    question_id: str
    subject: str
    chapter: str
    difficulty: str
    allotted: int
    spent: float
    ratio: Optional[float]
    outcome: str
    efficiency: Optional[str]
    category: str
    marks: float
    initial_answer: Optional[str]
    initial_marks: float
    final_at: Optional[float]  # seconds since start of the final saved answer
    first_view: Optional[float]
    first_look_answer: Optional[str]
    first_look_known: bool
    visits: int
    diagnosis: Optional[m.QuestionDiagnosisRecord]


def _rows(sitting: m.Sitting, bp: Blueprint, diagnoses: Dict[int, m.QuestionDiagnosisRecord],
          tl: Optional[Timeline], th: Thresholds) -> List[Row]:
    out: List[Row] = []
    for a in sorted(sitting.attempts, key=lambda a: a.question_pk):
        q = a.question
        qid = q.question_id
        ev = tl.questions.get(qid) if tl else None
        visits = (ev.visits if ev else 0) if tl else a.visits
        spent = (ev.active_ms / 1000 if ev else 0.0) if tl else float(a.time_spent_seconds)
        allotted = expected_seconds(q)

        if not visits and a.student_answer is None:
            outcome = "not_visited"
        elif a.student_answer is None:
            outcome = "unattempted"
        else:
            outcome = "correct" if a.is_correct else "incorrect"
        ratio = spent / max(1, allotted) if visits else None
        eff = None
        if ratio is not None:
            eff = ("overtime" if ratio > th.overtime_ratio
                   else "fast" if ratio < th.fast_ratio.get(q.difficulty.value, 0.25) else "within_time")

        # Initial saved answer, final-answer time, first-look answer.
        if ev is not None:
            initial = _norm(ev.initial_answer, q)
            final_at = ev.final_answer_ms / 1000 if ev.final_answer_ms is not None else None
            first_view = ev.first_view_ms / 1000 if ev.first_view_ms is not None else None
            first_look_answer, first_look_known = _norm(ev.answer_after_first_visit, q), True
        else:
            history = a.answer_history or []
            initial = next((h.get("answer") for h in history if h.get("answer") is not None), a.student_answer)
            if history:
                final_at = history[-1].get("at_seconds")
            elif a.student_answer is not None and a.visits == 1 and a.first_seen_at_seconds is not None:
                final_at = a.first_seen_at_seconds + a.time_spent_seconds  # single visit: saved on leaving
            else:
                final_at = None
            first_view = a.first_seen_at_seconds
            # Without events we only know the first-look answer when there was a single visit.
            first_look_known = a.visits == 1
            first_look_answer = a.student_answer if first_look_known else None

        out.append(Row(
            attempt=a, question_id=qid, subject=q.subject.value, chapter=resolve_question(q).names[1],  # canonical name
            difficulty=q.difficulty.value, allotted=allotted, spent=spent,
            ratio=round(ratio, 2) if ratio is not None else None, outcome=outcome, efficiency=eff,
            category=_category(outcome, eff), marks=score_of(a.student_answer, q, bp),
            initial_answer=initial, initial_marks=score_of(initial, q, bp),
            final_at=final_at, first_view=first_view, first_look_answer=first_look_answer,
            first_look_known=first_look_known, visits=visits, diagnosis=diagnoses.get(a.id),
        ))
    return out


# ----------------------------------------------------------------------------- metric blocks


def _group(rows: List[Row], key, th: Thresholds, order: Optional[List[str]] = None) -> List[dict]:
    buckets: Dict[str, dict] = defaultdict(_bucket)
    for r in rows:
        b = buckets[key(r)]
        b["questions"] += 1
        b["marks"] += r.marks
        b["time_seconds"] += r.spent
        if r.outcome in ("correct", "incorrect"):
            b["attempted"] += 1
            b[r.outcome] += 1
        else:
            b[r.outcome] += 1
    names = order or sorted(buckets)
    return [_finish(n, buckets[n], th) for n in names if n in buckets]


def _curve(rows: List[Row], bp: Blueprint, th: Thresholds) -> dict:
    duration = bp.duration_minutes * 60
    n = max(1, -(-duration // th.interval_seconds))
    slots = [{"index": i, "start_minute": i * th.interval_seconds // 60,
              "end_minute": min(duration, (i + 1) * th.interval_seconds) // 60,
              "answered": 0, "correct": 0, "incorrect": 0, "net_marks": 0.0, "hard": 0, "viewed_first_time": 0}
             for i in range(n)]
    unplaced = 0
    for r in rows:
        if r.first_view is not None:
            slots[min(n - 1, int(r.first_view // th.interval_seconds))]["viewed_first_time"] += 1
        if r.outcome not in ("correct", "incorrect"):
            continue
        if r.final_at is None:
            unplaced += 1
            continue
        s = slots[min(n - 1, int(r.final_at // th.interval_seconds))]
        s["answered"] += 1
        s[r.outcome] += 1
        s["net_marks"] += r.marks
        s["hard"] += int(r.difficulty == "hard")
    for s in slots:
        s["accuracy"] = _acc(s["correct"], s["answered"])
        s["net_marks"] = round(s["net_marks"], 2)
        s["small_sample"] = s["answered"] < th.min_sample

    # A drop is only mentioned with enough attempts on both sides, and never called fatigue.
    note = None
    filled = [s for s in slots if s["answered"] >= th.min_sample]
    if len(filled) >= 2:
        last, earlier = filled[-1], filled[:-1]
        e_ans = sum(s["answered"] for s in earlier)
        e_acc = sum(s["correct"] for s in earlier) / e_ans
        drop = e_acc - last["accuracy"]
        if drop >= th.accuracy_drop_points:
            harder = last["hard"] / last["answered"] - sum(s["hard"] for s in earlier) / e_ans
            note = {
                "kind": "accuracy_drop", "interval": last["index"], "drop_points": round(drop, 3),
                "harder_questions_late": harder >= th.harder_mix_points,
                "text": (f"Accuracy fell from {e_acc:.0%} to {last['accuracy']:.0%} in minutes "
                         f"{last['start_minute']}-{last['end_minute']}"
                         + (", but those questions were harder than earlier ones." if harder >= th.harder_mix_points
                            else f" on {last['answered']} answers. Check whether you were rushing or tired.")),
            }
    return {"interval_minutes": th.interval_seconds // 60, "intervals": slots,
            "answers_without_timestamp": unplaced, "note": note,
            "basis": "Each answer is placed by the time its final answer was saved."}


def _time_block(rows: List[Row], th: Thresholds) -> dict:
    attempted = [r for r in rows if r.outcome in ("correct", "incorrect")]
    sinks = sorted(
        (r for r in rows if r.efficiency == "overtime" and r.outcome in ("incorrect", "unattempted")),
        key=lambda r: -(r.spent - r.allotted),
    )
    return {
        "total_active_seconds": round(sum(r.spent for r in rows)),
        "avg_seconds_per_attempted": round(sum(r.spent for r in attempted) / len(attempted)) if attempted else None,
        "on_correct_seconds": round(sum(r.spent for r in rows if r.outcome == "correct")),
        "on_incorrect_seconds": round(sum(r.spent for r in rows if r.outcome == "incorrect")),
        "on_unanswered_seconds": round(sum(r.spent for r in rows if r.outcome == "unattempted")),
        "stuck": [  # overtime and not solved: the questions where time went without marks
            {"question_id": r.question_id, "subject": r.subject, "chapter": r.chapter, "difficulty": r.difficulty,
             "spent_seconds": round(r.spent), "allotted_seconds": r.allotted, "time_ratio": r.ratio,
             "outcome": r.outcome, "visits": r.visits}
            for r in sinks[:8]
        ],
    }


def _first_look(rows: List[Row], tl: Optional[Timeline]) -> dict:
    total = len(rows)
    viewed = [r for r in rows if r.first_view is not None]
    complete = len(viewed) == total and total > 0
    known = [r for r in rows if r.first_look_known and r.first_look_answer is not None]
    correct = [r for r in known if answers_match(r.first_look_answer, r.attempt.question)]
    return {
        "viewed": len(viewed), "questions": total, "complete": complete,
        # time until every question had been opened at least once; null when some never were
        "completed_at_seconds": round(max(r.first_view for r in viewed)) if complete else None,
        "attempted": len(known), "correct": len(correct), "accuracy": _acc(len(correct), len(known)),
        "exact": tl is not None,
        "basis": ("Answer held when the student first left each question (from exam events)." if tl is not None
                  else "Only questions opened once are counted: without exam events a revisited question's "
                       "first-look answer is unknown."),
    }


def _subject_movement(rows: List[Row], tl: Optional[Timeline], th: Thresholds) -> dict:
    subject_of = {r.question_id: r.subject for r in rows}
    if tl is not None:
        segments: List[dict] = []
        total = rapid = 0
        rapid_examples: List[str] = []
        prev = None
        for v in tl.visits:
            subj = subject_of.get(v.question_id)
            if subj is None:
                continue
            if segments and segments[-1]["subject"] == subj:
                seg = segments[-1]
            else:
                seg = {"subject": subj, "start_seconds": round(v.start_ms / 1000), "active_seconds": 0, "questions": 0}
                segments.append(seg)
                if prev is not None:
                    total += 1
                    if (prev.is_revisit and not prev.saved
                            and prev.active_seconds < th.rapid_switch_seconds):
                        rapid += 1
                        rapid_examples.append(prev.question_id)
            seg["active_seconds"] += round(v.active_seconds)
            seg["end_seconds"] = round((v.end_ms or v.start_ms) / 1000)
            seg["questions"] += 1
            prev = v
        per_subject: Dict[str, int] = defaultdict(int)
        for s in segments:
            per_subject[s["subject"]] += s["active_seconds"]
        return {"source": "events", "total_switches": total, "rapid_switches": rapid,
                "rapid_switch_questions": rapid_examples[:10], "segments": segments,
                "time_per_subject_seconds": dict(per_subject)}

    order = sorted((r for r in rows if r.attempt.first_seen_order), key=lambda r: r.attempt.first_seen_order)
    segments = []
    for r in order:
        if segments and segments[-1]["subject"] == r.subject:
            segments[-1]["questions"] += 1
        else:
            segments.append({"subject": r.subject, "start_seconds": r.first_view, "questions": 1})
    per_subject: Dict[str, int] = defaultdict(int)
    for r in rows:
        per_subject[r.subject] += round(r.spent)
    return {"source": "first_pass_only", "total_switches": max(0, len(segments) - 1), "rapid_switches": None,
            "rapid_switch_questions": [], "segments": segments, "time_per_subject_seconds": dict(per_subject),
            "note": "Without exam events only the order questions were first opened is known, so returns are not counted."}


def _negative_review(rows: List[Row]) -> dict:
    changed = [r for r in rows if r.initial_answer is not None and r.initial_answer != r.attempt.student_answer]
    neg = [r for r in changed if r.initial_marks > r.marks]
    pos = [r for r in changed if r.marks > r.initial_marks]
    return {
        "changed": len(changed),
        "correct_to_incorrect": [{"question_id": r.question_id, "initial": r.initial_answer,
                                  "final": r.attempt.student_answer, "marks_lost": round(r.initial_marks - r.marks, 2)}
                                 for r in neg],
        "incorrect_to_correct": [{"question_id": r.question_id, "initial": r.initial_answer,
                                  "final": r.attempt.student_answer, "marks_gained": round(r.marks - r.initial_marks, 2)}
                                 for r in pos],
        "marks_lost": round(sum(r.initial_marks - r.marks for r in neg), 2),
        "marks_gained": round(sum(r.marks - r.initial_marks for r in pos), 2),
    }


def _easy_probability(rows: List[Row], history: Optional[Tuple[int, int]], th: Thresholds) -> Tuple[Optional[float], str, int]:
    if history and history[1] >= th.min_sample:
        return history[0] / history[1], "your earlier tests", history[1]
    here = [r for r in rows if r.difficulty == "easy" and r.outcome in ("correct", "incorrect")]
    if len(here) >= th.min_sample:
        return sum(r.outcome == "correct" for r in here) / len(here), "this test", len(here)
    return None, "not enough Easy attempts yet", len(here)


def _marks_left(rows: List[Row], bp: Blueprint, neg: dict, history: Optional[Tuple[int, int]],
                th: Thresholds) -> dict:
    counted: set = set()
    confirmed: List[dict] = []
    for item in neg["correct_to_incorrect"]:
        confirmed.append({"question_id": item["question_id"], "kind": "negative_review", "marks": item["marks_lost"],
                          "basis": f"Saved {item['initial']} (correct) first, then changed to {item['final']}."})
        counted.add(item["question_id"])

    estimated: List[dict] = []
    for r in rows:
        d = r.diagnosis
        if (r.question_id in counted or r.outcome != "incorrect" or d is None
                or d.diagnosis not in SLIP_DIAGNOSES or d.confidence < th.min_diagnosis_confidence):
            continue
        right, _, _ = _marking(bp, r.attempt.question)
        estimated.append({"question_id": r.question_id, "kind": "computational_slip",
                          "marks": round(right - r.marks, 2), "confidence": round(d.confidence, 2),
                          "basis": d.rationale})
        counted.add(r.question_id)

    p, p_source, p_n = _easy_probability(rows, history, th)
    if p is not None:
        for r in rows:
            if r.outcome != "not_visited" or r.difficulty != "easy" or r.question_id in counted:
                continue
            right, wrong, blank = _marking(bp, r.attempt.question)
            gain = max(0.0, right * p + wrong * (1 - p) - blank)  # +4/-1: max(0, 5p - 1)
            if gain > 0:
                estimated.append({"question_id": r.question_id, "kind": "unvisited_easy", "marks": round(gain, 2),
                                  "basis": f"Expected gain at your {p:.0%} Easy accuracy ({p_source}, {p_n} attempts)."})
                counted.add(r.question_id)

    score = sum(r.marks for r in rows)
    c_total = round(sum(x["marks"] for x in confirmed), 2)
    e_total = round(sum(x["marks"] for x in estimated), 2)
    potential = min(bp.max_marks, score + c_total + e_total)
    return {
        "confirmed_marks": c_total, "estimated_marks": e_total, "confirmed": confirmed, "estimated": estimated,
        "easy_probability": round(p, 3) if p is not None else None, "easy_probability_source": p_source,
        "current_marks": round(score, 2), "potential_marks": round(potential, 2),
        "current_percent": round(100 * score / bp.max_marks, 1) if bp.max_marks else None,
        "potential_percent": round(100 * potential / bp.max_marks, 1) if bp.max_marks else None,
        "basis": "Confirmed = answer changes you can see in the log. Estimated = AI-diagnosed slips and "
                 "unvisited Easy questions at your usual accuracy. Each question is counted once.",
    }


def _loss_causes(rows: List[Row], bp: Blueprint, neg: dict, th: Thresholds) -> List[dict]:
    """Where were marks lost? Marks below full credit on each incorrect answer, by cause, counted once."""
    flipped = {x["question_id"] for x in neg["correct_to_incorrect"]}
    causes: Dict[str, dict] = {k: {"cause": k, "label": v, "marks": 0.0, "question_ids": []} for k, v in CAUSE_LABELS.items()}
    for r in rows:
        if r.outcome != "incorrect":
            continue
        right, _, _ = _marking(bp, r.attempt.question)
        d = r.diagnosis
        if r.question_id in flipped:
            key = "negative_review"
        elif d is not None and d.confidence >= th.min_diagnosis_confidence and d.diagnosis in CAUSE_OF:
            key = CAUSE_OF[d.diagnosis]
        else:
            key = "unclear"
        causes[key]["marks"] += right - r.marks
        causes[key]["question_ids"].append(r.question_id)
    return [dict(c, marks=round(c["marks"], 2)) for c in causes.values() if c["question_ids"]]


# ----------------------------------------------------------------------------- habits


HABIT_PRIORITY = ["negative_review", "unvisited_easy", "overtimed_unresolved", "rapid_switching",
                  "wasted_attempts", "incomplete_first_look", "accuracy_drop"]

HABIT_ACTIONS = {
    "negative_review": "Only change a saved answer when you can point to a concrete error in your first working.",
    "overtimed_unresolved": "Set a time limit for uncertain questions. When you cross it, mark for review and move on.",
    "wasted_attempts": "On questions you answer in seconds, re-read the question and options once before saving.",
    "unvisited_easy": "Do a quick first pass through every question so no Easy question is left unseen.",
    "rapid_switching": "When you return to a question, give it a fixed short window before leaving it again.",
    "accuracy_drop": "Plan your last 30 minutes: review marked questions instead of starting new long ones.",
    "incomplete_first_look": "Finish a first look of the whole paper early so you know where the easy marks are.",
}


def _habits(rows, curve, first_look, movement, neg, th) -> Tuple[List[dict], List[dict]]:
    pos: List[dict] = []
    bad: List[dict] = []
    by_cat: Dict[str, List[Row]] = defaultdict(list)
    for r in rows:
        by_cat[r.category].append(r)
    ids = lambda xs: [r.question_id for r in xs]  # noqa: E731
    attempted = [r for r in rows if r.outcome in ("correct", "incorrect")]

    if first_look["complete"]:
        mins = first_look["completed_at_seconds"] // 60
        pos.append({"id": "complete_first_look", "title": "Saw the whole paper",
                    "detail": f"You had opened every question by minute {mins}.", "question_ids": []})
    else:
        missing = [r for r in rows if r.first_view is None]
        bad.append({"id": "incomplete_first_look", "title": "Part of the paper never seen",
                    "detail": f"{len(missing)} question{'s' if len(missing) != 1 else ''} were never opened.",
                    "question_ids": ids(missing)[:15], "marks": None})
    easy = [r for r in attempted if r.difficulty == "easy"]
    if len(easy) >= th.min_sample:
        acc = sum(r.outcome == "correct" for r in easy) / len(easy)
        if acc >= 0.85:
            pos.append({"id": "easy_accuracy", "title": "Reliable on Easy questions",
                        "detail": f"{acc:.0%} correct on Easy questions ({sum(r.outcome == 'correct' for r in easy)}/{len(easy)}).",
                        "question_ids": []})
    if neg["incorrect_to_correct"]:
        pos.append({"id": "good_review", "title": "Productive answer review",
                    "detail": f"Your answer changes gained {neg['marks_gained']:g} marks.",
                    "question_ids": [x["question_id"] for x in neg["incorrect_to_correct"]]})
    if len(attempted) >= 10 and not by_cat["wasted"]:
        pos.append({"id": "no_rushed_errors", "title": "No rushed mistakes",
                    "detail": "None of your wrong answers came from rushing through a question.", "question_ids": []})
    if len(attempted) >= 10 and len(by_cat["overtimed"]) + len(by_cat["confused"]) == 0:
        pos.append({"id": "time_discipline", "title": "Good time discipline",
                    "detail": "You never went over time on a question you then got wrong or left blank.",
                    "question_ids": []})
    filled = [s for s in curve["intervals"] if s["answered"] >= th.min_sample]
    if len(filled) >= 2 and curve["note"] is None:
        pos.append({"id": "steady_accuracy", "title": "Steady accuracy through the exam",
                    "detail": "Your accuracy held up across the half-hour intervals.", "question_ids": []})

    if neg["correct_to_incorrect"]:
        n = len(neg["correct_to_incorrect"])
        bad.append({"id": "negative_review", "title": "Changed correct answers",
                    "detail": f"You changed {n} initially correct answer{'s' if n != 1 else ''} to incorrect, "
                              f"costing {neg['marks_lost']:g} marks.",
                    "question_ids": [x["question_id"] for x in neg["correct_to_incorrect"]], "marks": neg["marks_lost"]})
    stuck = by_cat["overtimed"] + by_cat["confused"]
    if len(stuck) >= 2:
        extra = round(sum(r.spent - r.allotted for r in stuck) / 60)
        bad.append({"id": "overtimed_unresolved", "title": "Stuck past the time limit",
                    "detail": f"{len(stuck)} questions ran over time and still ended wrong or blank "
                              f"(about {extra} extra minutes).",
                    "question_ids": ids(stuck), "marks": None})
    if len(by_cat["wasted"]) >= 3:
        bad.append({"id": "wasted_attempts", "title": "Rushed wrong answers",
                    "detail": f"{len(by_cat['wasted'])} wrong answers were given very quickly.",
                    "question_ids": ids(by_cat["wasted"]), "marks": None})
    unvisited_easy = [r for r in by_cat["not_visited"] if r.difficulty == "easy"]
    if unvisited_easy:
        bad.append({"id": "unvisited_easy", "title": "Easy questions left unseen",
                    "detail": f"{len(unvisited_easy)} Easy question{'s were' if len(unvisited_easy) != 1 else ' was'} never opened.",
                    "question_ids": ids(unvisited_easy), "marks": None})
    if movement.get("rapid_switches") and movement["rapid_switches"] >= 3:
        bad.append({"id": "rapid_switching", "title": "Quick exits after returning",
                    "detail": f"You switched subjects {movement['total_switches']} times; {movement['rapid_switches']} "
                              f"of those came within {th.rapid_switch_seconds // 60} minutes of returning to a "
                              "question you then left unanswered. Check whether you are abandoning questions too early.",
                    "question_ids": movement["rapid_switch_questions"], "marks": None})
    if curve["note"] and not curve["note"]["harder_questions_late"]:
        bad.append({"id": "accuracy_drop", "title": "Accuracy dropped late", "detail": curve["note"]["text"],
                    "question_ids": [], "marks": None})
    for h in bad:
        h["action"] = HABIT_ACTIONS.get(h["id"])
    return pos, bad


# ----------------------------------------------------------------------------- top level


def compute(
    sitting: m.Sitting,
    diagnoses: Dict[int, m.QuestionDiagnosisRecord],
    events: Optional[Iterable[m.ExamEvent]] = None,
    easy_history: Optional[Tuple[int, int]] = None,
    th: Thresholds = DEFAULT_THRESHOLDS,
) -> dict:
    """Full dashboard analytics for one sitting.

    ``easy_history``: (correct, attempted) on Easy questions in the student's *earlier* sittings,
    used for the unvisited-Easy expected gain."""
    bp = blueprint_of(sitting)
    events = list(events or [])
    known = [a.question.question_id for a in sitting.attempts]
    tl = replay(events, known_questions=known) if events else None
    rows = _rows(sitting, bp, diagnoses, tl, th)

    notes: List[str] = []
    if tl is None:
        notes.append("Timing comes from the uploaded summary, not from live exam events, so first-look accuracy "
                     "and subject switching are approximate.")
    else:
        if tl.unknown_questions:
            notes.append(f"Ignored events for questions not on this paper: {', '.join(tl.unknown_questions[:5])}.")
        mismatched = [r.question_id for r in rows if tl.questions.get(r.question_id)
                      and _norm(tl.questions[r.question_id].final_answer, r.attempt.question) != r.attempt.student_answer]
        if mismatched:
            notes.append(f"The event log's last answer differs from the submitted answer for "
                         f"{', '.join(mismatched[:5])}; scores use the submitted answers.")
    if not diagnoses:
        notes.append("This test has not been analysed yet, so slips and concept gaps are not separated.")

    subjects = _group(rows, lambda r: r.subject, th, ["Physics", "Chemistry", "Mathematics"])
    difficulty = _group(rows, lambda r: r.difficulty, th, ["easy", "medium", "hard"])
    chapters = _group(rows, lambda r: f"{r.subject}/{r.chapter}", th)
    curve = _curve(rows, bp, th)
    time_block = _time_block(rows, th)
    first_look = _first_look(rows, tl)
    movement = _subject_movement(rows, tl, th)
    neg = _negative_review(rows)
    left = _marks_left(rows, bp, neg, easy_history, th)
    causes = _loss_causes(rows, bp, neg, th)
    positive, negative = _habits(rows, curve, first_look, movement, neg, th)

    cats = {k: {"label": v, "count": 0, "question_ids": []} for k, v in CATEGORIES.items()}
    for r in rows:
        cats[r.category]["count"] += 1
        cats[r.category]["question_ids"].append(r.question_id)

    ranked = [c for c in chapters if c["attempted"] >= 3]
    top = max(ranked, key=lambda c: (c["accuracy"], c["correct"]), default=None)

    score = sum(r.marks for r in rows)
    counts = {k: sum(r.outcome == k for r in rows) for k in ("correct", "incorrect", "unattempted", "not_visited")}

    # The student-facing three questions.
    unvisited_gain = sum(x["marks"] for x in left["estimated"] if x["kind"] == "unvisited_easy")
    for h in negative:
        if h["id"] == "unvisited_easy" and unvisited_gain:
            h["marks"] = round(unvisited_gain, 2)
    ranked_habits = sorted(negative, key=lambda h: (-(h.get("marks") or 0), HABIT_PRIORITY.index(h["id"])))
    worst_habit = ranked_habits[0] if ranked_habits else None
    hurt = worst_habit["detail"] if worst_habit else None
    by_id = {h["id"]: h for h in negative}
    if "overtimed_unresolved" in by_id and "unvisited_easy" in by_id:  # the classic trade-off, said once
        n_stuck = len(by_id["overtimed_unresolved"]["question_ids"])
        n_easy = len(by_id["unvisited_easy"]["question_ids"])
        hurt = (f"You spent too long on {n_stuck} questions you did not solve while leaving {n_easy} Easy "
                f"question{'s' if n_easy != 1 else ''} unvisited.")
        worst_habit = by_id["overtimed_unresolved"]
    kinds = {x["kind"] for x in left["estimated"]}
    where = " and ".join(w for k, w in (("computational_slip", "identified slips"),
                                         ("unvisited_easy", "Easy questions you left unvisited")) if k in kinds)
    summary = {
        "where_lost": causes,
        "habit_that_hurt": hurt,
        "change_next_time": worst_habit["action"] if worst_habit else None,
        "headline": " ".join(x for x in (
            f"You lost {left['confirmed_marks']:g} confirmed marks by changing correct answers."
            if left["confirmed_marks"] else None,
            f"There were {'another ' if left['confirmed_marks'] else ''}{left['estimated_marks']:g} estimated marks "
            f"of opportunity in {where}."
            if left["estimated_marks"] else None,
        ) if x) or None,
    }

    return {
        "analytics_version": ANALYTICS_VERSION,
        "telemetry_source": "events" if tl is not None else "summary",
        "data_notes": notes,
        "thresholds": {"fast_ratio": th.fast_ratio, "overtime_ratio": th.overtime_ratio,
                       "rapid_switch_seconds": th.rapid_switch_seconds, "min_sample": th.min_sample},
        "score": {"marks": round(score, 2), "max_marks": bp.max_marks,
                  "percent": round(100 * score / bp.max_marks, 1) if bp.max_marks else None,
                  **counts, "attempted": counts["correct"] + counts["incorrect"],
                  "accuracy": _acc(counts["correct"], counts["correct"] + counts["incorrect"])},
        "subjects": subjects,
        "difficulty": difficulty,
        "chapters": chapters,
        "top_chapter": top,
        "categories": cats,
        "questions": [
            {"question_id": r.question_id, "subject": r.subject, "chapter": r.chapter,
             "topic": r.attempt.question.topic, "subtopic": r.attempt.question.subtopic,
             "difficulty": r.difficulty, "outcome": r.outcome, "time_efficiency": r.efficiency,
             "category": r.category, "student_answer": r.attempt.student_answer,
             "correct_answer": r.attempt.question.correct_answer, "initial_answer": r.initial_answer,
             "marks": r.marks, "spent_seconds": round(r.spent), "allotted_seconds": r.allotted,
             "time_ratio": r.ratio, "visits": r.visits,
             "diagnosis": ({"label": r.diagnosis.diagnosis.value, "confidence": round(r.diagnosis.confidence, 2),
                            "rationale": r.diagnosis.rationale, "evidence_sources": r.diagnosis.evidence_sources}
                           if r.diagnosis else None)}
            for r in rows
        ],
        "time": time_block,
        "curve": curve,
        "first_look": first_look,
        "subject_movement": movement,
        "negative_review": neg,
        "marks_left": left,
        "habits": {"positive": positive, "negative": negative},
        "summary": summary,
    }
