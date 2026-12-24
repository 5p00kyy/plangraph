"""A worktrees:<base> plan's map describes the branch the work lands on.

A plan lands on `factory` (23 commits ahead of master) but its map and
anchor checks read `master` — the map read as fresh while 46 of 49 "missing in repo" anchors
existed on `factory`. `graph_freshness`/`graph_rev` now take the plan's base ref and report
`stale: true` with `behind_base` when the sidecar's rev is not that branch's tip; anchor
existence checks the ref's tree (`git cat-file -e <ref>:<path>`); refreshing a `worktrees:`
plan's map extracts from the base branch's worktree.
"""
import os
import subprocess
from pathlib import Path

import pytest

from plangraph import overlays as ov
from plangraph import service

PLAN_WORKTREES = """---
type: plan
repo: {repo}
workspace: worktrees:factory
---
# Base branch map

## Landed on factory
id:: landed
status:: done
code:: plangraph/only_on_factory.py
accept:: it reads cleanly

## On master
id:: master-file
status:: done
code:: plangraph/master_file.py
accept:: it reads cleanly

## Genuinely gone
id:: gone
status:: done
code:: plangraph/never_existed.py
accept:: it reads cleanly
"""

PLAN_MAIN = PLAN_WORKTREES.replace("workspace: worktrees:factory\n", "")


def git(cwd, *args):
    r = subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True)
    assert r.returncode == 0, f"git {' '.join(args)} failed: {r.stderr.strip()}"
    return r.stdout.strip()


@pytest.fixture()
def repo(tmp_path):
    """A repo where `factory` is one commit ahead of `master`, checked out in its own
    worktree, while the main checkout sits on `master` — the Demo App shape."""
    path = tmp_path / "repo"
    path.mkdir(parents=True)
    git(path, "init", "-q", "-b", "master")
    git(path, "config", "user.email", "tester@example.com")
    git(path, "config", "user.name", "Tester")
    (path / "plangraph").mkdir()
    (path / "plangraph" / "master_file.py").write_text("x = 1\n")
    git(path, "add", "-A")
    git(path, "commit", "-q", "-m", "seed")
    git(path, "checkout", "-q", "-b", "factory")
    (path / "plangraph" / "only_on_factory.py").write_text("y = 2\n")
    git(path, "add", "-A")
    git(path, "commit", "-q", "-m", "factory work")
    git(path, "checkout", "-q", "master")
    git(path, "worktree", "add", "-q", str(tmp_path / "wt" / "factory"), "factory")
    return path


@pytest.fixture()
def cache(tmp_path, monkeypatch):
    d = tmp_path / "graphify-cache"
    monkeypatch.setattr(ov, "GRAPHIFY_CACHE", d)
    ov._load_graph.cache_clear()
    yield d
    ov._load_graph.cache_clear()


def put_graph(cache_dir: Path, repo: Path) -> None:
    out = cache_dir / ov.cache_key(str(repo)) / "graphify-out"
    out.mkdir(parents=True, exist_ok=True)
    (out / "graph.json").write_text('{"nodes": [], "edges": []}')


