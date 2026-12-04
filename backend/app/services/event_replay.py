"""Replay exam-player events into a per-question timeline (deterministic, no LLM).

Input: the ordered events for one (student, paper). Output: every visit to every question with
its *active* time (time with the tab focused and the student not idle), every answer save in
order, and the time each question was first opened.

Rules
-----
* A ``question_view`` closes the previous visit and opens a new one at the same instant.
* Active time stops on ``focus_lost`` / ``idle_start`` and restarts on ``focus_gained`` /
  ``idle_end`` (only when both focus and activity are back).
* ``exam_submit`` closes the open visit. Without it, the last event closes the exam.
* Viewing the same question twice in a row (e.g. the player re-renders) is one visit.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, Iterable, List, Optional

from app.models.events import ExamEventType as T


@dataclass
class Visit:
    question_id: str
    start_ms: int
    end_ms: int = 0
    active_ms: int = 0
    saved: bool = False  # an answer was saved or cleared during this visit
    answer_at_end: Optional[str] = None
    is_revisit: bool = False

    @property
    def active_seconds(self) -> float:
        return self.active_ms / 1000


@dataclass
class Save:
    at_ms: int
    previous: Optional[str]
    new: Optional[str]  # None = cleared


@dataclass
class QuestionTimeline:
    question_id: str
    first_view_ms: Optional[int] = None
    active_ms: int = 0
    visits: int = 0
    saves: List[Save] = field(default_factory=list)
    answer_after_first_visit: Optional[str] = None
    first_visit_done: bool = False

    @property
    def initial_answer(self) -> Optional[str]:
        """First answer ever saved (the 'initial saved answer' for negative-review analysis)."""
        return next((s.new for s in self.saves if s.new is not None), None)

    @property
    def final_answer(self) -> Optional[str]:
        return self.saves[-1].new if self.saves else None

    @property
    def final_answer_ms(self) -> Optional[int]:
        return self.saves[-1].at_ms if self.saves else None


@dataclass
class Timeline:
    questions: Dict[str, QuestionTimeline]
    visits: List[Visit]
    exam_end_ms: int
    submitted: bool
    focus_lost_ms: int  # total time with the tab hidden / window blurred
    idle_ms: int  # total idle time (while focused)
    unknown_questions: List[str]


def replay(events: Iterable, known_questions: Optional[Iterable[str]] = None) -> Timeline:
    """``events``: objects with seq/client_seq, at_ms, event_type/type, question_id, new_answer.

    Accepts both ORM rows (``ExamEvent``) and the request schema (``ExamEventIn``)."""
    known = set(known_questions) if known_questions is not None else None
    evs = sorted(events, key=lambda e: e.client_seq if hasattr(e, "client_seq") else e.seq)

    questions: Dict[str, QuestionTimeline] = {}
    visits: List[Visit] = []
    unknown: List[str] = []
    seen: set = set()
    answers: Dict[str, Optional[str]] = {}

    current: Optional[Visit] = None
    focused, idle = True, False
    active_from: Optional[int] = None  # start of the running active segment, None while paused
    paused_from: Optional[int] = None
    focus_lost_ms = idle_ms = 0
    lost_at = idle_at = 0
    last_ms = 0
    submitted = False

    def qt(qid: str) -> QuestionTimeline:
        if qid not in questions:
            questions[qid] = QuestionTimeline(question_id=qid)
        return questions[qid]

    def pause(t: int) -> None:
        nonlocal active_from, paused_from
        if active_from is not None and current is not None:
            current.active_ms += max(0, t - active_from)
        active_from = None
        if paused_from is None:
            paused_from = t

    def resume(t: int) -> None:
        nonlocal active_from, paused_from
        if focused and not idle and active_from is None:
            active_from = t
            paused_from = None

    def close_visit(t: int) -> None:
        nonlocal current, active_from
        if current is None:
            return
        if active_from is not None:
            current.active_ms += max(0, t - active_from)
            active_from = t  # the next visit starts its own segment at the same instant
        current.end_ms = t
        current.answer_at_end = answers.get(current.question_id)
        q = qt(current.question_id)
        q.active_ms += current.active_ms
        if not q.first_visit_done:
            q.first_visit_done = True
            q.answer_after_first_visit = current.answer_at_end
        current = None

    for e in evs:
        etype = T(getattr(e, "event_type", None) or e.type)
        t = max(int(e.at_ms), last_ms)  # tolerate small clock reordering
        last_ms = t
        qid = e.question_id
        if qid and known is not None and qid not in known:
            if qid not in unknown:
                unknown.append(qid)
            continue

        if etype == T.QUESTION_VIEW:
            if current is not None and current.question_id == qid:
                continue
            close_visit(t)
            q = qt(qid)
            q.visits += 1
            if q.first_view_ms is None:
                q.first_view_ms = t
            current = Visit(question_id=qid, start_ms=t, is_revisit=qid in seen)
            visits.append(current)
            seen.add(qid)
            if active_from is None:
                resume(t)
            else:
                # Time with no question open (instructions before the first view) belongs to
                # no question: this visit's segment starts now.
                active_from = t
        elif etype in (T.ANSWER_SAVE, T.ANSWER_CLEAR):
            new = e.new_answer if etype == T.ANSWER_SAVE else None
            prev = answers.get(qid)
            if new == prev:
                continue  # re-saving the same answer is not a change
            qt(qid).saves.append(Save(at_ms=t, previous=prev, new=new))
            answers[qid] = new
            if current is not None and current.question_id == qid:
                current.saved = True
        elif etype == T.FOCUS_LOST:
            if focused:
                pause(t)
                focused = False
                lost_at = t
        elif etype == T.FOCUS_GAINED:
            if not focused:
                focus_lost_ms += max(0, t - lost_at)
                focused = True
                resume(t)
        elif etype == T.IDLE_START:
            if not idle:
                pause(t)
                idle = True
                idle_at = t
        elif etype == T.IDLE_END:
            if idle:
                idle_ms += max(0, t - idle_at)
                idle = False
                resume(t)
        elif etype == T.EXAM_START:
            resume(t)
        elif etype == T.EXAM_SUBMIT:
            close_visit(t)
            submitted = True
            break

    close_visit(last_ms)
    return Timeline(
        questions=questions, visits=visits, exam_end_ms=last_ms, submitted=submitted,
        focus_lost_ms=focus_lost_ms, idle_ms=idle_ms, unknown_questions=unknown,
    )


def attempt_fields(tl: Timeline, question_id: str) -> dict:
    """The existing ``Attempt`` telemetry fields, derived from events.

    Lets an online test player build the v1 Assessment payload from the same events, so the
    summary telemetry and the event log can never disagree."""
    q = tl.questions.get(question_id)
    if q is None or not q.visits:
        return {"time_spent_seconds": 0, "first_seen_order": None, "first_seen_at_seconds": None,
                "visits": 0, "answer_changes": 0, "answer_history": []}
    order = sorted((x for x in tl.questions.values() if x.first_view_ms is not None), key=lambda x: x.first_view_ms)
    return {
        "time_spent_seconds": round(q.active_ms / 1000),
        "first_seen_order": next(i for i, x in enumerate(order, start=1) if x.question_id == question_id),
        "first_seen_at_seconds": q.first_view_ms // 1000,
        "visits": q.visits,
        "answer_changes": max(0, len(q.saves) - 1),
        "answer_history": [{"answer": s.new, "at_seconds": s.at_ms // 1000} for s in q.saves],
    }
