"""Live check against the configured AI provider (Groq or Anthropic).

Put the provider settings in student-mindmap/.env (LLM_PROVIDER + GROQ_API_KEY, or
ANTHROPIC_API_KEY), then from backend/:

    python -m scripts.live_check

Runs one sample test end to end in a throw-away database and storage folder (your dev data is
not touched): 8 rough-work photos read by the AI model, a feedback report and a plan explanation
(about 10-12 requests). Prints what happened and the tokens used, and exits non-zero if any AI
step failed or fell back to rules.

The sample photos are typed text in a handwriting-style font, so this proves the real API
plumbing (requests, structured outputs, validation, ledger), not reading accuracy on real
handwriting — that needs the reviewed set and `python -m scripts.eval_vision`.
"""

from __future__ import annotations

import shutil
import sys
import tempfile
from pathlib import Path

from fastapi.testclient import TestClient
from sqlalchemy.orm import sessionmaker

import app.models  # noqa: F401
from app.ai.claude import credentials_available, model_name
from app.core.config import get_settings
from app.db import Base, get_db, make_engine
from app.main import app
from app.storage import LocalStorage, get_storage
from scripts import generate_rough_work
from tests.helpers import sample

# List prices per million tokens for the default model, for a rough cost line only.
PRICE_PER_MTOK = {"claude-opus-5-5": (4.0, 20.0)}


def main() -> int:
    settings = get_settings()
    if not settings.claude_enabled or not credentials_available(settings):
        print("No AI credentials found. Set LLM_PROVIDER and GROQ_API_KEY (or ANTHROPIC_API_KEY) in "
              "student-mindmap/.env and run again.")
        return 2
    print(f"Provider: {settings.llm_provider}, model: {model_name(settings)}")

    payload = sample("MOCK_01_S101.json")
    names = [i["rough_work"]["filename"] for i in payload["items"] if i.get("rough_work")]
    if any(not (generate_rough_work.OUT_DIR / n).exists() for n in names):
        generate_rough_work.main()

    tmp = Path(tempfile.mkdtemp(prefix="sm-live-"))
    engine = make_engine(f"sqlite:///{(tmp / 'live.db').as_posix()}")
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
    problems = []
    try:
        with TestClient(app) as c:
            sid, aid = payload["student_id"], payload["assessment_id"]
            c.post("/api/students", json={"student_id": sid})
            c.post(f"/api/students/{sid}/consent", json={"ai_processing": True, "given_by": "live check (sample data)"})
            c.post("/api/sittings", json=payload)
            files = [("files", (n, (generate_rough_work.OUT_DIR / n).read_bytes(), "image/jpeg")) for n in names]
            c.post(f"/api/students/{sid}/sittings/{aid}/rough-work", files=files)

            s = c.post(f"/api/students/{sid}/sittings/{aid}/process").json()
            v = s["vision"]
            print(f"Rough work: {v['analysed']} read, {v['unreadable']} unreadable, {v['failed']} failed, {v['waiting']} waiting")
            if v["failed"] or v["waiting"] or s.get("ai_blocked"):
                problems.append(f"vision: {v['errors'] or s.get('ai_blocked')}")

            fb = c.post(f"/api/students/{sid}/sittings/{aid}/feedback").json()
            print(f"Feedback: written by {fb['source']}; attempts: {fb['validation'].get('attempts')}")
            if fb["source"] != "ai":
                problems.append(f"feedback fell back to rules: {fb['validation']}")
            for f in fb["report"]["findings"][:3]:
                print(f"  - [{f['type']}] {f['finding']} (questions {', '.join(f['question_ids']) or '-'})")

            plan = c.post(f"/api/students/{sid}/strategy", json={}).json()
            print(f"Plan explanation: written by {plan['source']}")
            print(f"  {plan['explanation']['overview']}")
            if plan["source"] != "ai":
                problems.append("plan explanation fell back to rules")

            usage = c.get("/api/usage").json()
            print("AI calls:")
            for row in usage["by_task"]:
                print(f"  {row['task']:9s} {row['status']:9s} calls={row['calls']} in={row['input_tokens']} out={row['output_tokens']}")
            price = PRICE_PER_MTOK.get(model_name(settings))  # only priced for models we know
            if price:
                cost = usage["total_input_tokens"] / 1e6 * price[0] + usage["total_output_tokens"] / 1e6 * price[1]
                print(f"Approximate cost at list price: ${cost:.2f}")
    finally:
        app.dependency_overrides.clear()
        engine.dispose()
        shutil.rmtree(tmp, ignore_errors=True)

    if problems:
        print("\nLIVE CHECK FAILED:\n- " + "\n- ".join(problems))
        return 1
    print("\nLive check passed: every AI step used the real API and passed validation.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
