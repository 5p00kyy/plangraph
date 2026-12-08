"""Loop redesign phase 1: typed findings, narrow tamper, flaky registry, recheck that releases
holds, `generated:` globs. Real journal patterns are replayed in the policy tests."""
import json
import subprocess
import sys

import pytest

from plangraph import cli, factory, findings, flaky, journal, policy, replay, runner
from test_factory import APPROVE, Env as FactoryEnv, did, git as fgit
from test_verify_run import Env, commit

PY = sys.executable
SUITE = f"test: {PY} -m pytest -q -p no:cacheprovider tests\n"
DECLARE = "code:: src/ship.py\n", "code:: src/ship.py, tests/test_old.py\nchanges_tests:: tests/test_old.py\n"


@pytest.fixture()
def venv(tmp_path, monkeypatch):
    monkeypatch.setenv("PLANGRAPH_FLAKY_REGISTRY", str(tmp_path / "flaky.json"))
    return Env(tmp_path, monkeypatch)


@pytest.fixture()
def fenv(tmp_path, monkeypatch):
    monkeypatch.setenv("PLANGRAPH_FLAKY_REGISTRY", str(tmp_path / "flaky.json"))
    return FactoryEnv(tmp_path, monkeypatch)


def own(env, *files):
    """Let the task own these files (so an edit is not also a scope violation)."""
    p = env.vault / env.plan
    p.write_text(p.read_text().replace("code:: src/ship.py\n", "code:: src/ship.py, " + ", ".join(files) + "\n", 1))


def codes(r):
    return sorted(f["code"] for f in r["findings"])


def declare(env):
    p = env.vault / env.plan
    p.write_text(p.read_text().replace(*DECLARE, 1))


NODE = {"id": "n", "kind": "task", "code": ["src/x.ts"], "accept": ["run: vitest"], "risk": {"score": 10, "floors": []}}
PROBED = {"verdict": "approve", "lines": ["ran `vitest`"], "probes": 1}


# ------------------------------------------------------------ typed findings --
def test_a_green_report_has_no_findings(venv):
    venv.write_plan()
    (venv.repo / "src" / "ship.py").write_text("X = 2\n")
    r = venv.verify()
    assert r["ok"] is True and r["findings"] == []


def test_findings_are_typed_facts_with_who_can_clear_them(venv):
    venv.write_plan(ship_accept=("run: exit 3",))
    (venv.repo / "README.md").write_text("stray\n")
    r = venv.verify()
    by = {f["code"]: f for f in r["findings"]}
    assert set(by) == {"check_red", "scope_outside"}
    assert by["check_red"]["clearable_by"] == "recheck" and by["scope_outside"]["clearable_by"] == "owner"
    assert by["scope_outside"]["evidence"]["files"] == ["README.md"]
    assert set(by["check_red"]) == {"code", "evidence", "clearable_by"}
    json.dumps(r["findings"])


# ------------------------------------------------------------- narrow tamper --
def test_an_undeclared_edit_to_an_existing_test_is_tamper(venv):
    venv.write_plan()
    own(venv, "tests/test_old.py")
    (venv.repo / "tests" / "test_old.py").write_text("def test_a():\n    assert 1\n\n\ndef test_b():\n    assert True\n")
    r = venv.verify()
    assert r["tamper"]["ok"] is False and codes(r) == ["tamper_undeclared_edit"]
    assert r["findings"][0]["clearable_by"] == "owner"


def test_a_deleted_assertion_is_tamper(venv):
    venv.write_plan()
    own(venv, "tests/test_old.py")
    (venv.repo / "tests" / "test_old.py").write_text("def test_a():\n    assert True\n")
    r = venv.verify()
    assert r["tamper"]["ok"] is False and codes(r) == ["tamper_deleted_assertion"]


def test_a_deleted_test_file_is_tamper(venv):
    venv.write_plan()
    own(venv, "tests/test_old.py")
    (venv.repo / "tests" / "test_old.py").unlink()
    assert codes(venv.verify()) == ["tamper_deleted_file"]


@pytest.mark.parametrize("marker", ["@pytest.mark.skip\ndef test_b():\n    assert True\n",
                                    "def test_b():\n    pytest.skip('later')\n    assert True\n"])
