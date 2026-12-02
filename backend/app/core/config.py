from functools import lru_cache
from pathlib import Path
from typing import List, Literal, Optional

from pydantic_settings import BaseSettings, SettingsConfigDict

BACKEND_DIR = Path(__file__).resolve().parents[2]
PROJECT_DIR = BACKEND_DIR.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=(PROJECT_DIR / ".env", BACKEND_DIR / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_name: str = "Student Mindmap API"
    # "production" turns off the interactive API docs (/docs, /redoc, /openapi.json) unless
    # API_DOCS=true; any other value keeps them on unless API_DOCS=false.
    environment: str = "development"
    api_docs: Optional[bool] = None

    # SQLite for local dev; swap to postgresql+psycopg://... later without code changes.
    database_url: str = f"sqlite:///{(BACKEND_DIR / 'student_mindmap.db').as_posix()}"

    # AI provider: "anthropic" (Claude) or "groq" (OpenAI-compatible API, e.g. Qwen models).
    llm_provider: Literal["anthropic", "groq"] = "anthropic"
    groq_api_key: str = ""
    groq_model: str = "qwen/qwen3.8-27b"
    groq_base_url: str = "https://api.groq.com/openai/v1"
    # Free tier allows ~1,000 output tokens/min; Groq rejects a request whose expected output exceeds it.
    groq_max_tokens: int = 950

    # Monthly AI spend guard: once the token ledger has recorded this many input+output tokens in
    # the current calendar month (UTC), every AI step falls back to its rule-based path.
    # 0 turns the guard off.
    ai_monthly_token_cap: int = 0
    # Python logging level for the app ("DEBUG", "INFO", "WARNING", ...).
    log_level: str = "INFO"

    anthropic_api_key: str = ""
    claude_model: str = "claude-opus-5-5"
    claude_enabled: bool = True  # False → every AI step uses its deterministic fallback
    claude_effort: str = "medium"  # low | medium | high | xhigh | max
    claude_max_tokens: int = 16000

    # ---- Pipeline (Steps 6-15) -----------------------------------------------------------
    vision_max_per_sitting: int = 20  # bounded: worst-first selection of questions to analyse
    vision_max_edge: int = 2576  # downscale before sending if smaller than the stored image
    vision_min_legibility: float = 0.4  # below → "unreadable": kept as uncertain evidence only
    vision_min_confidence: float = 0.5
    memory_confidence_threshold: float = 0.6  # diagnoses below this never touch long-term memory
    # Cap on the estimated input tokens of a whole feedback/strategy prompt: system text, output
    # schema, fixed text and the retrieved context together. Context blocks are trimmed to fit.
    # (Before 2026-12-03 this was CONTEXT_TOKEN_BUDGET=3500 and counted the context only, which
    # was about half of the real prompt; the old name is no longer read.)
    prompt_token_budget: int = 5000

    cors_origins: List[str] = ["http://localhost:5173", "http://127.0.0.1:5173"]
    # Step 18: when set, every API call except /api/health needs "Authorization: Bearer <token>".
    api_auth_token: str = ""
    # Built React app (npm run build). When present, the API also serves it at "/".
    frontend_dist: Optional[Path] = PROJECT_DIR / "frontend" / "dist"

    # ---- File storage (Step 5). Only URIs go in the database. -------------------------
    # "local" keeps files under storage_dir; S3 / Cloudinary can be added behind app.storage.
    storage_backend: str = "local"
    storage_dir: Path = BACKEND_DIR / "storage"
    store_raw_payloads: bool = True  # L0: keep each accepted assessment payload for audit

    # ---- Rough-work uploads ------------------------------------------------------------
    rough_work_max_bytes: int = 10 * 1024 * 1024
    rough_work_max_upload_pixels: int = 50_000_000  # reject absurd / decompression-bomb images
    rough_work_min_side: int = 200
    rough_work_max_pages: int = 5  # pages of rough work per question
    rough_work_max_bulk_files: int = 100
    # Size of the stored analysis image. Current Claude models read images up to 2576 px on
    # the long edge (~3.75 MP); Step 6 may send a smaller copy if token cost matters more.
    rough_work_max_edge: int = 2576
    rough_work_max_pixels: int = 3_750_000

    @property
    def is_production(self) -> bool:
        return self.environment.strip().lower() in ("production", "prod")

    @property
    def api_docs_enabled(self) -> bool:
        return self.api_docs if self.api_docs is not None else not self.is_production


@lru_cache
def get_settings() -> Settings:
    return Settings()
