"""`/try/` must give a previewed app the data it fetches and the code the factory built.

A user pressed Try it on an app's sign-in screens and got "Couldn't reach the server.
JSON.parse: unexpected character". Two faults: the app's own fetch("/dev/fixtures/demo.json") is
root-relative JavaScript no HTML rewrite reaches, so the SPA catch-all answered it with index.html; and the
plan builds on `workspace: worktrees:factory` while /try/ served the repo's own checkout (master), which has
none of the factory's work.
"""
import subprocess

import pytest
from fastapi.testclient import TestClient

from plangraph import api
from test_factory import Env


def git(repo, *a):
    subprocess.run(["git", "-C", str(repo), *a], check=True, capture_output=True)


@pytest.fixture()
def local():
    return TestClient(api.app, client=("127.0.0.1", 50000))


@pytest.fixture()
def env(tmp_path, monkeypatch):
    e = Env(tmp_path, monkeypatch)
    (e.repo / "web" / "dev" / "fixtures").mkdir(parents=True)
    (e.repo / "web" / "index.html").write_text('<html><script src="/app.js"></script>main page</html>')
    (e.repo / "web" / "dev" / "fixtures" / "demo.json").write_text('{"agent": "demo"}')
    git(e.repo, "add", "-A")
    git(e.repo, "commit", "-qm", "app")
    return e


def plan(env, extra=""):
    (env.vault / env.plan).write_text(
        f"---\ntype: plan\nrepo: {env.repo}\npreview: index.html\npreview_root: web\n{extra}---\n# App\n")


def page(env):
    return f"http://testserver/try/{env.plan}/?fixtures=1"


# ------------------------------------------------------------ app's own fetch --
def test_an_apps_root_relative_fetch_reaches_the_plans_copy(env, local):
    plan(env)
    r = local.get("/dev/fixtures/demo.json", headers={"referer": page(env), "accept": "application/json"})
    assert r.status_code == 200
    assert r.json() == {"agent": "demo"}
    assert "<!doctype" not in r.text.lower()


def test_the_query_survives_the_redirect(env, local):
    plan(env)
    r = local.get("/dev/fixtures/demo.json?v=2", headers={"referer": page(env)}, follow_redirects=False)
    assert r.status_code == 307
    assert r.headers["location"] == f"/try/{env.plan}/dev/fixtures/demo.json?v=2"


def test_a_missing_file_is_a_404_not_the_spa(env, local):
    plan(env)
    r = local.get("/dev/fixtures/nobody.json", headers={"referer": page(env)})
    assert r.status_code == 404


def test_without_a_preview_referer_the_spa_still_answers(env, local):
    """Deep links into plangraph itself (/plan/x, a refresh) must keep getting the SPA."""
    plan(env)
    for ref in (None, "http://testserver/plans/P/x.md", "http://elsewhere.example/try/P/x.md/"):
        h = {"referer": ref} if ref else {}
        r = local.get("/dev/fixtures/demo.json", headers=h, follow_redirects=False)
        assert r.status_code == 200, ref
        assert "text/html" in r.headers["content-type"], ref


def test_a_preview_cannot_reach_dotfiles_through_the_redirect(env, local):
    plan(env)
    (env.repo / "web" / ".env").write_text("SECRET=1")
    r = local.get("/.env", headers={"referer": page(env)})
    assert r.status_code == 404
    assert "SECRET" not in r.text


# --------------------------------------------------- the checkout that's tried --
def test_a_worktrees_plan_previews_its_base_branch_not_master(env, local, tmp_path):
    wt = tmp_path / "wt-factory"
    git(env.repo, "worktree", "add", "-q", "-b", "factory", str(wt))
    (wt / "web" / "index.html").write_text("<html>factory page with sign-in</html>")
    plan(env, "workspace: worktrees:factory\n")
    r = local.get(f"/try/{env.plan}/?fixtures=1")
    assert r.status_code == 200
    assert "factory page with sign-in" in r.text
    assert "main page" not in r.text


def test_a_worktrees_plan_whose_base_isnt_checked_out_falls_back_to_repo(env, local):
    plan(env, "workspace: worktrees:nowhere\n")
    r = local.get(f"/try/{env.plan}/")
    assert r.status_code == 200 and "main page" in r.text


def test_a_dir_workspace_is_what_gets_previewed(env, local, tmp_path):
    other = tmp_path / "other"
    (other / "web").mkdir(parents=True)
    (other / "web" / "index.html").write_text("<html>dir copy</html>")
    plan(env, f"workspace: dir:{other}\n")
    r = local.get(f"/try/{env.plan}/")
    assert r.status_code == 200 and "dir copy" in r.text
