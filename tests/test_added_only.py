"""A pure addition to an existing test file does not hold the work for the owner (verify + policy)."""
import pytest

from plangraph import policy, verify
from tests.test_verify_run import Env, PY, commit, git  # noqa: F401  (the tmp git repo harness)

CLS_BASE = ("import unittest\n\n\nclass NotesTest(unittest.TestCase):\n"
            "    def test_a(self):\n        self.assertEqual(1, 1)\n\n"
            "    def test_b(self):\n        self.assertTrue(True)\n")


@pytest.fixture()
def env(tmp_path, monkeypatch):
    e = Env(tmp_path, monkeypatch)
    (e.repo / "tests" / "test_old.py").write_text(CLS_BASE)
    commit(e.repo, "class tests")
    (e.vault / e.plan).write_text(
        f"---\ntype: plan\nworkspace: dir:{e.repo}\ntest: {PY} -m pytest -q tests\n---\n# Game\n\n"
        f"## Ship\nid:: ship\ncode:: src/ship.py, tests/test_old.py\naccept:: run: true\n")
    return e


def _write(env, text):
    (env.repo / "tests" / "test_old.py").write_text(text)


def _decide(report):
    node = {"id": "ship", "kind": "task", "code": ["src/ship.py", "tests/test_old.py"],
            "accept": ["run: true"], "risk": {"score": 13}}
    review = {"verdict": "approve", "probes": 1, "lines": ["ran it"], "card": "c1"}
    return policy.decide(node, report, review, {"autonomy": "auto"}, record=False)


def test_pure_append_of_a_method_is_added_only_and_lands_as_t1(env):
    _write(env, CLS_BASE + "\n    def test_c(self):\n        self.assertTrue(True)\n")
    r = env.verify()
    assert r["ok"] is True and r["tamper"]["extended"] == ["tests/test_old.py"]
    assert r["tamper"]["added_only"] == ["tests/test_old.py"]
    d = _decide(r)
    assert d["tier"] in ("T0", "T1") and d["action"] in ("land", "digest"), d
    assert "added tests only, no existing line changed: tests/test_old.py" in d["reasons"], d
    assert not any(x.startswith("changed tests") for x in d["reasons"]), d


def test_a_new_function_after_the_class_is_added_only(env):
    _write(env, CLS_BASE + "\n\ndef test_module_level():\n    assert True\n")
    r = env.verify()
    assert r["tamper"]["added_only"] == ["tests/test_old.py"]


def test_editing_an_existing_assertion_still_goes_to_the_owner(env):
    _write(env, CLS_BASE.replace("assertEqual(1, 1)", "assertEqual(2, 2)")
           + "\n    def test_c(self):\n        self.assertTrue(True)\n")
    r = env.verify()
    assert r["ok"] is True and r["tamper"]["extended"] == ["tests/test_old.py"]
    assert "added_only" not in r["tamper"]
    d = _decide(r)
    assert d["tier"] == "T2" and any(x.startswith("changed tests: tests/test_old.py") for x in d["reasons"]), d


def test_a_line_inserted_inside_an_existing_test_is_not_added_only(env):
    _write(env, CLS_BASE.replace("        self.assertTrue(True)\n",
                                 "        self.assertTrue(True)\n        self.assertTrue(1)\n")
           + "\n    def test_c(self):\n        self.assertTrue(True)\n")
    r = env.verify()
    assert "added_only" not in r["tamper"]
    assert _decide(r)["tier"] == "T2"


def test_appending_a_duplicate_test_name_goes_to_the_owner(env):
    _write(env, CLS_BASE + "\n    def test_a(self):\n        self.assertTrue(True)\n")
    r = env.verify()
    assert "added_only" not in r["tamper"]
    assert _decide(r)["tier"] == "T2"


def test_a_duplicate_name_in_another_class_is_a_different_test(env):
    _write(env, CLS_BASE + "\n\nclass OtherTest(unittest.TestCase):\n    def test_a(self):\n        self.assertTrue(True)\n")
    r = env.verify()
    assert r["tamper"]["added_only"] == ["tests/test_old.py"]


def test_an_added_skip_marker_is_still_tamper(env):
    _write(env, CLS_BASE + "\n    @unittest.skip('later')\n    def test_c(self):\n        self.assertTrue(True)\n")
    r = env.verify()
    assert r["tamper"]["ok"] is False and "tests/test_old.py" in r["tamper"]["files"]
    assert "added_only" not in r["tamper"]
    assert any("added skip marker" in w for w in r["tamper"]["why"])
    assert _decide(r)["tier"] == "T3"


