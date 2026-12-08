"""Dispatch keeps the code map fresh without anyone asking.

Once only the web button ran overlays.refresh_graph, so plans with a local
`repo:` that had no (or stale) map ran clash and risk blind. Now: a card sent by dispatch for
a plan whose map is stale or missing starts a refresh in a BACKGROUND thread — the dispatch
never blocks on it and never fails because of it — and the journal carries the outcome:
graph.refreshed (seconds, node count) or graph.refresh_failed (the error). And `analyse` tells
the truth up front: `no-code-map` when a local repo has code but no map in the cache, and
`stale-code-map` when the map's recorded rev is more than 20 commits behind repo HEAD.

Adversarial (from the brief): graphify not installed leaves the dispatch working and the
warning honest. Per the engine rule, tests monkeypatch refresh_graph — Graphify is never
actually run, not even on these scratch repos. The kickoff switch
(dispatch.MAP_REFRESH_ENABLED) is auto: ON in production, OFF under the pytest harness, so an
ordinary dispatch test in any file can never start a thread that reaches the real
refresh_graph; this file pins it ON for the tests that exercise the thread, and one test
proves the gate keeps an unprepared dispatch honest.
"""
import json
import os
import subprocess
import time

import pytest

from plangraph import dispatch, journal, overlays, registry, service
from plangraph.analysis import analyse
from plangraph.model import load_plan

P = "Projects/Demo/Plan.md"

PLAN = """---
type: plan
repo: {repo}
---
# Demo

## Build
id:: build
accept:: run: true

## Ship
id:: ship
accept:: run: true
"""

# what a refreshed graph.json looks like to the cache loader: two nodes in one file
DEFAULT_NODES = [
    {"id": "a.py::A", "source_file": "a.py"},
    {"id": "a.py::b", "source_file": "a.py"},
]


def _git(d, *a):
    r = subprocess.run(["git", "-C", str(d), "-c", "user.email=t@t", "-c", "user.name=t", *a],
                       capture_output=True, text=True)
    assert r.returncode == 0, (a, r.stderr)
    return r.stdout.strip()


def _commit(repo, i):
    (repo / f"f{i}.py").write_text(f"F{i} = {i}\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", f"c{i}")


# Captured at import, before any fixture patches it: the proof test below re-installs the
# REAL refresh_graph to show an ordinary dispatch test (no patch, switch auto) reaches
# neither the function nor the cache.
_REAL_REFRESH = overlays.refresh_graph


class Env:
    """A git repo with a plan pointing at it, a fake hermes, a redirected Graphify cache and
    journal, and a fake refresh_graph that records its calls and simulates what the real one
    leaves behind (graph file + rev sidecar)."""

    def __init__(self, repo, vault, cache, state):
        self.repo = repo
        self.vault = vault
        self.cache = cache
        self.state = state

    def commit(self, i):
        _commit(self.repo, i)

    def refresh(self):
        """Pin the map at the repo's current HEAD, exactly what a successful refresh leaves."""
        return overlays.refresh_graph(str(self.repo))

    def plan(self):
        return load_plan(service.VAULT, P)

    def entries(self, kinds):
        return journal.read_entries(P, kinds=kinds)

    def run(self, **kw):
        kw.setdefault("dry_run", False)
        kw.setdefault("hold", True)
        return dispatch.dispatch(P, "plans", "builder", **kw)

    def join(self):
        dispatch.join_map_refresh(timeout=15)


