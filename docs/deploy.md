# Deployment — Step 18

One container serves both the API (`/api`) and the built React app (`/`). It needs a PostgreSQL
database and a folder (volume) for uploaded images and archived payloads.

## What has and hasn't been verified

| | Status |
|---|---|
| Single-origin serving (API + built frontend from one process, client-side routes, `/api` 404s stay JSON) | Tested (`tests/test_static.py`) and checked in a browser |
| Reviewer flow on the production build: add student → record consent → upload → analyse → report with question evidence and photo → feedback → plan → delete student | Walked through in a browser on `http://localhost:8000` (the file-picker step was sent as the same API requests the page makes; browser automation can't drive the OS file dialog) |
| Migrations render valid PostgreSQL DDL (JSONB, enum CHECKs, plain ALTERs) | Checked with `alembic upgrade head --sql` against a `postgresql+psycopg` URL |
| Live Claude API calls (rough-work reading, feedback, plan explanations) | **Not run**: no API key on the development machine. Add `ANTHROPIC_API_KEY` to `.env`, then run `python -m scripts.live_check` from `backend/` (exits non-zero if any AI step fails or falls back) |
| Migrations / app running on a real PostgreSQL server | **Not verified**: no PostgreSQL or Docker on the development machine (WSL Ubuntu has neither, and installing needs a sudo password) |
| Docker image build and `docker compose up` | **Not verified**: Docker not installed on the development machine |
| A public deployment | **Not done**: needs your hosting account |

## Run it like production, locally (no Docker)

```powershell
cd frontend; npm ci; npm run build; cd ..\backend
.\.venv\Scripts\python.exe -m alembic upgrade head
.\.venv\Scripts\python.exe -m uvicorn app.main:app --port 8000
```

Open http://127.0.0.1:8000. The backend serves `frontend/dist` whenever it exists
(`FRONTEND_DIST` overrides the location).

## Docker (with PostgreSQL)

```powershell
docker compose up --build
```

`docker-compose.yml` starts PostgreSQL 16 and the app on port 8000; the app runs
`alembic upgrade head` on start. Put secrets in a `.env` next to the compose file (never commit it):

```
POSTGRES_PASSWORD=choose-a-strong-one
ANTHROPIC_API_KEY=...
API_AUTH_TOKEN=a-long-random-string
```

## Hosting checklist

1. **Database:** a managed PostgreSQL (e.g. the host's add-on). Set
   `DATABASE_URL=postgresql+psycopg://USER:PASSWORD@HOST:5432/DB`.
2. **Files:** `STORAGE_BACKEND=local` keeps them in a folder (`STORAGE_DIR`, default
   `/data/storage` in the image): mount a persistent volume there and run **one** instance.
   `STORAGE_BACKEND=supabase` keeps them in a **private** Supabase Storage bucket and is required on
   Vercel (read-only filesystem, many instances). Set `SUPABASE_URL`, `SUPABASE_SECRET_KEY`
   (`sb_secret_...`, server-side only) and `SUPABASE_STORAGE_BUCKET`. Object keys are the same in
   both (`papers/...`, `rough_work/...`, `raw/...`); URIs are `local://<key>` or `supabase://<key>`.
   **Vercel request bodies are limited to 4.5 MB**, so larger uploads (a scanned paper PDF, a bulk
   rough-work upload) are refused by Vercel before they reach the API, whatever the app's own limits.
3. **Secrets:** `ANTHROPIC_API_KEY` (AI features), `API_AUTH_TOKEN` (required before any real
   student data is stored; the frontend asks for it on the Upload page).
4. **CORS:** not needed when the frontend is served by the same container. If you host the frontend
   elsewhere, set `CORS_ORIGINS='["https://your-frontend"]'` and build it with
   `VITE_API_BASE_URL=https://your-api/api`.
5. **Before real students:** record consent per student (`POST /api/students/{id}/consent`; a parent
   or guardian for minors), and keep `DELETE /api/students/{id}` available for deletion requests.
   The access token is a single shared secret, so put the app behind proper user accounts before
   giving different students access.

## Environment variables

| Variable | Default | Purpose |
|---|---|---|
| `DATABASE_URL` | SQLite file in `backend/` | Database connection |
| `STORAGE_DIR` | `backend/storage` | Uploaded images and archived payloads |
| `STORAGE_BACKEND` | `local` | `local` or `supabase` |
| `SUPABASE_URL` | – | `https://<project-ref>.supabase.co` (supabase backend) |
| `SUPABASE_SECRET_KEY` | – | Server-side secret key `sb_secret_...` (supabase backend; never the publishable key) |
| `SUPABASE_SERVICE_ROLE_KEY` | – | Legacy service_role JWT, used only if `SUPABASE_SECRET_KEY` is empty |
| `SUPABASE_STORAGE_BUCKET` | `student-mindmap-files` | Private bucket for all uploaded files |
| `FRONTEND_DIST` | `frontend/dist` | Built frontend to serve at `/` |
| `ANTHROPIC_API_KEY` | – | Claude access (AI steps fall back to rules without it) |
| `CLAUDE_MODEL` | `claude-opus-5-5` | Model for all AI steps |
| `CLAUDE_EFFORT` | `medium` | `low` … `max` |
| `CLAUDE_ENABLED` | `true` | `false` forces the rule-based paths |
| `API_AUTH_TOKEN` | – | Require `Authorization: Bearer <token>` on all API calls except `/api/health` |
| `CORS_ORIGINS` | localhost:5173 | JSON list of allowed browser origins |
| `VISION_MAX_PER_SITTING` | `20` | Rough-work questions Claude reads per test |
| `VISION_MAX_EDGE` | `2576` | Long edge (px) of images sent to Claude |
| `MEMORY_CONFIDENCE_THRESHOLD` | `0.6` | Diagnoses below this never update the student profile |
| `CONTEXT_TOKEN_BUDGET` | `3500` | Max retrieved context per prompt |
| `ROUGH_WORK_MAX_BYTES` | `10485760` | Upload size limit per image |
| `LLM_PROVIDER` | `anthropic` | `anthropic` or `groq` |
| `GROQ_API_KEY`, `GROQ_MODEL` | –, `qwen/qwen3.8-27b` | Groq access and model |
| `GROQ_MAX_TOKENS` | `5000` | Output cap per Groq call (qwen3.8-27b free tier: 8K tokens per minute; a lower per-minute cap reported by Groq is learned and honoured) |
| `AI_MONTHLY_TOKEN_CAP` | `0` (off) | Once the token ledger records this many tokens this month (UTC), AI steps fall back to rules |
| `LOG_LEVEL` | `INFO` | App log level; AI failures and cap fallbacks are logged at WARNING |
| `ENVIRONMENT`, `API_DOCS` | `development`, – | `production` hides `/docs`, `/redoc` and `/openapi.json` unless `API_DOCS=true` |
