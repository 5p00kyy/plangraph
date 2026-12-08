"""Remote plans use the remote map everywhere (plan node remote-wire).

A plan that names `repo_host:` next to `repo:` is one whose code lives on that host: the map
sits under the host-scoped cache key and the verdicts are made against the remote checkout —
never against a stale local copy of the same path. Everything that reads the map for a plan
follows the host: `view`'s clash and neighbour reads, `node_detail`'s impact, `brief`'s caller
list and `refresh_code_graph` (refresh over ssh, pinning the map to the remote rev). In the
analysis, `repo-elsewhere` is silent when `repo_host:` names the host the `run:` lines ssh
into (and still fires for any other host), `no-code-map` / `stale-code-map` read the remote
map's rev, and the frontmatter checks never flag the `repo_host` key.

All remote traffic goes through a monkeypatched `overlays._remote`: no real ssh ever runs, and
no host is ever contacted for real.
"""
import json
import subprocess
from pathlib import Path

import pytest

from plangraph import overlays as ov
from plangraph import service
from plangraph.analysis import analyse
from plangraph.model import load_plan

# The path the plan's `repo:` names on the host — never a path that exists locally.
REPO = "/home/user/projects/demo-build/demo-app"
HOST = "buildbox"
HEAD1 = "2f97dcc8e9f0a1b2c3d4e5f60718293a4b5c6d7e8f"
HEAD2 = "9f8e7d6c5b4a39281706f5e4d3c2b1a09f8e7d6c"

# A map with a real relation: b.py imports a.py, so a.py's impact has one dependent and a.py
# and b.py soft-clash.
MAP = {
    "nodes": [
        {"id": "a.py::A", "source_file": "a.py"},
        {"id": "b.py::B", "source_file": "b.py"},
    ],
    "edges": [
        {"source": "b.py::B", "target": "a.py::A", "relation": "imports"},
    ],
}


class FakeRemote:
    """Stands in for `overlays._remote`: records every call and answers the wire protocol —
    copied from tests/test_repo_host.py, with a configurable graph for the scp step."""

    def __init__(self):
        self.calls: list[dict] = []
        self.head = HEAD1
        self.common_dir = REPO + "/.git"
        self.dead = False
        self.extract_rc = 0
        self.extract_err = ""
        self.graph = MAP
        self.common_ok = True
        self.head_ok = True

    def __call__(self, host, args, timeout=300):
        self.calls.append({"host": host, "args": list(args), "timeout": timeout})
        if self.dead:
            return subprocess.CompletedProcess(
                args=["ssh"], returncode=255, stdout="",
                stderr=f"ssh: Could not resolve hostname '{host}': Name or service not known")
        if args and args[0] == "scp":
            Path(args[2]).write_text(json.dumps(self.graph))
            return subprocess.CompletedProcess(args=["scp"], returncode=0, stdout="", stderr="")
        line = " ".join(args)
        if "--git-common-dir" in line:
            return self._ok(self._state())
        if "rev-parse HEAD" in line:
            return self._ok(self._rev())
        if " extract " in line:
            return subprocess.CompletedProcess(
                args=["ssh"], returncode=self.extract_rc,
                stdout="extracted 2 nodes\n", stderr=self.extract_err)
        return self._ok("")

    def _state(self):
        out = []
        out += ([self.common_dir] if self.common_ok else [])
        out.append("PG1=0" if self.common_ok else "PG1=1")
        out += ([self.head] if self.head_ok else [])
        out.append("PG2=0" if self.head_ok else "PG2=1")
        return "\n".join(out) + "\n"

    def _rev(self):
        out = []
        out += ([self.head] if self.head_ok else [])
        out.append("PG1=0" if self.head_ok else "PG1=1")
        out.append("PG2=0")
        return "\n".join(out) + "\n"

    @staticmethod
    def _ok(stdout):
        return subprocess.CompletedProcess(args=["ssh"], returncode=0, stdout=stdout, stderr="")


@pytest.fixture()
def remote(tmp_path, monkeypatch):
    cache = tmp_path / "cache"
    fake = FakeRemote()
    monkeypatch.setattr(ov, "GRAPHIFY_CACHE", cache)
    monkeypatch.setattr(ov, "_remote", fake)
    ov._REMOTE_STATES.clear()
    ov._REMOTE_KEYS.clear()
    ov._REMOTE_REFS.clear()
    ov._load_graph.cache_clear()
    yield fake
    ov._REMOTE_STATES.clear()
    ov._REMOTE_KEYS.clear()
    ov._REMOTE_REFS.clear()
    ov._load_graph.cache_clear()


