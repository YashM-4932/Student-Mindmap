"""Offline evaluation of the MVP (roadmap Step 18), on synthetic data — no API key needed.

Run from ``backend/``:

    python -m scripts.evaluate

Writes ``docs/evaluation.json`` and ``docs/evaluation.md``. Each check runs the real app
in-process against a throw-away database:

  1. token flatness      — context size for students with 5 vs 50 assessments
  2. memory pollution    — a deliberately noisy rough-work reader: how many false error
                           labels reach long-term memory with and without the confidence gate
  3. strategy constraints — plans for 30 varied synthetic students: time boxes, caps, warnings
  4. feedback grounding  — template reports cite real evidence; the validator rejects
                           invented question ids and numbers

What this cannot measure: extraction quality of the real Claude model on real handwriting.
That needs the reviewed set described in docs/evaluation.md and `scripts.eval_vision`.
"""

from __future__ import annotations

import json
import random
import shutil
import statistics
import sys
import tempfile
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))

from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import func, select  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402

import app.models  # noqa: E402,F401
from app import models as m  # noqa: E402
from app.ai.claude import get_claude  # noqa: E402
from app.core.config import Settings, get_settings  # noqa: E402
from app.db import Base, get_db, make_engine  # noqa: E402
from app.main import app  # noqa: E402
from app.services.context_builder import Context  # noqa: E402
from app.services.feedback import FeedbackOutput, validate  # noqa: E402
from app.storage import LocalStorage, get_storage  # noqa: E402
from tests.fakes import FakeClaude, vision_answer  # noqa: E402
from tests.helpers import sample, varied_sitting  # noqa: E402
from tests.images import text_page  # noqa: E402

IST = timezone(timedelta(hours=5, minutes=30))


@contextmanager
def sandbox(settings: Settings = None, claude=None):
    tmp = Path(tempfile.mkdtemp(prefix="sm-eval-"))
    engine = make_engine(f"sqlite:///{(tmp / 'eval.db').as_posix()}")
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)

    def _db():
        s = Session()
        try:
            yield s
        finally:
            s.close()

    app.dependency_overrides[get_db] = _db
    app.dependency_overrides[get_storage] = lambda: LocalStorage(tmp / "storage")
    app.dependency_overrides[get_claude] = lambda: claude
    if settings:
        app.dependency_overrides[get_settings] = lambda: settings
    try:
        with TestClient(app) as c:
            yield c, Session
    finally:
        app.dependency_overrides.clear()
        engine.dispose()
        shutil.rmtree(tmp, ignore_errors=True)


def student(c, sid):
    c.post("/api/students", json={"student_id": sid})
    c.post(f"/api/students/{sid}/consent", json={"ai_processing": True, "given_by": "synthetic"})


def history(c, sid, n, seed=0, wrong_rate=0.3):
    base = sample("MOCK_01_S101.json")
    start = datetime(2025, 1, 5, 9, 0, tzinfo=IST)
    last = None
    for i in range(n):
        last = f"{sid}_M{i:02d}"
        p = varied_sitting(base, last, (start + timedelta(days=7 * i)).isoformat(), seed=seed * 1000 + i,
                           student_id=sid, wrong_rate=wrong_rate)
        c.post("/api/sittings", json=p)
        c.post(f"/api/students/{sid}/sittings/{last}/process")
    return last


# ------------------------------------------------------------------------------ checks


def token_flatness() -> dict:
    out = {}
    with sandbox() as (c, _):
        for label, n in (("5 assessments", 5), ("50 assessments", 50)):
            sid = f"FLAT{n}"
            student(c, sid)
            last = history(c, sid, n)
            fb = c.get(f"/api/students/{sid}/sittings/{last}/context/feedback").json()["stats"]
            st = c.get(f"/api/students/{sid}/context/strategy").json()["stats"]
            out[label] = {"feedback_tokens": fb["tokens_estimate"], "strategy_tokens": st["tokens_estimate"],
                          "budget": fb["budget"], "trimmed": fb["trimmed"] + st["trimmed"]}
    a, b = out["5 assessments"], out["50 assessments"]
    out["max_relative_difference"] = round(max(
        abs(a[k] - b[k]) / max(a[k], b[k]) for k in ("feedback_tokens", "strategy_tokens")), 3)
    return out


