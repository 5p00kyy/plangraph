"""A plan's `setup:` command runs in each fresh card worktree; a failing setup leaves no half-made worktree.

Real temp git repos, no mocks of git (same style as test_base_diff.py).
"""
import os
import subprocess

import pytest

from plangraph import dispatch


def git(d, *a):
    r = subprocess.run(["git", "-C", str(d), "-c", "user.email=t@t", "-c", "user.name=t", *a],
                       capture_output=True, text=True)
    assert r.returncode == 0, (a, r.stderr)
    return r.stdout.strip()


@pytest.fixture
def repo(tmp_path):
    r = tmp_path / "repo"
    r.mkdir()
    git(r, "init", "-q", "-b", "main")
    (r / "a.txt").write_text("a\n")
    git(r, "add", "-A")
    git(r, "commit", "-qm", "one")
    return r


def test_setup_runs_inside_the_new_worktree(repo):
    w = dispatch._card_worktree(str(repo), "main", "P/plan.md", "node-1", "echo ready > installed.txt")
    assert (os.path.join(w["path"], "installed.txt"))
    with open(os.path.join(w["path"], "installed.txt")) as f:
        assert f.read().strip() == "ready"
    assert not (repo / "installed.txt").exists()  # ran in the card worktree, never in the repo


def test_no_setup_behaves_as_before(repo):
    w = dispatch._card_worktree(str(repo), "main", "P/plan.md", "node-2")
    assert sorted(os.listdir(w["path"])) == [".git", "a.txt"]


def test_failing_setup_raises_and_cleans_up(repo):
    with pytest.raises(RuntimeError, match="setup command failed"):
        dispatch._card_worktree(str(repo), "main", "P/plan.md", "node-3", "echo boom >&2; exit 3")
    branches = git(repo, "branch", "--list", "plangraph/*")
    assert "node-3" not in branches
    assert "node-3" not in git(repo, "worktree", "list")
    # a retry with a working setup succeeds on the same node
    w = dispatch._card_worktree(str(repo), "main", "P/plan.md", "node-3", "true")
    assert os.path.isdir(w["path"])


def test_setup_error_carries_the_output_tail(repo):
    with pytest.raises(RuntimeError) as e:
        dispatch._card_worktree(str(repo), "main", "P/plan.md", "node-4", "echo lockfile out of date >&2; exit 1")
    assert "lockfile out of date" in str(e.value)