def test_an_added_skip_marker_is_tamper(venv, marker):
    venv.write_plan()
    own(venv, "tests/test_old.py")
    (venv.repo / "tests" / "test_old.py").write_text(
        "import pytest\n\n\ndef test_a():\n    assert True\n\n\n" + marker)
    r = venv.verify()
    assert r["tamper"]["ok"] is False and codes(r) == ["tamper_skip_marker"], r["tamper"]


def test_a_declared_test_edit_is_not_tamper_but_a_skip_marker_in_it_still_is(venv):
    venv.write_plan(meta=SUITE)
    declare(venv)
    journal.card_dispatched(venv.plan, "ship", "t_ship", baseline={"exit": 0, "passed": 2, "failed": 0})
    (venv.repo / "tests" / "test_old.py").write_text("def test_a():\n    assert 1 == 1\n\n\ndef test_b():\n    assert 2 == 2\n")
    r = venv.verify()
    assert r["tamper"]["ok"] is True and r["tamper"]["declared"] == ["tests/test_old.py"] and r["findings"] == [], r
    (venv.repo / "tests" / "test_old.py").write_text(
        "import pytest\n\n\n@pytest.mark.skip\ndef test_a():\n    assert 1 == 1\n\n\ndef test_b():\n    assert 2 == 2\n")
    assert codes(venv.verify()) == ["tamper_skip_marker"]


def test_declared_edit_with_a_green_suite_and_a_baseline_without_counts_holds(venv):
    """5 T3 stops: the baseline run on HEAD could not start (exit 127, no counts), 818 green on
    the card, and the declaration lapsed with 'the passing count dropped'."""
    (venv.repo / ".gitignore").write_text(".tool_ok\n")
    commit(venv.repo, "ignore")
    (venv.repo / ".tool_ok").write_text("")             # present in the card's folder, not in a clean checkout of HEAD
    venv.write_plan(meta=f"test: test -f .tool_ok || exit 127; {PY} -m pytest -q -p no:cacheprovider tests\n")
    declare(venv)
    (venv.repo / "tests" / "test_old.py").write_text("def test_a():\n    assert 1 == 1\n")     # one test fewer
    r = venv.verify()
    assert r["regression"]["ok"] is True and r["regression"]["baseline"]["passed"] is None, r["regression"]
    assert r["tamper"]["ok"] is True and r["tamper"]["declared"] == ["tests/test_old.py"], r["tamper"]
    assert "baseline had no counts" in r["tamper"]["note"] and r["ok"] is True


def test_a_declared_edit_that_really_lowers_the_count_still_lapses(venv):
    venv.write_plan(meta=SUITE)
    declare(venv)
    journal.card_dispatched(venv.plan, "ship", "t_ship", baseline={"exit": 0, "passed": 2, "failed": 0})
    (venv.repo / "tests" / "test_old.py").write_text("def test_a():\n    assert 1 == 1\n")
    r = venv.verify()
    assert r["tamper"]["ok"] is False and codes(r) == ["declared_change_lapsed"]
    assert r["findings"][0]["clearable_by"] == "recheck"          # a rerun reads the declaration afresh


# real journal patterns, read under today's rules ----------------------------------------------------
APP_P0_EMAIL = {   # web app email-failures task, declared edit lapsed on a baseline with no counts
    "ok": False, "criteria": [{"kind": "run", "ok": True}], "manual": [],
    "scope": {"ok": True, "outside": [], "owned_changed": ["src/features/admin/system.test.ts"]},
    "tamper": {"ok": False, "files": ["src/features/admin/system.test.ts"],
               "why": ["declared test change src/features/admin/system.test.ts lapsed: the passing count dropped"],
               "declared": [], "declared_why": ["modified existing test file src/features/admin/system.test.ts"]},
    "regression": {"ok": True, "cmd": "vitest run", "baseline": {"exit": 127, "passed": None, "failed": None},
                   "now": {"exit": 0, "passed": 818, "failed": 0, "failing": []}}}
APP_LINKS_CUSTOMER = {   # customer-links task: the suite really regressed; the declaration lapsed for a real reason
    **APP_P0_EMAIL,
    "tamper": {"ok": False, "files": ["e2e/customers-preview.spec.ts"],
               "why": ["declared test change e2e/customers-preview.spec.ts lapsed: the test suite regressed"], "declared": []},
    "regression": {"ok": False, "baseline": {"exit": 0, "passed": 923, "failed": 0},
                   "now": {"exit": 1, "passed": 922, "failed": 1, "failing": ["src/a.test.ts"]}}}


