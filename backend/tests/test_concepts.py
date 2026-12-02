"""Canonical concept ids: aliases and renames must not split a student's memory history."""

import copy

import pytest

from app.data import concepts
from app.data.taxonomy import N
from tests.helpers import add_student, sample, upload_and_process

IBP = "Mathematics/integral-calculus/integration/integration-by-parts"


@pytest.mark.parametrize("names", [
    ("Integral Calculus", "Integration", "Integration by Parts"),
    ("integral calculus", "INTEGRATION", "IBP"),
    ("Integrals", "Indefinite Integration", "integration-by-parts"),
    ("Calculus", "Integration", "By Parts"),  # wrong chapter, unique subtopic: corrected
])
def test_names_and_aliases_resolve_to_one_key(names):
    r = concepts.resolve("Mathematics", *names)
    assert r.key("subtopic") == IBP and r.known
    assert r.label("subtopic") == "Mathematics/Integral Calculus/Integration/Integration by Parts"
    assert (r.note is not None) == (names[0] == "Calculus")


def test_unknown_names_get_stable_provisional_ids():
    a = concepts.resolve("Mathematics", "Integral Calculus", "Improper Integrals", "Comparison Test")
    b = concepts.resolve("Mathematics", "integral calculus", "improper  integrals", "comparison test")
    assert a.key("subtopic") == b.key("subtopic") == "Mathematics/integral-calculus/x:improper-integrals/x:comparison-test"
    assert a.unmapped == ("topic", "subtopic") and not a.known
    assert concepts.label_for_key(a.key("topic")) == "Mathematics/Integral Calculus/Improper integrals"


def test_old_name_paths_map_to_id_keys():
    assert concepts.key_for_path("Mathematics/Integral Calculus/Integration") == "Mathematics/integral-calculus/integration"
    assert concepts.key_for_path("Mathematics/integral-calculus/integration") == "Mathematics/integral-calculus/integration"
    assert concepts.key_for_path("Physics/x:waves/x:sound") == "Physics/x:waves/x:sound"
    assert concepts.key_for_path("Chemistry") == "Chemistry" and concepts.key_for_path("global") == "global"


def test_a_rename_keeps_the_id_when_the_old_name_becomes_an_alias():
    before = concepts._Index({"Physics": [N("optics", "Optics", children=[
        N("ray-optics", "Ray Optics", children=[N("lenses-and-mirrors", "Lenses and Mirrors")])])]})
    after = concepts._Index({"Physics": [N("optics", "Optics", children=[
        N("ray-optics", "Geometrical Optics", "Ray Optics", children=[N("lenses-and-mirrors", "Lenses and Mirrors")])])]})
    for idx in (before, after):
        assert idx.children[("Physics", "optics")][concepts.norm("Ray Optics")].id == "ray-optics"
    assert after.names[("Physics", "optics", "ray-optics")] == "Geometrical Optics"


def test_taxonomy_rejects_colliding_aliases_and_bad_ids():
    with pytest.raises(ValueError, match="matches both"):
        concepts._Index({"Physics": [N("a", "Alpha", "Same"), N("b", "Beta", "same")]})
    with pytest.raises(ValueError, match="slug"):
        concepts._Index({"Physics": [N("Not A Slug", "Alpha")]})


def test_paper_import_and_approaches_accept_aliases():
    from app.data.approaches import approaches_for

    assert concepts.find_subtopic("hybridization", "Chemistry").names[-1] == "Hybridisation"
    assert concepts.find_subtopic("hybridization", "Physics") is None
    assert approaches_for("IBP") == approaches_for("Integration by Parts") != []


# ------------------------------------------------------------------------------- end to end


def _renamed(payload: dict, assessment_id: str, student_id: str, rename) -> dict:
    p = copy.deepcopy(payload)
    p["assessment_id"], p["student_id"] = assessment_id, student_id
    for it in p["items"]:
        rename(it["question"])
    return p


def test_alias_payload_builds_the_same_memory_as_canonical_names(client):
    def aliases(q):
        q["chapter"], q["topic"] = q["chapter"].upper(), q["topic"].lower()
        q["subtopic"] = {"Rolling": "Rolling Motion", "Le Chatelier's Principle": "le chatelier principle",
                         "L'Hospital's Rule": "L'Hopital's rule"}.get(q["subtopic"], q["subtopic"])

    base = sample("MOCK_01_S101.json")
    add_student(client, "S101")
    add_student(client, "S102")
    upload_and_process(client, base, "S101")
    upload_and_process(client, _renamed(base, "MOCK_01_ALIAS", "S102", aliases), "S102")

    def skills(sid):
        return {s["skill_key"]: (s["attempts"], s["correct"], s["label"])
                for s in client.get(f"/api/students/{sid}/profile").json()["skills"]}

    canonical, aliased = skills("S101"), skills("S102")
    assert canonical == aliased
    assert all(concepts.UNMAPPED_PREFIX not in k for k in canonical)


def test_unknown_topic_is_accepted_flagged_and_shown(client):
    base = sample("MOCK_01_S101.json")
    target = next(it for it in base["items"]
                  if it["attempt"]["student_answer"] is not None and it["question"]["section_id"].startswith("PHY"))
    qid = target["question"]["question_id"]

    def unknown(q):
        if q["question_id"] == qid:
            q["chapter"], q["topic"], q["subtopic"] = "Electromagnetism", "Alternating Current", "LCR Resonance"

    add_student(client, "S101")
    payload = _renamed(base, "MOCK_01_NEW", "S101", unknown)
    r = client.post("/api/sittings", json=payload)
    assert r.status_code == 201, r.text
    assert any("Alternating Current/LCR Resonance" in w and qid in w for w in r.json()["warnings"])
    client.post("/api/students/S101/sittings/MOCK_01_NEW/process").raise_for_status()

    key = "Physics/electromagnetism/x:alternating-current/x:lcr-resonance"
    skills = {s["skill_key"]: s for s in client.get("/api/students/S101/profile").json()["skills"]}
    assert skills[key]["mapped"] is False and skills[key]["name"] == "Lcr resonance" and skills[key]["attempts"] == 1

    def find(nodes):
        for n in nodes:
            if n["key"] == key:
                return n, None
            hit = find(n["children"])
            if hit:
                return hit[0], hit[1] or n
        return None

    node, parent = find(client.get("/api/students/S101/mindmap").json()["tree"])
    assert node["mapped"] is False and node["attempts"] == 1
    assert parent["key"] == "Physics/electromagnetism/x:alternating-current"  # under its known chapter
