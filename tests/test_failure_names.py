"""A file that fails now and did not fail in the baseline is a regression even when the failure count is the
same: another old failure may have been fixed at the same time. The comparison is by test file."""
import pytest  # noqa: F401

from plangraph import flaky, journal, verify
from tests.test_gate_scope import PY, SUITE, Env, commit


def _no_worktrees(repo):
    import subprocess
    out = subprocess.run(["git", "-C", str(repo), "worktree", "list"], capture_output=True, text=True,
                         check=True).stdout
    return len([ln for ln in out.splitlines() if ln.strip()]) == 1


def _run(exit_, failed, failing=None, passed=0):
    d = {"exit": exit_, "passed": passed, "failed": failed}
    if failing is not None:
        d["failing"] = failing
    return d


def _same_count_repo(tmp_path, monkeypatch):
    """Base commit: `tests/test_old.py` always fails and `tests/test_fixed.py` fails on X == 1, while
    `tests/test_new.py` passes. The working tree changes `src/ship.py` to X = 2: test_fixed passes, test_new
    fails and test_old still fails. Two failures before and two after, but only one file is new."""
    env = Env(tmp_path, monkeypatch, with_ship_test=False)
    (env.repo / "tests" / "test_old.py").write_text("def test_a():\n    assert False\n")
    (env.repo / "tests" / "test_fixed.py").write_text(
        "from src.ship import X\n\n\ndef test_f():\n    assert X == 2\n")
    (env.repo / "tests" / "test_new.py").write_text(
        "from src.ship import X\n\n\ndef test_n():\n    assert X == 1\n")
    commit(env.repo, "base: two red")
    env.write_plan(ship_code="src/ship.py", meta=f"test: {SUITE}\n")
    (env.repo / "src" / "ship.py").write_text("X = 2\n")
    return env


# ---- the comparison itself ------------------------------------------------------

def test_regression_names_only_the_new_failing_file():
    base = _run(1, 2, ["tests/test_a.py", "tests/test_b.py"], 5)
    now = _run(1, 2, ["tests/test_a.py", "tests/test_c.py"], 5)
    g = verify._regression("pytest", base, now)
    assert g["ok"] is False and g["new_failing"] == ["tests/test_c.py"]
    assert g["baseline"]["failing"] == ["tests/test_a.py", "tests/test_b.py"]


def test_regression_new_file_is_caught_even_when_the_count_drops():
    base = _run(1, 3, ["tests/test_a.py", "tests/test_b.py"], 5)
    now = _run(1, 1, ["tests/test_c.py"], 5)
    g = verify._regression("pytest", base, now)
    assert g["ok"] is False and g["new_failing"] == ["tests/test_c.py"]


def test_regression_same_failing_file_is_not_a_regression():
    base = _run(1, 1, ["tests/test_a.py"], 5)
    g = verify._regression("pytest", base, _run(1, 1, ["tests/test_a.py"], 5))
    assert g["ok"] is True and "new_failing" not in g


def test_regression_keeps_the_count_rule_when_the_baseline_has_no_names():
    base = _run(1, 1)          # a baseline sent with the card: counts only
    g = verify._regression("pytest", base, _run(1, 1, ["tests/test_c.py"], 5))
    assert g["ok"] is True and "new_failing" not in g
    assert g["baseline"] == {"exit": 1, "passed": 0, "failed": 1}


def test_no_new_failures_compares_files_when_the_baseline_names_them():
    base = _run(1, 1, ["tests/test_a.py"], 5)
    assert verify._no_new_failures(_run(1, 1, ["tests/test_a.py"], 5), base, {"ok": True}, []) is True
    assert verify._no_new_failures(_run(1, 1, ["tests/test_c.py"], 5), base, {"ok": True}, []) is False
    assert verify._no_new_failures(_run(1, 1, ["tests/test_c.py"], 5), _run(1, 1), {"ok": True}, []) is True


# ---- through verify.run ---------------------------------------------------------

