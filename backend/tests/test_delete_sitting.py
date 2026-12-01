"""Deleting a sitting must leave no trace of it in the student's memory, events or plans."""

from tests.helpers import add_student, sample, upload_and_process

SID = "S101"


def _profile(client):
    p = client.get(f"/api/students/{SID}/profile").json()
    strip = lambda cards: sorted(({k: v for k, v in c.items() if k != "id"} for c in cards),  # noqa: E731
                                 key=lambda c: (c["pattern_id"], c["scope"]))
    return {"skills": sorted(p["skills"], key=lambda s: s["skill_key"]), "insights": strip(p["insights"]),
            "behavior": p["behavior"]}


def _strategies(client):
    return {s["id"]: s for s in client.get(f"/api/students/{SID}/strategies").json()}


def _plan(client):
    r = client.post(f"/api/students/{SID}/strategy", json={})
    assert r.status_code == 200, r.text
    return r.json()


def test_deleting_a_sitting_rebuilds_memory_from_the_rest(client):
    add_student(client)
    upload_and_process(client, "MOCK_01_S101.json")
    only_first = _profile(client)

    upload_and_process(client, "MOCK_02_S101.json")
    assert _profile(client) != only_first  # the second mock changed the model

    assert client.delete(f"/api/students/{SID}/sittings/MOCK_02").status_code == 204
    assert _profile(client) == only_first
    progress = client.get(f"/api/students/{SID}/progress").json()
    assert [p["assessment_id"] for p in progress] == ["MOCK_01"]


def test_deleting_the_only_sitting_empties_memory(client):
    add_student(client)
    upload_and_process(client, "MOCK_01_S101.json")
    assert client.delete(f"/api/students/{SID}/sittings/MOCK_01").status_code == 204
    p = client.get(f"/api/students/{SID}/profile").json()
    assert p["skills"] == [] and p["insights"] == []
    assert not p["behavior"] or p["behavior"].get("sittings_count", 0) == 0


def test_plans_depending_on_a_deleted_sitting_are_marked_outdated(client):
    add_student(client)
    upload_and_process(client, "MOCK_01_S101.json")
    first = _plan(client)  # built on MOCK_01, evaluated by MOCK_02
    upload_and_process(client, "MOCK_02_S101.json")
    second = _plan(client)  # built on MOCK_01 + MOCK_02, still pending
    assert _strategies(client)[first["id"]]["status"] == "evaluated"
    assert client.get(f"/api/students/{SID}").json()["strategy_feedback"]["strategy_id"] == first["id"]

    assert client.delete(f"/api/students/{SID}/sittings/MOCK_02").status_code == 204
    plans = _strategies(client)
    assert plans[first["id"]]["status"] == "outdated" and plans[first["id"]]["evaluation"] is None
    assert plans[second["id"]]["status"] == "outdated"
    assert client.get(f"/api/students/{SID}").json()["strategy_feedback"] is None

    # A fresh plan can be made from what remains.
    assert _plan(client)["status"] == "pending"


def test_plan_made_before_an_unrelated_sitting_stays_pending(client):
    add_student(client)
    upload_and_process(client, "MOCK_01_S101.json")
    plan = _plan(client)
    r = client.post("/api/sittings", json=sample("MOCK_02_S101.json"))
    assert r.status_code == 201  # uploaded, never processed: nothing was built on it
    assert client.delete(f"/api/students/{SID}/sittings/MOCK_02").status_code == 204
    assert _strategies(client)[plan["id"]]["status"] == "pending"
