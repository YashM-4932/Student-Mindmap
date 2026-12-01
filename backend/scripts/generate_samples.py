"""Generate deterministic sample assessments for the MVP demo.

Run from ``backend/``:

    python -m scripts.generate_samples

Writes to ``../sample_data/``:
  * taxonomy.json                    small curated subject → chapter → topic → subtopic tree
  * MOCK_01_S101.json, MOCK_02_S101.json, MOCK_01_S102.json
  * MOCK_01_S102.csv                 same sitting in the flat CSV upload format

Two synthetic students with deliberately different profiles so later steps
(behavior detection, strategy) have something to distinguish:
  * S101 — strong in Maths, weak in Electromagnetism, slow, over-invests on hard
           questions and runs out of time.
  * S102 — strong in Chemistry, fast, guesses a lot, accuracy drops late in the exam.

Every output is validated against ``app.schemas.Assessment`` before writing.
"""

from __future__ import annotations

import json
import random
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Dict, List

from app.schemas import Assessment
from app.schemas.blueprints import SUBJECT_CODES, SUBJECT_ORDER, jee_main_2025
from app.services.csv_format import assessment_to_csv

ROOT = Path(__file__).resolve().parents[2]
OUT_DIR = ROOT / "sample_data"

from app.data.taxonomy import TAXONOMY  # noqa: E402  (single source of truth for the taxonomy)

def blueprint() -> dict:
    return jee_main_2025().model_dump(mode="json")


BASE_TIME = {"easy": 90, "medium": 150, "hard": 240}


def question_bank(mock_id: str) -> List[dict]:
    """Same paper for every student who takes ``mock_id``."""
    rng = random.Random(f"paper-{mock_id}")
    questions = []
    qn = 0
    for subj in SUBJECT_ORDER:
        code = SUBJECT_CODES[subj]
        leaves = [
            (ch, tp, st)
            for ch, topics in TAXONOMY[subj].items()
            for tp, subs in topics.items()
            for st in subs
        ]
        for suffix, qtype, n in (("A", "mcq_single", 20), ("B", "numerical", 5)):
            for _ in range(n):
                qn += 1
                ch, tp, st = rng.choice(leaves)
                diff = rng.choices(["easy", "medium", "hard"], weights=[3, 5, 2])[0]
                if qtype == "mcq_single":
                    key = rng.choice("ABCD")
                    tol = 0.0
                else:
                    key = str(rng.randint(1, 99)) if rng.random() < 0.7 else f"{rng.uniform(0.5, 9.5):.2f}"
                    tol = 0.0 if "." not in key else 0.01
                questions.append(
                    {
                        "question_id": f"Q{qn:02d}",
                        "section_id": f"{code}_{suffix}",
                        "question_type": qtype,
                        "chapter": ch,
                        "topic": tp,
                        "subtopic": st,
                        "difficulty": diff,
                        "correct_answer": key,
                        "numerical_tolerance": tol,
                        "expected_time_seconds": BASE_TIME[diff] + (30 if qtype == "numerical" else 0),
                        "question_text": f"[{mock_id} {subj} Q{qn}] {st} problem",
                        "question_image_url": None,
                    }
                )
    return questions


PROFILES = {
    "S101": {
        "subject_mastery": {"Mathematics": 0.78, "Chemistry": 0.60, "Physics": 0.52},
        "chapter_mastery": {"Electromagnetism": 0.28, "Integral Calculus": 0.85},
        "section_order": ["Mathematics", "Chemistry", "Physics"],
        "speed": 1.0,  # >1 = slower than benchmark
        "hard_overinvest": 2.2,  # time multiplier when stuck on hard questions
        "guess_rate": 0.25,
        "skip_first_pass_hard": 0.15,
        "slip_rate": 0.08,
        "fatigue_drop": 0.0,
    },
    "S102": {
        "subject_mastery": {"Mathematics": 0.50, "Chemistry": 0.80, "Physics": 0.62},
        "chapter_mastery": {"Organic Chemistry": 0.88, "Integral Calculus": 0.35},
        "section_order": ["Chemistry", "Physics", "Mathematics"],
        "speed": 0.80,
        "hard_overinvest": 1.0,
        "guess_rate": 0.60,
        "skip_first_pass_hard": 0.55,
        "slip_rate": 0.15,
        "fatigue_drop": 0.30,  # accuracy multiplier loss in last quarter
    },
}


