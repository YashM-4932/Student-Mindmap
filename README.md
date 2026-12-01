# Student Mindmap — MVP

Assessment → question-level analysis → persistent student model → feedback & pre-exam strategy.
Scope for the MVP: **JEE Main** format only, JSON/CSV test input, Claude API at runtime.

| Layer | Choice |
|---|---|
| Backend | FastAPI + SQLAlchemy 2 (Python 3.10+), Alembic migrations |
| Database | SQLite locally → PostgreSQL in production (only `DATABASE_URL` changes) |
| Frontend | React 18 + Vite, React Flow (mindmap), Recharts (charts) |
| AI | Claude API (`claude-opus-5-5`) for reading rough work and explaining feedback/plans; every AI step has a rule-based fallback |

## Layout

```
student-mindmap/
  backend/
    app/
      api/        HTTP routes: health, students, assessments, sittings, rough_work, analysis, coaching
      ai/         Claude gateway (structured outputs, refusal fallbacks) + token ledger
      core/       settings (.env)
      data/       curated taxonomy and known solution approaches
      schemas/    Pydantic contracts — assessment input, AI analysis output, API models
      models/     SQLAlchemy models — core (tests, attempts, rough work), memory (L2/L3), pipeline
      services/   ingestion, preprocessing, vision, fusion, analytics, memory, context, feedback,
                  strategy, learning loop, privacy, event replay + exam analytics (test overview)
      crud.py, storage.py, db.py, main.py
    migrations/   Alembic
    scripts/      seed_dev, evaluate, eval_vision, generate_samples, generate_rough_work, ...
    tests/        155+ tests incl. end-to-end journeys
  frontend/src/   pages/ components/ (incl. dashboard/ bento test overview) services/ state/ telemetry/
  sample_data/    taxonomy, 3 sample mocks (+ CSV), synthetic rough-work images (generated)
  evaluation/     reviewed-set format for evaluating Claude on real handwriting
  docs/           architecture (start here), data-contract, database, ingestion, rough-work, pipeline, deploy, evaluation
  Dockerfile, docker-compose.yml
```

## Local setup (Windows / PowerShell)

Backend:

```powershell
cd backend
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m alembic upgrade head
.\.venv\Scripts\python.exe -m uvicorn app.main:app --reload --port 8000
```

Frontend (second terminal):

```powershell
cd frontend
npm install
npm run dev
```

Open http://localhost:5173 (Vite proxies `/api` to port 8000). API docs: http://127.0.0.1:8000/docs.

Demo data — with the backend running, from `backend/`:

```powershell
.\.venv\Scripts\python.exe -m scripts.seed_dev --reset
```

This creates two sample students and runs the whole journey (tests, rough work, analysis,
feedback, plans, plan evaluation). Copy `.env.example` to `.env` and set `ANTHROPIC_API_KEY` to
use Claude; without it the app runs on its rule-based paths.

Production-style (one server for API + built frontend) and Docker: see `docs/deploy.md`.

## Common tasks (run from `backend/`)

```powershell
.\.venv\Scripts\python.exe -m pytest -q                    # tests
.\.venv\Scripts\python.exe -m scripts.live_check           # real Claude API smoke test (needs ANTHROPIC_API_KEY in .env)
.\.venv\Scripts\python.exe -m scripts.evaluate             # offline evaluation → docs/evaluation.md
.\.venv\Scripts\python.exe -m scripts.eval_vision          # Claude vs reviewed real handwriting (needs key + data)
.\.venv\Scripts\python.exe -m scripts.reprocess_rough_work # re-run image preprocessing after changing it
.\.venv\Scripts\python.exe -m scripts.generate_samples     # regenerate sample_data/
.\.venv\Scripts\python.exe -m scripts.export_schemas       # regenerate docs/schemas/
```

## Roadmap progress

- [x] Step 1 — Input/output data contract (`docs/data-contract.md`)
- [x] Step 2 — Project initialised
- [x] Step 3 — Database models, migrations, CRUD (`docs/database.md`)
- [x] Step 4 — Assessment ingestion, JSON + CSV (`docs/ingestion.md`)
- [x] Step 5 — Rough-work upload, storage, preprocessing (`docs/rough-work.md`)
- [x] Steps 6–15 — vision, fusion, analytics, L0–L3 memory, mastery, behaviour patterns, bounded
      context + token ledger, feedback, strategy, learning loop (`docs/pipeline.md`)
- [x] Step 16 — React dashboard: dashboard, upload, reports, mindmap, next-test plan, progress
- [x] Step 17 — end-to-end tests (`tests/test_e2e.py`)
- [~] Step 18 — done: offline evaluation (`docs/evaluation.md`), real-handwriting evaluation harness,
      consent, deletion, access token, single-origin serving, Dockerfile + compose, PostgreSQL SQL check.
      Open: live Claude runs (needs a key), a reviewed real-handwriting set, running on a real
      PostgreSQL/Docker, and a public deployment (needs a hosting account). See `docs/deploy.md`.
