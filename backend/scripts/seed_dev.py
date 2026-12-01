"""Load the sample students, tests, rough-work images and a full demo journey via the API.

Start the backend first, then from ``backend/``:

    python -m scripts.seed_dev [--base http://127.0.0.1:8000/api] [--reset]

Journey (mirrors how a student would use the app):
  S101: Mock 1 → images → analyse → feedback → plan → Mock 2 → images → analyse
        (evaluates the plan) → feedback → new plan
  S102: Mock 1 → images → analyse → feedback → plan

Safe to re-run. ``--reset`` deletes the two sample students (and all their data) first.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import httpx

from scripts import generate_rough_work

SAMPLE_DIR = Path(__file__).resolve().parents[2] / "sample_data"
STUDENTS = {"S101": "Aarav (sample)", "S102": "Diya (sample)"}
JOURNEY = [
    ("MOCK_01_S101.json", "plan"),
    ("MOCK_02_S101.json", "plan"),
    ("MOCK_01_S102.json", "plan"),
]


def check(r: httpx.Response, ok=(200, 201)) -> dict:
    if r.status_code not in ok:
        raise SystemExit(f"{r.request.method} {r.request.url} -> {r.status_code}: {r.text[:500]}")
    return r.json() if r.content else {}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://127.0.0.1:8000/api")
    ap.add_argument("--reset", action="store_true", help="delete the sample students first")
    args = ap.parse_args()

    payloads = {f: json.loads((SAMPLE_DIR / f).read_text(encoding="utf-8")) for f, _ in JOURNEY}
    if any(
        it.get("rough_work") and not (generate_rough_work.OUT_DIR / it["rough_work"]["filename"]).exists()
        for p in payloads.values() for it in p["items"]
    ):
        generate_rough_work.main()

    with httpx.Client(base_url=args.base, timeout=300) as c:
        if args.reset:
            for sid in STUDENTS:
                print(f"reset {sid}: {c.delete(f'/students/{sid}').status_code}")
        for sid, name in STUDENTS.items():
            r = c.post("/students", json={"student_id": sid, "display_name": name})
            check(r, ok=(201, 409))
            check(c.post(f"/students/{sid}/consent", json={"ai_processing": True, "given_by": "self (sample data)"}),
                  ok=(200, 404))

        for fname, then in JOURNEY:
            p = payloads[fname]
            sid, aid = p["student_id"], p["assessment_id"]
            body = check(c.post("/sittings", json=p))
            names = [it["rough_work"]["filename"] for it in p["items"] if it.get("rough_work")]
            files = [("files", (n, (generate_rough_work.OUT_DIR / n).read_bytes(), "image/jpeg")) for n in names]
            rw = check(c.post(f"/students/{sid}/sittings/{aid}/rough-work", files=files))
            proc = check(c.post(f"/students/{sid}/sittings/{aid}/process"))
            fb = check(c.post(f"/students/{sid}/sittings/{aid}/feedback"))
            print(f"{sid}/{aid}: upload {'created' if body.get('created') else 'unchanged'}, "
                  f"{len(rw['stored'])} images, marks {proc['score']['marks']}, vision {proc['vision']}, "
                  f"loop {proc['learning_loop']}, feedback {fb['source']}")
            if then == "plan":
                plan = check(c.post(f"/students/{sid}/strategy", json={"exam_label": f"Next mock after {aid}"}))
                print(f"  plan {plan['id']}: order {plan['plan']['section_order']}, confidence {plan['confidence']}")


if __name__ == "__main__":
    main()
