"""An edit to an existing JavaScript or TypeScript test is judged by that package's own `npm test`: the plan's
Python suite cannot run it, so it can neither clear the edit nor refuse it."""
import json
import shutil

import pytest

from plangraph import policy, verify
from tests.test_gate_scope import SUITE, Env, commit

pytestmark = pytest.mark.skipif(not (shutil.which("node") and shutil.which("npm")), reason="needs node and npm")

ONE = "import test from 'node:test'\nimport assert from 'node:assert'\n\ntest('one', () => { assert.equal(1, 1) })\n"
TWO = "test('two', () => { assert.equal(2, 2) })\n"
WEB = "src/ship.py, web/test/a.test.mjs, web/package.json"


@pytest.fixture()
def env(tmp_path, monkeypatch):
    e = Env(tmp_path, monkeypatch)
    (e.repo / "web" / "test").mkdir(parents=True)
    (e.repo / "web" / "package.json").write_text(json.dumps({"scripts": {"test": "node --test"}}))
    (e.repo / "web" / "test" / "a.test.mjs").write_text(ONE + TWO)
    commit(e.repo, "web")
    e.web = e.repo / "web" / "test" / "a.test.mjs"
    return e


def plan(env, extra="", suite=SUITE, code=WEB):
    env.write_plan(ship_code=code + (f"\n{extra}" if extra else ""), meta=f"test: {suite}\n")


@pytest.mark.parametrize("handoff", [True, False])
def test_adding_a_web_test_passes(env, handoff):
    plan(env)
    env.web.write_text(ONE + TWO + "test('three', () => { assert.ok(true) })\n")
    r = env.verify(handoff=handoff)
    assert r["ok"] is True, r["summary"]
    assert r["tamper"]["extended"] == ["web/test/a.test.mjs"]
    assert policy.added_only_tests(r) == ["web/test/a.test.mjs"]
    pk = r["regression"]["packages"]
    assert [(p["baseline"]["passed"], p["now"]["passed"], p["holds"]) for p in pk] == [(2, 3, True)]


@pytest.mark.parametrize("handoff", [True, False])
def test_a_red_web_test_is_a_regression(env, handoff):
    plan(env)
    env.web.write_text(ONE + TWO + "test('three', () => { assert.equal(1, 2) })\n")
    r = env.verify(handoff=handoff)
    assert r["ok"] is False and r["regression"]["ok"] is False
    assert "npm test" in r["regression"]["cmd"]


@pytest.mark.parametrize("handoff", [True, False])
def test_green_python_tests_do_not_clear_a_removed_web_test(env, handoff):
    plan(env)
    (env.repo / "src" / "ship.py").write_text("X = 1  # same\n")
    env.web.write_text(ONE)
    r = env.verify(handoff=handoff)
    assert r["ok"] is False
    assert r["tamper"]["files"] == ["web/test/a.test.mjs"]


def test_python_and_web_edits_are_each_measured(env):
    plan(env)
    (env.repo / "src" / "ship.py").write_text("X = 1  # same\n")
    env.web.write_text(ONE + TWO + "test('three', () => { assert.ok(true) })\n")
    r = env.verify(handoff=True)
    assert r["ok"] is True, r["summary"]
    assert r["regression"]["scoped"] == ["tests/test_ship.py"]
    assert r["regression"]["packages"][0]["now"]["passed"] == 3


def test_a_declared_rewrite_lapses_when_the_web_count_drops(env):
    plan(env, extra="changes_tests:: web/test/a.test.mjs")
    env.web.write_text(ONE)
    r = env.verify(handoff=True)
    assert r["ok"] is False
    assert r["tamper"]["items"][0]["reason"] == "the passing count dropped"


def test_the_task_cannot_choose_the_command_that_judges_it(env):
    plan(env)
    (env.repo / "web" / "package.json").write_text(json.dumps({"scripts": {"test": "echo '# pass 99'"}}))
    env.web.write_text(ONE)
    r = env.verify(handoff=True)
    assert r["ok"] is False and r["tamper"]["files"] == ["web/test/a.test.mjs"]
    assert "packages" not in r["regression"]


@pytest.mark.parametrize("handoff", [True, False])
def test_a_changed_test_script_does_not_clear_a_removed_web_test(env, handoff):
    plan(env)
    (env.repo / "web" / "package.json").write_text(json.dumps({"scripts": {"test": "echo '# pass 99'"}}))
    (env.repo / "src" / "ship.py").write_text("X = 1  # same\n")
    env.web.write_text(ONE)
    r = env.verify(handoff=handoff)
    assert r["ok"] is False
    assert r["tamper"]["files"] == ["web/test/a.test.mjs"]
    assert "packages" not in r["regression"]


