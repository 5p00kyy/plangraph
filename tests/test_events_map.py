"""The events stream carries the plan's code map state: it fires when a map rebuild starts and
when a new one lands (data.map: the map's rev + a rebuilding flag), so the page can show
'Rebuilding the code map…' and reload without touching a plan file.
"""
import json
import os
import queue
import subprocess
import threading
import time

import pytest
from fastapi.testclient import TestClient

from plangraph import api, dispatch, overlays, service

PLAN = "Projects/Demo/Plan.md"
ORIGIN = {"Origin": "http://testserver"}       # TestClient's Host is `testserver`


def _git(repo, *a, check=True):
    return subprocess.run(["git", "-C", str(repo), *a], capture_output=True, text=True, check=check)


def _commit(repo, msg):
    (repo / "main.py").write_text(f"x = {msg}\n")
    _git(repo, "-c", "user.email=t@t", "-c", "user.name=t", "add", "-A")
    _git(repo, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", msg)


@pytest.fixture()
def env(tmp_path, monkeypatch):
    vault = tmp_path / "vault"
    (vault / "Projects" / "Demo").mkdir(parents=True)
    monkeypatch.setattr(service, "VAULT", vault)
    monkeypatch.setattr(overlays, "GRAPHIFY_CACHE", tmp_path / "cache")
    monkeypatch.setenv("PLANGRAPH_JOURNAL_DIR", str(tmp_path / "journal"))
    monkeypatch.setenv("PLANGRAPH_HOST", "127.0.0.1")
    monkeypatch.delenv("PLANGRAPH_TOKEN", raising=False)
    repo = tmp_path / "code"
    repo.mkdir()
    (repo / "main.py").write_text("x = 1\n")
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "add", "-A")
    _git(repo, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "init")
    return type("E", (), {"vault": vault, "repo": repo, "plan": PLAN})()


def head(env):
    return _git(env.repo, "rev-parse", "HEAD").stdout.strip()


def write_map(env):
    """The fake finished map: a graph.json in the cache's place, and the rev sidecar pinned to HEAD."""
    d = overlays.GRAPHIFY_CACHE / overlays.cache_key(str(env.repo)) / "graphify-out"
    d.mkdir(parents=True, exist_ok=True)
    (d / "graph.json").write_text("{}\n")
    assert overlays.write_rev_sidecar(str(env.repo)) is not None


def repo_key(env):
    return os.path.realpath(os.path.expanduser(str(env.repo)))


def make_plan(env, repo=True):
    meta = f"repo: {env.repo}\n" if repo else ""
    (env.vault / env.plan).write_text(
        f"---\ntype: plan\ntitle: Demo\n{meta}---\n"
        "id:: demo\nstatus:: pending\ndone:: false\n")


@pytest.fixture()
def local():
    return TestClient(api.app, client=("127.0.0.1", 50000))


class Stream:
    """An /api/events stream read into a queue from a background thread."""

    def __init__(self, client, plan):
        self.q: "queue.Queue[str]" = queue.Queue()
        threading.Thread(target=self._read, args=(client, plan), daemon=True).start()

    def _read(self, client, plan):
        with client.stream("GET", "/api/events", params={"path": plan}) as r:
            assert r.status_code == 200
            for line in r.iter_lines():
                self.q.put(line)

    def event(self, timeout=20.0) -> tuple[str, dict]:
        """The next (name, data) frame, comments and keepalives skipped. Raises on silence."""
        name, data = None, None
        end = time.time() + timeout
        while True:
            try:
                line = self.q.get(timeout=end - time.time())
            except queue.Empty:
                raise TimeoutError("the events stream went quiet")
            if line.startswith("event: "):
                name, data = line[len("event: "):].strip(), None
            elif line.startswith("data: "):
                data = json.loads(line[len("data: "):] or "{}")
            elif line == "" and name is not None:
                return name, data or {}

    def wait_for(self, pred, timeout=20.0):
        """Events until one satisfies pred(name, data) — intermediate frames (a tick landing
        between two of your state changes) are consumed, not failed on."""
        deadline = time.time() + timeout
        while True:
            remaining = deadline - time.time()
            if remaining <= 0:
                raise TimeoutError("the events stream never reached the wanted state")
            name, data = self.event(timeout=remaining)
            if pred(name, data):
                return name, data


