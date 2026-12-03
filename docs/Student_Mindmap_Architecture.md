# Student Mindmap: System Architecture and Data/Memory Design

*Technical summary of the MVP as implemented (code state: commit `4f39ea2` plus uncommitted UI work, 3 Dec 2026). Paths are relative to `backend/app/` unless noted. Status labels: **Implemented**, **Partial**, **Not built**.*

## A. System overview

Student Mindmap turns a student's JEE mock test (answers, per-question timing, handwritten rough work) into a persistent model of that student, then uses that model to write post-test feedback and a pre-test plan.

| Component | What it is | Where |
|---|---|---|
| API | FastAPI app, one SQLite/SQLAlchemy database, local file storage | `main.py`, `models/`, `storage.py` |
| Ingestion | Validated JSON/CSV test uploads, rough-work image uploads, paper import from scans | `services/ingestion.py`, `services/rough_work.py`, `services/paper_import.py` |
| Pipeline | Vision → fusion rules → analytics → learning-loop check → memory update | `services/pipeline.py` |
| Memory | Skill states, behaviour profile, insight cards (updated in place) | `services/memory.py`, `models/memory.py` |
| Retrieval | SQL selection + ranking + token budget per prompt | `services/context_builder.py` |
| Coaching | LLM-written feedback and strategy explanation, validated, with template fallback | `services/feedback.py`, `services/strategy.py` |
| LLM gateway | One `structured()` interface; Anthropic Claude or Groq (OpenAI-compatible); token ledger | `ai/claude.py`, `ai/openai_compat.py`, `ai/ledger.py` |
| Frontend | React/Vite. Teacher: Papers, Upload. Student: Report, Dashboards, Mindmap, Strategy, Progress | `frontend/src/pages/` |

**End-to-end flow:** a paper is published (Papers page) → a sitting is uploaded (Upload page: JSON or CSV, then rough-work images) → `POST …/process` runs the pipeline → `POST …/feedback` builds a bounded context and asks the LLM for a report → before the next test, `POST /students/{id}/strategy` builds a plan from memory → when that next test is processed, the plan is scored against what happened.

## B. System architecture

![Architecture: ingestion, pipeline, storage layers and coaching](assets/architecture.svg)

*Solid arrows: data flow. Dashed: the saved plan is evaluated by the learning loop when the next test is processed. The exam-event API is built but not used by any test player.*

| Stage | How it actually works | Status |
|---|---|---|
| Assessment ingestion | `ingest_sitting` validates the `Assessment` payload (`schemas/assessment.py`), creates the paper on first upload, rejects answer-key disagreements (409), dedupes by SHA-256 of the payload, archives the raw payload (L0). Topic names resolve to canonical concept ids (`data/concepts.py`); unknown names get provisional `x:` ids and a warning. | Implemented |
| Telemetry | Per-question summary in the upload: `time_spent_seconds`, `first_seen_order`, `visits`, `answer_changes`, `answer_history`. A live event stream (`POST …/events`, `models/events.py`, `frontend/src/telemetry/examRecorder.js`) is built, but no test player calls it (`exam_events` is empty). | Summary: Implemented. Live events: Partial |
| Rough-work processing | `image_preprocessing.py`: orientation, grayscale, shadow removal, contrast, deskew (±10°), crop, resize; original kept. `vision.py`: worst evidence first (wrong, then slow-correct, then blank), at most 20 questions per sitting, one structured call per question with all its pages. Output must match `RoughWorkAnalysis`; legibility < 0.4 or confidence < 0.5 → `unreadable` (never used for memory). A failed call leaves the page `uploaded`; the Groq client waits out per-minute limits (retry-after or the "try again in" hint, up to 4 retries), lowers the reply limit when a request exceeds the output-per-minute cap, and stops the run when the daily quota is spent. `python -m scripts.retry_rough_work` (`services/rough_work_retry.py`) re-runs every sitting with waiting pages, oldest first, pausing between tests. | Implemented |
| Mistake analysis | `fusion.py`: one diagnosis per attempt from ordered rules (first match wins), 9 fixed labels (`conceptual_gap`, `computational_slip`, `submission_error`, `method_inefficiency`, `approach_thrashing`, `risky_guess`, `skipped`, `correct_efficient`, `insufficient_evidence`). Stores `rule_id`, inputs and confidence; confidence < 0.6 → `eligible_for_memory = false`. No LLM. | Implemented |
| Performance analysis | `analytics.py`: marks from the blueprint's marking scheme, section/subject/difficulty/topic stats, time sinks, first pass, final-quarter accuracy, potential time savings. `exam_analytics.py` powers the dashboard. No LLM. | Implemented |
| Student-state update | `memory.apply_sitting` folds one sitting into memory once (guarded by `memory_applied_at`). `pipeline.process_sitting` instead replays all of the student's sittings by date (`rebuild_student`) when a re-run changes diagnoses, when a regrade changes a mark (a fingerprint of answers, marks and diagnoses is compared), or when a test arrives that is older than one already in memory. | Implemented |
| Retrieval and prompts | `context_builder.py`: fixed recipes of compact JSON blocks chosen by SQL filters and simple ranking; `_fit` trims/drops the lowest-priority block first so the whole prompt (system text, output schema, plan JSON and context) stays under `prompt_token_budget` (5,000 estimated tokens). No vector or semantic search. | Implemented |
| Feedback | `feedback.generate`: LLM returns `FeedbackOutput` (≤5 findings, ≤3 next steps). Validator rejects unknown question/insight ids, uncited findings and numbers not present in the context; one retry, then a deterministic template. Metrics in the report are copied from Python, not the model. | Implemented |
| Strategy | `strategy.build_plan`: section order, time boxes, per-difficulty time caps, two-pass and guessing rules, predicted marks, all in Python. LLM only explains (same number validator). `learning_loop.py` scores adherence and outcome on the next timed sitting. | Implemented |
| Safeguards | Student data reaches the LLM only with recorded consent (`services/privacy.py`); optional monthly token cap; every call logged in `token_usage`. | Implemented |

