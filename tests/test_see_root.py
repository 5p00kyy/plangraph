"""plangraph see: preview_root (serve a sub-folder as /), preview_query, and 404 URLs in the facts."""
import json
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from plangraph import see

NO_BROWSER = see.unavailable()
needs_browser = pytest.mark.skipif(bool(NO_BROWSER), reason=f"no headless Chromium here: {NO_BROWSER}")

PAGE = ("<!doctype html><html><head><link rel=stylesheet href=/app.css></head><body>"
        "<div id=app></div><script src=/app.js></script></body></html>")
CSS = "html,body{margin:0}#app{display:block;width:100vw;height:100vh;background:#357}"
JS = "document.getElementById('app').dataset.q = location.search"


@pytest.fixture()
def repo(tmp_path):
    (tmp_path / "web").mkdir()
    (tmp_path / "web" / "index.html").write_text(PAGE)
    (tmp_path / "web" / "app.css").write_text(CSS)
    (tmp_path / "web" / "app.js").write_text(JS)
    (tmp_path / "web" / ".hidden.html").write_text("x")
    (tmp_path / "secret.txt").write_text("top secret")
    return tmp_path


def get(url):
    try:
        with urllib.request.urlopen(url, timeout=5) as r:
            return r.status, r.read().decode()
    except urllib.error.HTTPError as e:
        return e.code, ""


# ---- pure (no browser) ----
def test_root_folder_is_served_as_slash(repo):
    base = see.serve_base(str(repo), "web")
    assert base == (repo / "web").resolve()
    with see.serve_dir(str(base)) as url:
        assert get(url + "app.css") == (200, CSS)          # absolute /app.css now resolves
        assert get(url + "secret.txt")[0] == 404           # the repo above the root is not served
        assert get(url + ".hidden.html")[0] == 404         # hidden files still refused


def test_preview_is_relative_to_the_root_and_old_style_still_works(repo):
    assert see.preview_target(str(repo), "index.html", "web") == "index.html"
    assert see.preview_target(str(repo), "web/index.html", "web") == "index.html"
    assert see.preview_target(str(repo), "web", "web/") == "index.html"
    assert see.preview_target(str(repo), "web/index.html") == "web/index.html"      # no root: unchanged


def test_escape_and_hidden_are_refused(repo):
    for bad in ("..", "../", "web/..", "/etc", ".git"):
        with pytest.raises(ValueError, match="preview_root"):
            see.serve_base(str(repo), bad)
    with pytest.raises(ValueError, match="not a folder"):
        see.serve_base(str(repo), "nope")
    with pytest.raises(ValueError, match="not a folder"):
        see.serve_base(str(repo), "web/index.html")
    (repo / "web" / ".git").mkdir()
    with pytest.raises(ValueError, match="hidden"):
        see.serve_base(str(repo), "web/.git")
    with pytest.raises(ValueError, match="outside"):
        see.preview_target(str(repo), "../secret.txt", "web")
    with pytest.raises(ValueError, match="hidden"):
        see.preview_target(str(repo), ".hidden.html", "web")
    link = repo / "web" / "out"
    link.symlink_to(repo.parent)
    with pytest.raises(ValueError, match="preview_root"):
        see.serve_base(str(repo), "web/out")


def test_query_is_normalised():
    assert see.query_of("") == "" and see.query_of(None) == ""
    assert see.query_of("?fixtures=1") == "?fixtures=1"
    assert see.query_of("fixtures=1&agent=worker") == "?fixtures=1&agent=worker"


def test_not_found_urls_are_collected(repo):
    srv = see.serve_dir(str(repo / "web"))
    with srv as url:
        get(url + "missing.js")
        get(url + "missing.js")
        get(url + "img/a.png?x=1")
        get(url + ".hidden.html")
        get(url + "favicon.ico")
        get(url + "app.js")
    assert srv.not_found == ["/missing.js", "/img/a.png", "/.hidden.html"]


def test_judge_lists_404s_after_a_failure_only():
    f = {"notFound": ["/app.css", "/app.js"], "viewports": {"phone": {
        "viewport": {"w": 412, "h": 915, "dpr": 3}, "main": {"tag": "div", "id": "app", "box": {"x": 0, "y": 0, "w": 412, "h": 0}}}}}
    ok, msg = see.judge("fills-viewport @phone", f)
    assert not ok and "404ed: /app.css, /app.js" in msg
    f["viewports"]["phone"]["main"]["box"]["h"] = 915
    ok, msg = see.judge("fills-viewport @phone", f)
    assert ok and "404" not in msg


def test_summary_shows_root_query_and_404s():
    v = {"viewport": {"w": 1, "h": 1, "dpr": 1}, "main": None, "errors": {"page": [], "console": []}, "scroll": {"w": 1, "h": 1}}
    facts = {"preview": "index.html", "previewRoot": "web", "previewQuery": "?fixtures=1", "seconds": 1, "out": "/o",
             "notFound": ["/app.js"], "viewports": {"desktop": v, "phone": v}}
    text = see.summary(facts)
    assert "index.html?fixtures=1" in text and "serving web as /" in text and "404:     /app.js" in text


# ---- with a browser ----
@needs_browser
def test_page_renders_from_root_with_query_and_without_404s(repo, tmp_path):
    f = see.see(str(repo), "index.html", str(tmp_path / "ok"), preview_root="web", preview_query="fixtures=1&agent=worker")
    assert f["notFound"] == [] and f["previewRoot"] == "web" and f["previewQuery"] == "?fixtures=1&agent=worker"
    assert f["url"].endswith("/index.html?fixtures=1&agent=worker")
    assert json.loads((tmp_path / "ok" / "facts.json").read_text())["notFound"] == []
    assert see.judge("fills-viewport", f)[0] is True
    res, _ = see.check_lines(str(repo), "index.html", ["fills-viewport"], str(tmp_path / "ok2"),
                             preview_root="web", preview_query="?fixtures=1")
    assert res[0][0] is True


@needs_browser
def test_without_root_the_absolute_assets_404_and_say_so(repo, tmp_path):
    f = see.see(str(repo), "web/index.html", str(tmp_path / "bad"))
    assert f["notFound"] == ["/app.css", "/app.js"] or sorted(f["notFound"]) == ["/app.css", "/app.js"]
    ok, msg = see.judge("fills-viewport @phone", f)
    assert not ok and "/app.css" in msg and "/app.js" in msg
    assert "404:     " in see.summary(f)
