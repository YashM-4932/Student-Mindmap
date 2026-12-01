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

import secrets
from typing import List, Optional, Tuple

from fastapi import Depends, Header, HTTPException
from sqlalchemy.orm import Session

from app import crud
from app.ai.claude import Claude
from app.core.config import Settings, get_settings
from app.models.types import utcnow
from app.services.rough_work import sitting_file_uris
from app.storage import Storage, delete_quietly

NO_CONSENT = "AI processing needs recorded consent (POST /api/students/{id}/consent); deterministic analysis only"


def claude_for(db: Session, student_id: str, claude: Optional[Claude]) -> Tuple[Optional[Claude], Optional[str]]:
    """The Claude client to use for this student, or (None, reason)."""
    if claude is None:
        return None, None
    student = crud.get_student(db, student_id)
    if not student.consent_ai_processing:
        return None, NO_CONSENT.format(id=student_id)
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
    return len(uris)


def require_token(authorization: str = Header(default=""), settings: Settings = Depends(get_settings)) -> None:
    expected = settings.api_auth_token
    if not expected:
        return
    if not secrets.compare_digest(authorization.encode(), f"Bearer {expected}".encode()):
        raise HTTPException(401, "missing or invalid access token", headers={"WWW-Authenticate": "Bearer"})