## C. Data and memory schema

```mermaid
flowchart LR
  S[students] -->|1:n| SIT[sittings]
  A[assessments] -->|1:n| Q[questions]
  A -->|1:n| SIT
  SIT -->|1:n| QA[question_attempts]
  Q -->|1:n| QA
  QA -->|"1:n, ≤5 pages"| RW[rough_work]
  QA -->|1:1| QD[question_diagnoses]
  SIT -->|1:1| SD[session_digests]
  SIT -->|1:1| FR[feedback_reports]
  S -->|"1:n per concept"| SK[skill_states]
  S -->|1:1| BP[behavior_profiles]
  S -->|"1:n per pattern"| IC[insight_cards]
  S -->|1:n| STR[strategies]
  classDef l1 fill:#e8f1ff,stroke:#6c8fd0
  classDef l2 fill:#fff4dc,stroke:#d0a24a
  classDef l3 fill:#ece5ff,stroke:#7d63c9
  class QA,RW,QD l1
  class SD,FR l2
  class SK,BP,IC l3
```

Colours: blue = L1 facts, amber = L2 per-sitting, violet = L3 memory.

| Layer | Table (file) | Key fields |
|---|---|---|
| Paper | `assessments`, `questions` (`models/core.py`) | blueprint (sections, marking), subject/chapter/topic/subtopic, difficulty, `correct_answer`, `expected_time_seconds` |
| L1 attempt + telemetry | `question_attempts` | `student_answer`, `is_correct`, `time_spent_seconds`, `first_seen_order`, `visits`, `answer_changes`, `answer_history[]` |
| L1 rough work | `rough_work` | `uri` (processed), `original_uri` (L0), `status`, `analysis` (JSON), `legibility`, `confidence` |
| L1 derived | `question_diagnoses` (`models/pipeline.py`) | `diagnosis`, `rule_id`, `evidence_sources`, `confidence`, `eligible_for_memory`, `inputs` |
| L2 per sitting | `session_digests` (`models/memory.py`) | `metrics` (score, subjects, time sinks, navigation, behaviour), `skill_deltas` (mastery before/after per key) |
| L3 concept memory | `skill_states` | one row per (student, `skill_key`) at 4 levels; `attempts`, `correct`, `conceptual_errors`, `computational_errors`, `mastery = (correct+1)/(attempts+2)`, `confidence = n/(n+5)`, `avg_time_ratio`, `trend` |
| L3 behaviour | `behavior_profiles` | one row per student; `traits{name: score (EMA α=0.5), last, history[≤5]}` for 6 traits |
| L3 patterns | `insight_cards` | unique (student, `pattern_id`, `scope`); `status` candidate→open→improving→resolved, `frequency`, `misses` (later tests without the pattern while still a candidate), `severity`, `evidence_refs[≤10]` |
| Overall profile | No single table: `GET /students/{id}/profile` assembles skills, traits and insights (`memory.profile`); `students.profile` holds `strategy_feedback` | |

