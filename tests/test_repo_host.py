"""Remote code maps over ssh (design note remote-code-maps.md, option B).

A plan whose code lives on another machine carries `repo_host:` next to `repo:`. The map is
built on that machine: graphify extract over ssh, only graph.json copied back under the
host-scoped cache key, the sidecar pinned to the REMOTE rev — the stale local copy of the
same repo never anchors the graph. All remote traffic goes through overlays._remote, so
these tests monkeypatch that one function: no ssh is ever really run and no host is ever
really touched. The caching contract under test: key + HEAD are ONE ssh call cached 60s,
the ref tip + gap one more — a warm graph_rev/code_graph makes zero ssh calls, a dead host
costs at most one ConnectTimeout per 60s window. A refresh installs the map only once the
remote rev is known (an unpinned map is never installed), every data word reaching the
remote shell is quoted, and a host outage keeps a worktree's map readable as unknown
instead of making it vanish. Adversarial (from the brief): an unreachable host returns
{"ok": False, "error": "<host> unreachable: ..."} and never raises; two hosts with the
same repo path get different cache keys; a local plan (no host) makes zero ssh calls.
"""
import hashlib
import json
import shlex
import subprocess
import time
from pathlib import Path

import pytest

from plangraph import model, overlays

# The path as the plan's `repo:` names it ON THE HOST — never a local path in this file.
REPO = "/home/user/projects/demo-build/demo-app"
HEAD1 = "2f97dcc8e9f0a1b2c3d4e5f60718293a4b5c6d7e8f"
HEAD2 = "9f8e7d6c5b4a39281706f5e4d3c2b1a09f8e7d6c"
DEFAULT_NODES = [
    {"id": "a.py::A", "source_file": "a.py"},
    {"id": "a.py::b", "source_file": "a.py"},
]


class FakeRemote:
    """Stands in for overlays._remote: records every call and answers the wire protocol —
    a git query arrives as one quoted command string whose tail is the PG1/PG2 markers the
    overlays' remote helpers parse (overlays._remote_state / _remote_rev /
    _remote_ref_info). `dead` makes every call come back the way ssh does for an
    unreachable host — exit 255, the resolve failure on stderr. The *_ok flags let a test
    fail a single lookup while the rest of the host keeps answering."""

    def __init__(self):
        self.calls: list[dict] = []
        self.head = HEAD1
        self.common_dir = REPO + "/.git"
        self.status = ""
        self.dead = False
        self.extract_rc = 0
        self.extract_err = ""
        self.common_ok = True   # the git-common-dir answer
        self.head_ok = True     # the HEAD answers (state lookup and the refresh's rev pin)
        self.ref_ok = True      # the ref's tip resolves
        self.count_ok = True    # the rev-list gap counts
        self.behind = 3
        self.status_ok = True

    def __call__(self, host, args, timeout=300):
        self.calls.append({"host": host, "args": list(args), "timeout": timeout})
        if self.dead:
            return subprocess.CompletedProcess(args=["ssh"], returncode=255, stdout="",
                                               stderr="ssh: Could not resolve hostname "
                                                      f"'{host}': Name or service not known")
        if args and args[0] == "scp":
            _src, dst = args[1], args[2]
            Path(dst).write_text(json.dumps({"nodes": DEFAULT_NODES, "edges": []}))
            return subprocess.CompletedProcess(args=["scp"], returncode=0, stdout="", stderr="")
        line = " ".join(args)
        if "--git-common-dir" in line:        # the state lookup: common dir + HEAD in one call
            return self._ok(self._state())
        if "rev-parse --verify" in line:     # the ref lookup: tip + gap in one call
            return self._ok(self._ref(line))
        if "rev-parse HEAD" in line:         # the refresh's rev pin: HEAD + status in one call
            return self._ok(self._rev())
        if " extract " in line:
            return subprocess.CompletedProcess(args=["ssh"], returncode=self.extract_rc,
                                               stdout="extracted 2 nodes\n", stderr=self.extract_err)
        return self._ok("")

    def _state(self):
        out = []
        out += ([self.common_dir] if self.common_ok else [])
        out.append("PG1=0" if self.common_ok else "PG1=1")
        out += ([self.head] if self.head_ok else [])
        out.append("PG2=0" if self.head_ok else "PG2=1")
        return "\n".join(out) + "\n"

    def _ref(self, line):
        out = []
        out += ([self.head] if self.ref_ok else [])
        out.append("PG1=0" if self.ref_ok else "PG1=1")
        if "rev-list --count" in line:
            out += ([str(self.behind)] if self.count_ok else [])
            out.append("PG2=0" if self.count_ok else "PG2=1")
        return "\n".join(out) + "\n"

    def _rev(self):
        out = []
        out += ([self.head] if self.head_ok else [])
        out.append("PG1=0" if self.head_ok else "PG1=1")
        if self.status:
            out.append(self.status.rstrip("\n"))
        out.append("PG2=0" if self.status_ok else "PG2=1")
        return "\n".join(out) + "\n"

    @staticmethod
    def _ok(stdout):
        return subprocess.CompletedProcess(args=["ssh"], returncode=0, stdout=stdout, stderr="")


