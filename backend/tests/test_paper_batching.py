"""Several paper pages per AI call (Gemini): grouping, fallback to single pages, and providers
that stay at one page per call. Fakes only: no network."""

from __future__ import annotations

import json
import re

from app.ai.claude import ClaudeUnavailable, build_llm
from app.ai.openai_compat import OpenAICompatibleLLM
from app.core.config import Settings
from app.services.paper_extraction import (AnswerKeyBatchOutput, AnswerKeyPageOutput, QuestionBatchOutput,
                                           QuestionPageOutput)
from tests.fakes import FakeClaude
from tests.test_paper_import import _upload, api, page_image, pdf_bytes  # noqa: F401  (fixture)
from tests.test_paper_reading import drafts, mcq, new_import, read

N_PAGES = 6
# Two questions per page, numbered 1..12 under one printed section; the key lists 4 per page.
PAGES = {n: {"page_kind": "questions", "questions": [
    mcq(2 * n - 1, f"Question {2 * n - 1} text", "PHY_A" if n == 1 else None, "Physics"),
    mcq(2 * n, f"Question {2 * n} text", None, "Physics")]} for n in range(1, N_PAGES + 1)}
KEY = {n: {"page_kind": "answer_key", "entries": [
    {"printed_number": str(i), "section": "PHY_A", "answers": ["B"]} for i in range(4 * n - 3, 4 * n + 1)]}
    for n in range(1, 4)}
LABEL = re.compile(r"^Page (\d+) of \d+")


def labels(content) -> list:
    return [int(LABEL.match(b["text"]).group(1)) for b in content if b.get("type") == "text" and LABEL.match(b["text"])]


def images(content) -> int:
    return sum(1 for b in content if b.get("type") == "image")


class BatchFake(FakeClaude):
    """Answers batched and single-page calls from PAGES / KEY. ``tweak(kind, pages, reply, n)`` may
    change a batched reply (or return a ClaudeUnavailable)."""

    def __init__(self, pages_per_call=3, tweak=None):
        self.pages_per_call = pages_per_call
        self.tweak = tweak or (lambda kind, pages, reply, n: reply)
        super().__init__(self.respond)

    def respond(self, output_model, content, n):
        nos = labels(content)
        if output_model in (QuestionBatchOutput, AnswerKeyBatchOutput):
            kind = "key" if output_model is AnswerKeyBatchOutput else "questions"
            src = KEY if kind == "key" else PAGES
            reply = {"pages": [{**src[p], "page_no": p} for p in nos]}
            return self.tweak(kind, nos, reply, n)
        if output_model is AnswerKeyPageOutput:
            return KEY[nos[0]]
        assert output_model is QuestionPageOutput
        return PAGES[nos[0]]


def upload(api, iid):
    _upload(api, iid, "question_paper", "paper.pdf", pdf_bytes([page_image(i) for i in range(1, N_PAGES + 1)]))
    _upload(api, iid, "answer_key", "key.pdf", pdf_bytes([page_image(10 + i) for i in range(1, 4)]))


def summary(fake):
    return [(c["output_model"].__name__, labels(c["content"]), images(c["content"])) for c in fake.calls]


def check_all_read(api, iid, imp):
    assert imp["pages_read"] == N_PAGES + 3 and imp["pages_failed"] == 0, imp
    ds = drafts(api, iid)
    assert [d["printed_number"] for d in ds] == [str(i) for i in range(1, 13)]
    assert all(d["fields"]["correct_answer"] == "B" for d in ds)


def test_six_pages_take_two_calls_and_three_key_pages_one(api):
    fake = BatchFake()
    api.fake["claude"] = fake
    iid = new_import(api, aid="BATCH_1")
    upload(api, iid)
    imp = read(api, iid)
    assert summary(fake) == [("QuestionBatchOutput", [1, 2, 3], 3), ("QuestionBatchOutput", [4, 5, 6], 3),
                             ("AnswerKeyBatchOutput", [1, 2, 3], 3)]
    check_all_read(api, iid, imp)
    # The subtopic list is sent once per call, not once per page.
    assert sum("Subtopics to choose from" in b.get("text", "") for b in fake.calls[0]["content"]) == 1