Representative records from the live database (student S101):

```json
// rough_work.analysis for MOCK_01 / Q07 (Gauss's Law, key D, answered B)
{"approach_used": "direct_coulomb_integration", "error_type": "submission", "efficiency": "optimal",
 "first_wrong_step": null, "final_answer_in_work": "1.8e6 N/C", "legibility": 0.95, "confidence": 0.95}
// skill_states row after two sittings
{"skill_key": "Physics/electromagnetism/electrostatics", "level": "topic", "attempts": 3, "correct": 2,
 "computational_errors": 1, "mastery": 0.6, "confidence": 0.375, "trend": 0.1, "avg_time_ratio": 1.05}
// insight_cards row (not seen in MOCK_02: one miss; a second miss expires it)
{"pattern_id": "submission_errors", "scope": "global", "status": "candidate", "frequency": 1, "misses": 1,
 "severity": 0.667, "evidence_refs": [{"assessment_id": "MOCK_01", "question_id": "Q07"},
                                      {"assessment_id": "MOCK_01", "question_id": "Q68"}]}
```

## D. Memory management and token optimisation

**What is stored.** Everything raw is kept: the payload archive and original images (L0), every attempt and rough-work analysis (L1), one digest per sitting (L2). None of this is sent to an LLM wholesale.

**What becomes structured memory (L3).** Only three bounded structures, updated in place by `memory.apply_sitting`:

| Structure | Update rule on a new sitting | Bound |
|---|---|---|
| `skill_states` | For each answered question, add counts at subject/chapter/topic/subtopic; recompute mastery and confidence; error counts only from diagnoses eligible for memory; time ratio only for timed tests; `trend` = mastery now minus mastery before the oldest of the last 3 tests that touched the concept (from the L2 `skill_deltas`) | One row per concept node touched (taxonomy size) |
| `behavior_profiles` | Six traits scored from this sitting's telemetry, blended with EMA (α = 0.5); traits with too little evidence are skipped | One row; 5-value history per trait |
| `insight_cards` | Patterns above threshold (traits, topic-level concept gaps, slips, submission errors, risky guessing) create or update a card; status moves candidate → open (seen in 2 sittings) → improving → resolved (absent twice). A candidate that is absent from 2 later tests where it could show, or not seen again within 60 days, expires (resolved); recurrence reopens it | One card per (pattern, scope); 10 evidence refs |

The L2 digest also stores `skill_deltas` (mastery before/after per key), which makes every memory change auditable.

**How memories are retrieved.** Per task, a fixed recipe of SQL queries (`context_builder.py`):

| Feedback block (priority order) | Selection |
|---|---|
| `assessment` | This sitting's digest, top 5 time sinks |
| `tested_topics` | Every topic on this paper with the student's stored mastery, weakest first |
| `problem_attempts` | ≤8 attempts ranked by diagnosis severity × eligibility + excess time, with rough-work summary |
| `historical_insights` | ≤6 non-resolved cards; relevant scope first, then status, severity, recency |
| `profile` | Subject mastery, traits, ≤6 weakest and ≤3 strongest topics not on this paper |

Strategy uses `exam`, `profile`, `recent_performance` (≤5 latest digests) and `insights`. This is ordinary database lookup and ranking, not semantic search.

**How context size is controlled.** Each block is capped by count, so history length does not grow the prompt: `tests/test_context.py` processes 5 and 50 sittings for two students and asserts the estimates differ by ≤15%. `_fit` then enforces `prompt_token_budget` (5,000) on the **whole prompt**: the context gets what is left after `prompt_overhead` reserves the system prompt, the output JSON schema, fixed text (for strategy, the plan JSON), chat wrapping and room for one retry note. It trims the lowest block's list from the end, then drops it, before touching a higher block; `assessment` (feedback) and `exam` (strategy) are never dropped. Each report's `context_stats` and the ledger's `context_tokens_estimate` record the whole-prompt estimate, split into `reserved_tokens` and `context_tokens_estimate`.

**Accuracy of the estimate (honest limits).**