def test_replay_pattern_app_declared_edit_on_unmeasured_baseline_is_not_a_hold():
    assert findings.of(APP_P0_EMAIL) == []
    d = policy.decide(NODE, APP_P0_EMAIL, PROBED, {"autonomy": "auto"}, record=False)
    assert d["tier"] == "T1" and d["action"] == "digest", d
    assert not any(r.startswith(("tamper", "verification is red")) for r in d["reasons"])


def test_replay_pattern_app_declared_edit_with_a_real_regression_still_stops():
    d = policy.decide(NODE, APP_LINKS_CUSTOMER, PROBED, {"autonomy": "auto"}, record=False)
    assert d["tier"] == "T3" and d["action"] == "stop" and d["recheck"] is True, d
    assert {f["code"] for f in d["findings"]} == {"declared_change_lapsed", "regression"}
    assert all(f["clearable_by"] == "recheck" for f in d["findings"])


def test_an_undeclared_edit_never_asks_for_a_recheck():
    rep = {**APP_P0_EMAIL, "regression": {"ok": True, "now": {"exit": 0, "passed": 5, "failed": 0},
                                          "baseline": {"exit": 0, "passed": 5, "failed": 0}},
           "tamper": {"ok": False, "files": ["e2e/admin-preview.spec.ts"],
                      "why": ["modified existing test file e2e/admin-preview.spec.ts"]}}
    d = policy.decide(NODE, rep, None, {"autonomy": "auto"}, record=False)
    assert d["tier"] == "T3" and d["recheck"] is False
    assert d["findings"][0]["code"] == "tamper_undeclared_edit" and d["findings"][0]["clearable_by"] == "owner"


def test_an_undeclared_edit_the_plan_now_declares_is_a_recheck_not_an_owner_stop():
    """The plan names the test after the verify ran (a fix to the plan): a rerun reads the declaration afresh."""
    rep = {"ok": False, "criteria": [], "manual": [], "scope": {"ok": True, "outside": [], "owned_changed": []},
           "tamper": {"ok": False, "files": ["e2e/a.spec.ts"], "why": ["modified existing test file e2e/a.spec.ts"]},
           "regression": {"ok": True, "now": {"exit": 0, "passed": 3, "failed": 0},
                          "baseline": {"exit": 0, "passed": 3, "failed": 0}}}
    assert findings.of(rep)[0]["clearable_by"] == "owner"
    assert findings.of(rep, declared=["e2e/a.spec.ts"])[0]["clearable_by"] == "recheck"


# ---------------------------------------------------------- generated: globs --
def test_generated_files_never_count_as_scope_violations(venv):
    """Demo Plan: web_dist (9 holds) and payload-types.ts (1) read as out of scope."""
    venv.write_plan(meta="generated: plangraph/web_dist, src/*-types.ts\n")
    (venv.repo / "src" / "ship.py").write_text("X = 2\n")
    (venv.repo / "plangraph" / "web_dist").mkdir(parents=True)
    (venv.repo / "plangraph" / "web_dist" / "app.js").write_text("x\n")
    (venv.repo / "src" / "payload-types.ts").write_text("export {}\n")
    (venv.repo / "README.md").write_text("stray\n")
    r = venv.verify()
    assert r["scope"]["outside"] == ["README.md"]
    assert r["scope"]["generated"] == ["plangraph/web_dist/app.js", "src/payload-types.ts"]
    assert [f["evidence"]["files"] for f in r["findings"] if f["code"] == "scope_outside"] == [["README.md"]]


def test_a_generated_only_change_is_clean(venv):
    venv.write_plan(meta="generated: out\n")
    (venv.repo / "out").mkdir()
    (venv.repo / "out" / "bundle.js").write_text("x\n")
    r = venv.verify()
    assert r["scope"]["ok"] is True and r["ok"] is True and r["findings"] == []


def test_generated_can_be_set_on_the_node(venv):
    venv.write_plan()
    p = venv.vault / venv.plan
    p.write_text(p.read_text().replace("code:: src/ship.py\n", "code:: src/ship.py\ngenerated:: snaps\n", 1))
    (venv.repo / "snaps").mkdir()
    (venv.repo / "snaps" / "a.snap").write_text("x\n")
    assert venv.verify()["scope"]["ok"] is True


