import base64
import io

import pytest
from PIL import Image
from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

from app import crud
from app import models as m
from app.ai.claude import ClaudeUnavailable
from app.core.config import Settings
from app.services import vision
from tests.fakes import FakeClaude, vision_answer
from tests.helpers import add_student, sample
from tests.images import text_page

SID, AID = "S101", "MOCK_01"


@pytest.fixture
def sitting_with_images(client):
    """Sample sitting with rough work uploaded for one wrong, one correct and one skipped question."""
    add_student(client, SID)
    payload = sample("MOCK_01_S101.json")
    client.post("/api/sittings", json=payload)

    def is_correct(i):
        a, q = i["attempt"], i["question"]
        return a["student_answer"] is not None and a["student_answer"] == q["correct_answer"]

    items = payload["items"]
    picks = {
        "wrong": next(i for i in items if i["attempt"]["student_answer"] is not None and not is_correct(i)),
        "correct": next(i for i in items if is_correct(i) and i["question"]["question_type"] == "mcq_single"),
        "skipped": next(i for i in items if i["attempt"]["student_answer"] is None and i["attempt"]["visits"]),
    }
    for n, (label, item) in enumerate(picks.items()):
        qid = item["question"]["question_id"]
        r = client.post(
            f"/api/students/{SID}/sittings/{AID}/questions/{qid}/rough-work",
            files={"file": ("p.jpg", text_page(seed=n, size=(1000, 1300), margin=150), "image/jpeg")},
        )
        assert r.status_code in (200, 201), r.text
    return {k: v["question"]["question_id"] for k, v in picks.items()}


@pytest.fixture
def session(engine):
    with sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)() as s:
        yield s


def load(session):
    found = crud.find_sitting(session, SID, AID)
    return crud.get_sitting(session, found.id)


def statuses(session, qids):
    sitting = load(session)
    out = {}
    for a in sitting.attempts:
        if a.question.question_id in qids.values():
            out[a.question.question_id] = [r.status.value for r in a.rough_work if r.uri]
    return out


def test_analyses_worst_first_within_bound(session, storage, sitting_with_images):
    qids = sitting_with_images
    fake = FakeClaude(lambda model, content, n: vision_answer())
    result = vision.analyse_sitting(session, storage, fake, Settings(vision_max_per_sitting=2), load(session))
    session.commit()

    assert (result.analysed, result.waiting) == (2, 1)
    # The wrong answer is analysed first, with everything the roadmap says to send.
    prompt = fake.texts(0)
    assert f"Question {qids['wrong']}" in prompt and "Answer key:" in prompt and "submitted answer" in prompt
    image = next(b for b in fake.calls[0]["content"] if b["type"] == "image")
    assert image["source"]["media_type"] == "image/png"
    Image.open(io.BytesIO(base64.b64decode(image["source"]["data"]))).verify()

    st = statuses(session, qids)
    assert st[qids["wrong"]] == ["analyzed"]
    row = session.scalar(select(m.RoughWork).where(m.RoughWork.status == m.RoughWorkStatus.ANALYZED))
    assert row.analysis["approach_used"] == "integration_by_parts" and row.model == "fake-claude"
    assert session.query(m.TokenUsage).filter_by(task="vision", status="ok").count() == 2

    # Re-running analyses only what is left.
    again = vision.analyse_sitting(session, storage, fake, Settings(), load(session))
    assert again.analysed == 1 and len(fake.calls) == 3
    assert vision.analyse_sitting(session, storage, fake, Settings(), load(session)).analysed == 0


def test_unreadable_work_is_kept_as_uncertain(session, storage, sitting_with_images):
    fake = FakeClaude(lambda model, content, n: vision_answer(legibility=0.2, confidence=0.3, solution_steps=[]))
    result = vision.analyse_sitting(session, storage, fake, Settings(), load(session))
    assert result.unreadable == 3 and result.analysed == 0
    assert set(sum(statuses(session, sitting_with_images).values(), [])) == {"unreadable"}


def test_invalid_output_and_api_errors_leave_images_for_retry(session, storage, sitting_with_images):
    def responder(model, content, n):
        if n == 1:  # first_wrong_step points past the listed steps: breaks the Step 1 contract
            return vision_answer(error_type="computational", first_wrong_step=7)
        if n == 2:
            return {"legibility": "very"}  # not even the right shape
        return ClaudeUnavailable("API error 529: overloaded")

    fake = FakeClaude(responder)
    result = vision.analyse_sitting(session, storage, fake, Settings(), load(session))
    session.commit()
    assert result.failed == 3 and result.analysed == 0
    assert set(sum(statuses(session, sitting_with_images).values(), [])) == {"uploaded"}
    by_status = {s: n for s, n in session.query(m.TokenUsage.status, m.TokenUsage.id).all()}
    assert set(by_status) == {"invalid", "error"}


def test_fatal_error_stops_the_run(session, storage, sitting_with_images):
    fake = FakeClaude(lambda *_: ClaudeUnavailable("AuthenticationError: no key", fatal=True))
    result = vision.analyse_sitting(session, storage, fake, Settings(), load(session))
    assert len(fake.calls) == 1 and result.failed == 1 and result.waiting == 2
    assert result.errors


def test_without_claude_images_wait(session, storage, sitting_with_images):
    result = vision.analyse_sitting(session, storage, None, Settings(), load(session))
    assert result.waiting == 3 and result.analysed == 0