def pin_map(host, repo, rev, graph=None):
    """A map the way a refresh leaves it: graph.json + the rev sidecar under the host's key."""
    key = ov.remote_cache_key(host, repo)
    out = ov.GRAPHIFY_CACHE / key / "graphify-out"
    out.mkdir(parents=True, exist_ok=True)
    (out / "graph.json").write_text(json.dumps(graph or MAP))
    (out / "plangraph-rev.json").write_text(json.dumps(
        {"rev": rev, "dirty": False, "built": "2026-11-16T00:00:00+1000"}))
    return key


PLAN_REMOTE = """---
type: plan
repo: {repo}
repo_host: {host}
---
# Remote renderer

## Edit the renderer
id:: edit-a
code:: a.py
accept:: run: ssh {host} 'pytest -q'

## Edit the physics
id:: edit-b
code:: b.py
accept:: run: ssh {host} 'pytest -q'

## Run the suite
id:: run-suite
accept:: run: ssh {host} 'pytest -q'
"""

PLAN_LOCAL = PLAN_REMOTE.replace("repo_host: {host}\n", "")


def write_plan(tmp_path, text, name="R.md"):
    vault = tmp_path / "vault"
    (vault / "Projects" / "Remote").mkdir(parents=True, exist_ok=True)
    (vault / "Projects" / "Remote" / name).write_text(text)
    return vault, f"Projects/Remote/{name}"


def code(an, name):
    return [c for c in an.checks if c["code"] == name]


def _plan(tmp_path, repo, host, tasks):
    """A plan file with `repo` (and optional `repo_host`), one open `##` task per (id, run)."""
    d = tmp_path / "P"
    d.mkdir(exist_ok=True)
    body = []
    for i, (tid, run) in enumerate(tasks, 1):
        body.append(f"## T{i}\nid:: {tid}")
        if run is not None:
            body.append(f"accept:: run: {run}")
        body.append("")
    host_line = f"repo_host: {host}\n" if host else ""
    (d / "a.md").write_text(
        f"---\ntype: plan\nrepo: {repo}\n{host_line}---\n# P\n\n" + "\n".join(body))
    return load_plan(tmp_path, "P/a.md")


# ---------------------------------------------------------------- the service ----

def test_view_reads_the_remote_map_for_clash(remote, tmp_path, monkeypatch):
    pin_map(HOST, REPO, HEAD1)
    vault, rel = write_plan(tmp_path, PLAN_REMOTE.format(repo=REPO, host=HOST))
    monkeypatch.setattr(service, "VAULT", vault)
    v = service.view(rel)
    # the map read crossed the host's ssh door, addressed to buildbox
    state = [c for c in remote.calls if "--git-common-dir" in " ".join(c["args"])]
    assert state, f"no remote state lookup happened: {remote.calls}"
    assert state[0]["host"] == HOST
    # the remote map's a.py<->b.py edge reaches clash detection as a soft clash
    clash = [c for c in v["conflicts"]
             if {c["a"], c["b"]} == {"edit-a", "edit-b"} and c["kind"] == "soft"]
    assert clash, v["conflicts"]
    assert sorted(clash[0]["files"]) == ["a.py", "b.py"]
    # the pinned map is fresh against the remote HEAD: no map staleness warnings
    assert [c for c in v["checks"] if c["code"] == "stale-code-map"] == []


def test_view_without_repo_host_never_reaches_the_host(remote, tmp_path, monkeypatch):
    # The same plan without `repo_host`: the map is looked up locally (where nothing lives),
    # the host's map is never read and not a single ssh goes out.
    pin_map(HOST, REPO, HEAD1)
    remote.calls.clear()  # the pin itself probed the host; view must not
    vault, rel = write_plan(tmp_path, PLAN_LOCAL.format(repo=REPO, host=HOST))
    monkeypatch.setattr(service, "VAULT", vault)
    v = service.view(rel)
    assert remote.calls == []
    assert not [c for c in v["conflicts"] if {c["a"], c["b"]} == {"edit-a", "edit-b"}]