def test_a_new_failing_file_is_caught_when_the_count_is_the_same(tmp_path, monkeypatch):
    env = _same_count_repo(tmp_path, monkeypatch)
    r = env.verify()
    g = r["regression"]
    assert g["ok"] is False and r["ok"] is False and "REGRESSION" in r["summary"]
    assert g["baseline"]["failed"] == g["now"]["failed"] == 2
    assert g["baseline"]["failing"] == ["tests/test_fixed.py", "tests/test_old.py"]
    assert g["now"]["failing"] == ["tests/test_new.py", "tests/test_old.py"]
    # the adversarial case: the same file stays red, another old failure was fixed, one new file fails;
    # only the new file is named
    assert g["new_failing"] == ["tests/test_new.py"]
    assert "new failing tests/test_new.py" in r["summary"]
    assert "new failing test file(s): tests/test_new.py" in verify.format_report(r)
    assert _no_worktrees(env.repo)


def test_a_dispatched_baseline_without_names_measures_the_base_commit(tmp_path, monkeypatch):
    env = _same_count_repo(tmp_path, monkeypatch)
    journal.card_dispatched(env.plan, "ship", "t_ship", baseline={"exit": 1, "passed": 1, "failed": 2})
    r = env.verify()
    g = r["regression"]
    assert g["ok"] is False and r["ok"] is False
    assert g["baseline"]["failing"] == ["tests/test_fixed.py", "tests/test_old.py"]
    assert g["new_failing"] == ["tests/test_new.py"]
    assert _no_worktrees(env.repo)


def test_when_the_base_commit_cannot_be_measured_the_count_rule_stands(tmp_path, monkeypatch):
    env = _same_count_repo(tmp_path, monkeypatch)
    journal.card_dispatched(env.plan, "ship", "t_ship", baseline={"exit": 1, "passed": 1, "failed": 2})
    monkeypatch.setattr(verify, "_baseline_on_head", lambda *a, **k: None)
    r = env.verify()
    g = r["regression"]
    assert g["ok"] is True and r["ok"] is True
    assert "new_failing" not in g
    assert g["baseline"] == {"exit": 1, "passed": 1, "failed": 2}


def test_the_same_failing_file_before_and_after_is_not_a_regression(tmp_path, monkeypatch):
    env = Env(tmp_path, monkeypatch, with_ship_test=False)
    env.write_plan(ship_code="src/ship.py", meta=f"test: {SUITE}\n")
    (env.repo / "tests" / "test_old.py").write_text("def test_a():\n    assert False\n")
    commit(env.repo, "one red")
    (env.repo / "src" / "ship.py").write_text("X = 2\n")
    r = env.verify()
    g = r["regression"]
    assert g["ok"] is True and r["ok"] is True
    assert g["baseline"]["failing"] == g["now"]["failing"] == ["tests/test_old.py"]
    assert "new_failing" not in g


def test_a_new_failing_file_that_passes_on_the_rerun_does_not_stop_the_task(tmp_path, monkeypatch):
    env = Env(tmp_path, monkeypatch, with_ship_test=False)
    flag = tmp_path / "ran-once"
    (env.repo / "tests" / "test_fixed.py").write_text(
        "from src.ship import X\n\n\ndef test_f():\n    assert X == 2\n")
    (env.repo / "tests" / "test_flaky.py").write_text(
        "import pathlib\nfrom src.ship import X\n\n\ndef test_f():\n"
        "    if X == 2:\n"
        "        p = pathlib.Path(%r)\n"
        "        first = not p.exists()\n"
        "        p.write_text('x')\n"
        "        assert not first\n" % str(flag))
    commit(env.repo, "base: one red, one green")
    env.write_plan(ship_code="src/ship.py", meta=f"test: {SUITE}\n")
    journal.card_dispatched(env.plan, "ship", "t_ship", baseline={"exit": 1, "passed": 1, "failed": 1})
    (env.repo / "src" / "ship.py").write_text("X = 2\n")
    r = env.verify()
    g = r["regression"]
    assert g["ok"] is True and r["ok"] is True, r["summary"]
    assert g["flaky_files"] == ["tests/test_flaky.py"] and "flaky" in g["note"]