def memory_pollution(error_rate=0.3, seed=7) -> dict:
    """True cause of each wrong answer is fixed per question; the reader mislabels some, usually with lower confidence."""
    payloads = [sample("MOCK_01_S101.json"), sample("MOCK_02_S101.json")]
    truth = {}
    rng = random.Random(seed)
    for p in payloads:
        for it in p["items"]:
            a = it["attempt"]
            if a["student_answer"] is not None and a["student_answer"] != it["question"]["correct_answer"]:
                truth[(p["assessment_id"], it["question"]["question_id"])] = rng.choice(["conceptual", "computational"])

    def reader(seed2):
        r = random.Random(seed2)

        def respond(model, content, n):
            text = "\n".join(b["text"] for b in content if b.get("type") == "text")
            qid = text.split("Question ")[1].split(" ")[0]
            aid = next(k[0] for k in truth if k[1] == qid) if any(k[1] == qid for k in truth) else None
            true = truth.get((aid, qid))
            if true is None:
                return vision_answer(confidence=r.uniform(0.6, 0.95))
            if r.random() < error_rate:  # mislabel, typically less sure
                wrong = "computational" if true == "conceptual" else "conceptual"
                return vision_answer(error_type=wrong, first_wrong_step=0, confidence=r.uniform(0.3, 0.75))
            return vision_answer(error_type=true, first_wrong_step=0, confidence=r.uniform(0.6, 0.95))

        return FakeClaude(respond)

    results = {}
    for label, threshold in (("with gate (0.6)", 0.6), ("without gate (0.0)", 0.0)):
        with sandbox(Settings(memory_confidence_threshold=threshold), reader(seed)) as (c, Session):
            student(c, "S101")
            for p in payloads:
                c.post("/api/sittings", json=p)
                wrong = [it for it in p["items"] if (p["assessment_id"], it["question"]["question_id"]) in truth]
                files = [("files", (f"{it['question']['question_id']}.png",
                                    text_page(seed=k, size=(640, 840), margin=90, fmt="PNG"), "image/png"))
                         for k, it in enumerate(wrong)]
                c.post(f"/api/students/S101/sittings/{p['assessment_id']}/rough-work", files=files)
                c.post(f"/api/students/S101/sittings/{p['assessment_id']}/process")
            with Session() as db:
                rows = db.execute(select(m.QuestionDiagnosisRecord, m.Question.question_id, m.Sitting.assessment_id)
                                  .join(m.QuestionAttempt, m.QuestionAttempt.id == m.QuestionDiagnosisRecord.attempt_id)
                                  .join(m.Question, m.Question.id == m.QuestionAttempt.question_pk)
                                  .join(m.Sitting, m.Sitting.id == m.QuestionAttempt.sitting_id)).all()
                labelled = {"conceptual_gap": "conceptual", "computational_slip": "computational"}
                into_memory = [(r, labelled[r.diagnosis.value], truth[(aid, qid)]) for r, qid, aid in rows
                               if r.eligible_for_memory and r.diagnosis.value in labelled and (aid, qid) in truth]
                false = sum(1 for _, got, want in into_memory if got != want)
                subj = {s.skill_key: (s.conceptual_errors, s.computational_errors) for s in db.scalars(
                    select(m.SkillState).where(m.SkillState.level == m.SkillLevel.SUBJECT))}
            results[label] = {
                "wrong_answers_with_rough_work": len(truth),
                "error_labels_reaching_memory": len(into_memory),
                "false_labels_in_memory": false,
                "pollution_rate": round(false / len(into_memory), 3) if into_memory else None,
                "subject_error_counts": subj,
            }
    results["reader_error_rate"] = error_rate
    return results


