"""The code map refreshes itself after work lands.

The map only ever refreshed when dispatch sent a card (map-fresh), so landings and
owner merges — which no card sends — left it stale between dispatches, and relink,
clash and risk ran on an old picture. Now the factory tick keeps it fresh: after each tick,
when the plan has a local repo and its map is behind its base ref (``overlays.graph_rev``
says stale, or there is no map at all), the tick starts the SAME background refresh
dispatch uses — dispatch's helper, one at a time per repo, and it never blocks the tick.
The journal carries the outcome: graph.refreshed (seconds, node count) or
graph.refresh_failed (the error).

Per the engine rule, tests monkeypatch refresh_graph — Graphify is never actually run, not
even on these scratch repos. The kickoff switch (dispatch.MAP_REFRESH_ENABLED) is auto: ON
in production, OFF under the pytest harness, so an ordinary factory tick in any test file
can never start a thread that reaches the real refresh_graph; this file pins it ON for the
tests that exercise the thread, and one test proves the gate keeps an unprepared tick
honest.

Adversarial (from the brief): a refresh already running for the repo starts no second one;
graphify missing leaves the tick working.
"""
import json
import os
import subprocess
import time

import pytest

from plangraph import dispatch, factory, journal, overlays, service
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


def _write_map(source):
    """What a successful refresh leaves behind: the graph file + the rev sidecar pinning the
    map at the repo's current HEAD. Used directly to *pin* a map in tests (not a recorded
    tick-triggered refresh) and inside the fake refresh itself."""
    out = overlays.GRAPHIFY_CACHE / overlays.cache_key(source) / "graphify-out"
    out.mkdir(parents=True, exist_ok=True)
    (out / "graph.json").write_text(json.dumps({"nodes": DEFAULT_NODES, "edges": []}))
    overlays.write_rev_sidecar(source)


# captured at import, before any fixture patches it: the proof test below re-installs the
# REAL refresh_graph to show an ordinary factory tick (no patch, switch auto) reaches
# neither the function nor the cache.
_REAL_REFRESH = overlays.refresh_graph


class Env:
    """A git repo with a plan pointing at it, a redirected Graphify cache and journal, and
    a fake refresh_graph that records its calls and simulates what the real one leaves
    behind (graph file + rev sidecar). The unit under test is ``factory.tick`` — the entry
    point the runner, the web API and the CLI all use — so the refresh fires wherever the
    plan is ticked, not only when dispatch happens to send a card."""

    def __init__(self, repo, vault, cache, state):
        self.repo = repo
        self.vault = vault
        self.cache = cache
        self.state = state

    def commit(self, i):
        _commit(self.repo, i)

    def refresh(self):
        """Pin the map at the repo's current HEAD, exactly what a successful refresh leaves.
        Done directly (not through the recording fake) so it doesn't count as a tick's refresh."""
        _write_map(str(self.repo))

    def plan(self):
        return load_plan(service.VAULT, P)

    def entries(self, kinds):
        return journal.read_entries(P, kinds=kinds)

    def tick(self):
        return factory.tick(P)

    def join(self):
        dispatch.join_map_refresh(timeout=15)


@pytest.fixture()
def env(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "a.py").write_text("A = 1\n")
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "c0")
    vault = tmp_path / "vault"
    (vault / "Projects" / "Demo").mkdir(parents=True)
    state = {"calls": [], "sleep": 0.0, "fail": None}

    def fake_refresh(source, *, ref=None, timeout=180.0):
        call = {"source": source, "ref": ref, "started": time.monotonic()}
        state["calls"].append(call)
        if state["sleep"]:
            time.sleep(state["sleep"])
        if state["fail"]:
            call["finished"] = time.monotonic()
            return {"ok": False, "error": state["fail"]}
        _write_map(source)
        call["finished"] = time.monotonic()
        return {"ok": True, "seconds": 1.25}

    monkeypatch.setattr(service, "VAULT", vault)
    monkeypatch.setattr(overlays, "GRAPHIFY_CACHE", tmp_path / "cache")
    monkeypatch.setattr(overlays, "refresh_graph", fake_refresh)
    # this file exercises the background refresh thread: pin the switch ON (with the fake
    # refresh installed above). Everywhere else the switch is auto — OFF under the pytest
    # harness — so an ordinary tick can never reach the real refresh_graph.
    monkeypatch.setattr(dispatch, "MAP_REFRESH_ENABLED", True)
    monkeypatch.setenv("PLANGRAPH_JOURNAL_DIR", str(tmp_path / "j"))
    overlays._load_graph.cache_clear()
    (vault / P).write_text(PLAN.format(repo=repo))
    yield Env(repo, vault, tmp_path / "cache", state)
    dispatch.join_map_refresh(timeout=15)  # no thread leaks past the test


# ---- the factory tick: the background refresh ----------------------------------
def test_fresh_map_gets_no_refresh(env):
    env.refresh()  # the map describes HEAD
    gr = overlays.graph_rev(str(env.repo))
    assert gr and gr["stale"] is False  # precondition: the map is fresh
    r = env.tick()
    assert r["paused"] is False and "errors" not in r, r
    env.join()
    assert env.state["calls"] == []  # a fresh map never starts a thread
    assert env.entries(["graph.refreshed", "graph.refresh_failed"]) == []


