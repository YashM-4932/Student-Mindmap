# Rough-work images — Step 5

Each image belongs to one **student × paper × question × page**. The routes include the student
because a paper (for example MOCK_01) is shared by everyone who sits it. The roadmap's
`/assessments/{id}/questions/{qid}/rough-work` path couldn't say whose work an image is.

## Endpoints (all under `/api`)

| Method & path | Purpose | Success | Errors |
|---|---|---|---|
| `POST /students/{sid}/sittings/{aid}/questions/{qid}/rough-work?page=1` | Upload one JPG/PNG (multipart field `file`) | 201 created · 200 `replaced` / `reprocessed` / `unchanged` | 404, 413 too big, 415 not JPG/PNG, 422 corrupt / too small / bad page, 503 storage down |
| `GET  /students/{sid}/sittings/{aid}/questions/{qid}/rough-work` | All pages for that question: status, URIs, `file_url`, preprocessing log | 200 | 404 |
| `GET  …/questions/{qid}/rough-work/{page}/file` | The preprocessed image (PNG); add `?variant=original` for the untouched upload | 200 | 404 if nothing stored yet |
| `DELETE …/questions/{qid}/rough-work/{page}` | Remove that page and its files | 204 | 404 |
| `GET  /students/{sid}/sittings/{aid}/rough-work` | Every image in the sitting, plus counts per status | 200 | 404 |
| `POST /students/{sid}/sittings/{aid}/rough-work` | Bulk upload (multipart field `files`, up to 100) | 200 with `stored` / `unmatched` / `failed` | 404, 422 |

**Bulk matching.** A file matches if:
1. its name equals a `rough_work.filename` referenced in the assessment payload (case-insensitive), or
2. it is named after the question, as `Q14.jpg` (page 1) or `Q14_p2.jpg` (page 2).

Each file is stored independently, so a bad file is reported in `failed` and doesn't block the rest.

## Status lifecycle

`pending_upload` → `uploaded` → (`processing` → `analyzed` | `unreadable`: Step 6). `failed` means a storage error.

- A payload that references a filename creates a `pending_upload` row straight away. If the image never arrives, the row stays pending and the sitting is still analysed from its telemetry.
- A storage failure marks only that image `failed`, with the reason in `error`. If the page already had a good image, it keeps serving that one.

## Upload rules

- Accepted formats are **JPG and PNG**, detected from the file's bytes rather than its name. Uploads must be at most 10 MB and 50 MP, with each side at least 200 px. The whole file is decoded, so truncated or corrupt files are rejected before anything is stored.
- **Same image again, same pipeline** → `unchanged`, and nothing is written.
  **Same image after the pipeline changed** → `reprocessed`.
  **Different image** → `replaced`. The old files are deleted after the database commit, and any earlier analysis is cleared.
- Storage keys look like `rough_work/<student>/<paper>/<question>/p<page>_<sha16>_original.<ext>` (the untouched upload, kept as L0) and `…_<sha16>_v<pipeline>.png` (the analysis image). The database stores only the URIs (`local://…`).

## Preprocessing (`app/services/image_preprocessing.py`)

Every step taken is recorded in `preprocessing` on the row:

1. **Orientation and colour.** Apply the EXIF rotation (phone photos), flatten transparency onto white, and convert to grayscale.
2. **Lighting.** Estimate the paper's brightness everywhere and divide it out. This removes shadows and uneven light.
3. **Contrast.** Map the darkest ink to black and the paper to flat white, then apply a mild gamma so faint pencil stays visible.
4. **Deskew.** Search ±10° for the angle that makes the text rows sharpest, using projection of ink-pixel coordinates. The correction is applied only when it is ≥ 0.5° and clearly sharpens the rows.
   - On sparse, handwriting-style synthetic pages the angle is typically accurate to about 0.5° (worst seen about 1.5°).
   - A long crossed-out line can pull the estimate by about 1°.
5. **Crop.** Cut away empty margins around the ink, using a lax ink threshold and 8×8 blocks, and keep some padding. Faint notes near the edge are kept and dust specks are ignored.
6. **Resize.** Shrink to at most **2576 px on the long edge and 3.75 MP**, the largest size current Claude models read. Step 6 can send a smaller copy if token cost matters more than detail.
7. **Blank pages.** If very little ink is found, the image is flagged with `blank_suspected` and left uncropped.

If an enhancement step fails, the image is still stored as an oriented grayscale copy, and `preprocessing.error` records why.

**Changing the pipeline:** bump `PIPELINE_VERSION`, then run

```powershell
.\.venv\Scripts\python.exe -m scripts.reprocess_rough_work
```

This re-derives every analysis image from its stored original, so no re-uploads are needed.

## L0 raw payloads

Every accepted assessment payload is archived as canonical JSON at `raw/sittings/<student>/<paper>/<sha256>.json`, and its URI is saved on the sitting. If archiving fails, the assessment is still ingested and `warnings` says so.

Deleting a sitting removes its images and archived payload. Deleting a student (Step 18) will need the same file cleanup.

## Sample images

`python -m scripts.generate_rough_work` writes the 24 synthetic "photos" referenced by the sample payloads to `sample_data/rough_work/`. They use typed lines in a handwriting-style font, with tilt, margins and uneven lighting. `seed_dev` uploads them.

They exercise the pipeline but are **not real handwriting**. Evaluating Claude's analysis in Step 6 needs real scanned rough work for real questions.
