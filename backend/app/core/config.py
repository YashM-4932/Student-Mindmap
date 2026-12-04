from functools import lru_cache
from pathlib import Path
from typing import List, Literal, Optional

from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

BACKEND_DIR = Path(__file__).resolve().parents[2]
PROJECT_DIR = BACKEND_DIR.parent

# Query parameters some hosts add to their connection strings that libpq/psycopg rejects
# (Supabase's Vercel integration appends "supa=base-pooler.x"; "pgbouncer=true" is a Prisma flag).
_NON_LIBPQ_PARAMS = {"supa", "pgbouncer"}


def normalize_database_url(url: str) -> str:
    """Make a host-provided PostgreSQL URL usable by SQLAlchemy with the Psycopg 3 driver.

    Supabase, Vercel and most hosts hand out ``postgres://`` or ``postgresql://`` URLs, which
    SQLAlchemy maps to psycopg2 (not installed). Those become ``postgresql+psycopg://``.
    Any other URL (SQLite, an explicit driver) is returned unchanged apart from whitespace.
    """
    url = url.strip()
    scheme, sep, rest = url.partition("://")
    if not sep or scheme.lower() not in ("postgres", "postgresql", "postgresql+psycopg"):
        return url
    parts = urlsplit("postgresql+psycopg://" + rest)
    query = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True) if k not in _NON_LIBPQ_PARAMS]
    return urlunsplit(parts._replace(query=urlencode(query)))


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

    # Read from the DATABASE_URL environment variable (or .env). Unset: SQLite for local dev.
    # Production (Vercel): the Supabase transaction pooler URL, port 6543; postgres:// and
    # postgresql:// are accepted and switched to the Psycopg 3 driver (see normalize_database_url).
    database_url: str = f"sqlite:///{(BACKEND_DIR / 'student_mindmap.db').as_posix()}"

    # AI provider: "anthropic" (Claude), "groq" (e.g. Qwen models), "gemini" (Google), or
    # "openai_compat" (any other OpenAI-compatible chat-completions API). All but Anthropic go
    # through app.ai.openai_compat. Switchable at runtime from the app (PUT /api/ai/provider).
    llm_provider: Literal["anthropic", "groq", "gemini", "openai_compat"] = "anthropic"
    groq_api_key: str = ""
    groq_model: str = "qwen/qwen3.8-27b"
    groq_base_url: str = "https://api.groq.com/openai/v1"
    # Reply limit per Groq call. qwen3.8-27b's free tier now allows 8K tokens/min; 5,000 leaves room
    # for the prompt. If Groq still answers "Request too large" (OTPM), openai_compat learns the
    # per-minute cap from the error and asks for less from then on.
    groq_max_tokens: int = 5000

    # Google Gemini through its OpenAI-compatible endpoint.
    gemini_api_key: str = ""
    gemini_model: str = "gemini-3.5-flash-lite"
    gemini_base_url: str = "https://generativelanguage.googleapis.com/v1beta/openai"
    gemini_max_tokens: int = 8192
    gemini_reasoning_effort: str = "low"  # sent as reasoning_effort ("" to leave it out)
    # Paper reading: consecutive page images sent in one Gemini call (its free tier counts requests
    # per day, not pages). Other providers always get one page per call.
    gemini_pages_per_call: int = 3

    # Any other OpenAI-compatible provider (base URL ends before /chat/completions).
    openai_compat_api_key: str = ""
    openai_compat_base_url: str = ""
    openai_compat_model: str = ""
    openai_compat_max_tokens: int = 4096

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
    # "local" keeps files under storage_dir (development). "supabase" keeps them in a private
    # Supabase Storage bucket (Vercel: its filesystem is read-only). See app.storage.
    storage_backend: str = "local"
    storage_dir: Path = BACKEND_DIR / "storage"
    supabase_url: str = ""  # https://<project-ref>.supabase.co
    # Server-side secret key (sb_secret_...). Backend environment only; never the frontend.
    supabase_secret_key: str = ""
    # Legacy JWT service_role key, used only when SUPABASE_SECRET_KEY is empty.
    supabase_service_role_key: str = ""
    supabase_storage_bucket: str = "student-mindmap-files"
    supabase_storage_timeout: int = 30  # seconds per storage request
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

    @field_validator("database_url")
    @classmethod
    def _normalize_database_url(cls, v: str) -> str:
        return normalize_database_url(v)

    @property
    def supabase_storage_key(self) -> str:
        return (self.supabase_secret_key or self.supabase_service_role_key).strip()

    @property
    def is_production(self) -> bool:
        return self.environment.strip().lower() in ("production", "prod")

    @property
    def api_docs_enabled(self) -> bool:
        return self.api_docs if self.api_docs is not None else not self.is_production


@lru_cache
def get_settings() -> Settings:
    return Settings()
