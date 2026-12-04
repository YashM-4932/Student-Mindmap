"""Paper reading that holds up on a small-budget provider (Groq), numbering that follows the
printed paper, visible page failures, and no database lock while pages are read."""

from __future__ import annotations

import json

import httpx
import pytest
from sqlalchemy.orm import sessionmaker

from app import models as m
from app.ai.claude import ClaudeUnavailable
from app.ai.openai_compat import OpenAICompatibleLLM, parse_json
from app.services import paper_extraction
from app.services.paper_extraction import AnswerKeyPageOutput, QuestionPageOutput, salvage
from tests.fakes import FakeClaude
from tests.test_paper_import import _upload, api, page_image, pdf_bytes, png_bytes  # noqa: F401  (fixture)


def mcq(n, stem, section=None, subject=None, **kw):
    out = {"printed_number": str(n), "stem": stem, "question_type": "mcq_single",
           "options": {"A": "1", "B": "2", "C": "3", "D": "4"}, "subtopic": "Friction", "confidence": 0.95}
    if section:
        out["section"] = section
    if subject:
        out["subject"] = subject
    out.update(kw)
    return out


# A small "PCM practice" paper: sections are printed as PHY_B / CHEM_A / CHEM_B, numbering
# restarts at 1 in each, and CHEM_A runs over a page break (page 2 has no heading).
PCM_PAGES = {
    1: {"page_kind": "questions", "questions": [
        mcq(1, "Speed after 5 s?", "PHY_B", "Physics"), mcq(2, "Force on 2 kg?", "PHY_B", "Physics"),
        mcq(1, "Moles in 18 g water?", "CHEM_A", "Chemistry"), mcq(2, "Atomic number equals?", "CHEM_A", "Chemistry")]},
    2: {"page_kind": "questions", "questions": [
        mcq(3, "Shape of an orbital?"), mcq(1, "A nucleophile?", "CHEM_B", "Chemistry"),
        mcq(2, "HBr and propene?", "CHEM_B", "Chemistry")]},
}
PCM_KEY = {"page_kind": "answer_key", "entries": [
    {"printed_number": "1", "section": "PHY_B", "answers": ["B"]},
    {"printed_number": "2", "section": "PHY_B", "answers": ["B"]},
    {"printed_number": "1", "section": "CHEM_A", "answers": ["B"]},
    {"printed_number": "2", "section": "CHEM_A", "answers": ["B"]},
    {"printed_number": "3", "section": "CHEM_A", "answers": ["B"]},
    {"printed_number": "1", "section": "CHEM_B", "answers": ["C"]},
    {"printed_number": "2", "section": "CHEM_B", "answers": ["A"]},
]}


def page_no(content) -> int:
    text = "\n".join(b["text"] for b in content if b.get("type") == "text")
    return int(text.split()[1])


def pcm_fake(pages=PCM_PAGES, key=PCM_KEY):
    def responder(output_model, content, n):
        return key if output_model is AnswerKeyPageOutput else pages[page_no(content)]
    return FakeClaude(responder)


def new_import(api, blueprint_id="FROM_PAPER", aid="PCM_7"):
    r = api.post("/api/paper-imports", json={"assessment_id": aid, "blueprint_id": blueprint_id})
    assert r.status_code == 201, r.text
    return r.json()["id"]


def upload_pcm(api, iid):
    _upload(api, iid, "question_paper", "paper.pdf", pdf_bytes([page_image(1), page_image(2)]))
    _upload(api, iid, "answer_key", "key.png", png_bytes(page_image(3)), "image/png")


def read(api, iid, **body):
    r = api.post(f"/api/paper-imports/{iid}/extract", json=body)
    assert r.status_code == 202, r.text
    return api.get(f"/api/paper-imports/{iid}").json()


def drafts(api, iid):
    return api.get(f"/api/paper-imports/{iid}/questions").json()


# ------------------------------------------------------------------------------ numbering