def test_node_detail_impact_comes_from_the_remote_map(remote, tmp_path, monkeypatch):
    pin_map(HOST, REPO, HEAD1)
    vault, rel = write_plan(tmp_path, PLAN_REMOTE.format(repo=REPO, host=HOST))
    monkeypatch.setattr(service, "VAULT", vault)
    d = service.node_detail(rel, "edit-a")
    imp = d["impact"]
    assert imp["files"] == ["a.py"]
    assert imp["dependents"] == [["b.py"]]


def test_brief_lists_callers_from_the_remote_map(remote, tmp_path, monkeypatch):
    pin_map(HOST, REPO, HEAD1)
    vault, rel = write_plan(tmp_path, PLAN_REMOTE.format(repo=REPO, host=HOST))
    monkeypatch.setattr(service, "VAULT", vault)
    t = service.brief(rel, "edit-a")
    assert "## Callers to keep working" in t
    assert "- `b.py`" in t


def test_brief_without_map_lists_no_callers(remote, tmp_path, monkeypatch):
    vault, rel = write_plan(tmp_path, PLAN_REMOTE.format(repo=REPO, host=HOST))
    monkeypatch.setattr(service, "VAULT", vault)
    t = service.brief(rel, "edit-a")
    assert "## Callers to keep working" not in t


def test_refresh_code_graph_refreshes_over_ssh_and_pins_the_remote_rev(remote, tmp_path,
                                                                       monkeypatch):
    vault, rel = write_plan(tmp_path, PLAN_REMOTE.format(repo=REPO, host=HOST))
    monkeypatch.setattr(service, "VAULT", vault)
    res = service.refresh_code_graph(rel)
    assert res["ok"] is True
    assert res["host"] == HOST
    assert res["rev"] == HEAD1
    assert res["key"] == ov.remote_cache_key(HOST, REPO)
    # every word that reached a host went to buildbox, and the map was extracted there
    assert {c["host"] for c in remote.calls} == {HOST}
    assert any(" extract " in " ".join(c["args"]) for c in remote.calls)
    # the map is installed under the host's key, pinned to the remote rev
    key = ov.remote_cache_key(HOST, REPO)
    g = ov.GRAPHIFY_CACHE / key / "graphify-out"
    edges = json.loads((g / "graph.json").read_text())["edges"]
    assert [e["relation"] for e in edges] == ["imports"]
    assert json.loads((g / "plangraph-rev.json").read_text())["rev"] == HEAD1
    # and it is what the plan's map read is served from
    assert ov.code_graph(REPO, host=HOST).files == {"a.py", "b.py"}


@pytest.mark.skipif(not ov.graphify_installed(), reason="runs graphify on this machine; graphify is optional")
def test_refresh_code_graph_without_host_stays_local(remote, tmp_path, monkeypatch):
    # The same plan without `repo_host`: the refresh runs on THIS machine (graphify extract on
    # the local checkout), the host's map is never read and no ssh goes out.
    local_repo = tmp_path / "lrepo"
    local_repo.mkdir()
    (local_repo / "x.py").write_text("def f():\n    return 1\n")
    vault, rel = write_plan(tmp_path, PLAN_LOCAL.format(repo=str(local_repo), host=HOST))
    monkeypatch.setattr(service, "VAULT", vault)
    res = service.refresh_code_graph(rel)
    assert res["ok"] is True
    assert remote.calls == []
    assert "host" not in res  # a local result — the remote result carries the host it ran on
    # the map landed under the LOCAL path key, not under any host key
    assert (ov.GRAPHIFY_CACHE / ov.cache_key(str(local_repo)) / "graphify-out" / "graph.json").is_file()


# -------------------------------------------------------------- analysis ----------

def test_repo_elsewhere_is_silenced_when_repo_host_matches(remote, tmp_path):
    repo = tmp_path / "checkout"
    repo.mkdir()
    plan = _plan(tmp_path, str(repo), "buildbox",
                 [("a", "ssh buildbox 'pytest -q'"),
                  ("b", "ssh buildbox 'npm test'"),
                  ("c", "ssh buildbox 'make check'")])
    assert code(analyse(plan), "repo-elsewhere") == []


