"""`findings.of` names two reds correctly: a `test:` suite that could not start, and a card whose added lines
cite the plan.

Both were mislabels seen on real cards:

1. The plan's `test:` suite exiting 126/127 (a card worktree with no `.venv` is the everyday case) never ran a
   test. verify already says "could not start" in the summary, but `findings.of` still appended a `regression`
   finding and `reasons` still rendered "regression: tests got worse than the baseline". It is `suite_unstarted`
   now: still red, never a regression.
2. verify reports a card whose own added lines cite the plan under `traces` (summary "..., plan traces found").
   `findings.of` had no branch for it, so it fell through to the generic `verify_failed` finding with
   `clearable_by: owner`. Rewriting the comment and rerunning the checks clears it, so it is `plan_traces` with
   `clearable_by: recheck`, like `check_red`.

The codes for criteria, scope, tamper, regression, confinement, typecheck and ci are unchanged.
"""
import pytest

from plangraph import findings, policy
from test_verify_run import Env

NOT_FOUND = "/bin/sh: 1: .venv/bin/python: not found"       # the shell's own words when the command is not there
SUITE = ".venv/bin/python -m pytest -q tests"               # the plan's `test:` line in a worktree with no .venv


def _report(**over) -> dict:
    """A red verify report with the shape `verify.run` writes and no problem in it but the one a test adds."""
    rep = {
        "ok": False, "criteria": [{"kind": "run", "ok": True}], "manual": [],
        "scope": {"ok": True, "outside": [], "owned_changed": ["src/ship.py"]},
        "tamper": {"ok": True, "files": [], "why": []},
        "confinement": {"ok": True},
        "regression": {"ok": True, "cmd": None, "baseline": None, "now": None},
        "summary": "1 check passed · 1 file changed",
    }
    rep.update(over)
    return rep


def codes(fs: list[dict]) -> list[str]:
    return [f["code"] for f in fs]


# ------------------------------------------ a suite that could not start is not a regression --
def test_a_suite_that_could_not_start_is_not_a_regression():
    """exit 127 and the summary's own "could not start": the reason says so, and never "tests got worse"."""
    rep = _report(
        regression={"ok": False, "cmd": SUITE, "baseline": {"exit": 127, "passed": None, "failed": None},
                    "now": {"exit": 127, "passed": None, "failed": None, "failing": []},
                    "could_not_start": NOT_FOUND},
        summary=f"1 check passed · 1 file changed · 1 check could not start ({NOT_FOUND})")
    fs = findings.of(rep)
    assert codes(fs) == ["suite_unstarted"], fs
    assert fs[0]["clearable_by"] == "recheck"           # a rerun reads the suite again
    assert fs[0]["evidence"]["could_not_start"] == NOT_FOUND
    rs = findings.reasons(rep, fs)
    assert any(r.startswith("the test suite could not start") for r in rs), rs
    assert not any("regression" in r for r in rs), rs


def test_the_exit_alone_marks_the_suite_unstarted():
    """A report that carries the exit but not verify's note still reads as a suite that never ran."""
    rep = _report(regression={"ok": False, "cmd": SUITE, "baseline": None,
                              "now": {"exit": 126, "passed": None, "failed": None, "failing": []}},
                  summary="1 check passed · 1 file changed · 1 check could not start")
    fs = findings.of(rep)
    assert codes(fs) == ["suite_unstarted"] and fs[0]["clearable_by"] == "recheck", fs


def test_a_suite_that_really_got_worse_is_still_a_regression():
    rep = _report(
        regression={"ok": False, "cmd": SUITE, "baseline": {"exit": 0, "passed": 5, "failed": 0},
                    "now": {"exit": 1, "passed": 4, "failed": 1, "failing": ["tests/test_old.py"]}},
        summary="1 check passed · 1 file changed · tests 4 pass, 1 fail (was 5 pass) REGRESSION")
    fs = findings.of(rep)
    assert codes(fs) == ["regression"] and fs[0]["clearable_by"] == "recheck", fs
    assert findings.reasons(rep, fs) == ["verification is red", "regression: tests got worse than the baseline"]


def test_a_suite_that_failed_without_counts_is_still_a_regression():
    """exit 1 with no counts is a real failure, not a suite that never ran: only 126/127 mean 'could not start'."""
    rep = _report(regression={"ok": False, "cmd": SUITE, "baseline": None,
                              "now": {"exit": 1, "passed": None, "failed": None, "failing": []}},
                  summary="1 check passed · 1 file changed · tests exit 1 REGRESSION")
    assert codes(findings.of(rep)) == ["regression"]


