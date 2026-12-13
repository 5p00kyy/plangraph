"""Two false alarms at landing, both seen on real runs.

1. A finished node is not checked or announced again. `factory._lane_done` runs the landing checks and, when
   they fail, tells the owner "the landing checks failed for ...". A tick reads the plan when its pass starts
   and a landing check can wait minutes for the repo's landing lock, so the owner can accept the node - or its
   pull request can merge - while the card waits: re-reading the node before the checks must skip both the
   check and the message, with one `factory.landing_skipped` journal line (reason "node already done").

2. A check that could not start is not a regression. A `run:` line (or the plan's `test:` suite) whose command
   exits 126/127 - not found or not executable, the everyday case being a card worktree with no `.venv` - ran
   no test at all: the criterion is marked `could_not_start`, the summary says "N check(s) could not start
   (<first line of its output>)" and never appends REGRESSION. A real failing test (exit 1) reads as before.
"""
import sys

from plangraph import factory, notify, verify
from test_reconciler import P, build, env  # noqa: F401  (the lane fixture board + repo the reconciler tests use)
from test_verify_run import Env, commit

PY = sys.executable
NO_VENV = "run: .venv/bin/python -m pytest -q tests"          # the worktree has no .venv: exit 127


# ------------------------------------------------------------- 1. a finished node --
def _approved(env, text=3):
    """Send alpha, build it, get it approved: its card sits in `done`, waiting for its finishing step."""
    assert [a["did"] for a in env.tick()["actions"]] == ["sent"]
    c = env.card()
    env.board.set(c, "running")
    build(env, text)
    env.board.builder_ships(c)
    env.board.reviewer_approves(c)
    return c


def test_a_node_finished_while_the_card_waited_is_not_checked_or_announced(env, monkeypatch):
    c = _approved(env)
    stale = env.plan()                       # the plan a tick read when its pass started
    env.service.apply(P, [{"op": "status", "node": "alpha", "value": "done"}], actor="owner")
    assert stale.nodes["alpha"].status != "done" and env.status() == "done"
    ran, told = [], []
    monkeypatch.setattr(verify, "run",
                        lambda *a, **k: ran.append(a) or {"ok": False, "summary": "0 checks passed, 1 failed"})
    monkeypatch.setattr(notify, "once", lambda key, text, **k: told.append(text) or True)

    r = factory._tick_lane(P, stale, "auto")

    assert [a for a in r["actions"] if a["did"] in ("verified", "decided", "landed", "land failed")] == [], r
    assert ran == []                         # the landing check never ran
    assert told == []                        # and the owner was not told the checks failed
    ev = env.kinds("factory.landing_skipped")
    assert len(ev) == 1 and ev[0]["node"] == "alpha" and ev[0]["card"] == c, ev
    assert ev[0]["reason"] == "node already done"
    assert env.status() == "done" and not env.kinds("factory.landed")


def test_the_same_card_is_checked_and_announced_while_the_node_is_not_done(env, monkeypatch):
    """The skip is not a blanket one: on a plan that does not say done, the check runs and the owner hears."""
    c = _approved(env)
    ran, told = [], []
    monkeypatch.setattr(verify, "run",
                        lambda *a, **k: ran.append(a) or {"ok": False, "summary": "0 checks passed, 1 failed"})
    monkeypatch.setattr(notify, "once", lambda key, text, **k: told.append(text) or True)

    r = factory._tick_lane(P, env.plan(), "auto")

    assert [a["did"] for a in r["actions"]] == ["verified"], r
    assert len(ran) == 1 and ran[0][1] == "alpha"
    assert len(told) == 1 and "landing checks failed" in told[0]
    assert not env.kinds("factory.landing_skipped")


# ------------------------------------------------- 2. a check that could not start --
def test_a_run_line_that_could_not_start_is_not_a_regression(tmp_path, monkeypatch):
    """A `run:` line whose command is not there (exit 127, no .venv) ran no test: the criterion says so, the
    summary says "could not start", and the suite that could not start either is not a REGRESSION."""
    e = Env(tmp_path, monkeypatch)
    e.write_plan(ship_accept=(NO_VENV,), meta="test: .venv/bin/python -m pytest -q tests\n")
    (e.repo / "src" / "ship.py").write_text("X = 2\n")
    r = e.verify()

    assert r["ok"] is False                                   # nothing was verified: still red
    c = r["criteria"][0]
    assert c["could_not_start"] is True and c["exit"] == 127, c
    assert "could not start" in r["summary"], r["summary"]
    assert "not found" in r["summary"]                        # the shell's own first line
    assert "REGRESSION" not in r["summary"], r["summary"]
    assert r["regression"]["ok"] is False                     # red, but never called a regression
    assert r["regression"]["could_not_start"] == "/bin/sh: 1: .venv/bin/python: not found"


def test_a_run_line_with_exit_1_reads_exactly_as_before(tmp_path, monkeypatch):
    e = Env(tmp_path, monkeypatch)
    e.write_plan(ship_accept=("run: echo boom; exit 1", "run: true"))
    (e.repo / "src" / "ship.py").write_text("X = 2\n")
    r = e.verify()

    assert r["ok"] is False
    bad, good = r["criteria"]
    assert bad["exit"] == 1 and bad["ok"] is False and "boom" in bad["out_tail"]
    assert "could_not_start" not in bad and good["ok"] is True
    assert "1 check passed, 1 failed" in r["summary"], r["summary"]
    assert "could not start" not in r["summary"] and "REGRESSION" not in r["summary"]


def test_a_real_regression_still_says_regression(tmp_path, monkeypatch):
    """The other half: a suite that really got worse is still a REGRESSION, with its counts."""
    e = Env(tmp_path, monkeypatch)
    (e.repo / "tests" / "test_old.py").write_text("def test_a():\n    assert False\n")
    commit(e.repo, "one red")
    e.write_plan(ship_accept=("run: true",), meta=f"test: {PY} -m pytest -q -p no:cacheprovider tests\n")
    (e.repo / "tests" / "test_new.py").write_text("def test_n():\n    assert False\n")
    r = e.verify()

    assert r["regression"]["ok"] is False and r["regression"]["now"]["failed"] == 2
    assert "REGRESSION" in r["summary"], r["summary"]
    assert "could not start" not in r["summary"]
