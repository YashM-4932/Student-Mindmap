"""Paper import (Phase 1): scans → pages → fake-AI extraction → review → publish → responses upload."""

from __future__ import annotations

import io
from datetime import datetime, timezone

import pytest
from PIL import Image, ImageDraw, ImageFilter
from sqlalchemy.orm import sessionmaker

from app import models as m
from app.ai.claude import get_claude
from app.api.paper_imports import get_session_factory
from app.main import app as fastapi_app
from app.services import grading, paper_pages
from app.services.paper_extraction import AnswerKeyPageOutput, QuestionPageOutput
from tests.fakes import FakeClaude

BLUEPRINT = {
    "exam_type": "JEE_MAIN",
    "duration_minutes": 60,
    "sections": [
        {"section_id": "PHY_A", "subject": "Physics", "question_type": "mcq_single", "num_questions": 3,
         "max_attempts": None, "marking": {"correct": 4, "incorrect": -1, "unattempted": 0}},
        {"section_id": "PHY_B", "subject": "Physics", "question_type": "numerical", "num_questions": 1,
         "max_attempts": None, "marking": {"correct": 4, "incorrect": -1, "unattempted": 0}},
    ],
}
OPTS = {"A": "1 N", "B": "2 N", "C": "3 N", "D": "4 N"}


def page_image(seed: int = 0, blur: bool = False, size=(1240, 1754)) -> Image.Image:
    im = Image.new("RGB", size, "white")
    d = ImageDraw.Draw(im)
    for i in range(60):
        y = 40 + i * 28
        d.text((60, y), f"Line {i + seed}: a block of mass 2 kg on a rough incline, mu = 0.{i % 9}", fill="black")
        d.line((60, y + 20, 60 + (i * 37) % 900, y + 20), fill="black", width=2)
    return im.filter(ImageFilter.GaussianBlur(12)) if blur else im


def pdf_bytes(images) -> bytes:
    buf = io.BytesIO()
    images[0].save(buf, "PDF", save_all=True, append_images=images[1:], resolution=150)
    return buf.getvalue()


def png_bytes(im: Image.Image) -> bytes:
    buf = io.BytesIO()
    im.save(buf, "PNG")
    return buf.getvalue()


def q(number, stem, **kw):
    base = {
        "printed_number": number, "subject": "Physics", "question_type": "mcq_single", "stem": stem,
        "options": dict(OPTS), "has_diagram": False, "bbox": [0.05, 0.1, 0.95, 0.3], "diagram_bbox": None,
        "continues_from_previous_page": False, "continues_on_next_page": False, "printed_difficulty": None,
        "subtopic": "Friction", "confidence": 0.95, "unclear": [],
    }
    base.update(kw)
    return base


PAPER_PAGES = {
    1: {"page_kind": "questions", "section_header": "Physics", "questions": [
        q("1", "Find the friction force.", printed_difficulty="easy"),
        q("2", "Which options are right?"),
        q("3", "A block slides down", options={"A": "1 N", "B": "2 N", "C": None, "D": None},
          continues_on_next_page=True),
    ]},
    2: {"page_kind": "questions", "section_header": None, "questions": [
        q(None, "an incline. Find its acceleration.", options={"A": None, "B": None, "C": "3 N", "D": "4 N"},
          continues_from_previous_page=True),
        q("4", "Find the acceleration in m/s^2.", question_type="numerical", options=None, subtopic="Rolling"),
    ]},
}


def key_page(first="B"):
    def e(n, answers=(), **kw):
        base = {"printed_number": n, "subject": None, "answers": list(answers), "range_low": None,
                "range_high": None, "marker": None, "printed_difficulty": None, "confidence": 0.98}
        base.update(kw)
        return base

    return {"page_kind": "answer_key", "entries": [
        e("1", [first]), e("2", ["A", "C"]), e("3", ["C"], marker="bonus"), e("4", [], range_low=2.5, range_high=2.6),
    ]}


def make_fake(key=None) -> FakeClaude:
    key = key or key_page()

    def responder(output_model, content, n):
        text = "\n".join(b["text"] for b in content if b.get("type") == "text")
        page_no = int(text.split()[1])
        if output_model is AnswerKeyPageOutput:
            return key
        assert output_model is QuestionPageOutput
        return PAPER_PAGES[page_no]

    return FakeClaude(responder)