def test_paper_with_its_own_sections_keeps_printed_numbers_and_key(api):
    api.fake["claude"] = pcm_fake()
    iid = new_import(api)
    upload_pcm(api, iid)
    imp = read(api, iid)
    assert imp["blueprint_mode"] == "from_paper"
    assert [(s["section_id"], s["num_questions"]) for s in imp["blueprint"]["sections"]] == \
        [("PHY_B", 2), ("CHEM_A", 3), ("CHEM_B", 2)]
    assert [(g["label"], g["questions"]) for g in imp["layout"]] == [("PHY_B", 2), ("CHEM_A", 3), ("CHEM_B", 2)]
    ds = drafts(api, iid)
    got = [(d["question_id"], d["section_id"], d["printed_number"], d["fields"]["correct_answer"]) for d in ds]
    assert got == [("Q01", "PHY_B", "1", "B"), ("Q02", "PHY_B", "2", "B"),
                   ("Q03", "CHEM_A", "1", "B"), ("Q04", "CHEM_A", "2", "B"), ("Q05", "CHEM_A", "3", "B"),
                   ("Q06", "CHEM_B", "1", "C"), ("Q07", "CHEM_B", "2", "A")]
    assert all(d["fields"]["subject"] == ("Physics" if d["section_id"] == "PHY_B" else "Chemistry") for d in ds)
    assert not [i for i in imp["issues"] if i["code"] in ("key_unmatched", "key_duplicate", "extra_question")]


def test_fixed_blueprint_uses_printed_headings_then_switches_to_the_papers_sections(api):
    api.fake["claude"] = pcm_fake()
    iid = new_import(api, "JEE_MAIN_2025")
    upload_pcm(api, iid)
    imp = read(api, iid)
    by_num = {(d["section_id"], d["printed_number"]): d["question_id"] for d in drafts(api, iid)}
    # PHY_B 1-2 → JEE slots 21-22, CHEM_A 1-3 → 26-28, CHEM_B 1-2 → 46-47: by heading and printed number.
    assert by_num == {("PHY_B", "1"): "Q21", ("PHY_B", "2"): "Q22", ("CHEM_A", "1"): "Q26",
                      ("CHEM_A", "2"): "Q27", ("CHEM_A", "3"): "Q28", ("CHEM_B", "1"): "Q46", ("CHEM_B", "2"): "Q47"}
    assert any(i["code"] == "blueprint_mismatch" for i in imp["issues"])

    # A teacher edit follows its printed question through the switch.
    r = api.patch(f"/api/paper-imports/{iid}/questions/Q27", json={"changes": {"question_text": "Edited"}})
    assert r.status_code == 200, r.text
    r = api.put(f"/api/paper-imports/{iid}/blueprint", json={"blueprint_id": "FROM_PAPER"})
    assert r.status_code == 200, r.text
    assert not any(i["code"] == "blueprint_mismatch" for i in r.json()["issues"])
    ds = {d["question_id"]: d for d in drafts(api, iid)}
    assert sorted(ds) == [f"Q{i:02d}" for i in range(1, 8)]
    assert ds["Q04"]["fields"]["question_text"] == "Edited" and ds["Q04"]["printed_number"] == "2"


def test_continuous_numbering_without_headings(api):
    pages = {1: {"questions": [mcq(1, "p1", subject="Physics"), mcq(2, "p2", subject="Physics"),
                               mcq(3, "c1", subject="Chemistry")]},
             2: {"questions": [mcq(4, "c2", subject="Chemistry"), mcq(5, "m1", subject="Mathematics")]}}
    key = {"entries": [{"printed_number": str(i), "answers": [a]} for i, a in enumerate("ABCDA", start=1)]}
    api.fake["claude"] = pcm_fake(pages, key)
    iid = new_import(api)
    upload_pcm(api, iid)
    imp = read(api, iid)
    assert [(s["subject"], s["num_questions"]) for s in imp["blueprint"]["sections"]] == \
        [("Physics", 2), ("Chemistry", 2), ("Mathematics", 1)]
    got = [(d["question_id"], d["printed_number"], d["fields"]["correct_answer"]) for d in drafts(api, iid)]
    assert got == [("Q01", "1", "A"), ("Q02", "2", "B"), ("Q03", "3", "C"), ("Q04", "4", "D"), ("Q05", "5", "A")]


