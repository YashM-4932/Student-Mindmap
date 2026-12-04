"""Step 18 safeguards: consent before AI processing, full deletion, optional access token."""

from sqlalchemy import func, select
from sqlalchemy.orm import sessionmaker

from app import models as m
from app.ai.claude import get_claude
from app.core.config import Settings, get_settings
from app.main import app as fastapi_app
from tests.fakes import FakeClaude, vision_answer
from tests.helpers import add_student, sample, upload_and_process
from tests.images import text_page

SID, AID = "S101", "MOCK_01"


def upload_one_image(client):
    payload = sample("MOCK_01_S101.json")
    qid = next(i["question"]["question_id"] for i in payload["items"] if i["attempt"]["student_answer"])
    client.post(f"/api/students/{SID}/sittings/{AID}/questions/{qid}/rough-work",
                files={"file": ("p.jpg", text_page(size=(900, 1200), margin=120), "image/jpeg")})


def test_no_data_goes_to_claude_without_consent(client):
    fake = FakeClaude(lambda *_: vision_answer())
    fastapi_app.dependency_overrides[get_claude] = lambda: fake
    add_student(client, SID, consent=False)
    client.post("/api/sittings", json=sample("MOCK_01_S101.json"))
    upload_one_image(client)

    summary = client.post(f"/api/students/{SID}/sittings/{AID}/process").json()
    fb = client.post(f"/api/students/{SID}/sittings/{AID}/feedback").json()
    plan = client.post(f"/api/students/{SID}/strategy", json={}).json()
    assert fake.calls == []
    assert "consent" in summary["ai_blocked"] and summary["vision"]["waiting"] == 1
    assert fb["source"] == "template" and "consent" in fb["validation"]["reason"]
    assert plan["source"] == "template"

    r = client.post(f"/api/students/{SID}/consent", json={"ai_processing": True, "given_by": "parent: A. Kumar"})
    assert r.json()["consent_ai_processing"] is True and r.json()["consent_given_by"] == "parent: A. Kumar"
    summary = client.post(f"/api/students/{SID}/sittings/{AID}/process").json()
    assert summary["ai_blocked"] is None and summary["vision"]["analysed"] == 1 and len(fake.calls) == 1

    # Withdrawing consent stops further calls.
    client.post(f"/api/students/{SID}/consent", json={"ai_processing": False, "given_by": "parent: A. Kumar"})
    client.post(f"/api/students/{SID}/sittings/{AID}/feedback")
    assert len(fake.calls) == 1


def test_delete_student_removes_everything(client, engine, storage):
    fastapi_app.dependency_overrides[get_claude] = lambda: FakeClaude(lambda *_: vision_answer())
    add_student(client, SID)
    add_student(client, "S102")
    client.post("/api/sittings", json=sample("MOCK_01_S101.json"))
    upload_one_image(client)
    client.post(f"/api/students/{SID}/sittings/{AID}/process")
    client.post(f"/api/students/{SID}/sittings/{AID}/feedback")
    client.post(f"/api/students/{SID}/strategy", json={})
    upload_and_process(client, "MOCK_01_S102.json")
    files_before = [p for p in storage.root.rglob("*") if p.is_file()]
    assert any(f"/{SID}/" in p.as_posix() for p in files_before)

    assert client.delete(f"/api/students/{SID}").status_code == 204
    assert client.get(f"/api/students/{SID}").status_code == 404
    remaining = [p.as_posix() for p in storage.root.rglob("*") if p.is_file()]
    assert remaining and not any(f"/{SID}/" in p for p in remaining)  # S102's files untouched
    assert not [d for d in storage.root.rglob(SID) if d.is_dir()], "no empty folder named after the student"

    with sessionmaker(bind=engine)() as db:
        for model in (m.Sitting, m.SkillState, m.InsightCard, m.SessionDigest, m.FeedbackReport, m.Strategy):
            n = db.scalar(select(func.count()).select_from(model).where(model.student_id == SID))
            assert n == 0, model.__name__
        ledger = db.scalars(select(m.TokenUsage)).all()
        assert ledger and all(row.student_id != SID for row in ledger)  # kept for cost, de-identified
        assert db.scalar(select(func.count()).select_from(m.Sitting)) == 1  # S102 intact


def test_access_token_when_configured(client):
    fastapi_app.dependency_overrides[get_settings] = lambda: Settings(api_auth_token="s3cret")
    assert client.get("/api/health").status_code == 200
    r = client.get("/api/students")
    assert r.status_code == 401 and r.headers["www-authenticate"] == "Bearer"
    assert client.get("/api/students", headers={"Authorization": "Bearer wrong"}).status_code == 401
    assert client.get("/api/students", headers={"Authorization": "Bearer s3cret"}).status_code == 200