@pytest.fixture()
def remote(tmp_path, monkeypatch):
    cache = tmp_path / "cache"
    fake = FakeRemote()
    monkeypatch.setattr(overlays, "GRAPHIFY_CACHE", cache)
    monkeypatch.setattr(overlays, "_remote", fake)
    overlays._REMOTE_STATES.clear()
    overlays._REMOTE_KEYS.clear()
    overlays._REMOTE_REFS.clear()
    overlays._load_graph.cache_clear()
    yield fake
    overlays._REMOTE_STATES.clear()
    overlays._REMOTE_KEYS.clear()
    overlays._REMOTE_REFS.clear()
    overlays._load_graph.cache_clear()


def _pin_map(host, repo, rev, dirty=False):
    """A map the way a refresh leaves it: graph.json + the rev sidecar under the host's key."""
    key = overlays.remote_cache_key(host, repo)
    out = overlays.GRAPHIFY_CACHE / key / "graphify-out"
    out.mkdir(parents=True, exist_ok=True)
    (out / "graph.json").write_text(json.dumps({"nodes": DEFAULT_NODES, "edges": []}))
    (out / "plangraph-rev.json").write_text(json.dumps(
        {"rev": rev, "dirty": dirty, "built": "2026-11-16T00:00:00+1000"}))
    return key


# ---- repo_host: the frontmatter ---------------------------------------------
def test_repo_host_reads_and_strips_frontmatter():
    assert overlays.repo_host({"repo_host": "  buildbox "}) == "buildbox"
    assert overlays.repo_host({"repo_host": ""}) == ""
    assert overlays.repo_host({}) == ""
    assert overlays.repo_host(None) == ""


def test_repo_host_comes_out_of_the_plan_meta(tmp_path):
    plan_file = tmp_path / "P.md"
    plan_file.write_text("---\ntype: plan\nrepo: /home/user/projects/demo-build/demo-app\n"
                         "repo_host: hostb\n---\n# P\n\n## T\nid:: t\naccept:: run: true\n")
    assert overlays.repo_host(model.load_plan(tmp_path, "P.md").meta) == "hostb"
    plan_file.write_text("---\ntype: plan\nrepo: /home/user/x\n---\n# P\n\n## T\nid:: t\naccept:: run: true\n")
    assert overlays.repo_host(model.load_plan(tmp_path, "P.md").meta) == ""


# ---- remote_cache_key --------------------------------------------------------
def test_remote_cache_key_is_the_documents_value(remote):
    # the concrete key from design note remote-code-maps.md: the host inside the hash.
    # One ssh call asks for BOTH the main root (key) and the HEAD (staleness), quoted.
    key = overlays.remote_cache_key("buildbox", REPO)
    assert key == "demo-app-42e81822a4c0"
    cmd = remote.calls[-1]["args"][0]
    assert f"git -C {shlex.quote(REPO)} rev-parse --path-format=absolute --git-common-dir" in cmd
    assert "rev-parse HEAD" in cmd