def test_stale_map_is_refreshed_in_the_background_after_a_tick(env):
    env.refresh()  # the map was built at c0
    for i in range(1, 26):
        env.commit(i)  # HEAD is 25 commits ahead of the map
    gr = overlays.graph_rev(str(env.repo))
    assert gr and gr["stale"] is True  # precondition: the map is stale
    env.state["sleep"] = 1.0  # the refresh takes a while, like a real graphify run
    t_start = time.monotonic()
    r = env.tick()
    t_return = time.monotonic()
    assert r["paused"] is False and "errors" not in r, r
    call = env.state["calls"][-1]
    assert t_return - call["started"] < 0.9, (t_return - t_start, "the tick waited for the refresh")
    env.join()
    assert len(env.state["calls"]) == 1, env.state["calls"]  # the tick started exactly one
    e = env.entries(["graph.refreshed"])
    assert len(e) == 1, e
    assert e[0]["seconds"] == 1.25 and e[0]["nodes"] == 2 and e[0]["repo"] == str(env.repo), e[0]
    assert env.entries(["graph.refresh_failed"]) == []
    gr = overlays.graph_rev(str(env.repo))
    assert gr and gr["stale"] is False  # the map caught up with HEAD


def test_no_map_is_refreshed_by_the_tick(env):
    assert overlays.graph_rev(str(env.repo)) is None  # precondition: no map at all
    r = env.tick()
    assert r["paused"] is False and "errors" not in r, r
    env.join()
    assert len(env.state["calls"]) == 1, env.state["calls"]
    e = env.entries(["graph.refreshed"])
    assert len(e) == 1 and e[0]["seconds"] == 1.25 and e[0]["nodes"] == 2, e
    assert env.entries(["graph.refresh_failed"]) == []


def test_a_completed_refresh_is_not_restarted(env):
    # idempotent across ticks: once the map has caught up, a later tick does not refresh again
    env.refresh()
    for i in range(1, 26):
        env.commit(i)  # stale
    r1 = env.tick()
    assert r1["paused"] is False
    env.join()  # the first refresh finishes; the map is now fresh
    assert len(env.state["calls"]) == 1, env.state["calls"]
    gr = overlays.graph_rev(str(env.repo))
    assert gr and gr["stale"] is False
    r2 = env.tick()  # a later tick on the now-fresh map
    assert r2["paused"] is False
    env.join()
    assert len(env.state["calls"]) == 1, env.state["calls"]  # no second refresh
    assert len(env.entries(["graph.refreshed"])) == 1


# ---- adversarial ---------------------------------------------------------------
def test_a_refresh_in_flight_starts_no_second_one(env):
    env.state["sleep"] = 1.0
    r1 = env.tick()
    assert r1["paused"] is False and "errors" not in r1, r1
    # the first refresh is still in flight; a second tick must not start a second thread
    r2 = env.tick()
    assert r2["paused"] is False and "errors" not in r2, r2
    env.join()
    assert len(env.state["calls"]) == 1, env.state["calls"]  # one refresh for one repo
    assert len(env.entries(["graph.refreshed"])) == 1


def test_graphify_missing_is_journaled_and_leaves_the_tick_working(env, monkeypatch):
    # graphify not installed is a broken install (plangraph depends on it): the refresh reports its error, the
    # tick does not feel it, and the journal says what is wrong
    monkeypatch.setattr(overlays, "graphify_installed", lambda: False)
    env.state["fail"] = "graphify not installed"
    r = env.tick()
    assert r["paused"] is False and "errors" not in r, r  # the tick finished cleanly
    env.join()
    e = env.entries(["graph.refresh_failed"])
    assert len(e) == 1 and e[0]["error"] == "graphify not installed", e
    assert env.entries(["graph.refreshed"]) == []


def test_graphify_erroring_is_still_journaled(env):
    env.state["fail"] = "graphify exited 2: parse error"
    r = env.tick()
    assert r["paused"] is False and "errors" not in r, r
    env.join()
    e = env.entries(["graph.refresh_failed"])
    assert len(e) == 1 and "parse error" in e[0]["error"], e


# ---- the repo must be local ---------------------------------------------------
def test_remote_repo_is_untouched(env):
    # a remote repo: no local checkout, no local refresh
    (env.vault / P).write_text(PLAN.format(repo="git@github.com:foo/bar.git"))
    r = env.tick()
    assert r["paused"] is False and "errors" not in r, r
    env.join()
    assert env.state["calls"] == []
    assert env.entries(["graph.refreshed", "graph.refresh_failed"]) == []


# ---- the test-harness gate (an ordinary tick never reaches the real refresh) ----
def test_ordinary_tick_cannot_reach_the_real_refresh(env, monkeypatch):
    # Proof of the gate: an ordinary tick — one that does not monkeypatch refresh_graph and
    # does not enable the switch — must never start the background refresh. Re-install the
    # REAL refresh_graph and restore the switch to auto (None): under the pytest harness the
    # kickoff is off, so a tick against a repo whose map is DUE starts no thread and journals
    # no graph event.
    monkeypatch.setattr(overlays, "refresh_graph", _REAL_REFRESH)
    monkeypatch.setattr(dispatch, "MAP_REFRESH_ENABLED", None)
    assert os.environ.get("PYTEST_CURRENT_TEST"), "the auto gate keys on the pytest harness signal"
    assert overlays.graph_rev(str(env.repo)) is None  # due: no map at all
    threads_before = set(dispatch._MAP_REFRESH_THREADS)
    r = env.tick()
    assert r["paused"] is False and "errors" not in r, r
    env.join()
    assert set(dispatch._MAP_REFRESH_THREADS) - threads_before == set(), "a thread was started"
    assert not env.cache.exists() or list(env.cache.iterdir()) == []  # nothing was written
    assert env.entries(["graph.refreshed", "graph.refresh_failed"]) == []