@pytest.fixture()
def env(tmp_path, monkeypatch):
    dispatch._MAP_FAILED_LOGGED.clear()
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "a.py").write_text("A = 1\n")
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "c0")
    vault = tmp_path / "vault"
    (vault / "Projects" / "Demo").mkdir(parents=True)
    home = tmp_path / "hermes"
    for cfg in ("config.yaml", "profiles/builder/config.yaml", "profiles/reviewer/config.yaml"):
        f = home / cfg
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text("model: {default: m, provider: lan}\n")
    (home / "kanban" / "boards" / "plans").mkdir(parents=True)
    state = {"calls": [], "sleep": 0.0, "fail": None}

    def fake_refresh(source, *, ref=None, timeout=180.0):
        call = {"source": source, "ref": ref, "started": time.monotonic()}
        state["calls"].append(call)
        if state["sleep"]:
            time.sleep(state["sleep"])
        if state["fail"]:
            call["finished"] = time.monotonic()
            return {"ok": False, "error": state["fail"]}
        out = overlays.GRAPHIFY_CACHE / overlays.cache_key(source) / "graphify-out"
        out.mkdir(parents=True, exist_ok=True)
        (out / "graph.json").write_text(json.dumps({"nodes": DEFAULT_NODES, "edges": []}))
        overlays.write_rev_sidecar(source)
        call["finished"] = time.monotonic()
        return {"ok": True, "seconds": 1.25}

    hermes_calls = []

    def fake_hermes(*args, timeout=60, input=None):
        hermes_calls.append(list(args))
        return type("R", (), {"returncode": 0,
                              "stdout": json.dumps({"id": f"t_{len(hermes_calls):08x}"}),
                              "stderr": ""})()

    monkeypatch.setattr(registry, "HERMES", home)
    monkeypatch.setattr(overlays, "HERMES", home)
    monkeypatch.setattr(service, "VAULT", vault)
    monkeypatch.setattr(overlays, "GRAPHIFY_CACHE", tmp_path / "cache")
    monkeypatch.setattr(overlays, "refresh_graph", fake_refresh)
    monkeypatch.setattr(dispatch, "_hermes", fake_hermes)
    # this file exercises the background refresh thread: pin the switch ON (with the fake
    # refresh installed above). Everywhere else the switch is auto — OFF under the pytest
    # harness — so an ordinary dispatch test can never reach the real refresh_graph.
    monkeypatch.setattr(dispatch, "MAP_REFRESH_ENABLED", True)
    monkeypatch.setenv("PLANGRAPH_JOURNAL_DIR", str(tmp_path / "j"))
    overlays._load_graph.cache_clear()
    (vault / P).write_text(PLAN.format(repo=repo))
    yield Env(repo, vault, tmp_path / "cache", state)
    dispatch.join_map_refresh(timeout=15)  # no thread leaks past the test


# ---- dispatch: the background refresh -----------------------------------------
def test_fresh_map_gets_no_refresh(env):
    env.refresh()  # the map describes HEAD
    gr = overlays.graph_rev(str(env.repo))
    assert gr and gr["stale"] is False  # precondition: the map is fresh
    # a fresh map never starts a thread — checked directly and through a full dispatch
    assert dispatch.kickoff_map_refresh(P, str(env.repo), env.plan()) is False
    r = env.run()
    assert not r["errors"] and len(r["created"]) == 2, r
    env.join()
    assert len(env.state["calls"]) == 1, env.state["calls"]  # only the manual pin
    assert env.entries(["graph.refreshed", "graph.refresh_failed"]) == []


def test_stale_map_is_refreshed_in_the_background(env):
    env.refresh()  # the map was built at c0
    for i in range(1, 26):
        env.commit(i)  # HEAD is 25 commits ahead of the map
    gr = overlays.graph_rev(str(env.repo))
    assert gr and gr["stale"] is True  # precondition: the map is stale
    env.state["sleep"] = 1.0  # the refresh takes a while, like a real graphify run
    t_start = time.monotonic()
    r = env.run()
    t_return = time.monotonic()
    # the dispatch sent the cards and did not wait for the refresh
    assert not r["errors"] and len(r["created"]) == 2, r
    call = env.state["calls"][-1]
    assert t_return - call["started"] < 0.9, (t_return - t_start, "the dispatch waited for the refresh")
    env.join()
    assert len(env.state["calls"]) == 2, env.state["calls"]  # the dispatch started exactly one
    e = env.entries(["graph.refreshed"])
    assert len(e) == 1, e
    assert e[0]["seconds"] == 1.25 and e[0]["nodes"] == 2 and e[0]["repo"] == str(env.repo), e[0]
    assert env.entries(["graph.refresh_failed"]) == []
    gr = overlays.graph_rev(str(env.repo))
    assert gr and gr["stale"] is False  # the map caught up with HEAD


def test_no_map_dispatch_refreshes_and_the_warning_clears(env):
    plan = env.plan()
    got = [c for c in analyse(plan).checks if c["code"] == "no-code-map"]
    assert len(got) == 1, got  # before the dispatch, the analysis says the map is missing
    r = env.run()
    assert not r["errors"] and len(r["created"]) == 2, r
    env.join()
    assert len(env.state["calls"]) == 1
    e = env.entries(["graph.refreshed"])
    assert len(e) == 1 and e[0]["seconds"] == 1.25 and e[0]["nodes"] == 2, e
    # the map now exists and is fresh: the warning is gone
    checks = [c for c in analyse(env.plan()).checks
              if c["code"] in ("no-code-map", "stale-code-map")]
    assert checks == []


