"""Step 12: bounded context. Done when students with 5 and 50 assessments get similar-sized prompts."""

from datetime import datetime, timedelta, timezone

import pytest

from tests.helpers import add_student, sample, upload_and_process, varied_sitting

BUDGET = 3500  # Settings.context_token_budget default


def history(client, sid: str, n: int) -> str:
    add_student(client, sid)
    base = sample("MOCK_01_S101.json")
    start = datetime(2025, 1, 1, 9, 0, tzinfo=timezone(timedelta(hours=5, minutes=30)))
    last = None
    for i in range(n):
        last = f"{sid}_M{i:02d}"
        upload_and_process(client, varied_sitting(base, last, (start + timedelta(days=7 * i)).isoformat(), seed=i,
                                                  student_id=sid), sid)
    return last


@pytest.fixture
def short_and_long(client):
    return {"short": ("SHORT", history(client, "SHORT", 5)), "long": ("LONG", history(client, "LONG", 50))}


def test_prompt_size_is_flat_across_history_length(client, short_and_long):
    sizes = {}
    for label, (sid, last) in short_and_long.items():
        fb = client.get(f"/api/students/{sid}/sittings/{last}/context/feedback").json()
        st = client.get(f"/api/students/{sid}/context/strategy").json()
        assert fb["stats"]["tokens_estimate"] <= BUDGET and st["stats"]["tokens_estimate"] <= BUDGET
        assert len(fb["blocks"]["problem_attempts"]) <= 8 and len(fb["blocks"]["historical_insights"]) <= 6
        assert len(st["blocks"]["recent_performance"]) <= 5
        sizes[label] = (fb["stats"]["tokens_estimate"], st["stats"]["tokens_estimate"])

    for i, task in enumerate(("feedback", "strategy")):
        short, long = sizes["short"][i], sizes["long"][i]
        assert abs(short - long) / max(short, long) <= 0.15, (task, sizes)

    # Evidence may differ even though size doesn't: the long history has seen far more attempts.
    prof_short = client.get("/api/students/SHORT/profile").json()
    prof_long = client.get("/api/students/LONG/profile").json()
    assert prof_long["sittings"] == 50 and prof_short["sittings"] == 5


def test_budget_trims_lowest_priority_first():
    from app.services import context_builder as cb

    blocks = {"a": {"keep": "x" * 200}, "b": list(range(200)), "c": ["y" * 50] * 40}
    ctx = cb._fit(blocks, ["a", "b", "c"], budget=150)
    assert "a" in ctx.blocks and ctx.tokens <= 150
    assert ctx.stats["trimmed"][0] == "c"  # least important trimmed first
