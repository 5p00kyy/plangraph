"""A card branch that conflicts with the base ONLY in generated output (a rebuilt web bundle) lands by rerunning the
plan's `rebuild:` command; a conflict in a real source file still refuses."""
import subprocess

import pytest

from plangraph import service


def _git(d, *a):
    r = subprocess.run(["git", "-C", str(d), *a], capture_output=True, text=True)
    assert r.returncode == 0, (a, r.stderr)
    return r.stdout.strip()


@pytest.fixture()
def repo(tmp_path, monkeypatch):
    for k, v in {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}.items():
        monkeypatch.setenv(k, v)
    r = tmp_path / "r"
    r.mkdir()
    _git(r, "init", "-q", "-b", "main")
    (r / "src.txt").write_text("a\n")
    (r / "gen").mkdir()
    (r / "gen" / "out.txt").write_text("built from a\n")
    _git(r, "add", "-A"); _git(r, "commit", "-qm", "base")
    _git(r, "checkout", "-qb", "card")
    (r / "card.txt").write_text("card\n")
    (r / "gen" / "out.txt").write_text("built on card\n")
    _git(r, "add", "-A"); _git(r, "commit", "-qm", "card")
    _git(r, "checkout", "-q", "main")
    (r / "other.txt").write_text("other\n")
    (r / "gen" / "out.txt").write_text("built on main\n")
    _git(r, "add", "-A"); _git(r, "commit", "-qm", "main moved")
    return r


REGEN = {"cmd": "cat src.txt card.txt other.txt > gen/out.txt", "paths": ["gen"]}


def test_generated_only_conflict_is_rebuilt_and_lands(repo):
    assert service._merge_branch(str(repo), "card", None, "", REGEN) is None
    assert (repo / "card.txt").exists()
    assert (repo / "gen" / "out.txt").read_text() == "a\ncard\nother\n"
    assert _git(repo, "status", "--porcelain") == ""
    assert "card" in _git(repo, "log", "--format=%s", "-3")


def test_without_a_rebuild_command_it_still_refuses(repo):
    err = service._merge_branch(str(repo), "card", None, "", None)
    assert err and "conflicted" in err["error"]
    assert _git(repo, "status", "--porcelain") == ""


def test_a_real_source_conflict_still_refuses(repo):
    _git(repo, "checkout", "-q", "card"); (repo / "src.txt").write_text("card edit\n"); _git(repo, "commit", "-qam", "c2")
    _git(repo, "checkout", "-q", "main"); (repo / "src.txt").write_text("main edit\n"); _git(repo, "commit", "-qam", "m2")
    err = service._merge_branch(str(repo), "card", None, "", REGEN)
    assert err and "conflicted" in err["error"]
    assert _git(repo, "status", "--porcelain") == ""


def test_a_failing_rebuild_refuses(repo):
    err = service._merge_branch(str(repo), "card", None, "", {"cmd": "exit 3", "paths": ["gen"]})
    assert err and "conflicted" in err["error"]
    assert _git(repo, "status", "--porcelain") == ""