@pytest.mark.parametrize("measured", [
    {"exit": 124, "passed": None, "failed": None, "failing": [], "timed_out": 60},
    {"exit": 127, "passed": None, "failed": None, "failing": []},
])
def test_an_unmeasurable_base_commit_keeps_the_count_rule(tmp_path, monkeypatch, measured):
    """A base measurement that timed out or could not start has no counts and no names: the baseline sent with
    the card keeps deciding, as it did before names were compared."""
    env = Env(tmp_path, monkeypatch, with_ship_test=False)
    env.write_plan(ship_code="src/ship.py", meta=f"test: {SUITE}\n")
    (env.repo / "tests" / "test_old.py").write_text("def test_a():\n    assert False\n")
    commit(env.repo, "one red")
    journal.card_dispatched(env.plan, "ship", "t_ship", baseline={"exit": 1, "passed": 1, "failed": 1})
    (env.repo / "src" / "ship.py").write_text("X = 2\n")
    monkeypatch.setattr(verify, "_baseline_on_head", lambda *a, **k: dict(measured))
    r = env.verify()
    g = r["regression"]
    assert g["ok"] is True and r["ok"] is True, r["summary"]
    assert "new_failing" not in g
    assert g["baseline"] == {"exit": 1, "passed": 1, "failed": 1}


def _flaky_suite_repo(tmp_path, monkeypatch):
    """Base commit: `tests/test_old.py` always fails and `tests/test_flaky.py` passes. The change sets
    X = 2, which makes the flaky tests fail on their first run and pass on any later one. No `test_fixed.py`:
    the old red is the only pre-existing failure, so the count rule alone passes only if the flaky failures
    come off the count."""
    env = Env(tmp_path, monkeypatch, with_ship_test=False)
    flag = tmp_path / "seen"
    (env.repo / "tests" / "test_old.py").write_text("def test_a():\n    assert False\n")
    (env.repo / "tests" / "test_flaky.py").write_text(
        "import pathlib\nfrom src.ship import X\n\n\ndef _check(name):\n"
        "    if X != 2:\n        return\n"
        "    p = pathlib.Path(%r + '-' + name)\n"
        "    first = not p.exists()\n"
        "    p.write_text('x')\n"
        "    assert not first\n\n\n"
        "def test_a():\n    _check('a')\n\n\ndef test_b():\n    _check('b')\n" % str(flag))
    commit(env.repo, "base: one old red")
    env.write_plan(ship_code="src/ship.py", meta=f"test: {SUITE}\n")
    (env.repo / "src" / "ship.py").write_text("X = 2\n")
    return env


def test_a_flaky_new_file_is_rerun_alone_and_dropped_when_an_old_failure_persists(tmp_path, monkeypatch):
    """Both flaky tests fail on the first run and pass on the rerun. The rerun runs only the new file, its two
    failures come off the count, and the old red is not rerun or recorded."""
    monkeypatch.setenv("PLANGRAPH_FLAKY_REGISTRY", str(tmp_path / "flaky.json"))
    env = _flaky_suite_repo(tmp_path, monkeypatch)
    r = env.verify()
    g = r["regression"]
    assert g["ok"] is True and r["ok"] is True, r["summary"]
    assert g["baseline"]["failing"] == ["tests/test_old.py"] and g["baseline"]["failed"] == 1
    assert g["now"]["failing"] == ["tests/test_old.py"] and g["now"]["failed"] == 1
    assert "new_failing" not in g
    assert g["flaky_files"] == ["tests/test_flaky.py"] and "flaky" in g["note"]
    assert g["flaky"]["failed"] == 3 and g["flaky"]["failing"] == ["tests/test_flaky.py"]
    assert g["rerun"]["files"] == ["tests/test_flaky.py"] and g["rerun"]["runs"] == 1
    e = flaky.entries(str(env.repo))
    assert e["tests/test_flaky.py"]["passed_on_rerun"] == 1 and "tests/test_old.py" not in e