@pytest.fixture
def api(client, engine):
    """The shared API client, with a fake Claude and background extraction on the test database."""
    fake = {"claude": make_fake()}
    fastapi_app.dependency_overrides[get_claude] = lambda: fake["claude"]
    fastapi_app.dependency_overrides[get_session_factory] = lambda: sessionmaker(
        bind=engine, autoflush=False, expire_on_commit=False)
    client.fake = fake
    return client


def _upload(api, iid, kind, name, data, ctype="application/pdf"):
    r = api.post(f"/api/paper-imports/{iid}/documents", data={"kind": kind}, files=[("files", (name, data, ctype))])
    assert r.status_code == 201, r.text
    return r.json()


def _new_import(api, aid="MOCK_09"):
    r = api.post("/api/paper-imports", json={"assessment_id": aid, "title": "Mock 9", "blueprint": BLUEPRINT})
    assert r.status_code == 201, r.text
    return r.json()["id"]


def _extract(api, iid, **body):
    r = api.post(f"/api/paper-imports/{iid}/extract", json=body)
    assert r.status_code == 202, r.text
    return api.get(f"/api/paper-imports/{iid}").json()


def _drafts(api, iid):
    return {d["question_id"]: d for d in api.get(f"/api/paper-imports/{iid}/questions").json()}


def _review_and_publish(api, iid):
    for qid in ("Q02", "Q03", "Q04"):
        r = api.patch(f"/api/paper-imports/{iid}/questions/{qid}", json={"changes": {"difficulty": "medium"}})
        assert r.status_code == 200, r.text
    for qid in ("Q01", "Q02", "Q03", "Q04"):
        r = api.patch(f"/api/paper-imports/{iid}/questions/{qid}", json={"approve": True, "reviewer": "T1"})
        assert r.status_code == 200, r.text
    assert api.post(f"/api/paper-imports/{iid}/approve-key", json={"reviewer": "T1"}).status_code == 200
    r = api.post(f"/api/paper-imports/{iid}/publish", json={"reviewer": "T1"})
    assert r.status_code == 200, r.text
    return r.json()


def _imported(api):
    iid = _new_import(api)
    _upload(api, iid, "question_paper", "paper.pdf", pdf_bytes([page_image(1), page_image(2)]))
    _upload(api, iid, "answer_key", "key.png", png_bytes(page_image(3)), "image/png")
    return iid


# ------------------------------------------------------------------------------------- pages


def test_render_pdf_pages_and_quality_gate():
    ctype, pages = paper_pages.render(pdf_bytes([page_image(1), page_image(2)]), keep_colour=True, max_pages=10)
    assert ctype == "application/pdf" and [p.page_no for p in pages] == [1, 2]
    assert all(p.quality == "ok" for p in pages)
    _, blurred = paper_pages.render(png_bytes(page_image(0, blur=True)), keep_colour=False, max_pages=10)
    assert blurred[0].quality == "rejected" and "blurry" in blurred[0].notes[0]
    _, small = paper_pages.render(png_bytes(page_image(0, size=(600, 800))), keep_colour=True, max_pages=10)
    assert small[0].quality == "rejected"
    with pytest.raises(paper_pages.UnsupportedDocument):
        paper_pages.render(b"not a document", keep_colour=True, max_pages=10)
    with pytest.raises(paper_pages.UnsupportedDocument) as exc:
        paper_pages.render(pdf_bytes([page_image(1), page_image(2)]), keep_colour=True, max_pages=1)
    assert exc.value.status_code == 413


# --------------------------------------------------------------------------------- full flow


