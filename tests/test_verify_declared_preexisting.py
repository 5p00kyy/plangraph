"""A `changes_tests::` declaration holds when the suite was already red before the task, in tests the
task doesn't own; it still lapses when the task adds a failure or a failure lands in its own tests."""
import sys

from test_verify_run import Env, commit

PY = sys.executable


def _setup(tmp_path, monkeypatch):
    env = Env(tmp_path, monkeypatch)
    (env.repo / "tests" / "test_broken.py").write_text("def test_x():\n    assert False\n")
    commit(env.repo, "pre-existing red test")
    (env.vault / env.plan).write_text(
        f"---\ntype: plan\nworkspace: dir:{env.repo}\ntest: {PY} -m pytest -q tests\n---\n# Game\n\n"
        f"## Ship\nid:: ship\ncode:: src/ship.py, tests/test_old.py\n"
        f"changes_tests:: tests/test_old.py\naccept:: run: true\n")
    return env


def _rewrite_old(env, body):
    (env.repo / "tests" / "test_old.py").write_text(body)


def test_declared_change_holds_over_preexisting_failure(tmp_path, monkeypatch):
    env = _setup(tmp_path, monkeypatch)
    # rewrite test_b's assertion (a declared change, not an extension); the suite stays at 1 pre-existing fail
    _rewrite_old(env, "def test_a():\n    assert True\n\n\ndef test_b():\n    assert 1 == 1\n")
    r = env.verify()
    assert r["regression"]["ok"] is True
    assert r["tamper"]["ok"] is True, r["tamper"]
    assert "declared test change" in r["tamper"].get("note", "")
    assert r["ok"] is True


def test_declared_change_lapses_when_task_adds_a_failure(tmp_path, monkeypatch):
    env = _setup(tmp_path, monkeypatch)
    _rewrite_old(env, "def test_a():\n    assert True\n\n\ndef test_b():\n    assert False\n")
    r = env.verify()
    assert r["tamper"]["ok"] is False
    assert r["ok"] is False


def test_declared_change_lapses_when_own_test_fails_even_at_same_count(tmp_path, monkeypatch):
    env = _setup(tmp_path, monkeypatch)
    # fix the pre-existing failure and break an owned test instead: same fail count, but now it's ours
    (env.repo / "tests" / "test_broken.py").write_text("def test_x():\n    assert True\n")
    _rewrite_old(env, "def test_a():\n    assert True\n\n\ndef test_b():\n    assert False\n")
    r = env.verify()
    assert r["tamper"]["ok"] is False
    assert r["ok"] is False