def test_failed_refresh_never_breaks_the_dispatch(env):
    # graphify is installed but errors: the refresh reports its error, the dispatch does not feel it
    env.state["fail"] = "graphify exited 2: parse error"
    r = env.run()
    assert not r["errors"] and len(r["created"]) == 2, r
    env.join()
    e = env.entries(["graph.refresh_failed"])
    assert len(e) == 1, e
    assert "parse error" in e[0]["error"], e[0]
    assert env.entries(["graph.refreshed"]) == []
    # the map is still absent: the warning stays honest
    got = [c for c in analyse(env.plan()).checks if c["code"] == "no-code-map"]
    assert len(got) == 1, got
    # and the next dispatch retries: the dead thread never blocks the due-refresh check
    # (reset the plan so the dispatch sends the cards again: what must hold is that a failed
    # refresh leaves no state that keeps future dispatches from retrying)
    (env.vault / P).write_text(PLAN.format(repo=env.repo))
    r = env.run()
    assert not r["errors"] and len(r["created"]) == 2, r
    env.join()
    assert len(env.state["calls"]) == 2          # it retried ...
    assert len(env.entries(["graph.refresh_failed"])) == 1     # ... but the same failure is journaled once per process
    # a different error for the same repo is news again
    env.state["fail"] = "graphify timed out after 600s"
    (env.vault / P).write_text(PLAN.format(repo=env.repo))
    env.run()
    env.join()
    assert [e["error"] for e in env.entries(["graph.refresh_failed"])][-1].startswith("graphify timed out")


def test_graphify_not_installed_is_journaled_as_a_failure(env, monkeypatch):
    # graphify is a dependency of plangraph: a box that cannot find it has a broken install, and the journal says so
    monkeypatch.setattr(overlays, "graphify_installed", lambda: False)
    env.state["fail"] = "graphify not installed"
    r = env.run()
    assert not r["errors"] and len(r["created"]) == 2, r     # the dispatch itself is not blocked
    env.join()
    assert len(env.state["calls"]) == 1                      # it still tried
    failed = env.entries(["graph.refresh_failed"])
    assert len(failed) == 1 and failed[0]["error"] == "graphify not installed", failed


def test_graphify_not_installed_is_journaled_once_not_every_tick(env):
    env.state["fail"] = "graphify not installed"
    env.run()
    env.join()
    (env.vault / P).write_text(PLAN.format(repo=env.repo))
    env.run()
    env.join()
    assert len(env.state["calls"]) == 2                      # it keeps trying ...
    assert len(env.entries(["graph.refresh_failed"])) == 1   # ... but the plan's journal is not flooded


def test_graphify_installed_but_failing_still_journals(env):
    env.state["fail"] = "graphify exited 2: parse error"
    env.run()
    env.join()
    assert len(env.entries(["graph.refresh_failed"])) == 1


def test_a_refresh_in_flight_is_not_started_twice(env):
    env.state["sleep"] = 1.0
    r1 = env.run()
    assert not r1["errors"] and len(r1["created"]) == 2, r1
    # the first refresh is still in flight; a second dispatch must not start a second thread
    (env.vault / P).write_text(PLAN.format(repo=env.repo))
    r2 = env.run()
    assert not r2["errors"] and len(r2["created"]) == 2, r2
    env.join()
    assert len(env.state["calls"]) == 1, env.state["calls"]  # one refresh for one repo
    assert len(env.entries(["graph.refreshed"])) == 1


def test_remote_repo_is_untouched_by_dispatch(env):
    # a remote repo: no local checkout, no local refresh
    (env.vault / P).write_text(PLAN.format(repo="git@github.com:foo/bar.git"))
    r = env.run()
    assert not r["errors"] and len(r["created"]) == 2, r
    env.join()
    assert env.state["calls"] == []
    assert env.entries(["graph.refreshed", "graph.refresh_failed"]) == []


def test_dry_run_never_refreshes(env):
    r = env.run(dry_run=True)
    assert r["dry_run"] is True and not r["errors"]
    env.join()
    assert env.state["calls"] == []  # no thread was started at all
    assert env.entries(["graph.refreshed", "graph.refresh_failed"]) == []


# ---- the test-harness gate (an ordinary test never reaches the real refresh) ----
def test_switch_pins_off_blocks_a_due_refresh(env, monkeypatch):
    # the pinned switch beats the auto: with False the kickoff refuses before any thread
    # exists — even with the fake refresh ready and the map due
    monkeypatch.setattr(dispatch, "MAP_REFRESH_ENABLED", False)
    assert overlays.graph_rev(str(env.repo)) is None  # due: no map at all
    assert dispatch._map_refresh_due(str(env.repo), None) is True
    assert dispatch.kickoff_map_refresh(P, str(env.repo), env.plan()) is False
    env.join()
    assert env.state["calls"] == []
    assert env.entries(["graph.refreshed", "graph.refresh_failed"]) == []