def test_a_page_missing_from_a_batch_is_read_on_its_own(api):
    def drop_page_2(kind, pages, reply, n):
        if kind == "questions" and 2 in pages:
            reply["pages"] = [p for p in reply["pages"] if p["page_no"] != 2]
        return reply

    fake = BatchFake(tweak=drop_page_2)
    api.fake["claude"] = fake
    iid = new_import(api, aid="BATCH_2")
    upload(api, iid)
    imp = read(api, iid)
    assert ("QuestionPageOutput", [2], 1) in summary(fake)
    assert len(fake.calls) == 4  # 2 batches + page 2 alone + 1 key batch
    check_all_read(api, iid, imp)


def test_a_cut_off_batch_keeps_complete_pages_and_reads_the_rest_singly(api):
    def cut(kind, pages, reply, n):
        if kind == "questions" and pages == [1, 2, 3]:
            text = json.dumps(reply)
            cut_at = text.index('"page_no": 2') + 5  # inside page 2's object
            return ClaudeUnavailable("output truncated at max_tokens", status="truncated", partial=text[:cut_at])
        return reply

    fake = BatchFake(tweak=cut)
    api.fake["claude"] = fake
    iid = new_import(api, aid="BATCH_3")
    upload(api, iid)
    imp = read(api, iid)
    singles = [s for s in summary(fake) if s[0] == "QuestionPageOutput"]
    assert [s[1] for s in singles] == [[2], [3]]  # page 1 came back whole before the cut
    check_all_read(api, iid, imp)


def test_a_page_stopped_at_the_limit_is_read_again_on_its_own(api):
    def more_on_5(kind, pages, reply, n):
        for p in reply["pages"]:
            if kind == "questions" and p["page_no"] == 5:
                p["more"] = True
        return reply

    fake = BatchFake(tweak=more_on_5)
    api.fake["claude"] = fake
    iid = new_import(api, aid="BATCH_4")
    upload(api, iid)
    imp = read(api, iid)
    assert [s[1] for s in summary(fake) if s[0] == "QuestionPageOutput"] == [[5]]
    check_all_read(api, iid, imp)


def test_daily_quota_during_a_batch_stops_and_marks_every_page(api):
    fake = BatchFake(tweak=lambda *a: ClaudeUnavailable(
        "gemini 429 (daily quota spent): Gemini daily quota used up; resets at midnight Pacific", fatal=True))
    api.fake["claude"] = fake
    iid = new_import(api, aid="BATCH_5")
    upload(api, iid)
    imp = read(api, iid)
    assert len(fake.calls) == 2  # one question batch (stops that document), one key batch
    rows = imp["reading"]["failed"]
    assert len(rows) == N_PAGES + 3 and all("daily quota" in r["error"] for r in rows)


def test_one_page_per_call_when_the_provider_does_not_batch(api):
    fake = BatchFake(pages_per_call=1)
    api.fake["claude"] = fake
    iid = new_import(api, aid="BATCH_6")
    upload(api, iid)
    imp = read(api, iid)
    assert len(fake.calls) == N_PAGES + 3
    assert all(images(c["content"]) == 1 for c in fake.calls)
    assert {c["output_model"].__name__ for c in fake.calls} == {"QuestionPageOutput", "AnswerKeyPageOutput"}
    check_all_read(api, iid, imp)


def test_only_gemini_batches():
    def s(**kw):
        return Settings(_env_file=None, claude_enabled=True, groq_api_key="g" * 24, gemini_api_key="m" * 24, **kw)

    gem, groq = build_llm(s(llm_provider="gemini")), build_llm(s(llm_provider="groq", gemini_pages_per_call=3))
    assert gem.pages_per_call == 3 and groq.pages_per_call == 1
    assert build_llm(s(llm_provider="gemini", gemini_pages_per_call=2)).pages_per_call == 2
    assert OpenAICompatibleLLM(api_key="k", model="m", base_url="http://x", provider="openai_compat",
                               pages_per_call=3).pages_per_call == 1
    gem.close()
    groq.close()
