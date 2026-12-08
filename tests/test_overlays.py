"""Graph cache location and revision pinning (overlays.py).

Keyed by the repo's real main worktree: a git worktree finds its repo's graph,
two repos that share a folder name don't collide, the legacy `<basename>/`
location still resolves, and a graph is flagged stale once HEAD moves past the
revision it was built from.
"""
import json
import subprocess
from pathlib import Path

import pytest

from plangraph import overlays as ov


def git(cwd, *args):
    r = subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True)
    assert r.returncode == 0, f"git {' '.join(args)}: {r.stderr}"
    return r.stdout.strip()


def make_repo(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    git(path, "init", "-q", "-b", "main")
    git(path, "config", "user.email", "tester@example.com")
    git(path, "config", "user.name", "Tester")
    (path / "app.py").write_text("def f():\n    pass\n")
    git(path, "add", "-A")
    git(path, "commit", "-q", "-m", "one")
    return path


GRAPH = {"nodes": [{"id": "n1", "label": "f()", "source_file": "app.py",
                    "metadata": {"kind": "function"}}],
         "edges": []}


def put_graph(cache_dir: Path, dir_name: str, marker: str = "") -> Path:
    out = cache_dir / dir_name / "graphify-out"
    out.mkdir(parents=True, exist_ok=True)
    p = out / "graph.json"
    p.write_text(json.dumps(GRAPH))
    if marker:
        (out / "marker.txt").write_text(marker)
    return p


@pytest.fixture
def cache(tmp_path, monkeypatch):
    d = tmp_path / "graphify-cache"
    monkeypatch.setattr(ov, "GRAPHIFY_CACHE", d)
    ov._load_graph.cache_clear()
    yield d
    ov._load_graph.cache_clear()


def test_worktree_finds_its_repos_graph(tmp_path, cache):
    repo = make_repo(tmp_path / "repos" / "repo-a")
    wt = tmp_path / "worktrees" / "repo-a"  # same basename, different dir
    git(repo, "worktree", "add", "-q", "--detach", str(wt), "HEAD")
    p = put_graph(cache, ov.cache_key(str(repo)), marker="main")

    assert ov.graph_path(str(wt)) == p
    assert ov.cache_key(str(wt)) == ov.cache_key(str(repo))
    g = ov.code_graph(str(wt))
    assert g is not None and "app.py" in g.files


def test_legacy_basename_location_still_found(tmp_path, cache):
    repo = make_repo(tmp_path / "repos" / "legacy-repo")
    p = put_graph(cache, "legacy-repo")  # written by an older version of plangraph

    assert ov.graph_path(str(repo)) == p
    fr = ov.graph_freshness(str(repo))
    assert fr and fr["available"] and fr["path"] == str(p)


def test_same_named_repos_in_different_dirs_do_not_collide(tmp_path, cache):
    r1 = make_repo(tmp_path / "one" / "proj")
    r2 = make_repo(tmp_path / "two" / "proj")
    p1 = put_graph(cache, ov.cache_key(str(r1)), marker="one")
    p2 = put_graph(cache, ov.cache_key(str(r2)), marker="two")
    assert ov.cache_key(str(r1)) != ov.cache_key(str(r2))

    assert ov.graph_path(str(r1)) == p1
    assert ov.graph_path(str(r2)) == p2
    assert (p1.parent / "marker.txt").read_text() == "one"
    assert (p2.parent / "marker.txt").read_text() == "two"


def test_rev_pin_fresh_then_stale_after_head_moves(tmp_path, cache):
    repo = make_repo(tmp_path / "repos" / "pinned")
    put_graph(cache, ov.cache_key(str(repo)))
    head0 = git(repo, "rev-parse", "HEAD")

    rec = ov.write_rev_sidecar(str(repo))
    assert rec and rec["rev"] == head0 and rec["dirty"] is False

    info = ov.graph_rev(str(repo))
    assert info["known"] is True and info["rev"] == head0 and info["stale"] is False
    assert ov.graph_freshness(str(repo))["stale"] is False

    (repo / "app.py").write_text("def f():\n    return 1\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "two")
    head1 = git(repo, "rev-parse", "HEAD")

    info = ov.graph_rev(str(repo))
    assert info["rev"] == head0 and info["head"] == head1 and info["stale"] is True
    fr = ov.graph_freshness(str(repo))
    assert fr["stale"] is True and fr["rev"] == head0


def test_missing_sidecar_reports_rev_unknown_and_falls_back_to_mtime(tmp_path, cache):
    repo = make_repo(tmp_path / "repos" / "no-sidecar")
    put_graph(cache, ov.cache_key(str(repo)))

    info = ov.graph_rev(str(repo))
    assert info["known"] is False and info["rev"] is None and info["stale"] is None

    fr = ov.graph_freshness(str(repo))  # mtime-based judgement still works
    assert fr["available"] is True and isinstance(fr["stale"], bool)
    assert fr["age_s"] >= 0


def test_dirty_worktree_recorded_in_sidecar(tmp_path, cache):
    repo = make_repo(tmp_path / "repos" / "dirty")
    put_graph(cache, ov.cache_key(str(repo)))
    (repo / "wip.py").write_text("x = 1\n")  # uncommitted

    rec = ov.write_rev_sidecar(str(repo))
    assert rec and rec["dirty"] is True
    assert ov.graph_rev(str(repo))["dirty"] is True