def test_ordinary_dispatch_cannot_reach_the_real_refresh(env, monkeypatch):
    # Proof of the gate: an ordinary dispatch test — one that does not monkeypatch
    # refresh_graph and does not enable the switch — must never start the background
    # refresh. Re-install the REAL refresh_graph and restore the switch to auto (None):
    # under the pytest harness the kickoff is off, so a full dispatch against a repo whose
    # map is DUE creates every card, starts no thread, writes nothing into the (tmp)
    # Graphify cache and journals no graph event.
    monkeypatch.setattr(overlays, "refresh_graph", _REAL_REFRESH)
    monkeypatch.setattr(dispatch, "MAP_REFRESH_ENABLED", None)
    assert os.environ.get("PYTEST_CURRENT_TEST"), "the auto gate keys on the pytest harness signal"
    # the map really is due: nothing for this repo in the cache
    assert overlays.graph_rev(str(env.repo)) is None
    assert dispatch._map_refresh_due(str(env.repo), None) is True
    threads_before = set(dispatch._MAP_REFRESH_THREADS)
    r = env.run()
    assert not r["errors"] and len(r["created"]) == 2, r
    env.join()
    assert set(dispatch._MAP_REFRESH_THREADS) - threads_before == set(), "a thread was started"
    assert not env.cache.exists() or list(env.cache.iterdir()) == []  # nothing was written
    assert env.entries(["graph.refreshed", "graph.refresh_failed"]) == []
    assert dispatch.kickoff_map_refresh(P, str(env.repo), env.plan()) is False


# ---- analyse: the honest warnings ---------------------------------------------
class AEnv:
    def __init__(self, tmp, repo, cache):
        self.tmp = tmp
        self.repo = repo
        self.cache = cache
        self.vault = tmp / "vault"
        (self.vault / "P").mkdir(parents=True, exist_ok=True)
        self._write_plan(repo)

    def _write_plan(self, repo):
        (self.vault / "P" / "a.md").write_text(
            f"---\ntype: plan\nrepo: {repo}\n---\n# P\n\n## T1\nid:: t1\naccept:: run: true\n")

    def plan(self):
        return load_plan(self.vault, "P/a.md")

    def checks(self, *codes):
        return [c for c in analyse(self.plan()).checks if c["code"] in codes]

    def commit(self, i):
        _commit(self.repo, i)

    def pin(self):
        """A map at the repo's current HEAD, written the way a refresh leaves it."""
        out = self.cache / overlays.cache_key(str(self.repo)) / "graphify-out"
        out.mkdir(parents=True, exist_ok=True)
        (out / "graph.json").write_text(json.dumps({"nodes": DEFAULT_NODES, "edges": []}))
        overlays.write_rev_sidecar(str(self.repo))


_REAL_GRAPHIFY_INSTALLED = overlays.graphify_installed


@pytest.fixture()
def aenv(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "a.py").write_text("A = 1\n")
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "c0")
    cache = tmp_path / "cache"
    monkeypatch.setattr(overlays, "GRAPHIFY_CACHE", cache)
    monkeypatch.setenv("PLANGRAPH_JOURNAL_DIR", str(tmp_path / "j"))
    overlays._load_graph.cache_clear()
    yield AEnv(tmp_path, repo, cache)
    overlays._load_graph.cache_clear()


def test_no_map_warns_no_code_map(aenv):
    got = aenv.checks("no-code-map", "stale-code-map")
    assert len(got) == 1, got
    c = got[0]
    assert c["code"] == "no-code-map" and c["severity"] == "warn" and c["node"] is None
    assert str(aenv.repo) in c["msg"], c["msg"]


def test_fresh_map_is_quiet(aenv):
    aenv.pin()
    assert aenv.checks("no-code-map", "stale-code-map") == []


def test_map_more_than_20_commits_behind_warns(aenv):
    aenv.pin()
    for i in range(1, 22):
        aenv.commit(i)  # 21 commits behind HEAD
    got = aenv.checks("no-code-map", "stale-code-map")
    assert len(got) == 1, got
    c = got[0]
    assert c["code"] == "stale-code-map" and c["severity"] == "warn" and c["node"] is None
    assert "21" in c["msg"], c["msg"]
    assert "20" in c["msg"], c["msg"]  # the limit, so the owner knows the bar


def test_map_exactly_20_commits_behind_is_quiet(aenv):
    # the brief says MORE than 20 commits: at the limit the map is still usable
    aenv.pin()
    for i in range(1, 21):
        aenv.commit(i)  # exactly 20 commits behind HEAD
    assert aenv.checks("no-code-map", "stale-code-map") == []