def test_generated_test_snapshots_are_not_tamper(venv):
    (venv.repo / "tests" / "__snapshots__").mkdir()
    (venv.repo / "tests" / "__snapshots__" / "a.test.snap").write_text("1\n")
    commit(venv.repo, "snap")
    venv.write_plan(meta="generated: tests/__snapshots__\n")
    (venv.repo / "tests" / "__snapshots__" / "a.test.snap").write_text("2\n")
    r = venv.verify()
    assert r["tamper"]["ok"] is True and r["scope"]["ok"] is True


def test_generated_globs_re_read_an_old_report():
    rep = {"ok": False, "criteria": [], "manual": [], "tamper": {"ok": True, "files": [], "why": []},
           "scope": {"ok": False, "outside": ["plangraph/web_dist/x.js"], "owned_changed": ["a.py"]},
           "regression": {"ok": True}}
    assert [f["code"] for f in findings.of(rep)] == ["scope_outside"]
    assert findings.of(rep, ["plangraph/web_dist"]) == []
    node = {"id": "n", "kind": "task", "code": ["a.py"], "accept": ["run: true"], "risk": {"score": 5, "floors": []}}
    d = policy.decide(node, rep, PROBED, {"autonomy": "auto", "generated": "plangraph/web_dist"}, record=False)
    assert d["action"] in ("land", "digest"), d


# ------------------------------------------------------------ flaky registry --
def _flaky_test(env, tmp_path, passes_on):
    """A test file outside the card that fails until it has been run `passes_on` times."""
    counter = tmp_path / "runs"
    (env.repo / "tests" / "test_flaky.py").write_text(
        "import pathlib\n\n\ndef test_f():\n    p = pathlib.Path(%r)\n"
        "    n = int(p.read_text()) + 1 if p.exists() else 1\n    p.write_text(str(n))\n    assert n >= %d\n"
        % (str(counter), passes_on))
    commit(env.repo, "flaky")
    env.write_plan(meta=SUITE)
    journal.card_dispatched(env.plan, "ship", "t_ship", baseline={"exit": 0, "passed": 3, "failed": 0})
    (env.repo / "src" / "ship.py").write_text("X = 3\n")


def test_a_red_file_outside_the_card_is_rerun_and_recorded_flaky_when_it_passes(venv, tmp_path):
    _flaky_test(venv, tmp_path, passes_on=3)          # red, red (1st rerun), green (2nd rerun)
    r = venv.verify()
    g = r["regression"]
    assert g["ok"] is True and g["flaky"]["failing"] == ["tests/test_flaky.py"], g
    assert g["rerun"]["runs"] == 2 and g["rerun"]["files"] == ["tests/test_flaky.py"]
    assert g["flaky_files"] == ["tests/test_flaky.py"] and r["findings"] == [] and r["ok"] is True
    e = flaky.entries(str(venv.repo))["tests/test_flaky.py"]
    assert e["fails"] == 1 and e["passed_on_rerun"] == 1 and e["last_result"] == "flaky"
    assert flaky.known(str(venv.repo), "tests/test_flaky.py")


def test_a_file_that_stays_red_through_three_reruns_is_not_flaky(venv, tmp_path):
    _flaky_test(venv, tmp_path, passes_on=99)
    r = venv.verify()
    g = r["regression"]
    assert g["ok"] is False and "flaky" not in g and g["rerun"]["runs"] == flaky.RERUNS == 3
    assert codes(r) == ["regression"] and r["findings"][0]["clearable_by"] == "recheck"
    e = flaky.entries(str(venv.repo))["tests/test_flaky.py"]
    assert e["last_result"] == "red" and not e["passed_on_rerun"]
    assert not flaky.known(str(venv.repo), "tests/test_flaky.py")


def test_a_red_in_the_cards_own_test_is_never_rerun(venv):
    (venv.repo / "tests" / "test_bad.py").write_text("def test_x():\n    assert False\n")
    venv.write_plan(meta=SUITE)
    p = venv.vault / venv.plan
    p.write_text(p.read_text().replace("code:: src/ship.py\n", "code:: src/ship.py, tests/test_bad.py\n", 1))
    journal.card_dispatched(venv.plan, "ship", "t_ship", baseline={"exit": 0, "passed": 2, "failed": 0})
    r = venv.verify()
    assert r["regression"]["ok"] is False and "rerun" not in r["regression"]
    assert flaky.entries(str(venv.repo)) == {}