def test_a_missing_printed_number_is_reported_not_shifted(api):
    pages = {1: {"questions": [mcq(1, "a", "CHEM_A", "Chemistry"), mcq(2, "b", "CHEM_A", "Chemistry")]},
             2: {"questions": [mcq(4, "d"), mcq(5, "e")]}}
    api.fake["claude"] = pcm_fake(pages, {"entries": []})
    iid = new_import(api)
    upload_pcm(api, iid)
    imp = read(api, iid)
    nums = {d["question_id"]: d["printed_number"] for d in drafts(api, iid)}
    assert nums == {"Q01": "1", "Q02": "2", "Q04": "4", "Q05": "5"}  # no question renumbered into Q03
    assert any(i["code"] == "missing_numbers" and "3" in i["message"] for i in imp["issues"])


# -------------------------------------------------------------- reading in parts / failures


def test_cut_off_replies_keep_complete_questions_and_continue(api):
    full = [mcq(i, f"Question {i} text") for i in range(1, 7)]
    calls = []

    def responder(output_model, content, n):
        text = "\n".join(b["text"] for b in content if b.get("type") == "text")
        calls.append(text)
        if output_model is AnswerKeyPageOutput:
            return {"entries": []}
        if "already listed" not in text:
            body = json.dumps({"page_kind": "questions", "questions": full[:3]})
            return ClaudeUnavailable("output truncated at max_tokens", status="truncated", partial=body[:-40])
        return {"questions": full[2:], "more": False}  # repeats question 3: dropped as a duplicate

    api.fake["claude"] = FakeClaude(responder)
    iid = new_import(api)
    _upload(api, iid, "question_paper", "paper.pdf", pdf_bytes([page_image(1)]))
    imp = read(api, iid)
    assert [d["printed_number"] for d in drafts(api, iid)] == ["1", "2", "3", "4", "5", "6"]
    assert len(calls) == 2 and "number '2'" in calls[1]
    assert imp["reading"]["read"] == 1 and not imp["reading"]["failed"]


def test_failed_pages_are_visible_block_publishing_and_can_be_retried(api):
    def broken(output_model, content, n):
        if output_model is AnswerKeyPageOutput:
            return PCM_KEY
        if page_no(content) == 2:
            return ClaudeUnavailable("groq 500: upstream error")
        return PCM_PAGES[1]

    api.fake["claude"] = FakeClaude(broken)
    iid = new_import(api)
    upload_pcm(api, iid)
    imp = read(api, iid)
    assert imp["pages_failed"] == 1 and imp["reading"]["pages"] == 3
    assert [p["page_no"] for p in imp["reading"]["failed"]] == [2]
    assert "upstream error" in imp["reading"]["failed"][0]["error"]
    assert any(i["code"] == "page_failed" and i["severity"] == "blocker" for i in imp["issues"])
    assert any("question paper page 2" in b for b in imp["blockers"])

    api.fake["claude"] = pcm_fake()
    imp = read(api, iid, failed_only=True)
    assert len(api.fake["claude"].calls) == 1  # only the failed page was sent again
    assert imp["pages_failed"] == 0 and len(drafts(api, iid)) == 7


def test_salvage_reads_complete_objects_from_a_cut_off_reply():
    text = '{"page_kind":"questions","questions":[{"printed_number":"1","stem":"a {b} \\"c\\""},' \
           '{"printed_number":"2","stem":"x"},{"printed_number":"3","stem":"unfinish'
    got = salvage(text, is_key=False)
    assert [q.printed_number for q in got] == ["1", "2"] and got[0].stem == 'a {b} "c"'
    assert salvage(None, False) == [] and salvage('{"entries":[{"printed_number":"4","answers":["C"]}', True)[0].answers == ["C"]


def test_batch_size_follows_the_providers_output_cap():
    class Capped:
        output_cap = 950

    assert paper_extraction.batch_size(Capped(), is_key=False) == 4
    assert paper_extraction.batch_size(FakeClaude(), is_key=False) == 15


