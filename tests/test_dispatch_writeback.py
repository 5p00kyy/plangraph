"""Write-back is per-card and the baseline is measured once.

Dispatching 3 lane cards ran the full baseline suite once PER card (~86 s each),
so the call took over 4 minutes. A shell timeout cut the run after card 1 was created but before
card::/worktree:: were written back (they landed in one batched write at the end), leaving a running
card the plan did not know about — and the missing worktree:: made the factory refuse to land the
approved card. Now: card:: and worktree:: are written back the moment each card exists, and the plan's
test command is run once per dispatch, stamped into every brief in the exact shape the probe used to
render.
"""
import json
import subprocess
from pathlib import Path

import pytest

from plangraph.model import load_plan

P = "Projects/Demo/Plan.md"

PLAN = """---
type: plan
repo: {repo}
workspace: worktrees:master
commit_on_accept: true
test: sh {script}
---
# Demo

## Alpha
id:: alpha
code:: a.py
accept:: run: true

## Beta
id:: beta
code:: b.py
accept:: run: true

## Gamma
id:: gamma
code:: c.py
accept:: run: true
"""


def _git(d, *a):
    r = subprocess.run(["git", "-C", str(d), "-c", "user.email=t@t", "-c", "user.name=t", *a],
                       capture_output=True, text=True)
    assert r.returncode == 0, (a, r.stderr)
    return r.stdout.strip()


@pytest.fixture()
def env(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    repo.mkdir()
    for f in ("a.py", "b.py", "c.py"):
        (repo / f).write_text(f"{f[0].upper()} = 1\n")
    _git(repo, "init", "-q", "-b", "master")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "init")
    monkeypatch.setenv("GIT_AUTHOR_NAME", "t")
    monkeypatch.setenv("GIT_AUTHOR_EMAIL", "t@t")
    monkeypatch.setenv("GIT_COMMITTER_NAME", "t")
    monkeypatch.setenv("GIT_COMMITTER_EMAIL", "t@t")
    vault = tmp_path / "vault"
    (vault / "Projects" / "Demo").mkdir(parents=True)
    home = tmp_path / "hermes"
    for cfg in ("config.yaml", "profiles/builder/config.yaml", "profiles/reviewer/config.yaml"):
        f = home / cfg
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text("model: {default: m, provider: lan}\n")
    (home / "kanban" / "boards" / "plans").mkdir(parents=True)
    from plangraph import dispatch, overlays, registry, service
    monkeypatch.setattr(registry, "HERMES", home)
    monkeypatch.setattr(overlays, "HERMES", home)
    monkeypatch.setattr(service, "VAULT", vault)
    monkeypatch.setenv("PLANGRAPH_JOURNAL_DIR", str(tmp_path / "j"))
    # the plan's test command records WHERE it ran, so a test can count runs and check the cwd
    marker = tmp_path / "baseline-runs"
    script = tmp_path / "baseline.sh"
    script.write_text(f'#!/bin/sh\necho "$PWD" >> {marker}\n')
    (vault / P).write_text(PLAN.format(repo=repo, script=script))
    calls = []

    def fake(*args, timeout=60, input=None):
        calls.append({"args": list(args), "input": input})
        return type("R", (), {"returncode": 0, "stdout": json.dumps({"id": f"t_{len(calls):08x}"}), "stderr": ""})()

    monkeypatch.setattr(dispatch, "_hermes", fake)
    return type("E", (), {"calls": calls, "dispatch": dispatch, "service": service, "repo": repo,
                          "vault": vault, "tmp": tmp_path, "marker": marker})()


def _plan(env):
    return load_plan(env.service.VAULT, P)


def _runs(env):
    return env.marker.read_text().splitlines() if env.marker.exists() else []


def test_baseline_measured_once_for_the_whole_dispatch(env):
    r = env.dispatch.dispatch(P, "plans", "builder", dry_run=False, hold=True)
    assert not r["errors"] and len(r["created"]) == 3 and r["plan_written"], r
    runs = _runs(env)
    assert len(runs) == 1, f"the suite ran {len(runs)} times for 3 cards: {runs}"
    wts = {_plan(env).nodes[n].f("worktree").strip() for n in ("alpha", "beta", "gamma")}
    assert runs[0].strip() in wts  # measured in a card worktree — all three fork off the same tip
    for c in env.calls:
        assert "Baseline at hand-off: exit 0" in c["input"]
        assert "(baseline is measured when the card is created)" not in c["input"]
    # the stamped line is what _baseline() journals (same shape the probe used to render)
    from plangraph import journal
    ev = journal.read_entries(P, kinds=["card.dispatched"])
    assert len(ev) == 3 and all(e["baseline"] and e["baseline"]["exit"] == 0 for e in ev)


def test_cut_short_run_leaves_the_plan_knowing_every_card_it_created(env):
    # the shell timeout kills the run after card 1 exists, before card 2 is created:
    # everything the board knows about, the plan must know about too
    real_fake = env.dispatch._hermes

    def cut_short(*args, **kw):
        if len(env.calls) >= 1:
            raise SystemExit(130)
        return real_fake(*args, **kw)

    env.dispatch._hermes = cut_short
    with pytest.raises(SystemExit):
        env.dispatch.dispatch(P, "plans", "builder", dry_run=False, hold=True)
    plan = _plan(env)
    a = plan.nodes["alpha"]
    assert a.f("card") == "t_00000001"
    wt = a.f("worktree").strip()
    assert wt and Path(wt).is_dir()  # the factory finds a usable workspace for the card that was cut short
    for nid in ("beta", "gamma"):
        assert plan.nodes[nid].f("card") == ""  # their cards were never created
        assert plan.nodes[nid].f("worktree") == ""


def test_plain_workspace_baseline_once_and_cards_written_back(env):
    # no worktrees: the baseline is measured once in the repo, and card:: (no worktree::) lands per card
    (env.vault / P).write_text(PLAN.format(repo=env.repo, script=env.tmp / "baseline.sh").replace(
        "workspace: worktrees:master\n", ""))
    r = env.dispatch.dispatch(P, "plans", "builder", dry_run=False, hold=True)
    assert not r["errors"] and len(r["created"]) == 3 and r["plan_written"], r
    runs = _runs(env)
    assert len(runs) == 1
    assert runs[0].strip() == str(env.repo)  # measured in the repo, where the brief probes
    plan = _plan(env)
    for nid in ("alpha", "beta", "gamma"):
        assert plan.nodes[nid].f("card").startswith("t_")
        assert plan.nodes[nid].f("worktree") == ""
