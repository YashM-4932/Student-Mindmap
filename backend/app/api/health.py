import logging
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app import models as m
from app.ai.claude import ai_switch_on, credentials_available, model_name, set_ai_switch
from app.core.config import Settings, get_settings
from app.db import get_db
from app.schemas import ANALYSIS_SCHEMA_VERSION, SCHEMA_VERSION
from app.services.privacy import require_token

router = APIRouter(tags=["health"])
log = logging.getLogger(__name__)

# When the key was last replaced from the app: ledger errors from before it say nothing about the new key.
_key_changed_at: Optional[datetime] = None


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
        "storage_backend": settings.storage_backend,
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
    elif last is not None and last.status == "error" and _counts_for_current_key(last.created_at):
        state = "down"
    else:
        state = "ok"
    return {
        "enabled": ai_switch_on(),
        "configured": configured,
        "provider": settings.llm_provider,
        "model": model_name(settings),
        "state": state,
        "key_hint": _key_hint(settings) if configured else None,
        "last_call": None if last is None else {
            "task": last.task,
            "status": last.status,
            "at": last.created_at.isoformat() if last.created_at else None,
            "detail": (last.detail or "")[:200] or None,
        },
    }


def _counts_for_current_key(at: Optional[datetime]) -> bool:
    """A ledger row from before the key was last replaced says nothing about the new key."""
    if _key_changed_at is None or at is None:
        return True
    at = at if at.tzinfo else at.replace(tzinfo=timezone.utc)
    return at >= _key_changed_at


def _key_hint(settings) -> Optional[str]:
    """The last 4 characters of the configured key, never more."""
    key = settings.groq_api_key if settings.llm_provider == "groq" else settings.anthropic_api_key
    return f"…{key[-4:]}" if key and len(key) >= 12 else None


# ------------------------------------------------------------------ replace the AI API key from the app
KEY_ENV = {"groq": "GROQ_API_KEY", "anthropic": "ANTHROPIC_API_KEY"}
_LOCAL_HOSTS = {"127.0.0.1", "::1", "localhost", "testclient"}  # "testclient": FastAPI's in-process test client


class AIKey(BaseModel):
    api_key: str = Field(min_length=20, max_length=300)


def local_only(request: Request) -> None:
    """Changing a secret is allowed only from this computer (the Vite proxy also comes from 127.0.0.1)."""
    host = request.client.host if request.client else ""
    if host not in _LOCAL_HOSTS:
        raise HTTPException(403, "the API key can only be changed from the computer running the app")


def check_key(provider: str, key: str, settings) -> tuple:
    """Cheapest real check: list the provider's models with the key. Spends no tokens.

    Returns (ok, message). The key is sent only as an auth header and never logged or returned.
    """
    if provider == "groq":
        url, headers = f"{settings.groq_base_url.rstrip('/')}/models", {"Authorization": f"Bearer {key}"}
    else:
        url, headers = "https://api.anthropic.com/v1/models", {"x-api-key": key, "anthropic-version": "2023-06-01"}
    try:
        r = httpx.get(url, headers=headers, timeout=15)
    except httpx.HTTPError as exc:
        return False, f"could not reach {provider} ({exc.__class__.__name__})"
    if r.status_code == 200:
        return True, "key works"
    if r.status_code in (401, 403):
        return False, f"{provider} rejected this key"
    return False, f"{provider} answered {r.status_code}; key not saved"


def env_file_for(name: str) -> Path:
    """The .env file that holds `name` (the last one wins, as in Settings), else the project .env."""
    files = [Path(p) for p in Settings.model_config["env_file"]]
    for path in reversed(files):
        if path.is_file() and re.search(rf"(?m)^\s*{name}\s*=", path.read_text(encoding="utf-8")):
            return path
    return files[0]


def write_env_value(path: Path, name: str, value: str) -> None:
    """Set NAME=value in a .env file, keeping every other line; written atomically."""
    text_ = path.read_text(encoding="utf-8") if path.is_file() else ""
    line = f"{name}={value}"
    pattern = re.compile(rf"(?m)^\s*{name}\s*=.*$")
    if pattern.search(text_):
        text_ = pattern.sub(lambda _m: line, text_, count=1)
    else:
        text_ = (text_ if not text_ or text_.endswith("\n") else text_ + "\n") + line + "\n"
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text_, encoding="utf-8")
    os.replace(tmp, path)


@router.put("/ai/key", dependencies=[Depends(require_token), Depends(local_only)])
def set_ai_key(body: AIKey, db: Session = Depends(get_db)) -> dict:
    key = body.api_key.strip()
    if not re.fullmatch(r"[A-Za-z0-9_\-.]+", key):
        raise HTTPException(422, "that doesn't look like an API key (letters, digits, - _ . only)")
    settings = get_settings()
    provider = settings.llm_provider
    ok, message = check_key(provider, key, settings)
    if not ok:
        raise HTTPException(400, message)
    name = KEY_ENV[provider]
    write_env_value(env_file_for(name), name, key)
    os.environ[name] = key  # environment variables outrank .env, so keep them in step
    get_settings.cache_clear()  # next get_claude() sees the new key and rebuilds the client
    global _key_changed_at
    _key_changed_at = datetime.now(timezone.utc)
    log.info("AI API key for %s replaced from the app (ends …%s)", provider, key[-4:])
    status = _ai_status(db)
    status["message"] = "Key saved and working"
    return status


@router.get("/ai", dependencies=[Depends(require_token)])
def ai_status(db: Session = Depends(get_db)) -> dict:
    return _ai_status(db)


@router.put("/ai", dependencies=[Depends(require_token)])
def set_ai(body: AISwitch, db: Session = Depends(get_db)) -> dict:
    set_ai_switch(body.enabled)
    return _ai_status(db)