def test_remote_worktree_shares_its_repo_key(remote):
    # the remote worktree's git-common-dir resolves to the MAIN checkout: same key
    k_main = overlays.remote_cache_key("buildbox", REPO)
    k_wt = overlays.remote_cache_key("buildbox", "/home/user/projects/demo-build/wt-sync")
    assert k_wt == k_main


def test_two_hosts_same_path_get_different_keys(remote):
    k_a = overlays.remote_cache_key("host-a", REPO)
    k_b = overlays.remote_cache_key("host-b", REPO)
    assert k_a != k_b
    assert k_a.startswith("demo-app-") and k_b.startswith("demo-app-")
    assert len(k_a.rsplit("-", 1)[1]) == 12  # the sha1 prefix, per the scheme
    # and neither is the key a stale LOCAL copy of the same path would get
    assert k_a != overlays.cache_key(REPO) and k_b != overlays.cache_key(REPO)


def test_remote_cache_key_falls_back_to_the_path_for_a_non_git_dir(remote):
    remote.dead = True  # the lookup fails on the host and the path was never seen: path is keyed
    key = overlays.remote_cache_key("host-a", "/srv/buildbox")
    assert key == "buildbox-" + hashlib.sha1(b"host-a:/srv/buildbox").hexdigest()[:12]


def test_remote_cache_key_accepts_a_runner(remote):
    seen = []

    def runner(host, args, timeout=300):
        seen.append((host, list(args)))
        return subprocess.CompletedProcess(args=["ssh"], returncode=0,
                                           stdout=f"/srv/other/.git\n{HEAD1}\nPG1=0\nPG2=0\n",
                                           stderr="")

    key = overlays.remote_cache_key("host-a", "/srv/other", runner=runner)
    assert key == "other-" + hashlib.sha1(b"host-a:/srv/other").hexdigest()[:12]
    assert seen[0][0] == "host-a"
    assert remote.calls == []  # the injected runner, not the module door


# ---- refresh_graph over ssh --------------------------------------------------
def test_refresh_remote_pulls_the_graph_and_pins_the_remote_rev(remote):
    res = overlays.refresh_graph(REPO, host="buildbox")
    assert res["ok"] is True and res["host"] == "buildbox" and res["rev"] == HEAD1, res
    key = res["key"]
    assert key == "demo-app-42e81822a4c0"
    g = overlays.GRAPHIFY_CACHE / key / "graphify-out" / "graph.json"
    assert g.is_file() and json.loads(g.read_text())["nodes"] == DEFAULT_NODES
    side = json.loads((g.parent / "plangraph-rev.json").read_text())
    assert side["rev"] == HEAD1 and side["dirty"] is False and side["built"], side
    # the whole protocol, in order: state (key+head), extract, the one-file copy (to a temp
    # name), the rev pin (head+dirty) — only after which graph.json is renamed into place
    calls = remote.calls
    assert len(calls) == 4, calls
    state = calls[0]["args"][0]
    assert "--git-common-dir" in state and "rev-parse HEAD" in state and shlex.quote(REPO) in state
    extract = calls[1]["args"][0]
    assert f"~/.local/bin/graphify extract {shlex.quote(REPO)}" in extract
    assert "--code-only --no-cluster --max-workers 4" in extract
    assert extract.endswith(f"--out /tmp/graphify-remote-map/{key}")
    assert calls[2]["args"][0] == "scp"
    assert calls[2]["args"][1] == f"buildbox:/tmp/graphify-remote-map/{key}/graphify-out/graph.json"
    assert calls[2]["args"][2].startswith(str(g.parent / "graph.json."))  # temp name, not the live one
    rev_pin = calls[3]["args"][0]
    assert "rev-parse HEAD" in rev_pin and "--porcelain" in rev_pin
    # the map is readable as this host's code graph
    cg = overlays.code_graph(REPO, host="buildbox")
    assert cg is not None and "a.py" in cg.files


def test_refresh_remote_pins_a_dirty_remote_tree(remote):
    remote.status = " M tools/skate_xp_table.py\n"
    res = overlays.refresh_graph(REPO, host="buildbox")
    assert res["ok"] is True, res
    side = json.loads((overlays.GRAPHIFY_CACHE / res["key"] / "graphify-out" /
                       "plangraph-rev.json").read_text())
    assert side["dirty"] is True and side["rev"] == HEAD1, side


