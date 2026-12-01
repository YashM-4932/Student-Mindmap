# System architecture

One page for a reviewer: what the system does, how the parts fit, what goes into each AI prompt, and
why rules decide the numbers while the language model only explains them. Details live in the linked
docs.

## What it does

A coaching institute uploads each student's test (answers, per-question telemetry and optional photos of
rough work). The system works out **why** marks were lost, keeps a growing memory of each student, writes
post-test feedback, and builds a personal plan for the next test. The memory grows with every test, but
every prompt stays the same size.

## Components

```
 Teacher / student browser (React, frontend/)
   │  Upload · Papers (paper import) · Reports · Test overview · Mindmap · Next test plan · Progress
   ▼
 FastAPI (backend/app/main.py) ── optional bearer token on every /api route except /api/health
   │
   ├─ Ingestion            api/sittings.py, services/ingestion.py, csv_format.py, responses.py
   │    JSON / CSV results, or answers-only for a published paper; strict validation; idempotent
   ├─ Paper import         api/paper_imports.py, services/paper_*.py, grading.py
   │    scanned paper + key → AI reads pages → teacher review → publish (bonus / dropped / regrade)
   ├─ Rough work           api/rough_work.py, services/rough_work.py, image_preprocessing.py
   ├─ Exam-player events   api/dashboard.py, telemetry/examRecorder.js, services/event_replay.py
   │
   ├─ Pipeline (per test)  services/pipeline.py
   │    vision (AI, optional) → fusion rules → analytics digest → plan scoring → memory update
   ├─ Feedback             services/feedback.py      AI explains; validator; rule-based fallback
   ├─ Strategy             services/strategy.py      rules build the plan; AI explains; validator
   ├─ Test overview        services/exam_analytics.py (deterministic dashboard)
   │
   ├─ AI gateway           ai/claude.py (Anthropic), ai/openai_compat.py (Groq), ai/ledger.py
   │    one shared client; every call (ok or failed) in token_usage; consent + monthly cap gate
   └─ Storage              storage.py (local folder; images and raw payloads by URI, never in the DB)

 SQLite locally, PostgreSQL in production (same models and Alembic migrations).
```

## Memory schema (L0 to L3)

| Layer | Tables | Holds | Bounded by |
|---|---|---|---|
| L0 raw | storage files, `sittings.raw_payload_uri`, `rough_work`, `exam_events` | Original uploads, photos, player events | Never read into prompts |
| L1 facts | `question_attempts`, `question_diagnoses` | One row per question: answer, telemetry, fused label, rule id, confidence | Per test |
| L2 digest | `session_digests` | Score, accuracy splits, time sinks, time savings with the faster method, navigation summary, skill changes | One per test |
| L3 model | `skill_states`, `behavior_profiles`, `insight_cards` | Mastery per subject / chapter / topic / subtopic, six behaviour traits, recurring patterns with a lifecycle | Taxonomy size, 6 traits, pattern × scope |

Memory is updated in place once per test and never rereads old tests. Labels below 0.6 confidence never
reach it. Homework updates mastery and diagnosis patterns only, never timing traits. Deleting a test
rebuilds the student's memory from the remaining tests. Table details: `database.md`.

## What goes into each prompt

| Call | Content | Size |
|---|---|---|
| Vision (per question) | Question, key, submitted answer, known approaches for the subtopic (fastest first), 1 to 5 page images | Text ~300 tokens plus images; at most 20 questions per test |
| Feedback | This test's digest (top time sinks, savings with the faster method), the 8 worst questions, 6 relevant insight cards, a short profile | ~2,000 to 2,500 tokens from 1 to 100 past tests (measured) |
| Strategy explanation | The computed plan and prediction, up to 5 recent test summaries, the profile | ~2,000 to 2,400 tokens; the upcoming paper's question picks add a few hundred |

`services/context_builder.py` builds these from fixed-size blocks under `CONTEXT_TOKEN_BUDGET` (3,500).
Raw logs, old rough work and old transcripts never enter a prompt. Measurements: `evaluation.md` and
`Startup/brief-audit/results.json`.

## Rules decide, the model explains

Every number a student sees is computed in Python: marks, accuracy, time sinks, savings, mastery, the
plan's order, time boxes, caps, predicted range and question picks. The model writes the words around
them. Its output is checked before anyone sees it:

* cited question and pattern ids must exist in the context;
* every number must appear in the context or be a simple conversion of one;
* a number written with a time unit ("105 s", "3 minutes") must be a time from the context;
* on failure it gets one retry with the reasons, then a rule-based report replaces it.

This keeps reports correct even with a weaker or cheaper model, and the app works with no AI at all.

## Cost and failure controls

* No AI without recorded consent; `AI_MONTHLY_TOKEN_CAP` stops AI for the rest of the month once reached.
* An existing feedback report is reused unless the user asks to write it again.
* One AI client per process; rate limits and server errors are retried with back-off; every failure becomes
  a logged fallback, never a crash.

## Known limits

See the final audit report for the current list. The largest: AI diagnosis accuracy on real handwriting is
unmeasured; one shared access token instead of per-user logins; analysis runs inside the HTTP request; no
hosting, backups or monitoring yet.