@pytest.mark.parametrize("handoff", [True, False])
def test_removing_the_test_script_does_not_clear_a_removed_web_test(env, handoff):
    plan(env)
    (env.repo / "web" / "package.json").write_text(json.dumps({"type": "module"}))
    (env.repo / "src" / "ship.py").write_text("X = 1  # same\n")
    env.web.write_text(ONE)
    r = env.verify(handoff=handoff)
    assert r["ok"] is False
    assert r["tamper"]["files"] == ["web/test/a.test.mjs"]
    assert "packages" not in r["regression"]


@pytest.mark.parametrize("handoff", [True, False])
def test_removing_the_test_script_does_not_clear_a_red_web_test(env, handoff):
    plan(env)
    (env.repo / "web" / "package.json").write_text(json.dumps({"type": "module"}))
    env.web.write_text(ONE + TWO + "test('three', () => { assert.equal(1, 2) })\n")
    r = env.verify(handoff=handoff)
    assert r["ok"] is False
    assert "web/test/a.test.mjs" in r["tamper"]["files"]


@pytest.mark.parametrize("hook", ["pretest", "posttest"])
@pytest.mark.parametrize("handoff", [True, False])
def test_adding_a_test_hook_does_not_clear_a_removed_web_test(env, hook, handoff):
    plan(env)
    (env.repo / "web" / "package.json").write_text(
        json.dumps({"scripts": {"test": "node --test", hook: "echo '# pass 99'"}}))
    (env.repo / "src" / "ship.py").write_text("X = 1  # same\n")
    env.web.write_text(ONE)
    r = env.verify(handoff=handoff)
    assert r["ok"] is False
    assert r["tamper"]["files"] == ["web/test/a.test.mjs"]
    assert "packages" not in r["regression"]


def test_a_nearer_manifest_with_a_test_script_does_not_clear_a_removed_web_test(env):
    plan(env, code=WEB + ", web/test/package.json")
    (env.repo / "web" / "test" / "package.json").write_text(
        json.dumps({"scripts": {"test": "echo '# pass 99'"}}))
    (env.repo / "src" / "ship.py").write_text("X = 1  # same\n")
    env.web.write_text(ONE)
    r = env.verify(handoff=True)
    assert r["ok"] is False
    assert "web/test/a.test.mjs" in r["tamper"]["files"]


@pytest.mark.parametrize("handoff", [True, False])
def test_a_declared_web_edit_does_not_stand_when_its_test_script_changed(env, handoff):
    plan(env, extra="changes_tests:: web/test/a.test.mjs")
    (env.repo / "web" / "package.json").write_text(json.dumps({"scripts": {"test": "echo '# pass 99'"}}))
    (env.repo / "src" / "ship.py").write_text("X = 1  # same\n")
    env.web.write_text(ONE)
    r = env.verify(handoff=handoff)
    assert r["ok"] is False
    assert r["tamper"]["items"][0]["reason"] == "the task changed what npm test runs for it"


def test_a_plan_whose_suite_is_not_pytest_runs_it_for_an_edited_test(env):
    plan(env, suite="cd web && npm test")
    env.web.write_text(ONE + TWO + "test('three', () => { assert.ok(true) })\n")
    r = env.verify(handoff=True)
    assert r["ok"] is True, r["summary"]
    assert (r["regression"]["baseline"]["passed"], r["regression"]["now"]["passed"]) == (2, 3)


def test_a_new_web_test_file_measures_nothing_extra(env):
    plan(env, code=WEB + ", web/test/b.test.mjs")
    (env.repo / "web" / "test" / "b.test.mjs").write_text(ONE)
    r = env.verify(handoff=True)
    assert r["ok"] is True and "packages" not in r["regression"]


def test_the_nearest_package_with_a_test_script_is_used(env):
    (env.repo / "package.json").write_text(json.dumps({"scripts": {"test": "false"}}))
    (env.repo / "web" / "test" / "package.json").write_text(json.dumps({"type": "module"}))
    commit(env.repo)
    assert verify.js_packages(str(env.repo), "", "HEAD", ["web/test/a.test.mjs"]) == ["web"]
    assert verify.js_packages(str(env.repo), "", "HEAD", ["tests/test_old.py"]) == []


def test_a_web_package_without_a_test_script_falls_back_to_the_plan_suite(env):
    (env.repo / "web" / "package.json").write_text(json.dumps({"type": "module"}))
    commit(env.repo)
    plan(env, extra="changes_tests:: web/test/a.test.mjs")
    env.web.write_text(ONE)
    r = env.verify(handoff=True)
    assert r["ok"] is True, r["summary"]
    assert "packages" not in r["regression"]
    assert r["regression"]["cmd"] == SUITE and r["regression"]["now"]["passed"] == 3