# ------------------------------------------------- a card's added lines that cite the plan --
def test_added_lines_that_cite_the_plan_are_cleared_by_a_recheck():
    rep = _report(
        traces={"ok": False, "count": 2, "files": ["src/ship.py"],
                "reason": "src/ship.py:3: say what the code does, not which task wrote it"},
        summary="1 check passed · 1 file changed · plan traces found")
    fs = findings.of(rep)
    assert len(fs) == 1 and codes(fs) == ["plan_traces"], fs
    assert fs[0]["clearable_by"] == "recheck"           # not the generic `verify_failed`'s owner
    assert fs[0]["evidence"]["files"] == ["src/ship.py"] and fs[0]["evidence"]["count"] == 2
    assert findings.machine_clearable(fs) is True
    assert any(r.startswith("added lines cite the plan") for r in findings.reasons(rep, fs))


def test_policy_offers_the_rerun_for_a_trace_only_hold():
    node = {"id": "n", "kind": "task", "code": ["src/ship.py"], "accept": ["run: true"],
            "risk": {"score": 10, "floors": []}}
    review = {"verdict": "approve", "lines": ["ran it"], "probes": 1}
    rep = _report(traces={"ok": False, "count": 1, "files": ["src/ship.py"], "reason": "src/ship.py:3: ..."},
                  summary="1 check passed · 1 file changed · plan traces found")
    d = policy.decide(node, rep, review, {"autonomy": "auto"}, record=False)
    assert d["tier"] == "T3" and d["action"] == "stop" and d["recheck"] is True, d
    assert {f["clearable_by"] for f in d["findings"]} == {"recheck"}, d


# ------------------------------------------------------- clean reports and the older codes --
def test_a_clean_report_still_has_no_findings():
    rep = _report(
        ok=True, criteria=[{"kind": "run", "ok": True}],
        regression={"ok": True, "cmd": SUITE, "baseline": {"exit": 0, "passed": 5, "failed": 0},
                    "now": {"exit": 0, "passed": 5, "failed": 0, "failing": []}},
        summary="1 check passed · 1 file changed · tests 5 pass")
    assert findings.of(rep) == []
    assert findings.reasons(rep, []) == []
    # a traces object that passes is no finding either
    assert findings.of({**rep, "traces": {"ok": True, "count": 0, "files": []}}) == []


@pytest.mark.parametrize("over,code,by", [
    ({"criteria": [{"kind": "run", "ok": False, "exit": 3, "cmd": "run: exit 3"}],
      "summary": "0 checks passed, 1 failed"}, "check_red", "recheck"),
    ({"scope": {"ok": False, "outside": ["README.md"], "owned_changed": ["src/ship.py"]}},
     "scope_outside", "owner"),
    ({"tamper": {"ok": False, "files": ["tests/test_old.py"],
                 "why": ["modified existing test file tests/test_old.py"]}}, "tamper_undeclared_edit", "owner"),
    ({"confinement": {"ok": False, "files": ["/live/src/ship.py"]}}, "live_checkout_changed", "owner"),
    ({"typecheck": {"ok": False, "cmd": "tsc", "exit": 2}}, "typecheck_red", "recheck"),
    ({"ci": {"ok": False, "cmd": "ci", "failed": {"cmd": "lint"}, "error": "boom"}}, "ci_red", "recheck"),
])
def test_the_existing_codes_and_who_can_clear_them_are_unchanged(over, code, by):
    fs = findings.of(_report(**over))
    assert codes(fs) == [code], fs
    assert fs[0]["clearable_by"] == by


# ------------------------------------------------ the same two cases through verify.run --
def test_verify_reports_a_suite_that_could_not_start_as_suite_unstarted(tmp_path, monkeypatch):
    """A card worktree with no `.venv`: verify's own report carries the exit, and the finding is not `regression`."""
    e = Env(tmp_path, monkeypatch)
    e.write_plan(ship_accept=("run: true",), meta=f"test: {SUITE}\n")
    (e.repo / "src" / "ship.py").write_text("X = 2\n")
    r = e.verify()

    assert r["ok"] is False
    assert r["regression"]["now"]["exit"] in (126, 127) and "could not start" in r["summary"], r["summary"]
    assert codes(r["findings"]) == ["suite_unstarted"], r["findings"]
    assert r["findings"][0]["clearable_by"] == "recheck"
    assert any(x.startswith("the test suite could not start") for x in findings.reasons(r, r["findings"]))


def test_verify_reports_a_card_citing_the_plan_as_plan_traces(tmp_path, monkeypatch):
    e = Env(tmp_path, monkeypatch)
    e.write_plan(extra="\n## Old worker\nid:: old-worker\ncode:: src/old.py\naccept:: run: true\n")
    (e.repo / "src" / "ship.py").write_text("X = 2\n\n# see (old-worker) for the wiring\n")
    r = e.verify()

    assert r["ok"] is False and r["traces"]["ok"] is False and "plan traces found" in r["summary"]
    assert codes(r["findings"]) == ["plan_traces"], r["findings"]
    assert r["findings"][0]["clearable_by"] == "recheck"
    assert r["findings"][0]["evidence"]["files"] == ["src/ship.py"]