# ---------------------------------------------------------------------- database lock


def test_other_writes_succeed_while_a_page_is_being_read(api, engine):
    Session = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    wrote = []

    def responder(output_model, content, n):
        with Session() as other:  # another request saving while the AI works on a page
            other.add(m.Student(id=f"S7{n:02d}"))
            other.commit()
            wrote.append(n)
        return {"entries": []} if output_model is AnswerKeyPageOutput else PCM_PAGES[page_no(content)]

    api.fake["claude"] = FakeClaude(responder)
    iid = new_import(api)
    upload_pcm(api, iid)
    read(api, iid)
    assert wrote == [1, 2, 3]


# ------------------------------------------------------------------------ Groq client


def make_llm(handler):
    client = httpx.Client(base_url="https://api.test/v1", transport=httpx.MockTransport(handler))
    return OpenAICompatibleLLM(api_key="k", model="qwen/test", base_url="https://api.test/v1", client=client,
                               sleep=lambda s: None)


def test_latex_backslashes_are_repaired():
    assert parse_json(r'{"stem": "$2\,\text{m/s}^{2}$ and \alpha"}')["stem"] == r"$2\,\text{m/s}^{2}$ and \alpha"
    assert parse_json('{"stem": "$\\frac{1}{2}$ \\nu"}')["stem"] == r"$\frac{1}{2}$ \nu"


def test_json_check_failure_is_retried_without_json_mode_and_page_calls_ask_for_more_tokens():
    bodies = []

    def handler(req):
        body = json.loads(req.content)
        bodies.append(body)
        if "response_format" in body:
            return httpx.Response(400, json={"error": {"code": "json_validate_failed", "failed_generation": "{"}})
        return httpx.Response(200, json={"choices": [{"message": {"content": '{"questions":[{"stem":"$\\,x$"}]}'},
                                                       "finish_reason": "stop"}], "usage": {}})

    out = make_llm(handler).structured(system="s", content=[{"type": "text", "text": "x"}],
                                       output_model=QuestionPageOutput, max_tokens=6000)
    assert out.output.questions[0].stem == r"$\,x$"
    assert len(bodies) == 2 and bodies[0]["max_tokens"] == 6000


def test_truncated_reply_carries_the_partial_text():
    def handler(req):
        return httpx.Response(200, json={"choices": [{"message": {"content": '{"questions":[{"stem":"a"},{"st'},
                                                       "finish_reason": "length"}], "usage": {}})

    with pytest.raises(ClaudeUnavailable) as exc:
        make_llm(handler).structured(system="s", content=[{"type": "text", "text": "x"}], output_model=QuestionPageOutput)
    assert exc.value.status == "truncated" and [q.stem for q in salvage(exc.value.partial, False)] == ["a"]


def test_empty_file_is_reported_as_empty():
    import pytest as _pt
    from app.services.paper_pages import UnsupportedDocument, detect_type
    with _pt.raises(UnsupportedDocument) as e:
        detect_type(b"")
    assert e.value.status_code == 422 and "empty" in e.value.detail


