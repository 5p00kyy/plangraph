"""`/try/<plan>/` serves the plan's app from its `preview_root` and opens pages with its `preview_query`.

Follow-up to the see fix: the owner's Try it link still opened the app without its
`preview_query:` (?fixtures=1), so an app with absolute asset paths (Demo App) 404'd; and the
escape and hidden-file rules only covered files under the repo, not `preview_root:` itself — a plan could
name a hidden folder or walk outside the repo and have it served as `/`.
"""
import re
import sys


def _purge_foreign_site_packages() -> None:
    # The gate's accept line can run under a PYTHONPATH that leaks another
    # Python version's site-packages (the hermes runtime env of the worker that
    # calls the gate). Foreign-version packages (a 3.14 pydantic / pydantic_core)
    # then shadow the venv's on sys.path and `from plangraph import api` (via
    # fastapi -> pydantic) dies with an ABI ImportError — a false red on every
    # such gate run. Purge entries whose site-packages belong to a different
    # interpreter before anything plangraph-related is imported.
    own = f"python{sys.version_info[0]}.{sys.version_info[1]}"
    for entry in list(sys.path):
        if "site-packages" not in entry:
            continue
        m = re.search(r"python\d+\.\d+", entry)
        if m and m.group(0) != own:
            sys.path.remove(entry)


_purge_foreign_site_packages()

import pytest
from fastapi.testclient import TestClient

from plangraph import api
from test_factory import Env


@pytest.fixture()
def env(tmp_path, monkeypatch):
    e = Env(tmp_path, monkeypatch)
    (e.repo / "web").mkdir()
    (e.repo / "web" / "index.html").write_text("<html>companion app</html>")
    (e.repo / "web" / "voice.html").write_text("<html>voice screen</html>")
    (e.repo / "web" / "app.js").write_text("console.log(1)")
    (e.repo / "web" / ".env").write_text("SECRET=1")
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


@pytest.fixture()
def local():
    return TestClient(api.app, client=("127.0.0.1", 50000))


def try_url(env, rest="", query=""):
    return "/try/" + env.plan + "/" + rest + query


def plan_with(e, extra, name="second.md"):
    """A second plan in the same vault/repo with `extra` frontmatter lines (the app files are shared)."""
    p = "P/" + name
    (e.vault / p).write_text(
        f"---\ntype: plan\nrepo: {e.repo}\n{extra}---\n# App\n")
    return p


# ------------------------------------------------------------------ preview_query --
def test_entry_redirects_to_carry_the_preview_query(env, local):
    r = local.get(try_url(env), follow_redirects=False)
    assert r.status_code == 307
    assert r.headers["location"] == "/try/" + env.plan + "/?fixtures=1"


def test_entry_with_the_query_serves_the_app(env, local):
    r = local.get(try_url(env, query="?fixtures=1"))
    assert r.status_code == 200 and "companion app" in r.text and "decoy" not in r.text


def test_the_redirect_lands_on_the_app(env, local):
    r = local.get(try_url(env))           # follow the redirect
    assert r.status_code == 200 and "companion app" in r.text


def test_a_request_query_is_kept_and_the_plan_s_is_merged_in(env, local):
    r = local.get(try_url(env, query="?screen=voice"), follow_redirects=False)
    assert r.status_code == 307
    assert r.headers["location"] == "/try/" + env.plan + "/?fixtures=1&screen=voice"


def test_a_request_value_wins_over_the_plan_s(env, local):
    r = local.get(try_url(env, query="?fixtures=0"), follow_redirects=False)
    assert r.status_code == 200          # the key is present: the owner's own value stands, no redirect


def test_a_sub_page_is_redirected_too(env, local):
    """App navigation drops the query (a relative link does not inherit it), so every page must carry it."""
    r = local.get(try_url(env, "voice.html"), follow_redirects=False)
    assert r.status_code == 307
    assert r.headers["location"] == "/try/" + env.plan + "/voice.html?fixtures=1"
    assert local.get(try_url(env, "voice.html")).text == "<html>voice screen</html>"


def test_an_asset_is_not_redirected(env, local):
    r = local.get(try_url(env, "app.js"), follow_redirects=False)
    assert r.status_code == 200 and "Location" not in r.headers and r.text == "console.log(1)"


def test_a_page_without_a_preview_query_is_served_directly(env, local):
    p = plan_with(env, "preview: index.html\npreview_root: web\n")
    r = local.get("/try/" + p + "/", follow_redirects=False)
    assert r.status_code == 200 and "companion app" in r.text


def test_a_preview_query_without_a_leading_question_mark_works(env, local):
    p = plan_with(env, "preview: index.html\npreview_root: web\npreview_query: fixtures=1\n", "bare.md")
    r = local.get("/try/" + p + "/", follow_redirects=False)
    assert r.status_code == 307 and r.headers["location"] == "/try/" + p + "/?fixtures=1"


# ------------------------------------------------------- escape and hidden-file rules --
def test_preview_root_cannot_walk_out_of_the_repo(env, local):
    p = plan_with(env, "preview: index.html\npreview_root: ../../outside\n", "escape.md")
    assert local.get("/try/" + p + "/").status_code == 404


def test_preview_root_cannot_name_a_hidden_folder(env, local):
    (env.repo / ".secrets").mkdir()
    (env.repo / ".secrets" / "leak.txt").write_text("no")
    p = plan_with(env, "preview: leak.txt\npreview_root: .secrets\n", "hiddenroot.md")
    assert local.get("/try/" + p + "/").status_code == 404
    assert local.get("/try/" + p + "/leak.txt").status_code == 404      # the folder itself is not served


def test_preview_root_must_be_a_folder_in_the_repo(env, local):
    p = plan_with(env, "preview: app.js\npreview_root: app.js\n", "fileroot.md")     # a file
    assert local.get("/try/" + p + "/").status_code == 404
    p = plan_with(env, "preview: index.html\npreview_root: nothere\n", "missroot.md")
    assert local.get("/try/" + p + "/").status_code == 404


def test_hidden_files_under_preview_root_are_not_served(env, local):
    assert local.get(try_url(env, ".env")).status_code == 404
    (env.repo / "web" / ".git").mkdir()
    (env.repo / "web" / ".git" / "config").write_text("secret")
    assert local.get(try_url(env, ".git/config")).status_code == 404


def test_a_rest_cannot_walk_out_of_preview_root(env, local):
    (env.repo / "secret.txt").write_text("no")
    # a raw `../` is normalised away by browsers and clients; `%2F` reaches the handler
    assert local.get(try_url(env, "..%2F..%2Fsecret.txt")).status_code == 404


def test_a_missing_entry_is_a_plain_404(env, local):
    p = plan_with(env, "preview: missing.html\npreview_root: web\n", "missentry.md")
    r = local.get("/try/" + p + "/", follow_redirects=False)
    assert r.status_code == 404 and "Location" not in r.headers