def _wrong_answer(rng: random.Random, q: dict) -> str:
    if q["question_type"] == "mcq_single":
        return rng.choice([o for o in "ABCD" if o != q["correct_answer"]])
    key = float(q["correct_answer"])
    while True:
        cand = round(key + rng.choice([-1, 1]) * rng.randint(1, 15), 2 if "." in q["correct_answer"] else 0)
        if cand != key:
            return str(int(cand)) if "." not in q["correct_answer"] else f"{cand:.2f}"


def simulate(student_id: str, mock_id: str, taken_at: datetime, improvements: Dict[str, float]) -> dict:
    p = PROFILES[student_id]
    rng = random.Random(f"{student_id}-{mock_id}")
    bp = blueprint()
    duration = bp["duration_minutes"] * 60
    questions = question_bank(mock_id)
    subj_of = {s["section_id"]: s["subject"] for s in bp["sections"]}

    def mastery(q: dict) -> float:
        subj = subj_of[q["section_id"]]
        m = p["chapter_mastery"].get(q["chapter"], p["subject_mastery"][subj])
        m += improvements.get(q["chapter"], 0.0)
        m += {"easy": 0.15, "medium": 0.0, "hard": -0.22}[q["difficulty"]]
        return min(max(m, 0.03), 0.97)

    # Navigation: student's preferred subject order, MCQs then numericals.
    order = [q for subj in p["section_order"] for q in questions if subj_of[q["section_id"]] == subj]

    state = {
        q["question_id"]: {
            "student_answer": None,
            "status": "not_visited",
            "time_spent_seconds": 0,
            "first_seen_order": None,
            "first_seen_at_seconds": None,
            "visits": 0,
            "answer_changes": 0,
            "answer_history": [],
        }
        for q in questions
    }
    clock = 0
    seen = 0
    deferred: List[dict] = []
    n_total = len(order)

    def answer(q: dict, s: dict, final: str) -> None:
        if rng.random() < 0.15 and clock > 30:
            first = _wrong_answer(rng, q) if final == q["correct_answer"] else q["correct_answer"]
            if first == final:
                first = _wrong_answer(rng, q)
            s["answer_history"].append({"answer": first, "at_seconds": clock - rng.randint(10, 30)})
            s["answer_changes"] += 1
        s["answer_history"].append({"answer": final, "at_seconds": clock})
        if len(s["answer_history"]) == 1:
            s["answer_history"] = []  # only record history when the answer changed
        s["student_answer"] = final
        s["status"] = "answered" if rng.random() > 0.1 else "answered_marked_for_review"

    # ---- first pass ----
    for q in order:
        s = state[q["question_id"]]
        exp = q["expected_time_seconds"] * p["speed"]
        if duration - clock < 40:
            break
        seen += 1
        s["first_seen_order"] = seen
        s["first_seen_at_seconds"] = clock
        s["visits"] = 1
        late = seen > 0.75 * n_total
        m = mastery(q) * (1 - p["fatigue_drop"] if late else 1)

        if q["difficulty"] == "hard" and rng.random() < p["skip_first_pass_hard"]:
            t = int(rng.uniform(15, 45))
            s["status"] = "marked_for_review"
            deferred.append(q)
        elif rng.random() < m:  # knows how to solve it
            t = int(exp * rng.uniform(0.7, 1.3))
            clock_end = min(clock + t, duration)
            t = clock_end - clock
            clock = clock_end
            s["time_spent_seconds"] += t
            slipped = rng.random() < p["slip_rate"]
            answer(q, s, _wrong_answer(rng, q) if slipped else q["correct_answer"])
            continue
        else:  # stuck
            stuck_mult = {"hard": p["hard_overinvest"], "medium": 1.2, "easy": 1.0}[q["difficulty"]]
            if rng.random() < p["guess_rate"]:
                t = int(exp * rng.uniform(0.15, 0.35)) if p["speed"] < 1 else int(exp * stuck_mult * rng.uniform(0.8, 1.2))
                t = min(t, duration - clock)
                clock += t
                s["time_spent_seconds"] += t
                lucky = q["question_type"] == "mcq_single" and rng.random() < 0.25
                answer(q, s, q["correct_answer"] if lucky else _wrong_answer(rng, q))
                continue
            t = int(exp * stuck_mult * rng.uniform(0.6, 1.0))
            s["status"] = "not_answered" if rng.random() < 0.6 else "marked_for_review"
            deferred.append(q)
        t = min(t, duration - clock)
        clock += t
        s["time_spent_seconds"] += t

    # ---- second pass: revisit deferred questions with leftover time ----
    for q in deferred:
        if duration - clock < 60:
            break
        s = state[q["question_id"]]
        s["visits"] += 1
        exp = q["expected_time_seconds"] * p["speed"]
        t = min(int(exp * rng.uniform(0.5, 1.0)), duration - clock)
        clock += t
        s["time_spent_seconds"] += t
        if rng.random() < mastery(q) * 0.8:
            answer(q, s, q["correct_answer"])
        elif rng.random() < p["guess_rate"] * 0.5:
            answer(q, s, _wrong_answer(rng, q))

    # A few extra revisits on answered questions (reviewing)
    answered = [q for q in order if state[q["question_id"]]["student_answer"] is not None]
    for q in rng.sample(answered, k=min(len(answered), 4)):
        if duration - clock < 20:
            break
        s = state[q["question_id"]]
        s["visits"] += 1
        t = min(rng.randint(10, 40), duration - clock)
        clock += t
        s["time_spent_seconds"] += t

    # Rough work: attach filenames for a handful of attempted Maths/Physics questions.
    rough_candidates = [
        q for q in order
        if state[q["question_id"]]["visits"] > 0
        and subj_of[q["section_id"]] in ("Mathematics", "Physics")
        and state[q["question_id"]]["time_spent_seconds"] > 60
    ]
    rough_ids = {q["question_id"] for q in rng.sample(rough_candidates, k=min(8, len(rough_candidates)))}

    items = []
    for q in questions:
        s = state[q["question_id"]]
        item = {"question": q, "attempt": s}
        if q["question_id"] in rough_ids:
            item["rough_work"] = {"uri": None, "filename": f"{mock_id}_{student_id}_{q['question_id']}.jpg", "page": None}
        items.append(item)

    return {
        "schema_version": "1.0.0",
        "student_id": student_id,
        "assessment_id": mock_id,
        "title": f"JEE Main Full Mock {mock_id[-2:]}",
        "taken_at": taken_at.isoformat(),
        "blueprint": bp,
        "items": items,
    }


