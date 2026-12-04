"""Unreadable-glyph placeholders and unit normalisation in imported question text."""

from __future__ import annotations

import pytest

from app.services.paper_extraction import AnswerKeyPageOutput, QUESTION_SYSTEM, KEY_SYSTEM
from app.services.paper_text import UNREADABLE, has_bad_glyphs, normalize_units, scrub_placeholders
from tests.fakes import FakeClaude
from tests.test_paper_import import (  # noqa: F401  (api fixture)
    _drafts, _extract, _new_import, _upload, api, key_page, page_image, pdf_bytes, png_bytes, q,
)

# --------------------------------------------------------------------------------- placeholders


@pytest.mark.parametrize("text", [
    "A ■ acts", "A � acts", "A  acts", "A (cid:12) acts",
])
def test_has_bad_glyphs(text):
    assert has_bad_glyphs(text)


def test_has_bad_glyphs_clean_text():
    assert not has_bad_glyphs("A force of 10 N acts") and not has_bad_glyphs(None)


@pytest.mark.parametrize("text", [
    r"A $\blacksquare$ of 10 N", "A ■ of 10 N", "A �� of 10 N", r"A $\square$ of 10 N",
    "A (cid:7)(cid:8) of 10 N", "A [illegible] of 10 N",
])
def test_scrub_placeholders_marks_unreadable(text):
    out, found = scrub_placeholders(text)
    assert found and out == f"A {UNREADABLE} of 10 N"


def test_scrub_placeholder_inside_larger_span_and_clean_text():
    out, found = scrub_placeholders(r"$F = \blacksquare a$")
    assert found and UNREADABLE in out and "blacksquare" not in out
    assert scrub_placeholders("plain text") == ("plain text", False)
    assert scrub_placeholders(None) == (None, False)


# ------------------------------------------------------------------------------------------ units


@pytest.mark.parametrize("src", ["2 m/s²", "2 m/s^2", "2 m/s$^2$", "2 m/s$^{2}$"])
def test_acceleration_units_become_one_span(src):
    assert normalize_units(src) == r"$2\,\text{m}/\text{s}^{2}$"


@pytest.mark.parametrize("src, want", [
    ("10 N", r"$10\,\text{N}$"),
    ("$10$ N", r"$10\,\text{N}$"),
    ("5 kg", r"$5\,\text{kg}$"),
    ("3 x 10^8 m/s", r"$3 \times 10^{8}\,\text{m}/\text{s}$"),
    ("2 m s$^{-2}$", r"$2\,\text{m}\,\text{s}^{-2}$"),
    ("30°", r"$30^{\circ}$"),
    ("100 °C", r"$100\,{}^{\circ}\text{C}$"),
    ("4 Ω", r"$4\,\Omega$"),
    ("2 μF", r"$2\,\mu\text{F}$"),
])
def test_units(src, want):
    assert normalize_units(src) == want


def test_existing_latex_is_canonicalised_not_wrapped_again():
    assert normalize_units(r"$10 \mathrm{N}$") == r"$10\,\text{N}$"
    assert normalize_units(r"$x^2 + 1$") == r"$x^2 + 1$"


def test_labels_are_not_units():
    assert normalize_units("Option 2 A is correct") == "Option 2 A is correct"
    assert normalize_units("Statement 1 C") == "Statement 1 C"


def test_prompts_carry_the_new_rules():
    for system in (QUESTION_SYSTEM, KEY_SYSTEM):
        assert "[unreadable]" in system and r"\text{N}" in system and "m/s$^2$" in system


# ------------------------------------------------------------------------- replay through the API

BLUEPRINT_1 = {
    "exam_type": "JEE_MAIN", "duration_minutes": 60,
    "sections": [{"section_id": "PHY_A", "subject": "Physics", "question_type": "mcq_single", "num_questions": 1,
                  "max_attempts": None, "marking": {"correct": 4, "incorrect": -1, "unattempted": 0}}],
}

# The reported question: "force" came back as a box, m/s² as m/s$^2$, and no subtopic fitted.
REPLAY_STEM = r"A $\blacksquare$ of 10 N acts on a block of mass 5 kg. Its acceleration is 2 m/s$^2$. Find F."
REPLAY_OPTS = {"A": "10 N", "B": "2 m/s$^2$", "C": "■", "D": "50 N"}