def test_key_section_over_a_page_break_with_the_wrong_heading_still_matches(api):
    """Live Groq read of the PCM key: CHEM_A 13-20 sat at the top of key page 2 under no heading
    and came back labelled with the next heading. Numbering restarts decide the sections."""
    key = {"entries": [
        {"printed_number": "1", "section": "PHY_B (2 questions)", "answers": ["B"]},
        {"printed_number": "2", "section": "PHY_B (2 questions)", "answers": ["B"]},
        {"printed_number": "1", "section": "CHEM_A (3 questions)", "answers": ["B"]},
        {"printed_number": "2", "section": "CHEM_A", "answers": ["B"]},
        {"printed_number": "3", "section": "CHEM_B", "answers": ["D"]},  # wrong heading
        {"printed_number": "1", "section": "CHEM_B", "answers": ["C"]},
        {"printed_number": "2", "section": "CHEM_B", "answers": ["A"]},
    ]}
    pages = {1: {**PCM_PAGES[1], "questions": [{**q, "section": f"{q['section']} (2 questions)"} if q.get("section") == "PHY_B" else q
                                               for q in PCM_PAGES[1]["questions"]]}, 2: PCM_PAGES[2]}
    api.fake["claude"] = pcm_fake(pages, key)
    iid = new_import(api)
    upload_pcm(api, iid)
    imp = read(api, iid)
    assert [s["section_id"] for s in imp["blueprint"]["sections"]] == ["PHY_B", "CHEM_A", "CHEM_B"]
    got = [(d["section_id"], d["printed_number"], d["fields"]["correct_answer"]) for d in drafts(api, iid)]
    assert got == [("PHY_B", "1", "B"), ("PHY_B", "2", "B"), ("CHEM_A", "1", "B"), ("CHEM_A", "2", "B"),
                   ("CHEM_A", "3", "D"), ("CHEM_B", "1", "C"), ("CHEM_B", "2", "A")]
    assert not [i for i in imp["issues"] if i["code"] in ("key_unmatched", "key_duplicate")]


def test_section_labels_lose_their_printed_counts():
    from app.services.paper_import import clean_label
    assert [clean_label(x) for x in ["PHY_B (5 questions)", "Section A - 20 Questions", "MATH_A: 20 Qs",
                                     "Part II (Numerical, 5 questions)", "Section 2", None]] == \
        ["PHY_B", "Section A", "MATH_A", "Part II", "Section 2", None]


def test_a_spent_daily_quota_marks_the_pages_it_did_not_reach(api):
    from app.ai.claude import ClaudeUnavailable
    api.fake["claude"] = FakeClaude(lambda *_: ClaudeUnavailable(
        "groq 429 (daily quota spent): try again in about 8m", fatal=True))
    iid = new_import(api)
    upload_pcm(api, iid)
    imp = read(api, iid)
    rows = imp["reading"]["failed"]
    assert len(rows) == 3, rows  # both question pages and the key page, none hidden as "not read"
    assert any("not read yet" in r["error"] for r in rows) and all("daily quota" in r["error"] for r in rows)
    assert not imp["reading"]["unread"]


def test_mcq_key_letter_with_the_options_value_is_not_a_bad_answer():
    from app.services.paper_import import _key_fields
    fields, issues = _key_fields({"printed_number": "1", "answers": ["C", "5"]}, "mcq_single")
    assert fields["correct_answer"] == "C" and not [i for i in issues if i["code"] == "bad_answer"]


def test_key_uploaded_after_reading_is_flagged_then_read_and_matched(api):
    """The user's paper 13: the key was uploaded after the questions were read, so every answer
    showed "missing" with no reason. Layout 5 + 12 with numbering restarting per section."""
    pages = {1: {"questions": [mcq(i, f"phy {i}", "PHY_B", "Physics") for i in range(1, 6)]},
             2: {"questions": [mcq(i, f"chem {i}", "CHEM_A", "Chemistry") for i in range(1, 13)]}}
    key = {"entries": [{"printed_number": str(i), "section": "PHY_B", "answers": ["B"]} for i in range(1, 6)]
           + [{"printed_number": str(i), "section": "CHEM_A", "answers": ["C"]} for i in range(1, 13)]}
    api.fake["claude"] = pcm_fake(pages, key)
    iid = new_import(api)
    _upload(api, iid, "question_paper", "paper.pdf", pdf_bytes([page_image(1), page_image(2)]))
    read(api, iid)
    _upload(api, iid, "answer_key", "key.png", png_bytes(page_image(3)), "image/png")
    imp = api.get(f"/api/paper-imports/{iid}").json()
    assert any(i["code"] == "page_unread" and "answer key page 1" in i["message"] for i in imp["issues"])
    assert [r["kind"] for r in imp["reading"]["unread"]] == ["answer_key"]

    imp = read(api, iid)  # reads only the new key page
    rows = api.get(f"/api/paper-imports/{iid}/key").json()
    assert [(r["printed_number"], r["correct_answer"]) for r in rows] == \
        [(str(i), "B") for i in range(1, 6)] + [(str(i), "C") for i in range(1, 13)]
    assert all(r["source"] == "extracted" for r in rows)
    assert not [i for i in imp["issues"] if i["code"] in ("page_unread", "key_none_matched", "key_duplicate")]

    r = api.post(f"/api/paper-imports/{iid}/rematch")  # no AI call
    assert r.status_code == 200 and len(api.fake["claude"].calls) == 3


