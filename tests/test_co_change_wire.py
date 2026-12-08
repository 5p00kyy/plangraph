"""Co-change history feeds clash detection through the service layer.

Found by an audit: `analysis.analyse` accepts the `co_change` overlay, but
`service.view` and `service.apply` never passed one, so the third soft clash signal
never fired in any view or edit preview. Both calls now pass the overlays co-change
callable for the plan's repo.

Adversarial: a repo whose two tasks' files changed together in 2 commits yields a
soft conflict with signal == 'co-change'; a repo with no history yields none and no error.
"""
import subprocess
from pathlib import Path

import pytest

PLAN_REL = "Projects/Demo/CoChange.md"

PLAN_TEXT = """---
type: plan
repo: <REPO>
---
# Co-change wiring

## First task
id:: alpha
status:: active
code:: a.py
accept:: it reads cleanly

## Second task
id:: beta
status:: active
code:: b.py
accept:: it reads cleanly
"""


def git(cwd, *args):
    r = subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True)
    assert r.returncode == 0, f"git {' '.join(args)} failed: {r.stderr.strip()}"
    return r.stdout.strip()


def _vault(tmp_path, repo) -> Path:
    vault = tmp_path / "vault"
    d = vault / "Projects" / "Demo"
    d.mkdir(parents=True)
    (vault / ".plangraph-scratch").write_text("")
    (d / "CoChange.md").write_text(PLAN_TEXT.replace("<REPO>", str(repo)))
    return vault


@pytest.fixture()
def pair_svc(tmp_path, monkeypatch):
    """A repo where a.py and b.py changed together in two non-merge commits, and a
    plan whose two open leaves own one file each — the adversarial shape."""
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    git(repo, "config", "user.email", "tester@example.com")
    git(repo, "config", "user.name", "Tester")
    (repo / "a.py").write_text("a = 1\n")
    (repo / "b.py").write_text("b = 1\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "add both files together")
    (repo / "a.py").write_text("a = 2\n")
    (repo / "b.py").write_text("b = 2\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "change both files together again")
    from plangraph import service
    monkeypatch.setattr(service, "VAULT", _vault(tmp_path, repo))
    return service


def _co_change_conflicts(v):
    return [c for c in v["conflicts"] if c.get("signal") == "co-change"]


def test_view_reports_the_co_change_conflict(pair_svc):
    """Two leaves whose files share real commit history land in the same wave:
    view() surfaces one soft co-change conflict between them."""
    v = pair_svc.view(PLAN_REL)
    clashes = _co_change_conflicts(v)
    assert len(clashes) == 1
    c = clashes[0]
    assert {c["a"], c["b"]} == {"alpha", "beta"}
    assert c["kind"] == "soft"
    assert c["score"] >= 1.0
    assert ["a.py", "b.py"] in c["files"]
    # no other conflict (no shared anchors, no code graph in this repo's cache)
    assert v["conflicts"] == clashes
    # ranking-only: both leaves still land, in one wave, neither deferred
    wave = next(w for w in v["waves"] if "alpha" in w["nodes"])
    assert "beta" in wave["nodes"]
    assert [d["node"] for d in wave["deferred"]] == []


def test_apply_preview_passes_the_co_change_overlay(pair_svc, monkeypatch):
    """service.apply's preview analysis carries the co-change callable (the
    a second un-wired call); the internal before-view still runs overlay-free."""
    real = pair_svc.analyse
    seen = []

    def spy(plan, *a, **kw):
        seen.append(kw.get("co_change"))
        return real(plan, *a, **kw)

    monkeypatch.setattr(pair_svc, "analyse", spy)
    res = pair_svc.apply(PLAN_REL, [{"op": "status", "node": "alpha", "value": "review"}], dry_run=True)
    assert res["dry_run"] is True
    assert len(seen) == 2
    assert seen[0] is None  # the before-view runs with overlays off
    co = seen[1]
    assert callable(co)
    r = co(["a.py"], ["b.py"])
    assert r["score"] >= 1.0
    assert ["a.py", "b.py"] in r["files"]
    assert co(["a.py"], ["c.py"])["score"] == 0.0  # no shared history: no signal


def test_a_repo_with_no_history_yields_no_conflict_and_no_error(tmp_path, monkeypatch):
    """A plain directory with files but no git history: view() returns cleanly with
    no co-change conflict (a missing overlay means no signal, never an error)."""
    repo = tmp_path / "bare"
    repo.mkdir()
    (repo / "a.py").write_text("a = 1\n")
    (repo / "b.py").write_text("b = 2\n")
    from plangraph import service
    monkeypatch.setattr(service, "VAULT", _vault(tmp_path, repo))
    v = service.view(PLAN_REL)
    assert _co_change_conflicts(v) == []
    assert not [c for c in v["conflicts"] if {c["a"], c["b"]} == {"alpha", "beta"}]