def strategy_constraints(students=30) -> dict:
    stats = {"plans": 0, "duration_violations": 0, "cap_out_of_range": 0, "warning_mismatch": 0,
             "distinct_first_subjects": set(), "distinct_cap_sets": set(), "confidence": {}}
    from app.services.memory import TRAIT_THRESHOLDS

    with sandbox() as (c, _):
        for i in range(students):
            sid = f"ST{i:02d}"
            student(c, sid)
            history(c, sid, 1 + i % 3, seed=i, wrong_rate=0.1 + 0.4 * (i % 5) / 4)
            plan = c.post(f"/api/students/{sid}/strategy", json={}).json()
            p = plan["plan"]
            stats["plans"] += 1
            if sum(s["minutes"] for s in p["sections"]) + p["review_minutes"] != p["duration_minutes"]:
                stats["duration_violations"] += 1
            if not all(90 <= p["time_caps_seconds"]["easy"] <= 180 and p["time_caps_seconds"]["hard"] <= 480 for _ in [0]):
                stats["cap_out_of_range"] += 1
            traits = c.get(f"/api/students/{sid}/profile").json()["behavior"]
            expected = {k for k, v in traits.items() if (v.get("score") or 0) >= TRAIT_THRESHOLDS[k]}
            got = {w["trait"] for w in p["warnings"] if w["trait"] in TRAIT_THRESHOLDS}
            stats["warning_mismatch"] += int(expected != got)
            stats["distinct_first_subjects"].add(p["section_order"][0])
            stats["distinct_cap_sets"].add(tuple(sorted(p["time_caps_seconds"].items())))
            stats["confidence"][plan["confidence"]] = stats["confidence"].get(plan["confidence"], 0) + 1
    stats["distinct_first_subjects"] = sorted(stats["distinct_first_subjects"])
    stats["distinct_cap_sets"] = len(stats["distinct_cap_sets"])
    return stats


def feedback_grounding() -> dict:
    out = {"template_reports": 0, "findings": 0, "findings_with_evidence": 0, "unknown_references": 0}
    with sandbox() as (c, _):
        for i in range(6):
            sid = f"FB{i}"
            student(c, sid)
            last = history(c, sid, 2, seed=100 + i, wrong_rate=0.35)
            body = c.post(f"/api/students/{sid}/sittings/{last}/feedback").json()
            ctx_ids = {p["question_id"] for p in c.get(f"/api/students/{sid}/sittings/{last}/context/feedback")
                       .json()["blocks"]["problem_attempts"]}
            detail = c.get(f"/api/students/{sid}/sittings/{last}").json()
            all_ids = {it["question"]["question_id"] for it in detail["items"]}
            out["template_reports"] += 1
            for f in body["report"]["findings"]:
                out["findings"] += 1
                if f["question_ids"] or f["insight_ids"] or f["type"] in ("positive_pattern",):
                    out["findings_with_evidence"] += 1
                out["unknown_references"] += sum(1 for q in f["question_ids"] if q not in all_ids)
            # Adversarial outputs against the same context must all be rejected.
            ctx = Context(c.get(f"/api/students/{sid}/sittings/{last}/context/feedback").json()["blocks"], {})
            real = sorted(ctx_ids)[0] if ctx_ids else "Q01"
            bad = [
                {"question_ids": ["Q99"], "text": "Revise this."},
                {"question_ids": [real], "text": "You lost 23.5 marks here."},
                {"question_ids": [], "text": "Practise more."},
            ]
            for b in bad:
                o = FeedbackOutput(summary="Summary.", next_steps=[], findings=[
                    {"type": "conceptual_gap", "question_ids": b["question_ids"], "insight_ids": [],
                     "finding": b["text"], "recommendation": "Practise."}])
                out.setdefault("adversarial_rejected", 0)
                out.setdefault("adversarial_total", 0)
                out["adversarial_total"] += 1
                out["adversarial_rejected"] += int(bool(validate(o, ctx)))
    return out


