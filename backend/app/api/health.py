from fastapi import APIRouter, Depends
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.ai.claude import credentials_available, model_name
from app.core.config import get_settings
from app.db import get_db
from app.schemas import ANALYSIS_SCHEMA_VERSION, SCHEMA_VERSION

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
        "schema_versions": {"assessment": SCHEMA_VERSION, "analysis": ANALYSIS_SCHEMA_VERSION},
    }