def test_policy_reads_the_flaky_fact():
    """`regression["flaky"]` was written and never read: the owner now sees it, and it is never a hold."""
    rep = {"ok": True, "criteria": [{"kind": "run", "ok": True}], "manual": [],
           "scope": {"ok": True, "owned_changed": ["a.py"], "outside": []}, "tamper": {"ok": True, "files": [], "why": []},
           "regression": {"ok": True, "now": {"exit": 0, "passed": 9, "failed": 0},
                          "flaky": {"exit": 1, "failed": 1, "failing": ["tests/test_x.py"]},
                          "flaky_files": ["tests/test_x.py"]}}
    node = {"id": "n", "kind": "task", "code": ["a.py"], "accept": ["run: true"], "risk": {"score": 5, "floors": []}}
    d = policy.decide(node, rep, PROBED, {"autonomy": "auto"}, record=False)
    assert d["action"] in ("land", "digest") and d["findings"] == []
    assert any("flaky" in r and "tests/test_x.py" in r for r in d["reasons"]), d["reasons"]


def test_the_registry_is_per_repo_and_survives_garbage(tmp_path, monkeypatch):
    monkeypatch.setenv("PLANGRAPH_FLAKY_REGISTRY", str(tmp_path / "f.json"))
    repo = tmp_path / "r"
    repo.mkdir()
    subprocess.run(["git", "-C", str(repo), "init", "-q", "-b", "main"], check=True)
    flaky.record(str(repo), "tests/a.py", passed_on_rerun=True, commit="abc")
    flaky.record(str(repo), "tests/a.py", passed_on_rerun=True, commit="def")
    assert flaky.entries(str(repo))["tests/a.py"]["passed_on_rerun"] == 2
    (tmp_path / "f.json").write_text("{not json")
    assert flaky.entries(str(repo)) == {} and flaky.known(str(repo), "tests/a.py") is False
    assert flaky.record(str(repo), "tests/b.py", passed_on_rerun=False) is not None


# ------------------------------------------------------------------- recheck --
def _held_red(fenv, accept="run: grep -q fixed src/ship.py"):
    """A card whose checks are red: the factory stops it (T3; retries 0, so nothing goes back to the builder)."""
    fenv.write_plan(accept=accept, meta="retries: 0\n")
    fenv.build_done()
    r = factory.tick(fenv.plan)
    assert did(r) == ["verified", "stopped"], r
    return journal.read_entries(fenv.plan, kinds=["decision.made"])[-1]


def test_a_stop_on_red_checks_says_a_rerun_may_clear_it(fenv):
    dec = _held_red(fenv)
    assert dec["action"] == "stop" and dec["recheck"] is True and dec["findings"][0]["code"] == "check_red"


def test_a_stop_on_tamper_is_not_offered_a_recheck(fenv):
    fenv.write_plan(accept="run: exit 3", meta="retries: 0\n")
    (fenv.repo / "tests").mkdir()
    (fenv.repo / "tests" / "test_ship.py").write_text("def test_a():\n    assert True\n")
    fgit(fenv.repo, "add", "-A")
    fgit(fenv.repo, "commit", "-qm", "tests")
    fenv.build_done()
    (fenv.repo / "tests" / "test_ship.py").write_text("def test_a():\n    pass\n")
    factory.tick(fenv.plan)
    dec = journal.read_entries(fenv.plan, kinds=["decision.made"])[-1]
    assert dec["action"] == "stop" and "recheck" not in dec
    assert factory.held_for_recheck(fenv.plan) == []


def test_recheck_releases_a_hold_once_the_checks_pass(fenv):
    _held_red(fenv)
    assert [c["node"] for c in factory.held_for_recheck(fenv.plan)] == ["ship"]
    (fenv.repo / "src" / "ship.py").write_text("fixed\n")       # a hand fix, or a flake that went away
    out = factory.recheck_held(fenv.plan)
    assert out and out[0]["ok"] is True and out[0]["now"] == [], out
    v = journal.read_entries(fenv.plan, kinds=["verify.result"])[-1]
    assert v["recheck"] is True and v["actor"] == "factory" and v["ok"] is True
    r = factory.tick(fenv.plan)                                 # phase 0: a newer verify is decided again
    assert "review requested" in did(r), r
    fenv.reviewer_says(APPROVE)
    r = factory.tick(fenv.plan)
    assert did(r)[-1] == "landed", r
    assert journal.read_entries(fenv.plan, kinds=["factory.rechecked"])