def test_refresh_with_failed_rev_lookup_installs_nothing(remote):
    # the extract and the copy succeed but the remote HEAD can't be resolved: the map must
    # NOT be installed — a map pinned to no rev is never judged stale, so dispatch would
    # never retry it. The copy lands under a temp name and is removed instead of promoted.
    remote.head_ok = False
    res = overlays.refresh_graph(REPO, host="buildbox")
    assert res["ok"] is False and res["rev"] is None, res
    assert "rev lookup" in res["error"], res
    key = overlays.remote_cache_key("buildbox", REPO)  # the state answer is cached: no extra ssh
    out = overlays.GRAPHIFY_CACHE / key / "graphify-out"
    assert not (out / "graph.json").exists(), "an unpinned map must not be installed"
    assert not (out / "plangraph-rev.json").exists(), "and neither its sidecar"
    assert [p.name for p in out.iterdir()] == [], "no temp leftovers"


def test_remote_graphify_binary_comes_from_the_env(remote, monkeypatch):
    monkeypatch.setenv("PLANGRAPH_REMOTE_GRAPHIFY", "/opt/gf/bin/graphify")
    res = overlays.refresh_graph(REPO, host="buildbox")
    assert res["ok"] is True, res
    extract = [c["args"][0] for c in remote.calls if " extract " in c["args"][0]][0]
    assert "/opt/gf/bin/graphify extract " in extract


def test_unreachable_host_reports_and_never_raises(remote):
    remote.dead = True
    t0 = time.monotonic()
    res = overlays.refresh_graph(REPO, host="buildbox")
    assert res["ok"] is False
    assert res["error"].startswith("buildbox unreachable:"), res
    assert "Could not resolve hostname" in res["error"]
    assert time.monotonic() - t0 < 10  # within the timeout; the real ssh dies at ConnectTimeout=5
    # nothing was installed for the host: an unpinned map would never get judged stale
    assert not overlays.GRAPHIFY_CACHE.is_dir() or not any(overlays.GRAPHIFY_CACHE.iterdir())


def test_unreachable_host_extract_failure_is_not_mislabelled(remote):
    # a command that runs but fails on the host (rc 1) is a remote failure, not "unreachable"
    remote.extract_rc = 1
    remote.extract_err = "graphify: /home/user/... is not a directory"
    res = overlays.refresh_graph(REPO, host="buildbox")
    assert res["ok"] is False and res["error"].startswith("remote command on buildbox failed:"), res
    assert "is not a directory" in res["error"]


def test_unreachable_host_graph_rev_and_code_graph_degrade(remote):
    remote.dead = True
    assert overlays.graph_rev(REPO, host="buildbox") is None  # no map under the host's key
    assert overlays.code_graph(REPO, host="buildbox") is None


def test_dead_host_with_an_existing_map_never_lies(remote):
    # the map is pinned at HEAD1; the host goes dark: staleness is UNKNOWN, not a false fresh
    _pin_map("buildbox", REPO, HEAD1)
    remote.dead = True
    overlays._REMOTE_STATES.clear()  # the cached state dies with the connection
    gr = overlays.graph_rev(REPO, host="buildbox")
    assert gr is not None and gr["stale"] is None and gr["head"] is None and gr["host"] == "buildbox", gr


def test_dead_host_keeps_a_worktrees_map_unknown_not_missing(remote):
    # the map is pinned under the repo's key (a worktree shares it). When the host goes
    # dark, the worktree path must still resolve to that room — the empty room its own
    # path would key would read the map as missing and trigger a refresh that can't win
    _pin_map("buildbox", REPO, HEAD1)
    wt = "/home/user/projects/demo-build/wt-sync"
    assert overlays.code_graph(wt, host="buildbox") is not None  # up: the worktree reads the map
    remote.dead = True
    overlays._REMOTE_STATES.clear()
    gr = overlays.graph_rev(wt, host="buildbox")
    assert gr is not None and gr["stale"] is None and gr["head"] is None, gr
    assert overlays.code_graph(wt, host="buildbox") is not None  # still "unknown", not "no map"