def _fake_graphify(tmp_path, monkeypatch) -> Path:
    """A `graphify` named by $PLANGRAPH_GRAPHIFY that records where it extracted from and writes a graph.json
    naming the .py files of its source directory."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    log = tmp_path / "graphify-calls.log"
    fake = bin_dir / "graphify"
    fake.write_text(
        "#!/usr/bin/env python3\n"
        "import json, os, sys\n"
        "from pathlib import Path\n"
        f"LOG = {str(log)!r}\n"
        "argv = sys.argv[1:]\n"
        "src = argv[1]\n"
        "out = argv[argv.index('--out') + 1]\n"
        "open(LOG, 'a').write(src + '\\n')\n"
        "files = sorted(str(p.relative_to(src)) for p in Path(src).rglob('*.py'))\n"
        "os.makedirs(os.path.join(out, 'graphify-out'), exist_ok=True)\n"
        "graph = {'nodes': [{'id': 'n' + str(i), 'label': f, 'source_file': f} for i, f in enumerate(files)], 'edges': []}\n"
        "json.dump(graph, open(os.path.join(out, 'graphify-out', 'graph.json'), 'w'))\n"
    )
    fake.chmod(0o755)
    # the override wins over the graphify beside this Python, over PATH and over ~/.local/bin, whatever the host has
    monkeypatch.setenv("PLANGRAPH_GRAPHIFY", str(fake))
    return log


# ------------------------------------------------------------ the audit case ----

def test_base_ref_freshness_is_stale_when_the_sidecar_is_on_master(repo, cache):
    put_graph(cache, repo)
    ov.write_rev_sidecar(str(repo))  # the map was built from the main checkout (master)
    fr = ov.graph_freshness(str(repo), ref="factory")
    assert fr["stale"] is True
    assert fr["behind_base"] == 1
    assert fr["base_ref"] == "factory"
    info = ov.graph_rev(str(repo), ref="factory")
    assert info["stale"] is True
    assert info["rev"] == git(repo, "rev-parse", "master")
    assert info["base_tip"] == git(repo, "rev-parse", "factory")
    assert info["behind_base"] == 1


def test_no_ref_keeps_the_head_judgement(repo, cache):
    put_graph(cache, repo)
    ov.write_rev_sidecar(str(repo))
    fr = ov.graph_freshness(str(repo))
    assert fr["stale"] is False  # fresh against master's HEAD, exactly as before
    assert "behind_base" not in fr
    assert "base_ref" not in fr


def test_a_file_only_on_factory_is_not_missing_at_the_ref(repo):
    assert ov.anchor_exists_at(str(repo), "plangraph/only_on_factory.py", "factory") is True
    assert ov.anchor_exists_at(str(repo), "plangraph/only_on_factory.py") is False  # master really lacks it
    assert ov.anchor_exists_at(str(repo), "plangraph/master_file.py", "factory") is True
    assert ov.anchor_exists_at(str(repo), "plangraph/master_file.py", "master") is True
    assert ov.anchor_exists_at(str(repo), "plangraph/gone.py", "factory") is False
    assert ov.anchor_exists_at(str(repo), "plangraph/gone.py") is False


def test_an_unresolvable_ref_falls_back_to_the_checkout(repo, cache, tmp_path):
    assert ov.anchor_exists_at(str(repo), "plangraph/master_file.py", "no-such-branch") is True
    assert ov.anchor_exists_at(str(repo), "plangraph/only_on_factory.py", "no-such-branch") is False
    put_graph(cache, repo)
    ov.write_rev_sidecar(str(repo))
    fr = ov.graph_freshness(str(repo), ref="no-such-branch")
    assert fr["stale"] is False  # judged against HEAD, as before
    assert "behind_base" not in fr
    assert fr["base_ref"] == "no-such-branch"
    # git cannot read a non-git folder at all: the working tree decides
    plain = tmp_path / "plain"
    plain.mkdir()
    (plain / "f.py").write_text("x = 1\n")
    assert ov.anchor_exists_at(str(plain), "f.py", "master") is True


def test_refresh_extracts_from_the_base_branch_worktree(repo, cache, tmp_path, monkeypatch):
    log = _fake_graphify(tmp_path, monkeypatch)
    res = ov.refresh_graph(str(repo), ref="factory")
    assert res["ok"] is True
    assert res["base_ref"] == "factory"
    assert os.path.realpath(res["extracted_from"]) == str(tmp_path / "wt" / "factory")
    assert log.read_text().strip() == str(tmp_path / "wt" / "factory")
    # the map now describes factory: its file is in the graph, and the map is pinned to the tip
    assert "plangraph/only_on_factory.py" in ov.code_graph(str(repo)).files
    fr = ov.graph_freshness(str(repo), ref="factory")
    assert fr["stale"] is False
    assert fr["behind_base"] == 0
    assert fr["rev"] == git(repo, "rev-parse", "factory")


def test_refresh_without_ref_still_uses_the_main_checkout(repo, cache, tmp_path, monkeypatch):
    log = _fake_graphify(tmp_path, monkeypatch)
    res = ov.refresh_graph(str(repo))
    assert res["ok"] is True
    assert "base_ref" not in res
    assert "extracted_from" not in res
    assert log.read_text().strip() == str(repo)


def test_two_branches_keep_their_own_maps(repo, cache, tmp_path, monkeypatch):
    # two plans on one repo, one landing on master and one on factory: with a single map each refresh made the
    # other plan's map stale, and the two were rebuilt in turn every half minute all night
    from plangraph import dispatch
    _fake_graphify(tmp_path, monkeypatch)
    r = str(repo)
    assert ov.refresh_graph(r, ref="factory")["ok"] and ov.refresh_graph(r, ref="master")["ok"]
    for ref in ("factory", "master"):
        assert dispatch._map_refresh_due(r, ref) is False, ref
        assert ov.graph_rev(r, ref)["rev"] == git(repo, "rev-parse", ref)
    only = "plangraph/only_on_factory.py"
    assert only in ov.code_graph(r, ref="factory").files and only not in ov.code_graph(r, ref="master").files
    # new work on one branch makes that branch's map stale and leaves the other alone
    (tmp_path / "wt" / "factory" / "plangraph" / "more.py").write_text("z = 3\n")
    git(tmp_path / "wt" / "factory", "add", "-A")
    git(tmp_path / "wt" / "factory", "commit", "-q", "-m", "more factory work")
    assert dispatch._map_refresh_due(r, "factory") is True and dispatch._map_refresh_due(r, "master") is False


def test_a_branch_without_a_map_of_its_own_uses_the_repos(repo, cache):
    put_graph(cache, repo)               # a cache built before branches had their own maps
    ov.write_rev_sidecar(str(repo))
    assert ov.graph_path(str(repo), "factory") == ov.graph_path(str(repo)) and ov.graph_rev(str(repo), "factory")["stale"] is True


def test_branch_names_that_look_alike_do_not_share_a_map(repo):
    assert ov.branch_map_dir(str(repo), "feat/a") != ov.branch_map_dir(str(repo), "feat-a")
    assert ov.branch_map_dir(str(repo), "../../x").parent == ov.branch_map_dir(str(repo), "main").parent


# ------------------------------------------------------------------ service ----

def test_view_anchors_and_freshness_for_a_worktrees_plan(repo, cache, tmp_path, monkeypatch):
    put_graph(cache, repo)
    ov.write_rev_sidecar(str(repo))  # the map is master's — stale for the factory-landing plan
    vault = tmp_path / "vault"
    (vault / "Projects" / "Demo").mkdir(parents=True)
    (vault / "Projects" / "Demo" / "Base.md").write_text(PLAN_WORKTREES.format(repo=repo))
    (vault / "Projects" / "Demo" / "Main.md").write_text(PLAN_MAIN.format(repo=repo))
    monkeypatch.setattr(service, "VAULT", vault)

    v = service.view("Projects/Demo/Base.md")
    by = {n["id"]: n for n in v["nodes"]}
    assert (by["landed"].get("live") or {}).get("missing_anchors") is None  # no false alarm
    assert (by["master-file"].get("live") or {}).get("missing_anchors") is None
    assert (by["gone"].get("live") or {})["missing_anchors"] == ["plangraph/never_existed.py"]
    g = v["repo"]["graph"]
    assert g["stale"] is True
    assert g["behind_base"] == 1
    assert g["base_ref"] == "factory"

    # a plan that names no base branch keeps the old checkout-based judgement
    vm = service.view("Projects/Demo/Main.md")
    bym = {n["id"]: n for n in vm["nodes"]}
    assert (bym["landed"].get("live") or {})["missing_anchors"] == ["plangraph/only_on_factory.py"]
    assert (bym["gone"].get("live") or {})["missing_anchors"] == ["plangraph/never_existed.py"]
    assert vm["repo"]["graph"]["stale"] is False  # fresh against master


def test_refresh_code_graph_targets_the_base_branch(repo, cache, tmp_path, monkeypatch):
    log = _fake_graphify(tmp_path, monkeypatch)
    vault = tmp_path / "vault"
    (vault / "Projects" / "Demo").mkdir(parents=True)
    (vault / "Projects" / "Demo" / "Base.md").write_text(PLAN_WORKTREES.format(repo=repo))
    monkeypatch.setattr(service, "VAULT", vault)
    res = service.refresh_code_graph("Projects/Demo/Base.md")
    assert res["ok"] is True
    assert res["base_ref"] == "factory"
    assert log.read_text().strip() == str(tmp_path / "wt" / "factory")


# ------------------------------------------------------------------- parsing ---

def test_plan_base_ref_parsing(repo, tmp_path):
    assert ov.plan_base_ref({"workspace": "worktrees:factory"}) == "factory"
    assert ov.plan_base_ref({"workspace": " worktrees: factory "}) == "factory"
    assert ov.plan_base_ref({"workspace": "worktrees:"}) is None
    assert ov.plan_base_ref({"workspace": "dir:/elsewhere"}) is None
    assert ov.plan_base_ref({"workspace": ""}) is None
    assert ov.plan_base_ref(None) is None
    assert os.path.realpath(ov.worktree_path_of_branch(str(repo), "factory")) == str(tmp_path / "wt" / "factory")
    assert os.path.realpath(ov.worktree_path_of_branch(str(repo), "master")) == str(repo)
    assert ov.worktree_path_of_branch(str(repo), "nope") is None


def test_risk_judges_freshness_against_the_landing_branch(monkeypatch):
    """A worktrees:<base> plan whose main checkout sits elsewhere must not read 'code graph is stale' forever."""
    from plangraph import overlays, risk
    seen = []
    monkeypatch.setattr(overlays, "graph_freshness", lambda repo, ref=None: seen.append(ref) or {"stale": False})
    src = open(risk.__file__).read()
    assert "graph_freshness(repo, overlays.plan_base_ref(plan.meta))" in src