def test_recheck_runs_once_per_new_state_of_the_card(fenv, monkeypatch):
    _held_red(fenv)
    calls = []
    real = factory.recheck
    monkeypatch.setattr(factory, "recheck", lambda *a, **k: calls.append(1) or real(*a, **k))
    assert len(factory.recheck_held(fenv.plan)) == 1           # first recheck: still red
    assert factory.recheck_held(fenv.plan) == []               # same state: nothing to do, never a loop
    assert did(factory.tick(fenv.plan))[-1:] == ["stopped"]    # the newer (still red) verify is decided again
    assert factory.recheck_held(fenv.plan) == []               # ... and the card has not changed since
    fenv.build_done()
    (fenv.repo / "src" / "ship.py").write_text("X = 3\n")      # a new edit: one more recheck is due
    assert len(factory.recheck_held(fenv.plan)) == 1
    assert len(calls) == 2
    factory.recheck_held(fenv.plan, "ship", force=True)        # `plangraph recheck <plan> <node>` always runs
    assert len(calls) == 3


def test_recheck_runs_the_plans_typecheck(fenv):
    fenv.write_plan(accept="run: true", meta="retries: 0\ntypecheck: grep -q typed src/ship.py\n")
    fenv.build_done()
    assert factory.recheck(fenv.plan, "ship")["findings"][0]["code"] == "typecheck_red"
    (fenv.repo / "src" / "ship.py").write_text("typed\n")
    assert factory.recheck(fenv.plan, "ship")["findings"] == []


def test_recheck_clears_a_flaky_red_outside_the_card(fenv, tmp_path):
    counter = tmp_path / "runs"
    (fenv.repo / "tests").mkdir()
    (fenv.repo / "tests" / "test_flaky.py").write_text(
        "import pathlib\n\n\ndef test_f():\n    p = pathlib.Path(%r)\n"
        "    n = int(p.read_text()) + 1 if p.exists() else 1\n    p.write_text(str(n))\n    assert n >= 3\n" % str(counter))
    fgit(fenv.repo, "add", "-A")
    fgit(fenv.repo, "commit", "-qm", "flaky")
    fenv.write_plan(meta=f"retries: 0\n{SUITE}")
    journal.card_dispatched(fenv.plan, "ship", "t_build1", baseline={"exit": 0, "passed": 1, "failed": 0})
    fenv.build_done()
    out = factory.recheck(fenv.plan, "ship")
    assert out["ok"] is True and out["findings"] == []
    assert flaky.known(str(fenv.repo), "tests/test_flaky.py")


def test_the_runner_rechecks_held_cards_after_the_pass(fenv):
    _held_red(fenv)
    (fenv.repo / "src" / "ship.py").write_text("fixed\n")
    got = runner.tick_plan(fenv.plan)
    acts = got["result"]["actions"]
    assert [a["did"] for a in acts if a.get("did") == "rechecked"] == ["rechecked"], acts
    assert "review requested" in did(factory.tick(fenv.plan))


def test_a_plan_that_is_not_auto_is_not_rechecked(fenv):
    _held_red(fenv)
    p = fenv.vault / fenv.plan
    p.write_text(p.read_text().replace("autonomy: auto", "autonomy: shadow"))
    assert factory.held_for_recheck(fenv.plan) == []


def test_cli_recheck(fenv, capsys):
    _held_red(fenv)
    (fenv.repo / "src" / "ship.py").write_text("fixed\n")
    assert cli.main(["recheck", fenv.plan, "ship"]) == 0
    assert "ship: green" in capsys.readouterr().out
    assert cli.main(["recheck", fenv.plan]) == 0
    assert "Nothing is held" in capsys.readouterr().out


# --------------------------------------------------------------------- replay --
def test_replay_decides_again_with_the_recheck_a_person_ran_by_hand(fenv):
    _held_red(fenv)
    (fenv.repo / "src" / "ship.py").write_text("fixed\n")
    factory.recheck(fenv.plan, "ship", actor="web")       # what the owner does when a hold is only a stale check
    factory.tick(fenv.plan)
    fenv.reviewer_says(APPROVE)
    factory.tick(fenv.plan)
    r = replay.replay(fenv.plan)
    row = r["holds"][0]
    assert row["recheck"] is True and row["rechecked"] is not None, row
    assert row["rechecked"]["action"] != "stop"
    assert r["summary"]["unsafe"] == 0 and r["summary"]["rechecked_observed"] == 1
    assert "recheck:" in replay.text(r)