def test_import_review_publish_and_responses_upload(api):
    iid = _imported(api)
    again = _upload(api, iid, "answer_key", "key.png", png_bytes(page_image(3)), "image/png")
    assert again[0]["created"] is False  # same file: no duplicate document

    imp = _extract(api, iid)
    assert imp["status"] == "needs_review"
    assert len(api.fake["claude"].calls) == 3  # 2 paper pages + 1 key page
    drafts = _drafts(api, iid)
    assert list(drafts) == ["Q01", "Q02", "Q03", "Q04"]

    q3 = drafts["Q03"]["fields"]  # stitched across the page break
    assert "slides down" in q3["question_text"] and "acceleration" in q3["question_text"]
    assert q3["options"] == {k: "$" + v[0] + r"\,\text{N}$" for k, v in OPTS.items()}  # units normalised and len(drafts["Q03"]["field_meta"]["question_text"]["provenance"]) == 2
    assert q3["key_status"] == "bonus"

    q1 = drafts["Q01"]
    assert q1["fields"]["difficulty"] == "easy" and q1["field_meta"]["difficulty"]["source"] == "printed"
    assert q1["fields"]["chapter"] == "Mechanics" and q1["fields"]["correct_answer"] == "B"
    assert drafts["Q02"]["fields"]["key_status"] == "multiple_correct"
    assert drafts["Q02"]["fields"]["accepted_answers"] == ["C"]
    q4 = drafts["Q04"]["fields"]
    assert drafts["Q04"]["section_id"] == "PHY_B"
    assert q4["correct_answer"] == "2.55" and q4["numerical_tolerance"] == pytest.approx(0.05)
    # Difficulty is never invented: only Q01 had it printed.
    for qid in ("Q02", "Q03", "Q04"):
        assert drafts[qid]["fields"]["difficulty"] is None
        assert any(i["code"] == "missing_difficulty" and i["severity"] == "blocker" for i in drafts[qid]["issues"])

    key = api.get(f"/api/paper-imports/{iid}/key").json()
    assert [r["correct_answer"] for r in key] == ["B", "A", "C", "2.55"]

    r = api.post(f"/api/paper-imports/{iid}/publish", json={})
    assert r.status_code == 409 and "difficulty" in r.json()["detail"]
    r = api.patch(f"/api/paper-imports/{iid}/questions/Q02", json={"approve": True})
    assert r.status_code == 409  # still has a blocker

    pub = _review_and_publish(api, iid)
    assert pub["created"] is True and pub["questions"] == 4
    paper = api.get("/api/assessments/MOCK_09").json()
    assert [x["question_id"] for x in paper["questions"]] == ["Q01", "Q02", "Q03", "Q04"]
    assert paper["questions"][1]["difficulty"] == "medium"

    assert api.post("/api/students", json={"student_id": "S900"}).status_code == 201
    csv_text = "question_id,answer,time_spent_seconds\nQ01,B,60\nQ02,C,90\nQ03,D,30\nQ04,2.58,120\n"
    r = api.post("/api/assessments/MOCK_09/responses/csv",
                 data={"student_id": "S900", "taken_at": "2026-12-01T09:00:00+05:30"},
                 files={"file": ("r.csv", csv_text, "text/csv")})
    assert r.status_code == 201, r.text
    body = r.json()
    # B is the key; C is an accepted answer; Q03 is a bonus; 2.58 is inside 2.5-2.6.
    assert body["questions"] == 4 and body["attempted"] == 4 and body["correct"] == 4


def test_responses_json_marks_missing_questions_not_visited(api):
    iid = _imported(api)
    _extract(api, iid)
    _review_and_publish(api, iid)
    api.post("/api/students", json={"student_id": "S901"})
    r = api.post("/api/assessments/MOCK_09/responses", json={
        "student_id": "S901", "taken_at": "2026-12-01T09:00:00Z",
        "responses": [{"question_id": "Q01", "answer": "A", "time_spent_seconds": 50},
                      {"question_id": "Q02", "answer": None, "time_spent_seconds": 40}],
    })
    assert r.status_code == 201, r.text
    assert r.json()["attempted"] == 1 and r.json()["correct"] == 0
    detail = api.get("/api/students/S901/sittings/MOCK_09").json()
    statuses = {i["question"]["question_id"]: i["attempt"]["status"] for i in detail["items"]}
    assert statuses == {"Q01": "answered", "Q02": "not_answered", "Q03": "not_visited", "Q04": "not_visited"}
    bad = api.post("/api/assessments/MOCK_09/responses", json={
        "student_id": "S901", "taken_at": "2026-12-01T09:00:00Z", "responses": [{"question_id": "Q99", "answer": "A"}]})
    assert bad.status_code == 409


