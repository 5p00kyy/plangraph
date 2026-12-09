"""The full suite at landing on a real-sized repo (found 9 Dec 2026 landing plangraph's own first `land: pr` card).

Two faults made a green change read as a REGRESSION:
- the baseline runs on a fresh detached worktree that had no `.venv`, so a `test:` line like
  `.venv/bin/python -m pytest` could not start there (exit 127): the toolchain is now linked as a card worktree's is;
- the suite took longer than the fixed 300 s limit and was cut off (exit 124): `test_timeout:` raises it, and a
  cut-off run says so instead of reading as a failure count.
"""
import os
import sys

from plangraph import verify
from test_verify_run import Env, _no_worktrees, commit, git  # noqa: F401

PY = sys.executable


def _venv(env):
    """A `.venv/bin/python` in the repo (git-ignored, like a real one), pointing at this interpreter."""
    (env.repo / ".gitignore").write_text(".venv\n")
    commit(env.repo, "ignore venv")
    b = env.repo / ".venv" / "bin"
    b.mkdir(parents=True)
    os.symlink(PY, b / "python")


def test_baseline_worktree_gets_the_repo_venv(tmp_path, monkeypatch):
    env = Env(tmp_path, monkeypatch)
    _venv(env)
    env.write_plan(meta="test: .venv/bin/python -m pytest -q -p no:cacheprovider tests\n")
    (env.repo / "src" / "ship.py").write_text("X = 2\n")
    r = verify.run(env.plan, "ship")
    g = r["regression"]
    assert g["baseline"]["exit"] == 0 and g["baseline"]["passed"] == 2      # was 127: no .venv in the worktree
    assert g["ok"] is True and r["ok"] is True
    assert _no_worktrees(env.repo)


def test_test_timeout_from_the_plan(tmp_path, monkeypatch):
    env = Env(tmp_path, monkeypatch)
    assert verify.plan_test_timeout({}) == verify.DEFAULT_TEST_TIMEOUT
    assert verify.plan_test_timeout({"test_timeout": "900"}) == 900
    assert verify.plan_test_timeout({"test_timeout": "soon"}) == verify.DEFAULT_TEST_TIMEOUT
    assert verify.plan_test_timeout({"test_timeout": "0"}) == verify.DEFAULT_TEST_TIMEOUT
    seen = []
    real = verify._measure
    monkeypatch.setattr(verify, "_measure", lambda cmd, cwd, t: seen.append(t) or real(cmd, cwd, t))
    env.write_plan(meta=f"test: {PY} -m pytest -q -p no:cacheprovider tests\ntest_timeout: 900\n")
    verify.run(env.plan, "ship")
    assert seen and set(seen) == {900}


def test_a_suite_cut_off_says_so(tmp_path, monkeypatch):
    env = Env(tmp_path, monkeypatch)
    env.write_plan(meta="test: sleep 5\ntest_timeout: 1\n")
    (env.repo / "src" / "ship.py").write_text("X = 2\n")
    r = verify.run(env.plan, "ship")
    assert r["regression"]["now"]["exit"] == 124 and r["regression"]["now"]["timed_out"] == 1
    assert "stopped after the 1 s limit" in r["summary"] and "test_timeout" in r["summary"]