- The estimate is `len(text)/3.0` (3.0 characters per token, measured on Groq qwen3.8-27b: 2.95 for a strategy prompt). It is an estimate, not the provider's tokenizer. Before 3 Dec 2026 it counted the context only at 3.5 characters per token and real prompts were about 2× the estimate (feedback 3,489–3,693 real vs 1,744–1,919 estimated).
- Now the estimate errs high: the regenerated MOCK_01 feedback prompt was estimated at 4,327 tokens (1,137 reserved + 3,190 context) and Groq counted 3,445 real input tokens, so the budget is a safe upper bound rather than half the real size.
- `tested_topics` scales with the paper's topic count (27 topics ≈ 1,368 tokens for MOCK_01 at the new rate), not with history.
- Prompt size is therefore roughly flat as history grows, but it is not constant and not fixed-size.

## E. End-to-end example (real data, student S101)

| Step | What happened | Source |
|---|---|---|
| 1. Input | MOCK_01, Q07 (Physics / Electrostatics / Gauss's Law, medium, key D). Answered B in 199 s (benchmark 150 s), 1 visit, one rough-work page. | `question_attempts`, `rough_work` |
| 2. Analysis | Vision: steps reach 1.8e6 N/C, `error_type: submission`, optimal method, confidence 0.95. Fusion rule `R20_work_right_submission_wrong` → `submission_error`, confidence 0.95, eligible for memory. | `vision.py`, `fusion.py` |
| 3. Insight | Q07 and Q68 both submission errors → card `submission_errors/global`, candidate, severity 2/3 = 0.667. | `memory._detected_patterns` |
| 4. Memory update | MOCK_01 delta for `Physics/electromagnetism/electrostatics`: mastery 0.5 → 0.333, `computational_errors` +1. After MOCK_02 (2/2 correct): 3 attempts, mastery 0.6, trend +0.1 (0.5 before MOCK_01 → 0.6 now, the window of the last 3 tests). | `session_digests.skill_deltas`, `skill_states` |
| 5. Retrieved context | For MOCK_02 feedback, `historical_insights` returns card 7 (submission errors, candidate) and card 6 (overinvestment, open in 2 sittings); `tested_topics` lists all 27 topics; whole-prompt estimate 4,219 / 5,000 (Groq counted 3,417), nothing trimmed. | `build_feedback_context` |
| 6. Feedback | The MOCK_01 report (written by `qwen/qwen3.8-27b` via Groq, passed validation first try) contains a `submission_error` finding citing Q07 and Q68: "your work reached the correct value (1.8e6 N/C) but you submitted option B", with the advice to check the selected option against the final line. | `feedback_reports` |

Note: all three stored reports and both pending plans were regenerated on 3 Dec 2026 (`python -m scripts.regenerate_reports --plans`) with the current recipe, so every report's context includes `tested_topics`; all five are AI-written and passed validation (S102's report on the second try). The quote in step 6 is from the 1 Dec MOCK_01 report; the regenerated report's wording differs.

## Implemented vs. not yet

| Area | Status | Detail |
|---|---|---|
| Sitting upload, rough work, fusion, analytics, memory, retrieval, feedback, strategy, learning loop | Implemented | As described above, with deterministic fallbacks when AI is off, unconsented or failing |
| Live exam-event telemetry | Partial | Endpoint, replay and recorder exist; no test player uses them, so the `subject_switching` trait is never scored |
| Token budget | Implemented | Fixed 3 Dec 2026: `prompt_token_budget` caps the whole prompt (system, schema, plan, context). Still a character-based estimate; on live data it is about 1.25× the real count (safe side) |
| Vision coverage in live data | Implemented | Retry path added 3 Dec 2026 (`scripts.retry_rough_work`): all 24 pages analysed. The run hit Groq's free daily token quota, stopped as designed and finished on later runs; one call returned an empty object and succeeded on retry |
| Strategy explanation by LLM | Implemented | The 8 failed attempts (1 Dec) predate the validator change that lets the model quote numbers shown in `predicted` and `rationale` (commit `e1f63b9`). Regenerated on 3 Dec: both pending plans now have AI explanations that passed validation on the first try |
| Out-of-order uploads, regrades, card expiry, windowed trend | Implemented | Fixed 3 Dec 2026 (commit `4f39ea2`, `tests/test_gap_fixes.py`): replay by date for an older test or a changed mark; candidates expire after 2 misses or 60 days; `trend` over the last 3 tests |
| Lock time during AI calls | Partial | AI calls run inside the request's database transaction; on SQLite a long call (including rate-limit waits of up to a minute) blocks other writes until it finishes |
| Semantic / vector retrieval | Not built | Retrieval is SQL + ranking |
