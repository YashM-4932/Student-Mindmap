# Ingestion API — Step 4

All routes are under `/api`. You can try them interactively at http://127.0.0.1:8000/docs.

| Method & path | Purpose | Success | Errors |
|---|---|---|---|
| `POST /students` | Create a student `{student_id, display_name?, target_exam?}` | 201 | 409 exists, 422 bad id |
| `GET /students`, `GET /students/{sid}` | Read students | 200 | 404 |
| `POST /assessments` | Create a paper `{assessment_id, title?, blueprint, questions[]}` | 201 | 409 exists, 422 |
| `GET /assessments/{aid}` | Paper with all questions and `max_marks` | 200 | 404 |
| `POST /assessments/{aid}/questions` | Attach questions to a paper | 200 `{added, unchanged, total}` | 404, 409 changed question / full section |
| `POST /sittings` | **Upload a full assessment JSON** (schema v1) | 201 new / 200 identical re-upload | 404 student, 409 conflict, 422 schema |
| `POST /sittings/csv` | Upload a CSV (multipart: `file`, `student_id`, `assessment_id`, `taken_at`, `title?`, `blueprint_id`=`JEE_MAIN_2025`) | same as above | same as above, plus 413 if the file is over 2 MB |
| `GET /students/{sid}/sittings` | List a student's sittings with headline counts | 200 | 404 |
| `GET /students/{sid}/sittings/{aid}` | **All question-level data**: question, answer, correctness, telemetry, rough-work refs | 200 | 404 |
| `DELETE /students/{sid}/sittings/{aid}` | Remove a submission so it can be re-uploaded. The paper is kept. | 204 | 404 |

## Ingestion rules

1. **The student must exist.** Create them with `POST /students` first. Unknown students get a 404 and nothing is written.
2. **The paper is created on first upload.** After that, every question in an upload must match the stored paper:
   answer key, taxonomy, difficulty, section and blueprint. Otherwise the request gets a 409 that names the differing
   question and field. This stops two students' uploads from disagreeing about the answer key.
3. **Duplicate protection** works on `(student_id, assessment_id)`:
   - The same payload again, compared by SHA-256 of the canonical JSON, returns **200** with the existing sitting. This makes retries safe.
   - A different payload for an existing pair returns **409**. Use `DELETE` first to replace it.
   - A unique database constraint backs this up if two uploads race each other.
4. **Each upload is one transaction.** Any failure leaves the database unchanged.
5. Correctness (`is_correct`) is computed in Python when the upload is stored. It uses `numerical_tolerance` for numerical answers.
   For papers published through paper import, the new sitting is then re-graded with the paper's key status
   (extra accepted answers, bonus or dropped questions), the same way as the responses-only upload.

## Homework

A paper's blueprint has a `kind`: `mock` (default), `exam` or `homework`. Upload homework as CSV with
`blueprint_id=JEE_MAIN_HOMEWORK` (the Upload page's "Type" field), or as JSON with `"kind": "homework"` in the
blueprint. Homework is untimed: its total time is not checked against a duration. It updates topic mastery,
diagnoses and concept/slip insight cards like any test, but its timing never moves pace, behaviour traits,
time-based insight cards, the "how earlier plans went" scoring, or the next plan. Blueprints without a `kind`
are mocks, so papers stored before this field existed are unchanged.

## CSV format

There is one row per question, and the header must use these column names (order doesn't matter):

```
question_id, section_id, question_type, chapter, topic, subtopic, difficulty, correct_answer,
numerical_tolerance, expected_time_seconds, question_text,
student_answer, status, time_spent_seconds, first_seen_order, first_seen_at_seconds,
visits, answer_changes, answer_history, rough_work_filename
```

- **Required columns:** `question_id`, `section_id`, `question_type`, `chapter`, `topic`, `subtopic`, `difficulty`, `correct_answer`, `status` and `time_spent_seconds`. Empty cells mean null.
- `answer_history` is an optional JSON array, for example `[{"answer":"B","at_seconds":300}]`.
- Files must be UTF-8. An Excel BOM is accepted.
- The CSV is converted to the same `Assessment` schema as a JSON upload, so all the same validation applies.

The example file is `sample_data/MOCK_01_S102.csv`. It is the same sitting as `MOCK_01_S102.json`, so uploading both gives a 201 and then an idempotent 200.

## Dev seed

With the backend running, run this from `backend/`:

```powershell
.\.venv\Scripts\python.exe -m scripts.seed_dev
```

It creates S101 and S102 and uploads the 3 sample sittings. It is safe to re-run.