def test_dead_host_costs_one_connect_per_window(remote):
    # a dead host costs at most one ConnectTimeout per REMOTE_HEAD_TTL window: the second
    # call inside the window makes zero ssh calls
    _pin_map("buildbox", REPO, HEAD1)
    remote.dead = True
    overlays._REMOTE_STATES.clear()
    overlays._REMOTE_REFS.clear()
    gr1 = overlays.graph_rev(REPO, ref="demo-sync", host="buildbox")
    after_first = len(remote.calls)
    assert after_first >= 1  # the state lookup pays the window's ConnectTimeout
    assert gr1 is not None and gr1["stale"] is None  # unknown, not a false fresh
    gr2 = overlays.graph_rev(REPO, ref="demo-sync", host="buildbox")
    assert len(remote.calls) == after_first, [c["args"] for c in remote.calls[after_first:]]
    assert gr2 == gr1
    overlays.code_graph(REPO, host="buildbox")
    overlays.code_graph(REPO, host="buildbox")
    assert len(remote.calls) == after_first, "a warm dead-host pass must make 0 ssh calls"


# ---- graph_rev over ssh ------------------------------------------------------
def test_graph_rev_remote_judges_the_remote_head(remote):
    _pin_map("buildbox", REPO, HEAD1)
    gr = overlays.graph_rev(REPO, host="buildbox")
    assert gr and gr["stale"] is False and gr["head"] == HEAD1 and gr["host"] == "buildbox", gr
    # the remote moves on: the map is stale (the verdict a stale local copy gets wrong)
    remote.head = HEAD2
    overlays._REMOTE_STATES.clear()
    gr = overlays.graph_rev(REPO, host="buildbox")
    assert gr and gr["stale"] is True and gr["head"] == HEAD2, gr


def test_graph_rev_remote_caches_the_head_for_sixty_seconds(remote):
    _pin_map("buildbox", REPO, HEAD1)
    overlays.graph_rev(REPO, host="buildbox")
    n1 = len(remote.calls)
    assert n1 >= 1  # the state lookup (key + head) paid once
    overlays.graph_rev(REPO, host="buildbox")
    # the second call: key + head are one answer, still inside its 60s window — zero ssh
    assert len(remote.calls) == n1, [c["args"] for c in remote.calls[n1:]]


def test_remote_map_without_sidecar_reads_unknown_and_never_raises(remote):
    # a graph.json with no rev sidecar (an old map) must read as unknown, not raise
    key = overlays.remote_cache_key("buildbox", REPO)
    out = overlays.GRAPHIFY_CACHE / key / "graphify-out"
    out.mkdir(parents=True, exist_ok=True)
    (out / "graph.json").write_text(json.dumps({"nodes": DEFAULT_NODES, "edges": []}))
    gr = overlays.graph_rev(REPO, host="buildbox")
    assert gr and gr["known"] is False and gr["stale"] is None and gr["head"] == HEAD1, gr
    assert overlays.code_graph(REPO, host="buildbox") is not None


def test_graph_rev_remote_judges_a_base_branch_tip(remote):
    _pin_map("buildbox", REPO, HEAD1)
    gr = overlays.graph_rev(REPO, ref="demo-sync", host="buildbox")
    assert gr and gr["stale"] is False and gr.get("behind_base") == 3, gr
    # the tip moves past the recorded rev: stale, with the gap counted
    remote.head = HEAD2
    overlays._REMOTE_STATES.clear()
    overlays._REMOTE_REFS.clear()
    gr = overlays.graph_rev(REPO, ref="demo-sync", host="buildbox")
    assert gr and gr["stale"] is True and gr["behind_base"] == 3 and gr["base_ref"] == "demo-sync", gr


def test_warm_remote_lookups_make_zero_ssh_calls(remote):
    # the probe that failed review: a warm graph_rev(ref=...) used to make 3 ssh calls, a
    # warm code_graph one. The state (key+head) and the ref (tip+gap) are each one cached
    # answer, so a warm pass makes zero.
    _pin_map("buildbox", REPO, HEAD1)
    gr = overlays.graph_rev(REPO, ref="demo-sync", host="buildbox")
    assert gr and gr["stale"] is False and gr["behind_base"] == 3, gr
    n1 = len(remote.calls)
    assert n1 >= 1
    gr2 = overlays.graph_rev(REPO, ref="demo-sync", host="buildbox")
    assert len(remote.calls) == n1, [c["args"] for c in remote.calls[n1:]]
    assert gr2 == gr
    overlays.code_graph(REPO, host="buildbox")
    assert len(remote.calls) == n1, "a warm code_graph crossed the ssh door"


