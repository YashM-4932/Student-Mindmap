# Database — Step 3

The models are in `backend/app/models/`, the migrations in `backend/migrations/` (Alembic) and the CRUD functions in `backend/app/crud.py`.
The same models run on SQLite (local) and PostgreSQL (later). JSON columns become `JSONB` on Postgres, and enums are stored as
`VARCHAR` with a `CHECK` constraint, so no native enum types need migrating.

## Identity model

```
students ─┬─< sittings >── assessments (papers) ──< questions
          │       │                                     │
          │       └──< question_attempts >──────────────┘
          │                 └──< rough_work   (image URI, never a blob)
          ├──< session_digests (1 per sitting)
          ├──< skill_states    (1 per student × taxonomy node)
          ├─── behavior_profiles (1 per student)
          └──< insight_cards   (1 per student × pattern × scope)
```

One change from the roadmap's table list: it uses "assessments" for two different things. Here they are split:

- **`assessments`** is a *paper*, such as MOCK_01, with its blueprint and marking scheme. Its `questions` are shared by every student who sits it.
- **`sittings`** is one student × one paper. `UNIQUE(student_id, assessment_id)` is the duplicate-submission guard that Step 4 relies on.

| Table | Memory layer | Key constraints |
|---|---|---|
| students | — | PK = external `student_id` |
| assessments | — | PK = external `assessment_id`; `blueprint` JSON |
| questions | — | `UNIQUE(assessment_id, question_id)`; indexed by topic |
| sittings | L0 pointer (`raw_payload_uri`, `payload_sha256`) | `UNIQUE(student_id, assessment_id)` |
| question_attempts | **L1** attempt facts | `UNIQUE(sitting_id, question_pk)`; `is_correct` NULL = unattempted |
| rough_work | L0 image + Step 6 analysis | `UNIQUE(attempt_id, page)`; `uri` = preprocessed image, `original_uri` = untouched upload, `sha256`, `preprocessing` log; status `pending_upload → uploaded → processing → analyzed / unreadable / failed` (indexed). See `rough-work.md` |
| session_digests | **L2** | one per sitting |
| skill_states | **L3** | `UNIQUE(student_id, skill_key)`; mastery, conceptual and computational errors kept separate; speed (`avg_time_ratio`) is not part of mastery |
| behavior_profiles | **L3** | one row per student; fixed trait set in `traits` JSON |
| insight_cards | **L3** | `UNIQUE(student_id, pattern_id, scope)`; status `candidate → open → improving → resolved`; `evidence_refs` → (assessment_id, question_id) |
| exam_events | L0 exam-player events (online tests) | `UNIQUE(student_id, assessment_id, client_seq)`; no FK to the paper so events can stream in before the sitting exists; deleted with the sitting (`DELETE /sittings`) and with the student (FK cascade). Used by `services/event_replay.py` and `services/exam_analytics.py` |

**Deletion:** deleting a student cascades to their sittings, attempts, rough work and all memory rows. Papers and questions are kept. Step 18's data-deletion flow builds on this.

## Commands (run from `backend/`)

```powershell
.\.venv\Scripts\python.exe -m alembic upgrade head                         # apply migrations
.\.venv\Scripts\python.exe -m alembic revision --autogenerate -m "message"  # after changing models
.\.venv\Scripts\python.exe -m alembic check                                 # models vs migrations drift
```

Autogenerate sometimes writes `Text()` instead of `sa.Text()` inside JSONB variants, so review each generated file.
`tests/test_migrations.py` fails if the migrations and models drift apart.