# -------------------------------------------------------------------- the stream --
def test_hello_carries_the_map_rev_and_no_rebuild(env, local):
    make_plan(env)
    write_map(env)
    s = Stream(local, env.plan)
    name, data = s.event()
    assert name == "hello"
    assert data["map"] == {"rev": head(env), "refreshing": False}


def test_changed_fires_when_a_rebuild_starts_and_when_the_new_map_lands(env, local):
    make_plan(env)
    write_map(env)
    s = Stream(local, env.plan)
    s.event()                                   # hello
    # the button's rebuild starts in this process: the flag flips and the page is told
    api._MAP_REBUILDING.add(repo_key(env))
    name, data = s.wait_for(lambda n, d: d["map"]["refreshing"])
    assert name == "changed"
    assert data["map"] == {"rev": head(env), "refreshing": True}
    # the rebuild finishes: new commit, the new sidecar lands, the flag clears — the page reloads
    _commit(env.repo, "more work")
    write_map(env)
    api._MAP_REBUILDING.discard(repo_key(env))
    name, data = s.wait_for(lambda n, d: d["map"]["rev"] == head(env) and not d["map"]["refreshing"])
    assert name == "changed"
    assert data["map"] == {"rev": head(env), "refreshing": False}


def test_the_landing_refresh_thread_counts_as_refreshing(env, local):
    make_plan(env)
    write_map(env)
    s = Stream(local, env.plan)
    s.event()                                   # hello
    # the factory's landing refresh runs on dispatch's background thread
    t = threading.Thread(target=time.sleep, args=(10,), daemon=True)
    t.start()
    dispatch._MAP_REFRESH_THREADS[repo_key(env)] = t
    try:
        s.wait_for(lambda n, d: d["map"]["refreshing"])
    finally:
        dispatch._MAP_REFRESH_THREADS.pop(repo_key(env), None)
    s.wait_for(lambda n, d: not d["map"]["refreshing"] and d["map"]["rev"] == head(env))


def test_refresh_graph_route_marks_the_rebuild_while_it_runs(env, local, monkeypatch):
    make_plan(env)
    write_map(env)
    s = Stream(local, env.plan)
    s.event()                                   # hello
    started, release, done = threading.Event(), threading.Event(), {}

    def fake_refresh(path):
        started.set()
        release.wait(10)
        return {"ok": True}

    monkeypatch.setattr(service, "refresh_code_graph", fake_refresh)
    p = threading.Thread(
        target=lambda: done.update(r=local.post("/api/refresh-graph", json={"path": env.plan},
                                               headers=ORIGIN)), daemon=True)
    p.start()
    assert started.wait(10), "the route never started the refresh"
    s.wait_for(lambda n, d: d["map"]["refreshing"])
    release.set()
    p.join(15)
    assert done["r"].status_code == 200
    s.wait_for(lambda n, d: not d["map"]["refreshing"])
    assert repo_key(env) not in api._MAP_REBUILDING


# ------------------------------------------------------------- the quiet cases --
def test_no_repo_keeps_the_map_half_constant_and_edits_still_fire(env, local):
    make_plan(env, repo=False)
    s = Stream(local, env.plan)
    name, data = s.event()
    assert name == "hello" and data["map"] is None
    # the original contract: a plan edit still reaches the page
    (env.vault / env.plan).write_text((env.vault / env.plan).read_text() + "\n")
    name, data = s.wait_for(lambda n, d: n == "changed")
    assert data["map"] is None


def test_a_map_landing_from_nothing_moves_the_rev(env, local):
    make_plan(env)                              # a repo, no map yet
    s = Stream(local, env.plan)
    name, data = s.event()
    assert name == "hello" and data["map"] == {"rev": None, "refreshing": False}
    write_map(env)
    name, data = s.wait_for(lambda n, d: d["map"]["rev"] == head(env))
    assert name == "changed" and data["map"]["refreshing"] is False