def main() -> None:
    started = datetime.now()
    results = {
        "generated_at": started.isoformat(timespec="seconds"),
        "data": "synthetic (sample payloads + generated variants); no live Claude calls",
        "token_flatness": token_flatness(),
        "memory_pollution": memory_pollution(),
        "strategy_constraints": strategy_constraints(),
        "feedback_grounding": feedback_grounding(),
    }
    docs = ROOT / "docs"
    (docs / "evaluation.json").write_text(json.dumps(results, indent=2, default=str), encoding="utf-8")

    t, mp, sc, fg = (results[k] for k in ("token_flatness", "memory_pollution", "strategy_constraints", "feedback_grounding"))
    g, ng = mp["with gate (0.6)"], mp["without gate (0.0)"]
    md = f"""# Evaluation report (offline, synthetic data)

Generated {results['generated_at']} by `python -m scripts.evaluate`. Raw numbers: `evaluation.json`.
All checks run the real application in-process. **No live Claude calls and no real handwriting
were involved** — see "Not yet evaluated" below.

## 1. Prompt size stays flat (Step 12)

| History | Feedback context | Strategy context | Budget |
|---|---|---|---|
| 5 assessments | {t['5 assessments']['feedback_tokens']} tokens | {t['5 assessments']['strategy_tokens']} tokens | {t['5 assessments']['budget']} |
| 50 assessments | {t['50 assessments']['feedback_tokens']} tokens | {t['50 assessments']['strategy_tokens']} tokens | {t['50 assessments']['budget']} |

Largest relative difference: {t['max_relative_difference']:.1%} (target ≤ 15%).

## 2. Noisy rough-work readings and the memory gate (Steps 7, 9)

A simulated reader mislabels {mp['reader_error_rate']:.0%} of wrong answers (conceptual ↔ computational),
usually with lower confidence, across {g['wrong_answers_with_rough_work']} wrong answers in two mocks.

| | Error labels written to memory | False labels among them | Pollution |
|---|---|---|---|
| Confidence gate 0.6 (default) | {g['error_labels_reaching_memory']} | {g['false_labels_in_memory']} | {g['pollution_rate']:.1%} |
| No gate | {ng['error_labels_reaching_memory']} | {ng['false_labels_in_memory']} | {ng['pollution_rate']:.1%} |

The gate trades coverage for accuracy: fewer labels reach the profile, and fewer of them are wrong.
How well this transfers depends on whether Claude's confidence is actually lower when it is wrong;
that has to be measured on real reviewed examples.

## 3. Strategy plans respect constraints (Step 14)

{sc['plans']} plans for synthetic students with 1–3 tests each:
- time boxes not summing to the exam duration: {sc['duration_violations']}
- time caps outside sane ranges: {sc['cap_out_of_range']}
- warnings inconsistent with the student's behaviour traits: {sc['warning_mismatch']}
- distinct first subjects chosen: {', '.join(sc['distinct_first_subjects'])}; distinct cap sets: {sc['distinct_cap_sets']}
  (caps only widen for students slower than the benchmark — capped between 1.2x and 1.8x of it — and every
  synthetic student here was faster, so they share the floor; the sample students S101/S102 do get different caps)
- confidence labels: {sc['confidence']}

## 4. Feedback is grounded (Step 13)

- {fg['template_reports']} reports, {fg['findings']} findings; {fg['findings_with_evidence']} cite question or pattern ids
  (or are positive notes); {fg['unknown_references']} references to questions outside the test.
- Adversarial model outputs (invented question id, invented number, uncited claim):
  {fg['adversarial_rejected']} of {fg['adversarial_total']} rejected by the validator.

## Not yet evaluated (needs real data and an API key)

- **Extraction quality on real handwriting** (roadmap: 30–50 manually reviewed question/rough-work
  examples). Put reviewed examples in `evaluation/reviewed_set.json` using the format in
  `evaluation/reviewed_set.example.json`, set `ANTHROPIC_API_KEY`, and run
  `python -m scripts.eval_vision`. It reports approach agreement, error-type accuracy and a
  confusion matrix, first-wrong-step agreement, and whether confidence separates right from wrong.
- **Live feedback quality** (factual accuracy, specificity, actionability) needs human review of
  Claude-written reports; the validator only guarantees grounding, not usefulness.
"""
    (docs / "evaluation.md").write_text(md, encoding="utf-8")
    print(md)


if __name__ == "__main__":
    main()
