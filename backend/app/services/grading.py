"""Grading that honours key status (normal / multiple correct / bonus / dropped).

Questions created through the old JSON/CSV path have no ``QuestionMeta`` row and grade exactly
as before (one correct answer, numerical tolerance). Imported papers can carry extra accepted
answers, or a provisional key revision such as a bonus or dropped question.

``regrade_paper`` rewrites ``question_attempts.is_correct`` for every sitting of a paper; the
caller re-runs the processing pipeline for sittings whose grades changed.
"""

from __future__ import annotations

from typing import Dict, List, Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from app import models as m
from app.schemas.assessment import QuestionType


def _matches(answer: str, key: str, qtype: QuestionType, tolerance: float) -> bool:
    if qtype == QuestionType.NUMERICAL:
        try:
            return abs(float(answer) - float(key)) <= tolerance
        except ValueError:
            return False
    return answer == key


def grade(q: m.Question, answer: Optional[str], meta: Optional[m.QuestionMeta]) -> Optional[bool]:
    """None = unattempted (or a dropped question, which is out of scoring)."""
    if answer is None:
        return None
    status = meta.key_status if meta else m.KeyStatus.NORMAL
    if status == m.KeyStatus.DROPPED:
        return None
    if status == m.KeyStatus.BONUS:
        return True
    keys = [q.correct_answer] + list(meta.accepted_answers if meta else [])
    return any(_matches(answer, k, q.question_type, q.numerical_tolerance) for k in keys)


def metas_for(db: Session, question_pks: List[int]) -> Dict[int, m.QuestionMeta]:
    if not question_pks:
        return {}
    rows = db.scalars(select(m.QuestionMeta).where(m.QuestionMeta.question_pk.in_(question_pks)))
    return {r.question_pk: r for r in rows}


def apply_to_sitting(db: Session, sitting: m.Sitting) -> int:
    """Re-grade one sitting's attempts. Returns how many changed."""
    metas = metas_for(db, [a.question_pk for a in sitting.attempts])
    changed = 0
    for a in sitting.attempts:
        new = grade(a.question, a.student_answer, metas.get(a.question_pk))
        if new != a.is_correct:
            a.is_correct = new
            changed += 1
    db.flush()
    return changed


def regrade_paper(db: Session, assessment_id: str) -> List[m.Sitting]:
    """Re-grade every sitting of a paper. Returns the sittings whose grades changed."""
    sittings = db.scalars(select(m.Sitting).where(m.Sitting.assessment_id == assessment_id)).all()
    return [s for s in sittings if apply_to_sitting(db, s)]
