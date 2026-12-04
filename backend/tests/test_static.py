"""Production mode: the API also serves the built React app (one origin)."""

import pytest

from app.core.config import get_settings

dist = get_settings().frontend_dist
pytestmark = pytest.mark.skipif(not (dist and (dist / "index.html").is_file()),
                                reason="frontend not built (run npm run build in frontend/)")


def test_serves_app_and_client_side_routes(client):
    for path in ("/", "/reports/MOCK_01", "/mindmap"):
        r = client.get(path)
        assert r.status_code == 200 and '<div id="root">' in r.text, path


def test_api_paths_are_never_swallowed_by_the_app(client):
    r = client.get("/api/no-such-endpoint")
    assert r.status_code == 404 and r.headers["content-type"].startswith("application/json")
    assert client.get("/api/health").json()["status"] in ("ok", "degraded")


def test_missing_assets_are_404_not_the_page(client):
    """QA BUG-10: an old page asking for a deleted bundle got HTML back."""
    for path in ("/assets/nonexistent.js", "/assets/x.css", "/favicon-old.png"):
        assert client.get(path).status_code == 404, path