def test_repo_elsewhere_still_warns_when_repo_host_is_a_different_host(remote, tmp_path):
    repo = tmp_path / "checkout"
    repo.mkdir()
    plan = _plan(tmp_path, str(repo), "hosta",
                 [("a", "ssh buildbox 'pytest -q'"),
                  ("b", "ssh buildbox 'npm test'"),
                  ("c", "ssh buildbox 'make check'")])
    got = code(analyse(plan), "repo-elsewhere")
    assert len(got) == 1, got
    assert "buildbox" in got[0]["msg"], got[0]["msg"]


def test_repo_elsewhere_still_warns_without_repo_host(remote, tmp_path):
    repo = tmp_path / "checkout"
    repo.mkdir()
    plan = _plan(tmp_path, str(repo), None,
                 [("a", "ssh buildbox 'pytest -q'"),
                  ("b", "ssh buildbox 'npm test'"),
                  ("c", "ssh buildbox 'make check'")])
    assert len(code(analyse(plan), "repo-elsewhere")) == 1


def test_repo_elsewhere_warns_when_run_lines_cross_hosts(remote, tmp_path):
    # `repo_host` names one of two hosts the run lines ssh into: not every line runs on the
    # declared host, so the work is not fully "on" it — the warning stays (the safe direction).
    repo = tmp_path / "checkout"
    repo.mkdir()
    plan = _plan(tmp_path, str(repo), "buildbox",
                 [("a", "ssh buildbox 'pytest -q'"),
                  ("b", "ssh buildbox 'npm test'"),
                  ("c", "ssh hosta 'make check'")])
    got = code(analyse(plan), "repo-elsewhere")
    assert len(got) == 1, got
    assert "buildbox" in got[0]["msg"] and "hosta" in got[0]["msg"]


def test_frontmatter_checks_never_flag_repo_host(remote, tmp_path):
    repo = tmp_path / "checkout"
    repo.mkdir()
    plan = _plan(tmp_path, str(repo), "buildbox", [("a", "pytest -q")])
    an = analyse(plan)
    assert [c for c in an.checks if c["code"] in ("unknown-value", "unknown-meta")] == []


def test_no_code_map_when_the_host_map_is_absent(remote, tmp_path):
    repo = tmp_path / "checkout"
    repo.mkdir()
    plan = _plan(tmp_path, str(repo), "buildbox", [("a", "pytest -q")])
    an = analyse(plan)
    got = code(an, "no-code-map")
    assert len(got) == 1, got
    assert "buildbox" in got[0]["msg"], got[0]["msg"]
    assert code(an, "stale-code-map") == []


def test_stale_code_map_when_the_remote_head_moved(remote, tmp_path):
    repo = tmp_path / "checkout"
    repo.mkdir()
    pin_map("buildbox", str(repo), HEAD1)
    remote.head = HEAD2
    ov._REMOTE_STATES.clear()  # the pin cached the old HEAD: re-probe the host
    plan = _plan(tmp_path, str(repo), "buildbox", [("a", "pytest -q")])
    an = analyse(plan)
    got = code(an, "stale-code-map")
    assert len(got) == 1, got
    assert HEAD1[:12] in got[0]["msg"], got[0]["msg"]
    assert code(an, "no-code-map") == []


def test_fresh_remote_map_is_quiet(remote, tmp_path):
    repo = tmp_path / "checkout"
    repo.mkdir()
    pin_map("buildbox", str(repo), HEAD1)
    plan = _plan(tmp_path, str(repo), "buildbox", [("a", "pytest -q")])
    an = analyse(plan)
    assert code(an, "no-code-map") == []
    assert code(an, "stale-code-map") == []


def test_dead_host_reads_unknown_not_stale(remote, tmp_path):
    repo = tmp_path / "checkout"
    repo.mkdir()
    pin_map("buildbox", str(repo), HEAD1)
    remote.dead = True
    ov._REMOTE_STATES.clear()  # re-probe the host: it answers with a connection error
    plan = _plan(tmp_path, str(repo), "buildbox", [("a", "pytest -q")])
    an = analyse(plan)
    # the host is dark: the map's pinned rev stands, but the checkout's HEAD is unknown —
    # the verdict is unknown, not stale, and the map is not missing
    assert code(an, "stale-code-map") == []
    assert code(an, "no-code-map") == []