# ---- quoting: the remote shell sees quoted words only ------------------------
def test_remote_commands_are_quoted_for_spaces_and_hostile_refs(remote):
    # ssh joins its argv for the remote shell: a repo path with a space must arrive as one
    # quoted word, and a ref from plan frontmatter must never become a command on the host
    repo = "/srv/my repo"
    key = overlays.remote_cache_key("h", repo)
    assert key  # resolves through the fake's main root
    cmd = remote.calls[-1]["args"][0]
    assert shlex.quote(repo) in cmd and cmd.count(shlex.quote(repo)) == 2  # both git -C words

    res = overlays.refresh_graph(repo, host="h")
    assert res["ok"] is True, res
    extract = [c["args"][0] for c in remote.calls if " extract " in c["args"][0]][-1]
    assert shlex.quote(repo) in extract

    hostile = "x$(touch /tmp/pwn)^{commit}"
    overlays.graph_rev(repo, ref=hostile, host="h")
    ref_cmd = remote.calls[-1]["args"][0]
    # the ref (+ the ^{commit} decoration the engine appends) arrives as ONE quoted word
    assert shlex.quote(hostile + "^{commit}") in ref_cmd
    assert any(hostile in t for t in shlex.split(ref_cmd)), ref_cmd


# ---- host scoping -------------------------------------------------------------
def test_maps_are_scoped_to_their_host(remote):
    overlays.refresh_graph(REPO, host="buildbox")  # installs under buildbox's key
    assert overlays.code_graph(REPO, host="buildbox") is not None
    assert overlays.code_graph(REPO, host="other-host") is None  # same path, other host: no map there
    assert overlays.code_graph(REPO) is None  # and the local lookup never sees the remote's map


def test_local_lookups_make_zero_ssh_calls(remote):
    overlays.refresh_graph(REPO, host="buildbox")
    n = len(remote.calls)
    assert overlays.code_graph(REPO) is None
    assert overlays.graph_rev(REPO) is None
    assert len(remote.calls) == n, "a local lookup crossed the ssh door"


# ---- the local path stays untouched -------------------------------------------
def test_local_refresh_makes_zero_ssh_calls(tmp_path, monkeypatch):
    # a local plan: today's behaviour, not one ssh call — the fake door RAISES if crossed
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "a.py").write_text("A = 1\n")
    for a in (["init", "-q", "-b", "main"], ["add", "-A"], ["commit", "-qm", "c0"]):
        subprocess.run(["git", "-C", str(repo), "-c", "user.email=t@t", "-c", "user.name=t", *a],
                       check=True, capture_output=True)
    cache = tmp_path / "cache"
    monkeypatch.setattr(overlays, "GRAPHIFY_CACHE", cache)

    def raise_if_called(host, args, timeout=300):
        raise AssertionError(f"an ssh door crossed for a local plan: {host} {args}")

    monkeypatch.setattr(overlays, "_remote", raise_if_called)

    fake_bin = tmp_path / "graphify-fake"
    fake_bin.write_text("#!/bin/sh\nmkdir -p \"$8/graphify-out\"\n"
                        "printf '{\"nodes\": [], \"edges\": []}\\n' > \"$8/graphify-out/graph.json\"\n")
    fake_bin.chmod(0o755)
    monkeypatch.setattr(overlays, "graphify_bin", lambda: str(fake_bin))

    res = overlays.refresh_graph(str(repo))
    assert res["ok"] is True, res
    key_dir = cache / overlays.cache_key(str(repo))
    assert (key_dir / "graphify-out" / "graph.json").is_file()
    assert json.loads((key_dir / "graphify-out" / "plangraph-rev.json").read_text())["dirty"] is False
    overlays._load_graph.cache_clear()
