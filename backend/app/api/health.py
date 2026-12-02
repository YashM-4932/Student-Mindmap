from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app import models as m
from app.ai.claude import ai_switch_on, credentials_available, model_name, set_ai_switch
from app.core.config import get_settings
from app.db import get_db
from app.schemas import ANALYSIS_SCHEMA_VERSION, SCHEMA_VERSION
from app.services.privacy import require_token

router = APIRouter(tags=["health"])


@router.get("/health")
def health(db: Session = Depends(get_db)) -> dict:
    try:
        db.execute(text("SELECT 1"))
        db_status = "ok"
    except Exception as exc:  # report, don't crash the probe
        db_status = f"error: {exc.__class__.__name__}"
    settings = get_settings()
    return {
        "status": "ok" if db_status == "ok" else "degraded",
        "database": db_status,
        "database_backend": settings.database_url.split(":", 1)[0],
        "ai_provider": settings.llm_provider,
        "ai_model": model_name(settings),
        "ai_configured": settings.claude_enabled and credentials_available(settings),
        "ai_enabled": ai_switch_on(),
        "schema_versions": {"assessment": SCHEMA_VERSION, "analysis": ANALYSIS_SCHEMA_VERSION},
    }


# ------------------------------------------------------------------ AI switch + status (header pill)
class AISwitch(BaseModel):
    enabled: bool


def _ai_status(db: Session) -> dict:
    """Whether AI is switched on, set up, and whether its most recent call reached the API.

    No test call is made (that would spend quota): the last row of the token ledger tells us.
    A call that came back but was unusable (truncated, invalid) still means the API is reachable;
    only an "error" row (network failure, auth, rate limit or quota) counts as down.
    """
    settings = get_settings()
    configured = bool(settings.claude_enabled and credentials_available(settings))
    last = db.scalars(select(m.TokenUsage).order_by(m.TokenUsage.id.desc()).limit(1)).first()
    if not ai_switch_on():
        state = "off"
    elif not configured:
        state = "not_configured"
    elif last is not None and last.status == "error":
        state = "down"
    else:
        state = "ok"
    return {
        "enabled": ai_switch_on(),
        "configured": configured,
        "provider": settings.llm_provider,
        "model": model_name(settings),
        "state": state,
        "last_call": None if last is None else {
            "task": last.task,
            "status": last.status,
            "at": last.created_at.isoformat() if last.created_at else None,
            "detail": (last.detail or "")[:200] or None,
        },
    }


@router.get("/ai", dependencies=[Depends(require_token)])
def ai_status(db: Session = Depends(get_db)) -> dict:
    return _ai_status(db)


@router.put("/ai", dependencies=[Depends(require_token)])
def set_ai(body: AISwitch, db: Session = Depends(get_db)) -> dict:
    set_ai_switch(body.enabled)
    return _ai_status(db)
