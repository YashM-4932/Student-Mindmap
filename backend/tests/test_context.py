"""Step 12: bounded context. Done when students with 5 and 50 assessments get similar-sized prompts."""

from datetime import datetime, timedelta, timezone

import pytest

from tests.helpers import add_student, sample, upload_and_process, varied_sitting

BUDGET = 5000  # Settings.prompt_token_budget default (whole prompt, not just the context)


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


# --------------------------------------------------------------------- tested-topic retrieval


def _paper_with_weaker_untested_topics(client, db):
    """One processed mock, plus 10 untested topics that are all weaker than anything tested."""
    from app import crud
    from app import models as m

    add_student(client, "S101")
    upload_and_process(client, sample("MOCK_01_S101.json"), "S101")
    for i in range(10):
        db.add(m.SkillState(student_id="S101", skill_key=f"Physics/Untested/Topic {i:02d}", level=m.SkillLevel.TOPIC,
                            attempts=20, correct=0, conceptual_errors=5, computational_errors=0, mastery=0.01,
                            confidence=0.8))
    db.commit()
    return crud.get_sitting_for(db, "S101", "MOCK_01")


def test_feedback_context_always_has_every_tested_topic(client, db):
    from app.services import context_builder as cb
    from app.services.common import skill_label

    sitting = _paper_with_weaker_untested_topics(client, db)
    tested = {skill_label(a.question, "topic") for a in sitting.attempts}
    ctx = cb.build_feedback_context(db, sitting, BUDGET)

    got = [t["topic"] for t in ctx.blocks["tested_topics"]]
    assert set(got) == tested and len(got) == len(tested)
    masteries = [0.5 if t["mastery"] is None else t["mastery"] for t in ctx.blocks["tested_topics"]]
    assert masteries == sorted(masteries)  # weakest first, so trimming drops the strongest
    assert sum(t["this_test"]["questions"] for t in ctx.blocks["tested_topics"]) == len(sitting.attempts)
    # The weaker untested topics fill the profile's slots instead of displacing tested ones.
    weak = [t["topic"] for t in ctx.blocks["profile"]["weak_topics"]]
    assert weak and all(t.startswith("Physics/Untested/") for t in weak)


def test_tested_topics_outrank_profile_under_a_tight_budget(client, db):
    from app.services import context_builder as cb

    sitting = _paper_with_weaker_untested_topics(client, db)
    full = cb.build_feedback_context(db, sitting, BUDGET)
    tight = full.stats["per_block"]["assessment"] + full.stats["per_block"]["tested_topics"] + 40
    ctx = cb.build_feedback_context(db, sitting, tight)
    assert "profile" in ctx.stats["dropped"]
    assert ctx.blocks["tested_topics"] == full.blocks["tested_topics"]


def test_upload_endpoint_context_includes_tested_topics(client):
    add_student(client, "S101")
    upload_and_process(client, sample("MOCK_01_S101.json"), "S101")
    fb = client.get("/api/students/S101/sittings/MOCK_01/context/feedback").json()
    assert fb["blocks"]["tested_topics"] and fb["stats"]["tokens_estimate"] <= BUDGET


def test_budget_drops_a_lower_block_before_trimming_a_higher_one():
    from app.services import context_builder as cb

    blocks = {"a": {"keep": "x"}, "b": ["y" * 50] * 10, "c": ["z" * 50] * 10}
    ctx = cb._fit(blocks, ["a", "b", "c"], budget=cb.estimate_tokens({"a": {"keep": "x"}, "b": ["y" * 50] * 10}))
    assert ctx.stats["dropped"] == ["c"] and len(ctx.blocks["b"]) == 10