def test_a_key_that_matches_nothing_says_why(api):
    key = {"entries": [{"printed_number": str(i), "answers": ["A"]} for i in range(61, 68)]}
    api.fake["claude"] = pcm_fake(PCM_PAGES, key)
    iid = new_import(api)
    upload_pcm(api, iid)
    imp = read(api, iid)
    msg = next(i["message"] for i in imp["issues"] if i["code"] == "key_none_matched")
    assert "7 entries" in msg and "61-67" in msg and "PHY_B 1-2" in msg


def test_printed_marking_is_used_and_a_teacher_can_change_it(api):
    """QA BUG-02: "Each question carries 1 mark. No negative marking" was scored +4 / -1."""
    pages = {1: {**PCM_PAGES[1], "marking": {"correct": 1, "incorrect": 0}}, 2: PCM_PAGES[2]}
    api.fake["claude"] = pcm_fake(pages)
    iid = new_import(api)
    upload_pcm(api, iid)
    imp = read(api, iid)
    assert imp["printed_marking"] == {"correct": 1.0, "incorrect": 0.0, "unattempted": 0.0}
    assert str(imp["printed_marking"]["incorrect"]) == "0.0"  # not -0.0, which a form shows as "-0"
    assert {(s["marking"]["correct"], s["marking"]["incorrect"]) for s in imp["blueprint"]["sections"]} == {(1, 0)}
    assert any(i["code"] == "marking_printed" for i in imp["issues"])

    r = api.put(f"/api/paper-imports/{iid}/marking", json={"correct": 4, "incorrect": -1})
    assert r.status_code == 200, r.text
    assert {(s["marking"]["correct"], s["marking"]["incorrect"]) for s in r.json()["blueprint"]["sections"]} == {(4, -1)}
    assert api.put(f"/api/paper-imports/{iid}/marking", json={"correct": 1, "incorrect": 2}).status_code == 422
    r = api.delete(f"/api/paper-imports/{iid}/marking")
    assert {s["marking"]["correct"] for s in r.json()["blueprint"]["sections"]} == {1}


def test_no_printed_marking_says_which_marking_is_used(api):
    api.fake["claude"] = pcm_fake()
    iid = new_import(api)
    upload_pcm(api, iid)
    imp = read(api, iid)
    note = next(i for i in imp["issues"] if i["code"] == "marking_default")
    assert note["severity"] != "blocker" and "+4 correct, -1 wrong" in note["message"]


def test_hard_to_read_warning_goes_once_the_teacher_retypes_the_field(api):
    """Re-test: "stem was hard to read" stayed after the teacher typed the text in, so approve-clean skipped it."""
    page = {**PCM_PAGES[1], "questions": [dict(q) for q in PCM_PAGES[1]["questions"]]}
    page["questions"][0]["unclear"] = ["stem", "options.D"]
    api.fake["claude"] = pcm_fake({1: page, 2: PCM_PAGES[2]})
    iid = new_import(api)
    upload_pcm(api, iid)
    read(api, iid)
    q = api.get(f"/api/paper-imports/{iid}/questions").json()[0]
    msgs = [i["message"] for i in q["issues"] if i["code"] == "unclear"]
    assert any(m.startswith("question text was hard to read") for m in msgs), msgs
    assert any(m.startswith("options D was hard to read") for m in msgs), msgs
    r = api.patch(f"/api/paper-imports/{iid}/questions/{q['question_id']}",
                  json={"changes": {"question_text": "Speed after 5 s from rest at 2 m/s^2?"}})
    left = [i["message"] for i in r.json()["issues"] if i["code"] == "unclear"]
    assert left and all(m.startswith("options D") for m in left), left