def test_an_old_red_in_an_owned_test_does_not_skip_the_rerun_of_a_new_flaky_file(tmp_path, monkeypatch):
    """The old failure is in a file the task owns; the new failing file is not the task's own test and still
    gets its rerun and is dropped."""
    monkeypatch.setenv("PLANGRAPH_FLAKY_REGISTRY", str(tmp_path / "flaky.json"))
    env = Env(tmp_path, monkeypatch, with_ship_test=False)
    flag = tmp_path / "ran-once"
    (env.repo / "tests" / "test_old.py").write_text("def test_a():\n    assert False\n")
    (env.repo / "tests" / "test_flaky.py").write_text(
        "import pathlib\nfrom src.ship import X\n\n\ndef test_f():\n"
        "    if X != 2:\n        return\n"
        "    p = pathlib.Path(%r)\n"
        "    first = not p.exists()\n"
        "    p.write_text('x')\n"
        "    assert not first\n" % str(flag))
    commit(env.repo, "base: old red in an owned test")
    env.write_plan(ship_code="src/ship.py, tests/test_old.py", meta=f"test: {SUITE}\n")
    (env.repo / "src" / "ship.py").write_text("X = 2\n")
    r = env.verify()
    g = r["regression"]
    assert g["ok"] is True and r["ok"] is True, r["summary"]
    assert g["flaky_files"] == ["tests/test_flaky.py"]
    assert g["now"]["failing"] == ["tests/test_old.py"] and g["now"]["failed"] == 1


def test_a_new_failing_file_that_stays_red_is_recorded_red(tmp_path, monkeypatch):
    """A new file that fails on every rerun stays a regression and is recorded in the flaky registry as red,
    not as passed on a rerun."""
    monkeypatch.setenv("PLANGRAPH_FLAKY_REGISTRY", str(tmp_path / "flaky.json"))
    env = Env(tmp_path, monkeypatch, with_ship_test=False)
    (env.repo / "tests" / "test_old.py").write_text("def test_a():\n    assert False\n")
    (env.repo / "tests" / "test_new.py").write_text(
        "from src.ship import X\n\n\ndef test_f():\n    assert X == 1\n")
    commit(env.repo, "base: one red")
    env.write_plan(ship_code="src/ship.py", meta=f"test: {SUITE}\n")
    (env.repo / "src" / "ship.py").write_text("X = 2\n")
    r = env.verify()
    g = r["regression"]
    assert g["ok"] is False and r["ok"] is False and "REGRESSION" in r["summary"]
    assert g["new_failing"] == ["tests/test_new.py"]
    assert g["rerun"]["runs"] == flaky.RERUNS and g["rerun"]["files"] == ["tests/test_new.py"]
    assert "flaky" not in g and g["now"]["failing"] == ["tests/test_new.py", "tests/test_old.py"]
    e = flaky.entries(str(env.repo))
    assert e["tests/test_new.py"]["passed_on_rerun"] == 0
    assert "tests/test_old.py" not in e


def test_a_flaky_file_clears_on_a_whole_suite_rerun_when_an_old_failure_persists(tmp_path, monkeypatch):
    """`sh run.sh` cannot be narrowed to files, so the rerun runs the whole suite and the old failure keeps it
    red. The new flaky file is cleared because the rerun, which has counts and names, no longer lists it."""
    monkeypatch.setenv("PLANGRAPH_FLAKY_REGISTRY", str(tmp_path / "flaky.json"))
    env = Env(tmp_path, monkeypatch, with_ship_test=False)
    flag = tmp_path / "ran-once"
    (env.repo / "tests" / "test_old.py").write_text("def test_a():\n    assert False\n")
    (env.repo / "tests" / "test_fixed.py").write_text(
        "from src.ship import X\n\n\ndef test_f():\n    assert X == 2\n")
    (env.repo / "tests" / "test_flaky.py").write_text(
        "import pathlib\nfrom src.ship import X\n\n\ndef test_f():\n"
        "    if X != 2:\n        return\n"
        "    p = pathlib.Path(%r)\n"
        "    first = not p.exists()\n"
        "    p.write_text('x')\n"
        "    assert not first\n" % str(flag))
    (env.repo / "run.sh").write_text(f"#!/bin/sh\nexec {PY} -m pytest -q -p no:cacheprovider tests\n")
    commit(env.repo, "base: two red")
    env.write_plan(ship_code="src/ship.py", meta="test: sh run.sh\n")
    (env.repo / "src" / "ship.py").write_text("X = 2\n")
    r = env.verify()
    g = r["regression"]
    assert g["ok"] is True and r["ok"] is True, r["summary"]
    assert g["baseline"]["failed"] == 2 and g["baseline"]["failing"] == ["tests/test_fixed.py", "tests/test_old.py"]
    assert g["now"]["failed"] == 1 and g["now"]["failing"] == ["tests/test_old.py"]
    assert "new_failing" not in g
    assert g["flaky"]["failed"] == 2 and g["flaky"]["failing"] == ["tests/test_flaky.py"]
    assert g["flaky_files"] == ["tests/test_flaky.py"]
    assert g["rerun"]["runs"] == 1 and "cmd" not in g["rerun"]
    assert g["rerun"]["failed"] == 1 and g["rerun"]["failing"] == ["tests/test_old.py"]
    e = flaky.entries(str(env.repo))
    assert e["tests/test_flaky.py"]["passed_on_rerun"] == 1 and "tests/test_old.py" not in e