def main() -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    (OUT_DIR / "taxonomy.json").write_text(json.dumps(TAXONOMY, indent=2, ensure_ascii=False), encoding="utf-8")

    ist = timezone(timedelta(hours=5, minutes=30))
    runs = [
        ("S101", "MOCK_01", datetime(2026, 11, 8, 9, 0, tzinfo=ist), {}),
        ("S101", "MOCK_02", datetime(2026, 11, 22, 9, 0, tzinfo=ist), {"Electromagnetism": 0.12}),
        ("S102", "MOCK_01", datetime(2026, 11, 8, 14, 0, tzinfo=ist), {}),
    ]
    for sid, mid, when, imp in runs:
        payload = simulate(sid, mid, when, imp)
        a = Assessment.model_validate(payload)  # fail loudly if the generator drifts from the schema
        path = OUT_DIR / f"{mid}_{sid}.json"
        path.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
        correct = sum(1 for it in a.items if it.is_correct)
        attempted = sum(1 for it in a.items if it.attempt.attempted)
        print(f"wrote {path.name}: {attempted}/75 attempted, {correct} correct")

    # Same S102 sitting as CSV, to exercise the CSV upload path.
    csv_src = Assessment.model_validate_json((OUT_DIR / "MOCK_01_S102.json").read_text(encoding="utf-8"))
    (OUT_DIR / "MOCK_01_S102.csv").write_text(assessment_to_csv(csv_src), encoding="utf-8", newline="")
    print("wrote MOCK_01_S102.csv")


if __name__ == "__main__":
    main()
