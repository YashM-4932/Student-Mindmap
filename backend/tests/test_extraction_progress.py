"""Live reading progress and recovery from a reading run cut off by a server stop."""

from sqlalchemy.orm import sessionmaker

from app import models as m
from app.services import extraction_progress as progress
from tests.test_paper_import import _extract, _imported, api, make_fake  # noqa: F401  (fixture)


def test_progress_registry_counts_pages():
    progress.start(901)
    progress.set_total(901, 3)
    assert progress.get(901)["done"] == 0
    progress.page(901, "question paper page 1")
    progress.page(901, "question paper page 2")
    live = progress.get(901)
    assert live["done"] == 1 and live["total"] == 3 and live["step"] == "Reading question paper page 2"
    progress.finish(901)
    assert progress.get(901) is None and not progress.running(901)


def test_run_reports_each_page_and_clears_when_done(api, monkeypatch):
    seen = []
    real_page = progress.page
    monkeypatch.setattr(progress, "page", lambda iid, label: (seen.append(label), real_page(iid, label)))
    iid = _imported(api)
    body = _extract(api, iid)
    assert body["status"] == "needs_review"
    assert body["live"] is None  # the run finished, nothing left in memory
    assert seen == ["question paper page 1", "question paper page 2", "answer key page 1"]


def test_abandoned_run_becomes_failed_and_can_be_retried(api, engine):
    iid = _imported(api)
    # The server stopped mid-run: the row still says "extracting" but no run exists in this process.
    db = sessionmaker(bind=engine)()
    db.get(m.PaperImport, iid).status = m.ImportStatus.EXTRACTING
    db.commit()
    db.close()

    body = api.get(f"/api/paper-imports/{iid}").json()
    assert body["status"] == "failed"
    assert any(i["code"] == "extraction_interrupted" for i in body["issues"])
    listed = {p["id"]: p for p in api.get("/api/paper-imports").json()}
    assert listed[iid]["status"] == "failed"

    body = _extract(api, iid)  # Try again
    assert body["status"] == "needs_review"
    assert not any(i["code"] == "extraction_interrupted" for i in body["issues"])


def test_queued_run_is_not_mistaken_for_abandoned(api, engine):
    iid = _imported(api)
    progress.start(iid)  # queued: the endpoint registers the run before committing "extracting"
    try:
        db = sessionmaker(bind=engine)()
        db.get(m.PaperImport, iid).status = m.ImportStatus.EXTRACTING
        db.commit()
        db.close()
        body = api.get(f"/api/paper-imports/{iid}").json()
        assert body["status"] == "extracting" and body["live"]["step"] == "Starting"
        assert api.post(f"/api/paper-imports/{iid}/extract", json={}).status_code == 409
    finally:
        progress.finish(iid)