def _replay(api, stem=REPLAY_STEM, options=REPLAY_OPTS, subtopic=None):
    def responder(output_model, content, n):
        if output_model is AnswerKeyPageOutput:
            k = key_page()
            k["entries"] = k["entries"][:1]
            return k
        return {"page_kind": "questions", "section_header": "Physics",
                "questions": [q("1", stem, options=dict(options), subtopic=subtopic, printed_difficulty="easy")]}

    api.fake["claude"] = FakeClaude(responder)
    r = api.post("/api/paper-imports", json={"assessment_id": "MOCK_GLYPH", "title": "t", "blueprint": BLUEPRINT_1})
    iid = r.json()["id"]
    _upload(api, iid, "question_paper", "paper.pdf", pdf_bytes([page_image(1)]))
    _upload(api, iid, "answer_key", "key.png", png_bytes(page_image(3)), "image/png")
    _extract(api, iid)
    return iid, _drafts(api, iid)["Q01"]


def test_replay_force_box_and_ms2(api):
    iid, d = _replay(api)
    f, meta = d["fields"], d["field_meta"]
    assert f["question_text"] == (
        rf"A {UNREADABLE} of $10\,\text{{N}}$ acts on a block of mass $5\,\text{{kg}}$. "
        r"Its acceleration is $2\,\text{m}/\text{s}^{2}$. Find F.")
    assert "blacksquare" not in f["question_text"] and "■" not in str(f["options"])
    assert f["options"]["B"] == r"$2\,\text{m}/\text{s}^{2}$" and f["options"]["C"] == UNREADABLE
    assert meta["question_text"]["confidence"] <= 0.3 and meta["options"]["confidence"] <= 0.3
    codes = {(i["code"], i["field"], i["severity"]) for i in d["issues"]}
    assert ("unreadable", "question_text", "blocker") in codes and ("unreadable", "options", "blocker") in codes
    topic = next(i for i in d["issues"] if i["code"] == "missing_topic")
    assert "no subtopic in the subject list fits" in topic["message"]

    # Cannot be approved while [unreadable] is still in the text.
    r = api.patch(f"/api/paper-imports/{iid}/questions/Q01", json={"changes": {"subtopic": "Friction"}, "approve": True})
    assert r.status_code == 409 and UNREADABLE in r.json()["detail"]
    # Typed in from the page image: the blockers go away and the question can be approved.
    fixed_opts = dict(f["options"], C=r"$20\,\text{N}$")
    r = api.patch(f"/api/paper-imports/{iid}/questions/Q01", json={
        "changes": {"question_text": f["question_text"].replace(UNREADABLE, "force"), "options": fixed_opts,
                    "subtopic": "Friction"},
        "approve": True})
    assert r.status_code == 200, r.text
    assert not [i for i in r.json()["issues"] if i["code"] == "unreadable"]


def test_unknown_ai_subtopic_is_named_in_the_note(api):
    _, d = _replay(api, stem="Find F if 10 N acts.", options={"A": "1", "B": "2", "C": "3", "D": "4"},
                   subtopic="Newton's Second Law")
    topic = next(i for i in d["issues"] if i["code"] == "missing_topic")
    assert "Newton's Second Law" in topic["message"] and "not in the subject list" in topic["message"]
    assert not [i for i in d["issues"] if i["code"] == "unreadable"]
    assert d["field_meta"]["question_text"]["confidence"] == pytest.approx(0.95)


def test_escaped_unicode_and_doubled_backslashes_from_the_model_are_decoded():
    from app.services.paper_text import clean_model_text
    assert clean_model_text("pH at 25\\u00b0C") == "pH at 25°C"
    assert clean_model_text("\\u0394H and x\\u00b2 \\u2013 5x") == "ΔH and x² – 5x"
    assert clean_model_text("\\\\ln x") == "$\\ln x$"
    # an escaped box glyph becomes the visible [unreadable] marker, which blocks publishing
    assert scrub_placeholders(clean_model_text("CH\\u25a0"))[0] == "CH[unreadable]"


def test_bare_latex_is_wrapped_but_existing_spans_and_text_commands_are_kept():
    from app.services.paper_text import wrap_bare_latex
    assert wrap_bare_latex("If y = \\ln x then") == "If y = $\\ln x$ then"
    assert wrap_bare_latex("\\frac{1}{2} + \\sqrt{3}") == "$\\frac{1}{2}$ + $\\sqrt{3}$"
    assert wrap_bare_latex("already $\\ln x$ here") == "already $\\ln x$ here"
    assert wrap_bare_latex("plain text") == "plain text"