def test_a_failing_suite_does_not_make_an_addition_lighter(env):
    _write(env, CLS_BASE + "\n    def test_c(self):\n        self.assertTrue(False)\n")
    r = env.verify()
    assert r["ok"] is False and "extended" not in r["tamper"]


def test_py_added_only_unit():
    f = verify._py_added_only
    assert f("def test_a():\n    pass\n", "def test_a():\n    pass\n\n\ndef test_b():\n    pass\n")
    assert not f("def test_a():\n    pass\n", "def test_a():\n    pass\n\n\ndef test_a():\n    pass\n")
    assert not f("def test_a():\n    pass\n", "def test_a():\n    assert 1\n")
    assert not f("def test_a():\n    pass\n", "def test_a(:\n")        # does not parse: unknown, so not added-only
    assert not f("def test_a():\n    pass\n\ndef test_b():\n    pass\n",
                 "def test_b():\n    pass\n\ndef test_a():\n    pass\n")   # reordered


# ---- policy straight at decide(): old reports keep today's decision -------------------------------
def _report(**tamper):
    return {"ok": True, "scope": {"ok": True, "owned_changed": ["src/ship.py", "tests/test_old.py"]},
            "tamper": {"ok": True, "files": [], "why": [], "extended": ["tests/test_old.py"], **tamper},
            "confinement": {"ok": True},
            "regression": {"ok": True, "cmd": "x", "baseline": {"passed": 2}, "now": {"passed": 3}}}


def test_an_old_report_without_the_field_decides_as_today():
    d = _decide(_report())
    assert d["tier"] == "T2" and any(x.startswith("changed tests: tests/test_old.py") for x in d["reasons"]), d
    assert not any("added tests only" in x for x in d["reasons"])


def test_added_only_with_the_suite_holding_is_t1():
    d = _decide(_report(added_only=["tests/test_old.py"]))
    assert d["tier"] == "T1" and d["action"] == "digest", d
    # the build also changed src/ship.py, so the reason must not call the whole change "tests only" (#22)
    assert "tests extended without changing an existing line: tests/test_old.py" in d["reasons"], d
    assert not any("added tests only" in x for x in d["reasons"]), d
    assert policy.added_only_tests(_report(added_only=["tests/test_old.py"])) == ["tests/test_old.py"]
    assert policy.added_only_tests(_report()) == [] and policy.added_only_tests(None) == []


def test_added_only_without_a_holding_suite_keeps_the_hold():
    v = _report(added_only=["tests/test_old.py"])
    v["regression"] = {"ok": None, "cmd": None, "baseline": None, "now": None}
    d = _decide(v)
    assert d["tier"] == "T2" and any(x.startswith("changed tests:") for x in d["reasons"]), d


def test_added_only_on_one_of_two_files_holds_for_the_other():
    v = _report(added_only=["tests/test_old.py"], extended=["tests/test_old.py", "tests/test_x.py"])
    d = _decide(v)
    assert d["tier"] == "T2" and "changed tests: tests/test_x.py" in d["reasons"], d


def test_added_only_cannot_lift_real_tamper():
    v = _report(added_only=["tests/test_old.py"])
    v["tamper"].update(ok=False, files=["tests/test_old.py"], why=["modified existing test file tests/test_old.py"])
    v["ok"] = False
    assert _decide(v)["tier"] == "T3"


# ---- a module-level import may be widened ---------------------------------------------------------
HELPERS = ("def count(xs):\n    return len(xs)\n\n\ndef total_counts(xs):\n    return len(xs)\n\n\n"
           "def other(xs):\n    return 0\n")
IMP_BASE = ("from helpers import count\n\n\n"
            "def test_count():\n    assert count([1]) == 1\n\n\n"
            "def test_count_two():\n    assert count([1, 2]) == 2\n")
NEW_TESTS = "\n\ndef test_total():\n    assert total_counts([1]) == 1\n"