def test_teacher_edits_survive_re_extraction(api):
    iid = _imported(api)
    _extract(api, iid)
    r = api.patch(f"/api/paper-imports/{iid}/questions/Q01",
                  json={"changes": {"question_text": "Corrected stem", "subtopic": "Rolling"}})
    assert r.status_code == 200 and r.json()["fields"]["topic"] == "Rotational Motion"
    _extract(api, iid, force=True)
    d = _drafts(api, iid)["Q01"]
    assert d["fields"]["question_text"] == "Corrected stem" and d["fields"]["subtopic"] == "Rolling"
    assert d["field_meta"]["question_text"]["source"] == "teacher"


def test_key_correction_after_sittings_requires_confirmation_and_regrades(api):
    iid = _imported(api)
    _extract(api, iid)
    _review_and_publish(api, iid)
    api.post("/api/students", json={"student_id": "S902"})
    r = api.post("/api/assessments/MOCK_09/responses", json={
        "student_id": "S902", "taken_at": "2026-12-01T09:00:00Z",
        "responses": [{"question_id": "Q01", "answer": "C", "time_spent_seconds": 50}]})
    assert r.json()["correct"] == 0

    # Revised key: Q01 is C. Replace the key document and re-extract only the key.
    imp = api.get(f"/api/paper-imports/{iid}").json()
    old_key = next(d for d in imp["documents"] if d["kind"] == "answer_key")
    assert api.delete(f"/api/paper-imports/{iid}/documents/{old_key['id']}").status_code == 204
    api.fake["claude"] = make_fake(key_page(first="C"))
    _upload(api, iid, "answer_key", "key_v2.png", png_bytes(page_image(4)), "image/png")
    _extract(api, iid, kinds=["answer_key"])
    assert _drafts(api, iid)["Q01"]["fields"]["correct_answer"] == "C"
    imp = api.get(f"/api/paper-imports/{iid}").json()
    assert imp["key_approved"] is False  # the key changed, so it must be approved again
    assert api.post(f"/api/paper-imports/{iid}/approve-key", json={}).status_code == 200

    r = api.post(f"/api/paper-imports/{iid}/publish", json={})
    assert r.status_code == 409 and "confirm_regrade" in r.json()["detail"]
    r = api.post(f"/api/paper-imports/{iid}/publish", json={"confirm_regrade": True})
    assert r.status_code == 200, r.text
    assert r.json()["changed_questions"] == ["Q01"] and len(r.json()["regraded_sittings"]) == 1
    detail = api.get("/api/students/S902/sittings/MOCK_09").json()
    assert detail["correct"] == 1


def test_rejected_pages_are_never_sent_and_no_ai_leaves_pages_waiting(api):
    iid = _new_import(api)
    _upload(api, iid, "question_paper", "blurry.png", png_bytes(page_image(0, blur=True)), "image/png")
    imp = api.get(f"/api/paper-imports/{iid}").json()
    assert imp["documents"][0]["pages"][0]["quality"] == "rejected"
    _extract(api, iid)
    assert api.fake["claude"].calls == []

    api.fake["claude"] = None
    _upload(api, iid, "question_paper", "ok.pdf", pdf_bytes([page_image(1)]))
    imp = _extract(api, iid)
    assert imp["status"] == "needs_review"
    assert not any(p["extracted"] for d in imp["documents"] for p in d["pages"])


def test_grading_honours_key_status(db):
    question = m.Question(question_type=m.Question.question_type.type.enum_class("mcq_single"),
                          correct_answer="B", numerical_tolerance=0.0)
    meta = m.QuestionMeta(key_status=m.KeyStatus.DROPPED, accepted_answers=[])
    assert grading.grade(question, "B", None) is True
    assert grading.grade(question, "A", None) is False
    assert grading.grade(question, None, None) is None
    assert grading.grade(question, "A", meta) is None
    meta.key_status = m.KeyStatus.MULTIPLE_CORRECT
    meta.accepted_answers = ["A"]
    assert grading.grade(question, "A", meta) is True
