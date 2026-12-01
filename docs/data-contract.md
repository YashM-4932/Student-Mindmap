# Data contract — v1.0.0

The source of truth is the Pydantic code in `backend/app/schemas/`. Exported JSON Schema lives in
`docs/schemas/`. Samples are in `sample_data/`.

## Exam format: JEE Main (2025 pattern)

| Subject | Section A (MCQ, single correct) | Section B (numerical) |
|---|---|---|
| Physics / Chemistry / Mathematics | 20 questions | 5 questions |

All 75 are compulsory. Marking is +4 / −1 / 0 for both sections. Duration is 180 minutes and the paper
is out of 300. The `blueprint` stores this per section, so other formats can be added later without
schema changes. `max_attempts` covers the older "attempt any 5 of 10" numerical pattern.

## Input: `Assessment` (one student × one paper)

| Field | Notes |
|---|---|
| `schema_version` | `1.x.y`. Bump the minor version for additive changes and the major version for breaking ones. |
| `student_id`, `assessment_id` | Stable IDs (`[A-Za-z0-9_-]`). The same `assessment_id` means the same paper, so different students share its questions. |
| `taken_at` | ISO-8601 with timezone. |
| `blueprint` | Exam type, duration, sections and marking scheme. |
| `items[]` | One entry per question, made of `question` + `attempt` + optional `rough_work`. |

**`question`** (static, the same for every student): `question_id`, `section_id`, `question_type`
(`mcq_single` / `numerical`), `chapter → topic → subtopic` (the subject comes from the section),
`difficulty`, `correct_answer`, `numerical_tolerance`, `expected_time_seconds` (a benchmark, nullable),
and an optional `question_text` / `question_image_url`.

**`attempt`** (telemetry):

| Field | Meaning |
|---|---|
| `student_answer` | The final saved answer, or `null`. MCQ answers are normalised (`"Option b"` → `"B"`). |
| `status` | `answered`, `answered_marked_for_review`, `marked_for_review`, `not_answered` or `not_visited`. |
| `time_spent_seconds` | Total dwell time across all visits. |
| `first_seen_order`, `first_seen_at_seconds` | When the student first opened the question. |
| `visits` | How many times the question was opened. `revisits` = `visits − 1` (derived). |
| `answer_changes`, `answer_history[]` | Each change records the answer and the time since exam start. |

**`rough_work`**: `uri` (after upload) or `filename` (for bulk matching before upload). The image is
always linked to an `(assessment, student, question)` triple and binary data never goes into the payload.

### Validation rules (rejected → HTTP 422 from Step 4)
- No unknown fields at any level.
- Question IDs are unique, and each `section_id` exists with a matching question type.
- A section never holds more questions than the blueprint allows.
- MCQ answers are A–D and numerical answers are numbers.
- `status` is consistent with `student_answer`. `not_visited` means zero visits and zero time.
- `first_seen_order` values are unique, and total time does not exceed the exam duration.

## Output: AI analysis (kept separate from input)

`RoughWorkAnalysis` is what Claude Vision must return for one question: `legibility`, `approach_used`,
the visible `solution_steps` (never inferred), `first_wrong_step` (an index), `error_type`, `efficiency`,
`abandoned_attempts`, `final_answer_in_work`, `confidence` and `notes`.

`QuestionDiagnosis` is the fused label produced by **deterministic rules** (Step 7). Its labels are
`conceptual_gap`, `computational_slip`, `method_inefficiency`, `approach_thrashing`, `risky_guess`,
`submission_error`, `correct_efficient`, `skipped` and `insufficient_evidence`. Each diagnosis carries
its `rule_id`, `evidence_sources`, `confidence` and `eligible_for_memory`, so it can be audited and
low-confidence evidence is kept out of long-term memory.

## Sample data

| File | Student | Profile |
|---|---|---|
| `MOCK_01_S101.json`, `MOCK_02_S101.json` | S101 | Strong in Maths and weak in Electromagnetism. Slow, over-invests on hard questions and can run out of time. Improves slightly on Electromagnetism in Mock 2. |
| `MOCK_01_S102.json` | S102 | Strong in Chemistry and fast. Guesses a lot and loses accuracy late in the exam. |

The samples are deterministic and reproducible with `python -m scripts.generate_samples`.