@pytest.fixture()
def imp(tmp_path, monkeypatch):
    e = Env(tmp_path, monkeypatch)
    (e.repo / "tests" / "helpers.py").write_text(HELPERS)
    (e.repo / "tests" / "test_old.py").write_text(IMP_BASE)
    commit(e.repo, "import tests")
    (e.vault / e.plan).write_text(
        f"---\ntype: plan\nworkspace: dir:{e.repo}\ntest: {PY} -m pytest -q tests\n---\n# Game\n\n"
        f"## Ship\nid:: ship\ncode:: src/ship.py, tests/test_old.py\naccept:: run: true\n")
    return e


def _imp_run(env, text):
    _write(env, text)
    return env.verify()


def test_a_widened_import_with_appended_tests_is_added_only_and_lands_as_t1(imp):
    r = _imp_run(imp, IMP_BASE.replace("import count\n", "import count, total_counts\n") + NEW_TESTS)
    assert r["ok"] is True and r["tamper"]["extended"] == ["tests/test_old.py"], r
    assert r["tamper"]["added_only"] == ["tests/test_old.py"]
    assert r["tamper"]["added_widened"] == ["tests/test_old.py"]
    d = _decide(r)
    assert d["tier"] in ("T0", "T1") and d["action"] in ("land", "digest"), d
    assert "added tests and widened an import, no existing test changed: tests/test_old.py" in d["reasons"], d
    assert not any(x.startswith(("changed tests", "added tests only")) for x in d["reasons"]), d


def test_a_parenthesised_multiline_import_widened_is_added_only(imp):
    _write(imp, "from helpers import (\n    count,\n    other,\n)\n" + IMP_BASE.split("\n", 1)[1])
    imp.verify()
    # the base file is now this form: commit it, then widen it across lines
    commit(imp.repo, "multi-line import")
    r = _imp_run(imp, "from helpers import (\n    count,\n    other,\n    total_counts,\n)\n"
                 + IMP_BASE.split("\n", 1)[1] + NEW_TESTS)
    assert r["tamper"]["added_only"] == ["tests/test_old.py"], r
    assert _decide(r)["tier"] == "T1"


def test_import_a_widened_to_import_a_b_is_added_only(tmp_path, monkeypatch):
    e = Env(tmp_path, monkeypatch)
    (e.repo / "tests" / "test_old.py").write_text("import os\n\n\ndef test_a():\n    assert os.sep\n")
    commit(e.repo, "plain import")
    (e.vault / e.plan).write_text(
        f"---\ntype: plan\nworkspace: dir:{e.repo}\ntest: {PY} -m pytest -q tests\n---\n# Game\n\n"
        f"## Ship\nid:: ship\ncode:: src/ship.py, tests/test_old.py\naccept:: run: true\n")
    r = _imp_run(e, "import os, sys\n\n\ndef test_a():\n    assert os.sep\n\n\n"
                 "def test_b():\n    assert sys.path\n")
    assert r["tamper"]["added_only"] == ["tests/test_old.py"], r
    assert _decide(r)["tier"] == "T1"


def _held(env, text):
    r = _imp_run(env, text)
    assert r["ok"] is True and r["tamper"]["extended"] == ["tests/test_old.py"], r
    assert "added_only" not in r["tamper"] and "added_widened" not in r["tamper"], r
    d = _decide(r)
    assert d["tier"] == "T2" and any(x.startswith("changed tests: tests/test_old.py") for x in d["reasons"]), d


def test_a_widened_name_that_collides_with_a_base_definition_goes_to_the_owner(imp):
    base = IMP_BASE + "\n\ndef total_counts(xs):\n    return 42\n\n\ndef test_local():\n    assert total_counts([]) == 42\n"
    _write(imp, base)
    commit(imp.repo, "base with a local total_counts")
    _held(imp, base.replace("import count\n", "import count, total_counts\n")
          + "\n\ndef test_x():\n    assert True\n")


def test_a_narrowed_import_goes_to_the_owner(imp):
    _write(imp, "from helpers import count, other\n" + IMP_BASE.split("\n", 1)[1])
    commit(imp.repo, "two names")
    _held(imp, IMP_BASE + "\n\ndef test_x():\n    assert True\n")


def test_a_changed_import_module_goes_to_the_owner(imp):
    (imp.repo / "tests" / "helpers2.py").write_text(HELPERS)
    commit(imp.repo, "second helper module")
    _held(imp, IMP_BASE.replace("from helpers import count", "from helpers2 import count", 1) + NEW_TESTS.replace("total_counts", "count"))


