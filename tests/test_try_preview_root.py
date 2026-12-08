"""`/try/` must honour a plan's preview_root and preview_query.

A user pressed "Try it" on an app's sign-in screens and got
{"detail": "not found"} because try_it resolved preview: index.html against the
repo root while the plan's preview_root: web puts the app one folder down.
"""
import pytest
from fastapi.testclient import TestClient

from plangraph import api
from test_factory import Env


@pytest.fixture()
def env(tmp_path, monkeypatch):
    e = Env(tmp_path, monkeypatch)
    (e.repo / "web").mkdir()
    (e.repo / "web" / "index.html").write_text("<html>preview app</html>")
    (e.repo / "index.html").write_text("<html>decoy at repo root</html>")
    (e.vault / e.plan).write_text(f"""---
type: plan
repo: {e.repo}
preview: index.html
preview_root: web
preview_query: ?fixtures=1
---
# App
""")
    return e


def try_url(env, rest=""):
    return "/try/" + env.plan + "/" + rest


def test_try_serves_preview_root_entry(env):
    c = TestClient(api.app, client=("127.0.0.1", 50000))
    r = c.get(try_url(env))
    assert r.status_code == 200
    assert "preview app" in r.text
    assert "decoy" not in r.text


def test_try_serves_nested_file_under_preview_root(env):
    (env.repo / "web" / "app.js").write_text("console.log(1)")
    c = TestClient(api.app, client=("127.0.0.1", 50000))
    assert c.get(try_url(env, "app.js")).status_code == 200


def test_try_still_404s_outside_preview_root(env):
    c = TestClient(api.app, client=("127.0.0.1", 50000))
    (env.repo / "secret.txt").write_text("no")
    assert c.get(try_url(env, "secret.txt")).status_code == 404


# ---- root-relative assets resolve to the plan's app, not the SPA's shadow ----
APP = """<!doctype html>
<html>
  <head>
    <meta charset="utf-8">
    <title>t</title>
    <link rel="stylesheet" href="/app.css">
    <script src="/app.js"></script>
  </head>
  <body><div id="root"></div></body>
</html>
"""

JS = "document.getElementById('root').textContent = 'app ran';\n"
CSS = "#root { color: red }\n"



@pytest.fixture()
def rel_env(tmp_path, monkeypatch):
    e = Env(tmp_path, monkeypatch)
    e.write_plan(meta="preview: index.html\n")
    (e.repo / "index.html").write_text(APP)
    (e.repo / "app.js").write_text(JS)
    (e.repo / "app.css").write_text(CSS)
    return e


@pytest.fixture()
def local():
    return TestClient(api.app, client=("127.0.0.1", 50000))


# ------------------------------------------------------------------ the page --
def test_the_page_points_its_root_relative_assets_at_the_plans_own_copy(rel_env, local):
    r = local.get(f"/try/{rel_env.plan}/")
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/html")
    assert f'href="/try/{rel_env.plan}/app.css"' in r.text
    assert f'src="/try/{rel_env.plan}/app.js"' in r.text
    assert '<link rel="stylesheet"' in r.text and "<title>t</title>" in r.text   # rest of the page intact


def test_root_relative_assets_come_from_the_repo_not_the_spa(rel_env, local):
    """What the rewritten src fetches: the app's JS, not the SPA's HTML."""
    js = local.get(f"/try/{rel_env.plan}/app.js")
    assert js.status_code == 200
    assert js.text == JS and "<!doctype" not in js.text.lower()
    assert "text/html" not in js.headers["content-type"]
    css = local.get(f"/try/{rel_env.plan}/app.css")
    assert css.status_code == 200 and css.text == CSS


def test_a_nested_page_roots_at_the_repo_not_its_own_directory(rel_env, local):
    """/app.js means the app's root, so a page in vendor/ still points at the repo's app.js."""
    (rel_env.repo / "vendor").mkdir()
    (rel_env.repo / "vendor" / "demo.html").write_text(APP.replace('"/app.css"', '"app.css"'))
    r = local.get(f"/try/{rel_env.plan}/vendor/demo.html")
    assert r.status_code == 200
    assert f'src="/try/{rel_env.plan}/app.js"' in r.text
    assert f'href="/try/{rel_env.plan}/vendor/app.css"' not in r.text
    assert 'href="app.css"' in r.text          # a relative link keeps resolving against the page


def test_a_pages_own_base_of_root_is_moved_with_it(rel_env, local):
    (rel_env.repo / "based.html").write_text(
        '<!doctype html><html><head><base href="/"></head><body><a href="next.html">n</a></body></html>')
    r = local.get(f"/try/{rel_env.plan}/based.html")
    assert f'<base href="/try/{rel_env.plan}/"' in r.text and r.text.count("<base") == 1


def test_other_hosts_and_protocol_relative_urls_are_left_alone(rel_env, local):
    (rel_env.repo / "ext.html").write_text(
        '<!doctype html><html><head>'
        '<link href="//cdn.example/app.css"><script src="https://cdn.example/app.js"></script>'
        '</head><body></body></html>')
    r = local.get(f"/try/{rel_env.plan}/ext.html")
    assert 'href="//cdn.example/app.css"' in r.text
    assert 'src="https://cdn.example/app.js"' in r.text


def test_srcset_entries_are_moved_too(rel_env, local):
    (rel_env.repo / "shot.html").write_text(
        '<!doctype html><html><body><img srcset="/a.png 1x, /b.png 2x" src="/a.png"></body></html>')
    r = local.get(f"/try/{rel_env.plan}/shot.html")
    assert f'srcset="/try/{rel_env.plan}/a.png 1x, /try/{rel_env.plan}/b.png 2x"' in r.text
    assert f'src="/try/{rel_env.plan}/a.png"' in r.text


def test_a_stylesheets_own_root_relative_urls_are_moved(rel_env, local):
    (rel_env.repo / "bg.css").write_text(
        ".a { background: url(/img/bg.png) }\n.b { background: url('/img/b.png') }\n"
        ".c { background: url(https://cdn.example/x.png) }\n.d { background: url(//cdn.example/y.png) }\n")
    r = local.get(f"/try/{rel_env.plan}/bg.css")
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/css")
    assert f"url(/try/{rel_env.plan}/img/bg.png)" in r.text
    assert f"url('/try/{rel_env.plan}/img/b.png')" in r.text
    assert "url(https://cdn.example/x.png)" in r.text and "url(//cdn.example/y.png)" in r.text


def test_an_inline_styles_own_root_relative_url_is_moved(rel_env, local):
    (rel_env.repo / "inline.html").write_text(
        '<!doctype html><html><head><style>.a { background: url(/img/bg.png) }</style></head>'
        '<body><div style="background:url(/img/inline.png)"></div></body></html>')
    r = local.get(f"/try/{rel_env.plan}/inline.html")
    assert f"url(/try/{rel_env.plan}/img/bg.png)" in r.text
    assert f"url(/try/{rel_env.plan}/img/inline.png)" in r.text


def test_a_url_already_under_try_is_not_prefixed_twice(rel_env, local):
    (rel_env.repo / "twice.html").write_text(
        f'<!doctype html><html><head><script src="/try/{rel_env.plan}/app.js"></script></head><body></body></html>')
    r = local.get(f"/try/{rel_env.plan}/twice.html")
    assert r.text.count("/try/") == 1 and f'src="/try/{rel_env.plan}/app.js"' in r.text

