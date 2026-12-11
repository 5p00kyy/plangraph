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


def _own_ship_test(env):
    """Let the ship card own the test that touches its change, so adding/editing it is not a scope violation."""
    p = env.vault / env.plan
    p.write_text(p.read_text().replace("code:: src/ship.py\n", "code:: src/ship.py, tests/test_ship.py\n", 1))


def test_land_pr_local_run_is_the_quick_one(tmp_path, monkeypatch):
    """d-land-suite: under `land: pr` CI is the full gate. The local pre-PR run — the
    factory's landing verify and the by-hand `plangraph verify` (both handoff=False) — keeps the task's
    own accept lines and the tests for the files it touched; the pull request's checks run the suite. The
    same repo as a merge plan (no `land: pr`) still pays for the whole suite locally, so a red test the
    change does not touch is caught there, not in CI."""
    env = Env(tmp_path, monkeypatch)
    suite = f"{PY} -m pytest -q -p no:cacheprovider tests"
    env.write_plan(meta=f"land: pr\ntest: {suite}\n")
    _own_ship_test(env)
    (env.repo / "src" / "ship.py").write_text("X = 2\n")
    (env.repo / "tests" / "test_ship.py").write_text(
        "from src.ship import X\n\n\ndef test_x():\n    assert X == 2\n")
    r = verify.run(env.plan, "ship")                       # handoff=False: the landing / by-hand run
    g = r["regression"]
    assert g["scoped"] == ["tests/test_ship.py"]           # only the test that touches ship ran
    assert g["now"]["passed"] == 1 and g["now"]["failed"] == 0   # test_old's two did not run locally
    assert r["ok"] is True                                 # the accept line still ran and passed
    assert "in CI" in r["summary"] and "at landing" not in r["summary"]
    # the same repo without `land: pr` still runs the whole suite locally
    env.write_plan(meta=f"test: {suite}\n")
    _own_ship_test(env)
    full = verify.run(env.plan, "ship")["regression"]
    assert full.get("scoped") is None and full["cmd"] == suite
    assert full["now"]["passed"] == 3 and full["now"]["failed"] == 0   # test_old's two + the ship test


def test_land_pr_scoped_run_still_catches_a_red_the_change_touches(tmp_path, monkeypatch):
    """Scoping is not a rubber stamp: the tests for the files the card touched still run, and a red one
    fails the local run. CI would catch it on the pull request too — the local run catches it first."""
    env = Env(tmp_path, monkeypatch)
    suite = f"{PY} -m pytest -q -p no:cacheprovider tests"
    env.write_plan(meta=f"land: pr\ntest: {suite}\n")
    _own_ship_test(env)
    (env.repo / "src" / "ship.py").write_text("X = 2\n")   # the test still asserts X == 1
    (env.repo / "tests" / "test_ship.py").write_text(
        "from src.ship import X\n\n\ndef test_x():\n    assert X == 1\n")
    r = verify.run(env.plan, "ship")
    g = r["regression"]
    assert g["scoped"] == ["tests/test_ship.py"]
    assert g["ok"] is False and g["now"]["failed"] == 1
    assert r["ok"] is False and "REGRESSION" in r["summary"]


def test_land_pr_without_touching_tests_runs_only_the_accept_lines(tmp_path, monkeypatch):
    """A `land: pr` card that touches no test runs only its accept lines locally: the regression section
    is skipped (the full suite is CI's), and the run is still green when the accept line passes."""
    env = Env(tmp_path, monkeypatch)
    suite = f"{PY} -m pytest -q -p no:cacheprovider tests"
    env.write_plan(meta=f"land: pr\ntest: {suite}\n")
    (env.repo / "src" / "ship.py").write_text("X = 2\n")   # no test imports ship; no test file changed
    r = verify.run(env.plan, "ship")
    g = r["regression"]
    assert g["scoped"] == [] and g["now"] is None and g["ok"] is True   # suite skipped, not run
    assert r["ok"] is True                                 # the accept line is the local gate
    assert "skipped: no tests touch the changed files" in r["summary"] and "in CI" in r["summary"]
