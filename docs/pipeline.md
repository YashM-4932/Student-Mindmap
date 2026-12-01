# Analysis pipeline — Steps 6–15

`POST /api/students/{sid}/sittings/{aid}/process` runs, in order:

```
rough-work photos ──► vision (Claude, optional) ──► fusion rules ──► analytics (L2 digest)
                                                                        │
                       previous plan evaluated (learning loop) ◄────────┤
                                                                        ▼
                                                        memory update (L3, once per test)
```

Safe to re-run: only new images are read, fusion and analytics are recomputed, memory is applied
once (and rebuilt by replay only if late evidence changed a test's labels).

| Step | Code | What it does | Guarantees |
|---|---|---|---|
| 6 Vision | `services/vision.py`, `ai/claude.py` | One call per question: statement, answer key, submitted answer, known approaches (fastest first), page images → structured analysis (approach, steps, first wrong step, error type, efficiency, the faster known approach when the method was slow, confidence) | Worst questions first, at most 20 per test; output validated against the Step 1 contract; unreadable or low-confidence → `unreadable`, never used for the profile; no key / API error → images wait for a later run |
| 7 Fusion | `services/fusion.py` | Rule table (first match wins) combining timing, visits, answer changes and trusted rough work into one label per question | Stores the rule id, inputs and confidence; below 0.6 a label is kept but never reaches the profile |
| 8 Analytics | `services/analytics.py` | Marks from the marking scheme, accuracy by section/subject/difficulty/topic, time sinks, first-pass coverage, last-quarter accuracy, time savings with the faster method named (only with rough-work evidence of a slower method, for correct and wrong answers; the method comes from the analysis or `data/approaches.py`) | No LLM involved |
| 9–11 Memory | `services/memory.py` | L3 update: mastery `(correct+1)/(answered+2)` per subject/chapter/topic/subtopic, conceptual vs calculation errors, speed; six behaviour traits (subject switching only from exam-player events); a navigation summary per test (subject order, switches, returns); insight cards candidate → open → improving → resolved. Homework updates mastery and diagnosis cards only | Incremental, idempotent; `POST /api/students/{sid}/memory/rebuild` replays history |
| 12 Context | `services/context_builder.py`, `ai/ledger.py` | Compact blocks (digest, top 8 problem questions, 6 relevant patterns, profile) under a token budget; every Claude call logged in `token_usage` | Same-size prompts for 5 or 50 tests (`GET …/context/feedback`, `GET /api/usage`) |
| 13 Feedback | `services/feedback.py` | Claude explains; must cite question/pattern ids from the context and may only quote numbers that are in it | One retry with the validation errors, then a rule-based report; metrics always from Python; numbers quoted with a time unit must be times in the context; an existing report is reused unless `?regenerate=true` |
| 14 Strategy | `services/strategy.py` | Section order by marks per minute, time boxes summing to the duration, personal time caps, two-pass and guessing rules from the marking scheme, predicted range; the subject the student usually starts with; with `assessment_id` of an upcoming paper, per-question first/second-pass picks | All numbers from Python; Claude only explains (validated); low confidence with < 2 tests |
| 15 Loop | `services/learning_loop.py` | On the next test: order/time/cap adherence, actual vs predicted, accuracy vs what prior mastery predicted for that paper, weak topics before/after | Evaluated once; recorded as association, not cause; feeds the next plan's warnings |

AI is used only when credentials exist, the student has consent recorded
(`POST /api/students/{sid}/consent`) **and** the month's token ledger is under `AI_MONTHLY_TOKEN_CAP`
(when set). Otherwise every step runs on its rule-based path.