def test_a_rerun_does_not_trust_file_level_failure_counts(tmp_path, monkeypatch):
    """A jest-shaped report has one ` FAIL ` line per file however many tests failed in it, so the per-file
    counts sum to less than the failure count. The files left out of the rerun are measured again for their
    real count, so the two failures that passed on the rerun come off the count."""
    monkeypatch.setenv("PLANGRAPH_FLAKY_REGISTRY", str(tmp_path / "flaky.json"))
    env = Env(tmp_path, monkeypatch, with_ship_test=False)
    flag = tmp_path / "jest-flaky"
    (env.repo / "tests" / "old.test.js").write_text("// fails\n")
    (env.repo / "tests" / "flaky.test.js").write_text("// fails once, then passes\n")
    script = (
        "#!/usr/bin/env python3\n"
        "import pathlib, sys\n"
        "picked = [a for a in sys.argv[1:] if a.endswith('.js')]\n"
        "changed = 'X = 2' in pathlib.Path('src/ship.py').read_text()\n"
        "failed = passed = 0\n"
        "lines = []\n"
        "if not picked or any(a.endswith('old.test.js') for a in picked):\n"
        "    lines.append(' FAIL  tests/old.test.js > suite > old')\n"
        "    failed += 1\n"
        "if changed and (not picked or any(a.endswith('flaky.test.js') for a in picked)):\n"
        "    flag = pathlib.Path(%r)\n"
        "    n = int(flag.read_text()) if flag.exists() else 0\n"
        "    flag.write_text(str(n + 1))\n"
        "    if n == 0:\n"
        "        lines.append(' FAIL  tests/flaky.test.js > suite > a')\n"
        "        failed += 2\n"
        "    else:\n"
        "        passed += 2\n"
        "print('\\n'.join(lines))\n"
        "print('Tests: %%d failed, %%d passed, %%d total' %% (failed, passed, failed + passed))\n"
        "sys.exit(1 if failed else 0)\n" % str(flag))
    (env.repo / "jest").write_text(script)
    (env.repo / "jest").chmod(0o755)
    commit(env.repo, "base: one js red")
    env.write_plan(ship_code="src/ship.py", meta="test: ./jest tests\n")
    (env.repo / "src" / "ship.py").write_text("X = 2\n")
    r = env.verify()
    g = r["regression"]
    assert g["ok"] is True and r["ok"] is True, r["summary"]
    assert g["baseline"]["failed"] == 1 and g["baseline"]["failing"] == ["tests/old.test.js"]
    assert g["now"]["failed"] == 1 and g["now"]["failing"] == ["tests/old.test.js"] and g["now"]["passed"] == 2
    assert "new_failing" not in g
    assert g["flaky"]["failed"] == 3 and g["flaky"]["failing"] == ["tests/flaky.test.js"]
    assert g["flaky_files"] == ["tests/flaky.test.js"]
    assert flaky.entries(str(env.repo))["tests/flaky.test.js"]["passed_on_rerun"] == 1


def test_failing_counts_counts_tests_not_summary_lines():
    pytest_out = ("FAILED tests/test_a.py::test_x - assert 0\nFAILED tests/test_a.py::test_y - assert 0\n"
                  "ERROR tests/test_b.py\n1 passed, 3 failed in 0.1s\n")
    assert verify.failing_counts(pytest_out) == {"tests/test_a.py": 2, "tests/test_b.py": 1}
    node_out = ("✖ failing tests:\n\ntest at tests/x.test.mjs:3:1\n✖ tests/x.test.mjs (2ms)\n"
                "test at tests/x.test.mjs:4:1\n✖ tests/x.test.mjs (2ms)\n")
    assert verify.failing_counts(node_out) == {"tests/x.test.mjs": 2}
