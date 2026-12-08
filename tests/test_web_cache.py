"""The installed PWA must never be stuck on an old build: index.html is revalidated, hashed assets cache, /version names the build."""
import pytest
from fastapi.testclient import TestClient

from plangraph import api


@pytest.fixture()
def client(tmp_path, monkeypatch):
    web = tmp_path / "dist"
    (web / "assets").mkdir(parents=True)
    (web / "index.html").write_text('<script type="module" src="/assets/app-abc123.js"></script>')
    (web / "manifest.webmanifest").write_text("{}")
    (web / "version.json").write_text('{"build": "abc123def456"}\n')
    (web / "assets" / "app-abc123.js").write_text("console.log(1)")
    monkeypatch.setattr(api, "WEB", web)
    # the routes are registered at import time against the real WEB, so rebuild the app on the fake one
    from fastapi import FastAPI
    import importlib
    src = importlib.import_module("plangraph.api")
    app = FastAPI()
    app.mount("/assets", src._Assets(directory=web / "assets"), name="assets")
    app.add_api_route("/version", src.version, methods=["GET"])
    app.add_api_route("/{full:path}", src.spa, methods=["GET"])
    return TestClient(app, client=("127.0.0.1", 50000))


def test_index_is_revalidated_at_the_root_and_on_any_spa_route(client):
    for path in ("/", "/index.html", "/some/deep/route"):
        r = client.get(path)
        assert r.status_code == 200 and "app-abc123.js" in r.text
        assert r.headers["cache-control"] == "no-cache", path


def test_unhashed_files_are_revalidated_too(client):
    assert client.get("/manifest.webmanifest").headers["cache-control"] == "no-cache"


def test_hashed_assets_cache_for_good(client):
    r = client.get("/assets/app-abc123.js")
    assert r.status_code == 200
    assert r.headers["cache-control"] == "public, max-age=31536000, immutable"


def test_version_reports_the_build_and_is_never_cached(client):
    r = client.get("/version")
    assert r.json() == {"build": "abc123def456"}
    assert r.headers["cache-control"] == "no-cache"


def test_version_is_null_without_a_version_file(client, tmp_path):
    (tmp_path / "dist" / "version.json").unlink()
    assert client.get("/version").json() == {"build": None}


def test_the_real_app_serves_the_same_way():
    """The wiring on the real app object (not just the handlers): only meaningful when the UI is built."""
    if api.WEB is None:
        pytest.skip("web UI not built")
    c = TestClient(api.app, client=("127.0.0.1", 50000))
    assert c.get("/").headers["cache-control"] == "no-cache"
    assert "build" in c.get("/version").json()