def test_map_with_no_recorded_rev_is_quiet(aenv):
    # a map predating rev pinning: staleness cannot be judged from commits — no guess
    out = aenv.cache / overlays.cache_key(str(aenv.repo)) / "graphify-out"
    out.mkdir(parents=True, exist_ok=True)
    (out / "graph.json").write_text(json.dumps({"nodes": DEFAULT_NODES, "edges": []}))
    assert aenv.checks("no-code-map", "stale-code-map") == []


def test_missing_repo_gets_no_map_warnings(aenv):
    # the repo path does not exist: repo-missing already says that, the map checks stay quiet
    aenv._write_plan(aenv.tmp / "does-not-exist")
    assert aenv.checks("no-code-map", "stale-code-map") == []


def test_remote_repo_gets_no_map_warnings(aenv):
    # a remote repo has no local map to speak of
    aenv._write_plan("git@github.com:foo/bar.git")
    assert aenv.checks("no-code-map", "stale-code-map") == []


# ---- both sides of "the repo has code" (the no-code-map rule) ---------------------
def test_codeless_dir_gets_no_code_map_warning(aenv):
    # the gaps-surface case: an existing EMPTY dir (not even a git repo) has no code to map —
    # the plan stays clean instead of warning (the gaps check says what is missing there)
    empty = aenv.tmp / "empty-repo"
    empty.mkdir()
    aenv._write_plan(empty)
    assert aenv.checks("no-code-map", "stale-code-map") == []


def test_docs_only_dir_gets_no_code_map_warning(aenv):
    # docs and tooling are not code: a README-only checkout has nothing for the map to do
    docs = aenv.tmp / "docs-repo"
    docs.mkdir()
    (docs / "README.md").write_text("# words, not code\n")
    aenv._write_plan(docs)
    assert aenv.checks("no-code-map", "stale-code-map") == []


def test_non_git_dir_with_code_gets_no_code_map_warning(aenv):
    # the other side of the rule, off git: a plain dir holding a source file has code a
    # refresh would map, so with no map the warning is honest
    loose = aenv.tmp / "loose-repo"
    loose.mkdir()
    (loose / "thing.py").write_text("X = 1\n")
    aenv._write_plan(loose)
    got = aenv.checks("no-code-map")
    assert len(got) == 1 and got[0]["severity"] == "warn", got
    assert "no code map yet" in got[0]["msg"], got[0]["msg"]


# ---- graphify itself cannot be found: plangraph needs it, so the install is broken and that is a warning ----
def test_no_map_and_no_graphify_is_a_warning_that_points_at_the_doctor(aenv, monkeypatch):
    monkeypatch.setattr(overlays, "graphify_installed", lambda: False)
    got = aenv.checks("no-code-map")
    assert len(got) == 1 and got[0]["severity"] == "warn", got
    msg = got[0]["msg"]
    assert "plangraph's install is missing graphify" in msg and "clash and risk" in msg, msg
    assert "plangraph hermes doctor" in msg, msg
    assert "optional" not in msg and "work without it" not in msg and "Refresh the map" not in msg, msg


def test_no_map_with_graphify_installed_warns_to_refresh(aenv):
    assert _REAL_GRAPHIFY_INSTALLED(), "graphify is a dependency of plangraph and must be installed for the tests"
    got = aenv.checks("no-code-map")
    assert len(got) == 1 and got[0]["severity"] == "warn" and "Refresh the map" in got[0]["msg"], got


def test_graphify_installed_follows_the_which_lookup(monkeypatch, tmp_path):
    import shutil
    import sys
    monkeypatch.delenv("PLANGRAPH_GRAPHIFY", raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))          # no ~/.local/bin/graphify under it
    monkeypatch.setattr(sys, "executable", str(tmp_path / "bin" / "python"))   # and none beside this Python
    monkeypatch.setattr(shutil, "which", lambda cmd, *a, **k: None)
    assert _REAL_GRAPHIFY_INSTALLED() is False
    monkeypatch.setattr(shutil, "which", lambda cmd, *a, **k: "/usr/bin/graphify" if cmd in ("graphify", "/usr/bin/graphify") else None)
    assert _REAL_GRAPHIFY_INSTALLED() is True


def test_a_missing_graphify_reaches_worth_fixing_counts(aenv, monkeypatch):
    # the web lists checks whose severity is not info under "Worth fixing": a missing graphify belongs there
    monkeypatch.setattr(overlays, "graphify_installed", lambda: False)
    assert [c["severity"] for c in analyse(aenv.plan()).checks if c["code"] == "no-code-map"] == ["warn"]
