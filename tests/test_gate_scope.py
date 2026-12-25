"""Gate hand-off scope: at a kanban hand-off the gate runs the accept lines plus only the tests
that touch the card's changed files; the full suite runs once at landing.

``run(..., handoff=True)`` — used by ``gate`` only — scopes the regression section. Every other
caller of ``run`` (landing, the CLI) keeps the full suite."""
import shutil
import subprocess
import sys
import uuid

import pytest

from plangraph import journal, overlays, service, verify

PY = sys.executable
SUITE = f"{PY} -m pytest -q -p no:cacheprovider tests"


def git(repo, *a):
    return subprocess.run(["git", "-C", str(repo), *a], capture_output=True, text=True, check=True).stdout.strip()


def commit(repo, msg="c"):
    git(repo, "-c", "user.email=t@t", "-c", "user.name=t", "add", "-A")
    git(repo, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", msg)


class Env:
    """A tiny game: ship.py (owned by the ship card), a standalone test file, and — when asked —
    a test that imports src.ship. The suite is the repo's own pytest form (with a path argument)."""

    def __init__(self, tmp_path, monkeypatch, with_ship_test=True):
        self.with_ship_test = with_ship_test
        self.repo = tmp_path / "game"
        (self.repo / "src").mkdir(parents=True)
        (self.repo / "src" / "__init__.py").write_text("")
        (self.repo / "tests").mkdir()
        (self.repo / "src" / "ship.py").write_text("X = 1\n")
        (self.repo / "src" / "comets.py").write_text("Y = 1\n")
        (self.repo / "tests" / "test_old.py").write_text(
            "def test_a():\n    assert True\n\n\ndef test_b():\n    assert True\n")
        if with_ship_test:
            (self.repo / "tests" / "test_ship.py").write_text(
                "from src.ship import X\n\n\ndef test_x():\n    assert X == 1\n")
        git(self.repo, "init", "-q", "-b", "main")
        commit(self.repo, "init")
        self.vault = tmp_path / "vault"
        (self.vault / "P").mkdir(parents=True)
        (self.vault / ".plangraph-scratch").write_text("")
        self.plan = f"P/{uuid.uuid4().hex[:8]}.md"
        monkeypatch.setattr(service, "VAULT", self.vault)
        monkeypatch.setattr(overlays, "kanban_lookup", lambda ids: {})

    def code_anchor(self):
        files = ["src/ship.py"]
        if self.with_ship_test:
            files.append("tests/test_ship.py")
        return ", ".join(files)

    def write_plan(self, ship_code=None, meta=""):
        code = ship_code or self.code_anchor()
        (self.vault / self.plan).write_text(
            f"---\ntype: plan\nworkspace: dir:{self.repo}\n{meta}---\n# Game\n\n"
            f"## Ship\nid:: ship\ncode:: {code}\naccept:: run: true\n"
            f"## Comets\nid:: comets\ncard:: t_comets\ncode:: src/comets.py\naccept:: run: true\n\n"
            f"## Hits\nid:: hits\ncode:: src/hits/\naccept:: run: true\n")

    def verify(self, **kw):
        return verify.run(self.plan, "ship", **kw)


@pytest.fixture()
def env(tmp_path, monkeypatch):
    return Env(tmp_path, monkeypatch)


def test_handoff_scopes_to_the_tests_that_touch_the_change(env):
    env.write_plan(meta=f"test: {SUITE}\n")
    (env.repo / "src" / "ship.py").write_text("X = 2\n")
    (env.repo / "tests" / "test_ship.py").write_text(
        "from src.ship import X\n\n\ndef test_x():\n    assert X == 2\n")
    g = env.verify(handoff=True)["regression"]
    assert g["scoped"] == ["tests/test_ship.py"]
    # only the one test that touches ship ran — test_old's two tests did not
    assert g["now"] is not None and g["now"]["passed"] == 1 and g["now"]["failed"] == 0
    assert g["cmd"].endswith("tests/test_ship.py")
    r = env.verify(handoff=True)
    assert r["ok"] is True
    assert "regression scoped to 1 test file(s)" in r["summary"]
    assert "the whole suite runs at landing" in r["summary"]
    # landing still runs the full suite
    full = env.verify()["regression"]
    assert full["cmd"] == SUITE and full.get("scoped") is None
    assert full["now"] is not None and full["now"]["passed"] == 3


def test_handoff_red_touching_test_still_vetoes(env):
    env.write_plan(meta=f"test: {SUITE}\n")
    (env.repo / "src" / "ship.py").write_text("X = 2\n")   # the test still asserts X == 1
    r = env.verify(handoff=True)
    g = r["regression"]
    assert g["scoped"] == ["tests/test_ship.py"]
    assert g["ok"] is False and g["now"]["failed"] == 1
    assert r["ok"] is False and "REGRESSION" in r["summary"]
    assert "scope: only the 1 test file(s) that touch the changed files ran" in verify.format_report(r)


def test_handoff_without_relevant_tests_skips_the_suite(tmp_path, monkeypatch):
    e = Env(tmp_path, monkeypatch, with_ship_test=False)
    e.write_plan(meta=f"test: {SUITE}\n")
    (e.repo / "src" / "ship.py").write_text("X = 2\n")    # no test file imports ship
    r = e.verify(handoff=True)
    g = r["regression"]
    assert g["ok"] is True and g["now"] is None and g["scoped"] == []
    assert "no tests touch the changed files" in r["summary"]
    # the landing run is the one that pays for the suite
    full = e.verify()
    assert full["regression"]["now"] is not None and full["regression"]["now"]["passed"] == 2


def test_handoff_config_change_keeps_the_full_suite(tmp_path, monkeypatch):
    e = Env(tmp_path, monkeypatch, with_ship_test=False)
    (e.repo / "tests" / "conftest.py").write_text("def pytest_configure(config):\n    pass\n")
    commit(e.repo)
    e.write_plan(ship_code="src/ship.py, tests/conftest.py", meta=f"test: {SUITE}\n")
    (e.repo / "src" / "ship.py").write_text("X = 2\n")
    (e.repo / "tests" / "conftest.py").write_text("def pytest_configure(config):\n    config.x = 1\n")
    g = e.verify(handoff=True)["regression"]
    # conftest can touch every test: the whole suite ran (selection would have been empty)
    assert g.get("scoped") is None
    assert g["now"] is not None and g["now"]["passed"] == 2


def test_handoff_falls_back_to_full_suite_for_unscopable_command(env):
    # a selection exists (test_ship imports ship) but the suite command is not pytest:
    # the scope cannot be read, so the command runs as written
    env.write_plan(meta="test: make test\n")
    (env.repo / "src" / "ship.py").write_text("X = 2\n")
    (env.repo / "tests" / "test_ship.py").write_text(
        "from src.ship import X\n\n\ndef test_x():\n    assert X == 2\n")
    g = env.verify(handoff=True)["regression"]
    assert g["cmd"] == "make test"
    assert g["now"] is not None        # the command ran as written
    assert g.get("scoped") is None


def test_scoped_test_files(tmp_path):
    ws = tmp_path / "ws"
    (ws / "a" / "b").mkdir(parents=True)
    (ws / "tests").mkdir()
    (ws / "a" / "b" / "mod.py").write_text("f = 1\n")
    (ws / "tests" / "test_a.py").write_text("from a.b import mod\n")
    (ws / "tests" / "test_b.py").write_text("import a.b.mod\n")
    (ws / "tests" / "test_c.py").write_text("from a import b\n")            # the package only: no
    (ws / "tests" / "test_d.py").write_text("def test_d():\n    assert True\n")
    (ws / "tests" / "test_e.py").write_text("from a.b.mod import f\n")
    sel, broad = verify.scoped_test_files(str(ws), ["a/b/mod.py", "tests/test_d.py"])
    assert broad == []
    assert sel == ["tests/test_a.py", "tests/test_b.py", "tests/test_d.py", "tests/test_e.py"]
    assert verify.scoped_test_files(str(ws), ["tests/test_d.py"]) == (["tests/test_d.py"], [])
    assert verify.scoped_test_files(str(ws), ["README.md"]) == ([], [])
    assert verify.scoped_test_files(str(ws), ["tests/conftest.py"]) == ([], ["tests/conftest.py"])
    assert verify.scoped_test_files(str(ws), ["pyproject.toml"]) == ([], ["pyproject.toml"])


def test_scoped_command(tmp_path):
    ws = tmp_path / "ws"
    (ws / "tests").mkdir(parents=True)
    (ws / "tests" / "x.py").write_text("def test_x():\n    assert True\n")
    assert verify.scoped_command(SUITE, ["tests/x.py"], str(ws)) == \
        f"{PY} -m pytest -q -p no:cacheprovider tests/x.py"
    assert verify.scoped_command("pytest -q", ["a.py", "b/c.py"], str(ws)) == "pytest -q a.py b/c.py"
    assert verify.scoped_command("pytest -q tests/", ["a.py"], str(ws)) == "pytest -q a.py"
    assert verify.scoped_command("pytest -q tests", ["a.py"], str(ws)) == "pytest -q a.py"
    assert verify.scoped_command("env -u VIRTUAL_ENV PYTHONPATH=. pytest -q", ["a.py"], str(ws)) == \
        "env -u VIRTUAL_ENV PYTHONPATH=. pytest -q a.py"
    assert verify.scoped_command("pytest -k 'test_x' -q", ["a.py"], str(ws)) == "pytest -k test_x -q a.py"
    assert verify.scoped_command("make test", ["a.py"], str(ws)) is None
    assert verify.scoped_command("pytest -q", ["my tests/x.py"], str(ws)) == "pytest -q 'my tests/x.py'"


def test_gate_runs_the_scoped_suite_at_handoff(env):
    env.write_plan(meta=f"flow: lane\nreviewer: reviewer\ntest: {SUITE}\n")
    (env.repo / "src" / "ship.py").write_text("X = 2\n")
    (env.repo / "tests" / "test_ship.py").write_text(
        "from src.ship import X\n\n\ndef test_x():\n    assert X == 2\n")
    res = verify.gate(env.plan, "ship")
    assert res["lane"] is True and res["ok"] is True
    assert res["report"]["regression"]["scoped"] == ["tests/test_ship.py"]
    # the accept line ran, the scoped regression ran, the rest of the suite did not
    assert res["report"]["criteria"][0]["ok"] is True
    assert res["report"]["regression"]["now"]["passed"] == 1


def test_handoff_allows_extending_its_own_tests(tmp_path, monkeypatch):
    e = Env(tmp_path, monkeypatch, with_ship_test=False)
    e.write_plan(ship_code="src/ship.py, tests/test_old.py", meta=f"test: {SUITE}\n")
    (e.repo / "src" / "ship.py").write_text("X = 2\n")
    (e.repo / "tests" / "test_old.py").write_text(
        "def test_a():\n    assert True\n\n\ndef test_b():\n    assert True\n\n"
        "\ndef test_c():\n    assert True\n")
    r = e.verify(handoff=True)
    assert r["ok"] is True
    assert r["tamper"]["ok"] is True and r["tamper"]["extended"] == ["tests/test_old.py"]
    assert "scoped run green" in r["tamper"]["note"]
    assert r["regression"]["scoped"] == ["tests/test_old.py"]
    assert r["regression"]["now"]["passed"] == 3


# ---- a changed test that is not pytest cannot be scoped: the whole suite proves it held ----

JS_SUITE = "node --test tests/ship.test.js"
JS_TEST = ('const t = require("node:test"), a = require("node:assert");\n'
           't("x", () => a.equal(require("../src/ship.js"), %s));\n')


def js_card(env, meta="", field=""):
    (env.repo / "src" / "ship.js").write_text("module.exports = 1;\n")
    (env.repo / "tests" / "ship.test.js").write_text(JS_TEST % 1)
    commit(env.repo, "js")
    env.write_plan(ship_code="src/ship.js, tests/ship.test.js", meta=f"test: {JS_SUITE}\n{meta}")
    if field:
        p = env.vault / env.plan
        p.write_text(p.read_text().replace("id:: ship\n", f"id:: ship\n{field}\n"))


@pytest.mark.skipif(not shutil.which("node"), reason="needs node")
def test_a_declared_js_test_change_is_proved_by_the_suite_at_handoff(env):
    js_card(env, field="changes_tests:: tests/ship.test.js")
    (env.repo / "src" / "ship.js").write_text("module.exports = 2;\n")
    (env.repo / "tests" / "ship.test.js").write_text(JS_TEST % 2)
    r = env.verify(handoff=True)
    assert r["tamper"]["ok"], r["tamper"]
    assert r["regression"]["now"]["passed"] == 1
    assert r["ok"]


@pytest.mark.skipif(not shutil.which("node"), reason="needs node")
def test_a_declared_js_test_change_that_fails_is_refused_at_handoff(env):
    js_card(env, field="changes_tests:: tests/ship.test.js")
    (env.repo / "tests" / "ship.test.js").write_text(JS_TEST % 2)      # the code still says 1
    r = env.verify(handoff=True)
    assert not r["ok"] and r["regression"]["ok"] is False


@pytest.mark.skipif(not shutil.which("node"), reason="needs node")
def test_an_undeclared_js_test_rewrite_is_still_tamper_at_handoff(env):
    js_card(env)
    (env.repo / "tests" / "ship.test.js").write_text('require("node:test")("y", () => {});\n')
    env.write_plan(ship_code="src/ship.js", meta=f"test: {JS_SUITE}\n")      # the test is not the task's
    assert not env.verify(handoff=True)["tamper"]["ok"]


@pytest.mark.skipif(not shutil.which("node"), reason="needs node")
def test_a_js_source_change_alone_still_leaves_the_suite_to_landing(env):
    js_card(env)
    (env.repo / "src" / "ship.js").write_text("module.exports = 1; // same\n")
    r = env.verify(handoff=True)
    assert r["ok"] and r["regression"]["now"] is None