def test_a_changed_alias_goes_to_the_owner(imp):
    _write(imp, "from helpers import count as c\n" + IMP_BASE.split("\n", 1)[1].replace("assert count(", "assert c("))
    commit(imp.repo, "aliased")
    base = (imp.repo / "tests" / "test_old.py").read_text()
    _held(imp, base.replace("count as c", "count as d, other").replace("assert c(", "assert d(") + "\n\ndef test_total():\n    assert other([1]) == 0\n")


def test_a_widened_import_plus_an_edited_assertion_goes_to_the_owner(imp):
    _held(imp, IMP_BASE.replace("import count\n", "import count, total_counts\n").replace("== 2", "== 3")
          .replace("count([1, 2]) == 3", "count([1, 2, 3]) == 3") + NEW_TESTS)


def test_py_added_only_widening_unit():
    f = verify._py_added_only
    base = "from m import a\n\n\ndef test_a():\n    assert a\n"
    assert f(base, "from m import a, b\n\n\ndef test_a():\n    assert a\n")
    assert f(base, "from m import b, a\n\n\ndef test_a():\n    assert a\n")
    assert not f(base, "from m import a as b\n\n\ndef test_a():\n    assert b\n")
    assert not f(base, "from m import a, a as b2, test_a\n\n\ndef test_a():\n    assert a\n")  # rebinds a def
    assert not f(base, "from . import a, b\n\n\ndef test_a():\n    assert a\n")              # level changed
    assert not f(base, "from m import *\n\n\ndef test_a():\n    assert a\n")
    assert not f(base, "from m import a, *\n\n\ndef test_a():\n    assert a\n")
    assert f(base, "from m import a, b\nfrom m import c\n\n\ndef test_a():\n    assert a\n")      # a new import line too
    # a nested import stays strict
    nested = "def test_a():\n    from m import a\n    assert a\n"
    assert not f(nested, "def test_a():\n    from m import a, b\n    assert a\n")
    # an added name that the base file already mentions (a global it reads) is not free
    assert not f("from m import a\n\n\ndef test_a():\n    assert a(b)\n", "from m import a, b\n\n\ndef test_a():\n    assert a(b)\n")
    w: list = []
    assert f(base, "from m import a, b\n\n\ndef test_a():\n    assert a\n", w) and w
    w = []
    assert f(base, base + "\n\ndef test_b():\n    pass\n", w) and not w


def _decide_scored(report, score):
    node = {"id": "ship", "kind": "task", "code": ["tests/test_old.py"],
            "accept": ["run: true"], "risk": {"score": score}}
    review = {"verdict": "approve", "probes": 1, "lines": ["ran it"], "card": "c1"}
    return policy.decide(node, report, review, {"autonomy": "auto"}, record=False)


def test_a_mid_risk_score_does_not_read_as_a_miss_on_tests_only_work(env):
    # the build changes only a test file, by adding to it: the tests-only rule lands it, not the score
    (env.vault / env.plan).write_text(
        f"---\ntype: plan\nworkspace: dir:{env.repo}\ntest: {PY} -m pytest -q tests\n---\n# Game\n\n"
        f"## Ship\nid:: ship\ncode:: tests/test_old.py\naccept:: run: true\n")
    _write(env, CLS_BASE + "\n    def test_c(self):\n        self.assertTrue(True)\n")
    r = env.verify()
    assert r["scope"]["owned_changed"] == ["tests/test_old.py"], r["scope"]
    d = _decide_scored(r, 37)
    assert d["tier"] == "T1", d
    assert "risk 37, but tests-only work lands without Accept" in d["reasons"], d
    assert "risk 37 (>= 25)" not in d["reasons"], d
    assert "added tests only, no existing line changed: tests/test_old.py" in d["reasons"], d


def test_a_mid_risk_score_still_reads_as_before_when_other_files_changed(env):
    # tests plus source: the score is part of why this lands in the digest, so the old wording stays
    _write(env, CLS_BASE + "\n    def test_c(self):\n        self.assertTrue(True)\n")
    (env.repo / "src").mkdir(exist_ok=True)
    (env.repo / "src" / "ship.py").write_text("X = 2  # changed by the build\n")
    r = env.verify()
    d = _decide_scored(r, 37)
    assert "risk 37 (>= 25)" in d["reasons"], d
    assert not any("tests-only work" in x for x in d["reasons"]), d
