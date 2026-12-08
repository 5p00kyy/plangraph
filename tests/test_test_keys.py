"""Which plan keys let a builder add a test to an existing test file (verify's tamper rules, unchanged)."""
import sys

from tests.test_verify_run import Env, PY  # noqa: F401  (reuses the tmp git repo harness)
import pytest


@pytest.fixture()
def env(tmp_path, monkeypatch):
    return Env(tmp_path, monkeypatch)


ADD = "def test_a():\n    assert True\n\n\ndef test_b():\n    assert True\n\n\ndef test_c():\n    assert True\n"


def _plan(env, test=True, code="src/ship.py", extra=""):
    meta = f"test: {PY} -m pytest -q tests\n" if test else ""
    (env.vault / env.plan).write_text(
        f"---\ntype: plan\nworkspace: dir:{env.repo}\n{meta}---\n# Game\n\n"
        f"## Ship\nid:: ship\ncode:: {code}\n{extra}accept:: run: true\n")
    (env.repo / "tests" / "test_old.py").write_text(ADD)


def test_without_test_line_an_added_test_is_vetoed(env):
    _plan(env, test=False, code="src/ship.py, tests/test_old.py")
    r = env.verify()
    assert r["ok"] is False and r["tamper"]["files"] == ["tests/test_old.py"]


def test_test_line_alone_does_not_clear_an_unowned_test_file(env):
    _plan(env, test=True)
    r = env.verify()
    assert r["ok"] is False and r["tamper"]["files"] == ["tests/test_old.py"]


def test_test_line_plus_the_test_file_in_code_clears_a_pure_addition(env):
    _plan(env, test=True, code="src/ship.py, tests/test_old.py")
    r = env.verify()
    assert r["ok"] is True and r["tamper"]["extended"] == ["tests/test_old.py"]


def test_changes_tests_without_code_still_fails_on_scope(env):
    # the test file passes the tamper rule as declared, but it is outside the node's code::, so scope refuses it
    _plan(env, test=True, extra="changes_tests:: tests/test_old.py\n")
    r = env.verify()
    assert r["tamper"]["ok"] is True and r["scope"]["outside"] == ["tests/test_old.py"] and r["ok"] is False


def test_changes_tests_with_code_and_test_line_is_green(env):
    _plan(env, test=True, code="src/ship.py, tests/test_old.py", extra="changes_tests:: tests/test_old.py\n")
    r = env.verify()
    assert r["ok"] is True and r["tamper"]["declared"] == ["tests/test_old.py"]
