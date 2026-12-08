"""Hand-off loop: a Kanban card's state shows on the plan, the owner sees the worker's changes and accepts them."""
import subprocess
from pathlib import Path

import pytest

PLAN = """---
type: plan
repo: {repo}
workspace: dir:{repo}
commit_on_accept: true
---
# Game
Shared contract for every task.

## Ship
id:: ship
card:: t_ship
code:: src/ship.js
accept:: ship tests pass

## Comets
id:: comets
code:: src/comets.js
accept:: comet tests pass

## Hits
id:: hits
needs:: ship, comets
code:: src/hits.js
accept:: hit tests pass

## Curve
id:: curve
kind:: decision
status:: done

Steady: 0.8 s down to 0.3 s after 45 s.

## Ramp
id:: ramp
needs:: curve
code:: src/difficulty.js
accept:: follows the curve
"""


def git(repo, *a):
    return subprocess.run(["git", "-C", str(repo), *a], capture_output=True, text=True, check=True).stdout.strip()


@pytest.fixture()
def env(tmp_path, monkeypatch):
    repo = tmp_path / "game"
    (repo / "src").mkdir(parents=True)
    (repo / "README.md").write_text("game\n")
    git(repo, "init", "-q", "-b", "main")
    git(repo, "-c", "user.email=t@t", "-c", "user.name=t", "add", "-A")
    git(repo, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "init")
    monkeypatch.setenv("GIT_AUTHOR_NAME", "t"); monkeypatch.setenv("GIT_AUTHOR_EMAIL", "t@t")
    monkeypatch.setenv("GIT_COMMITTER_NAME", "t"); monkeypatch.setenv("GIT_COMMITTER_EMAIL", "t@t")
    vault = tmp_path / "vault"
    (vault / "P").mkdir(parents=True)
    (vault / "P" / "Game.md").write_text(PLAN.format(repo=repo))
    from plangraph import overlays, service
    monkeypatch.setattr(service, "VAULT", vault)
    cards = {}
    monkeypatch.setattr(overlays, "kanban_lookup", lambda ids: {i: cards[i] for i in ids if i in cards})
    monkeypatch.setattr(subprocess, "run", _no_hermes(subprocess.run))
    return service, repo, cards


def _no_hermes(real):
    def run(args, *a, **kw):
        if args and args[0] == "hermes":  # never touch real boards from tests
            return subprocess.CompletedProcess(args, 0, "", "")
        return real(args, *a, **kw)
    return run


def card(status):
    return {"board": "b", "title": "Ship", "status": status, "assignee": "builder", "branch": None,
            "completed_at": None, "started_at": None, "result": "", "last_run": None}


def node(v, nid):
    return next(n for n in v["nodes"] if n["id"] == nid)


def test_running_card_shows_on_plan_without_editing_it(env):
    svc, _, cards = env
    cards["t_ship"] = card("running")
    n = node(svc.view("P/Game.md"), "ship")
    assert n["status"] == "idea" and n["eff"] == "active" and not n["ready"]


def test_finished_card_needs_owner_and_does_not_unlock_downstream(env):
    svc, _, cards = env
    cards["t_ship"] = card("done")
    v = svc.view("P/Game.md")
    n = node(v, "ship")
    assert n["eff"] == "review" and n["live"]["worker_done"]
    assert node(v, "hits")["eff"] == "waiting"


def test_changes_lists_only_owned_files(env):
    svc, repo, _ = env
    (repo / "src" / "ship.js").write_text("export const x = 1\n")
    (repo / "src" / "comets.js").write_text("other worker\n")
    ch = svc.changes("P/Game.md", "ship")
    assert [f["file"] for f in ch["files"]] == ["src/ship.js"]
    assert "export const x = 1" in ch["diff"]


def test_accept_marks_done_and_commits_only_owned_files(env):
    svc, repo, cards = env
    cards["t_ship"] = card("done")
    (repo / "src" / "ship.js").write_text("export const x = 1\n")
    (repo / "src" / "comets.js").write_text("other worker, not accepted yet\n")
    r = svc.accept("P/Game.md", "ship")
    assert isinstance(r["commit"], str)
    assert git(repo, "show", "--name-only", "--format=", "HEAD").split() == ["src/ship.js"]
    assert "?? src/comets.js" in git(repo, "status", "--porcelain")
    assert "status:: done" in (svc.VAULT / "P" / "Game.md").read_text().split("## Comets")[0]


def test_brief_carries_project_context_and_full_decision(env):
    svc, _, _ = env
    b = svc.brief("P/Game.md", "ramp")
    assert "Shared contract for every task." in b
    assert "Steady: 0.8 s down to 0.3 s after 45 s." in b
    assert "Do not commit" in b
