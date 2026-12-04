"""Consent, data deletion and access control (roadmap Step 18).

* AI consent: a student's rough-work images and results are sent to the Claude API only after
  consent is recorded (by the student, or a parent/guardian for minors). Without it every
  step runs on its deterministic path; nothing leaves the server.
* Deletion: removes the student, everything derived from them (sittings, attempts, rough
  work, digests, memory, feedback, strategies) and their stored files. Token-ledger rows are
  kept for cost accounting but lose the student id (FK set to NULL).
* Access token: when `API_AUTH_TOKEN` is set, every API call except /api/health needs
  `Authorization: Bearer <token>`.
"""

from __future__ import annotations

import logging
import secrets
from typing import List, Optional, Tuple

from fastapi import Depends, Header, HTTPException
from sqlalchemy.orm import Session

from app import crud
from app.ai.claude import Claude
from app.core.config import Settings, get_settings
from app.models.types import utcnow
from app.services.rough_work import sitting_file_uris
from app.storage import Storage, delete_prefix_quietly, delete_quietly

log = logging.getLogger(__name__)

NO_CONSENT = ("consent for AI processing has not been recorded for this student (record it on the Upload "
              "page); results use the rule-based analysis only")
OVER_CAP = "monthly AI token cap reached (AI_MONTHLY_TOKEN_CAP={cap}); deterministic analysis only"


def claude_for(db: Session, student_id: str, claude: Optional[Claude]) -> Tuple[Optional[Claude], Optional[str]]:
    """The Claude client to use for this student, or (None, reason).

    AI is skipped when the student has no recorded consent, or when the month's token ledger has
    reached AI_MONTHLY_TOKEN_CAP (cost guard; 0 = no cap)."""
    if claude is None:
        return None, None
    student = crud.get_student(db, student_id)
    if not student.consent_ai_processing:
        return None, NO_CONSENT.format(id=student_id)
    cap = get_settings().ai_monthly_token_cap
    if cap > 0:
        from app.ai.ledger import month_tokens  # local import: ledger imports the AI gateway

        if month_tokens(db) >= cap:
            log.warning("AI skipped for %s: monthly token cap %s reached", student_id, cap)
            return None, OVER_CAP.format(cap=cap)
    return claude, None


def record_consent(db: Session, student_id: str, ai_processing: bool, given_by: str) -> None:
    student = crud.get_student(db, student_id)
    student.consent_ai_processing = ai_processing
    student.consent_given_by = given_by
    student.consent_recorded_at = utcnow()
    db.flush()


def delete_student(db: Session, storage: Storage, student_id: str) -> int:
    """Delete all of a student's data. Returns the number of stored files removed."""
    uris: List[str] = []
    for s in crud.list_sittings_for_student(db, student_id):
        uris += sitting_file_uris(crud.get_sitting(db, s.id))
    crud.delete_student(db, student_id)
    db.commit()
    delete_quietly(storage, uris)
    # The student's own folders too, so no empty folder named after them is left behind.
    for prefix in STUDENT_PREFIXES:
        delete_prefix_quietly(storage, prefix.format(student_id=student_id))
    return len(uris)


# Storage folders that hold one student's files only (see ingestion.py and rough_work.py).
STUDENT_PREFIXES = ("raw/sittings/{student_id}", "rough_work/{student_id}")


def require_token(authorization: str = Header(default=""), settings: Settings = Depends(get_settings)) -> None:
    expected = settings.api_auth_token
    if not expected:
        return
    if not secrets.compare_digest(authorization.encode(), f"Bearer {expected}".encode()):
        raise HTTPException(401, "missing or invalid access token", headers={"WWW-Authenticate": "Bearer"})
