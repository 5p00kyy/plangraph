"""One landing check per repo (`factory.LandingLock`).

A landing check runs the plan's `test:` suite (`verify.run`). Two checks on ONE repo - two plans, or two
cards of a `worktrees:` plan, each in its own worktree - must never overlap, and the time one spends
waiting for the other is free: the plan's own limit (`test_timeout:`) starts once the lock is held, and
the wait is journaled as `wait_seconds` beside the landing's `verify.result`.
"""
import json
import os
import subprocess
import sys
import threading
import time

import pytest

from plangraph import factory, journal, service
from test_factory import env as oldenv  # noqa: F401  (the old-flow fixture: a landing through _tick)
from test_reconciler import build, env  # noqa: F401  (the lane fixture: a real landing through _lane_done)

P = "Projects/Lock/Plan.md"
PLAN = """---
type: plan
repo: {repo}
test: {test}
test_timeout: {timeout}
---
# Lock

## A1
id:: a1
code:: a.py
accept:: run: true
worktree:: {wt_a1}

## A2
id:: a2
code:: a.py
accept:: run: true
worktree:: {wt_a2}

## B1
id:: b1
code:: a.py
accept:: run: true
worktree:: {wt_b1}
"""


def _git(d, *a):
    r = subprocess.run(["git", "-C", str(d), "-c", "user.email=t@t", "-c", "user.name=t", *a],
                       capture_output=True, text=True)
    assert r.returncode == 0, (a, r.stderr)
    return r.stdout.strip()


def _new_repo(path):
    path.mkdir(parents=True)
    _git(path, "init", "-q", "-b", "master")
    (path / "a.py").write_text("A = 1\n")
    _git(path, "add", "-A")
    _git(path, "commit", "-qm", "init")
    return path


class Env:
    pass


@pytest.fixture()
def lockenv(tmp_path, monkeypatch):
    """Two repos and three card worktrees (two of repo A, one of repo B), named by one plan."""
    for k, v in (("NAME", "t"), ("EMAIL", "t@t")):
        monkeypatch.setenv(f"GIT_AUTHOR_{k}", v)
        monkeypatch.setenv(f"GIT_COMMITTER_{k}", v)
    repo_a, repo_b = _new_repo(tmp_path / "repo-a"), _new_repo(tmp_path / "repo-b")
    wt = {}
    for nid, repo in (("a1", repo_a), ("a2", repo_a), ("b1", repo_b)):
        wt[nid] = tmp_path / f"wt-{nid}"
        _git(repo, "worktree", "add", "-q", "-b", nid, str(wt[nid]))
    vault = tmp_path / "vault"
    (vault / "Projects" / "Lock").mkdir(parents=True)
    monkeypatch.setattr(service, "VAULT", vault)
    monkeypatch.setenv("PLANGRAPH_JOURNAL_DIR", str(tmp_path / "j"))
    e = Env()
    e.repo_a, e.repo_b, e.wt, e.rel, e.tmp = repo_a, repo_b, wt, P, tmp_path

    def write_plan(test="sleep 2", timeout="3"):
        (vault / P).write_text(PLAN.format(repo=repo_a, test=test, timeout=timeout, wt_a1=wt["a1"],
                                           wt_a2=wt["a2"], wt_b1=wt["b1"]))
    e.write_plan = write_plan
    write_plan()
    # every node's baseline is already on record, so the check compares counts instead of measuring a
    # second run of the suite on a detached worktree of HEAD (which would double every timing here)
    for nid in wt:
        journal.card_dispatched(P, nid, f"t_{nid}", baseline={"exit": 0, "passed": 1, "failed": 0})
    return e


def _check(e, nid):
    return factory._landing_check(e.rel, nid)


def _run(e, nid, out, i):
    out[i] = _check(e, nid)


def _together(e, one, other):
    """Two landing checks at once: ([check1, check2], seconds the pair took)."""
    out = [None, None]
    ts = [threading.Thread(target=_run, args=(e, nid, out, i)) for i, nid in enumerate((one, other))]
    t0 = time.monotonic()
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    return out, time.monotonic() - t0


def _hold(path, ready, seconds):
    """Take a repo's landing lock and hold it for `seconds` (a landing check already running)."""
    with factory.LandingLock(factory.repo_of_checkout(str(path), None)) as _lock:
        ready.set()
        time.sleep(seconds)


# --------------------------------------------------------------- one repo, one check --
def test_two_checks_on_one_repo_never_overlap(lockenv):
    """Two landing checks on the same repo, each a 2 s suite under a 3 s limit: both pass, and the
    second one waits - they never overlap."""
    (rep1, lk1), (rep2, lk2) = _together(lockenv, "a1", "a2")[0]
    assert rep1["ok"] is True and rep2["ok"] is True, (rep1["summary"], rep2["summary"])
    assert "stopped after" not in rep1["summary"] and "stopped after" not in rep2["summary"]
    assert lk1.repo == lk2.repo                        # two worktrees, one repo, one lock
    assert lk1.ended <= lk2.started or lk2.ended <= lk1.started
    assert max(lk1.wait_seconds, lk2.wait_seconds) >= 1.5    # the second check waited for the first
    assert min(lk1.wait_seconds, lk2.wait_seconds) < 0.5


def test_two_checks_on_one_repo_run_one_after_the_other(lockenv):
    """The same pair, timed: two 2 s suites in series, not side by side."""
    out, wall = _together(lockenv, "a1", "a2")
    assert all(rep["ok"] is True for rep, _ in out)
    assert wall >= 4.0


def test_two_different_repos_run_at_the_same_time(lockenv):
    """A check on another repo is not held up by this one: the two run at once."""
    (rep1, lk1), (rep2, lk2) = _together(lockenv, "a1", "b1")[0]
    assert rep1["ok"] is True and rep2["ok"] is True
    assert lk1.repo != lk2.repo
    assert lk1.started < lk2.ended and lk2.started < lk1.ended       # they really did run at once
    assert max(lk1.wait_seconds, lk2.wait_seconds) < 0.5


# the real case is two factory processes on one repo, not two threads: the lock is a file lock
CHILD = """
import json, sys, time
from plangraph import factory
with factory.LandingLock(sys.argv[1]) as lock:
    start = time.time()
    time.sleep(0.8)
    end = time.time()
print(json.dumps({"start": start, "end": end, "wait": lock.wait_seconds}))
"""


def test_the_lock_holds_between_processes(lockenv, tmp_path):
    """Two factory processes, not two threads: one holds the repo's lock while the other waits."""
    root = os.path.dirname(os.path.dirname(os.path.abspath(factory.__file__)))
    script = tmp_path / "hold.py"
    script.write_text(CHILD)
    child_env = {**os.environ, "PYTHONPATH": root}
    procs = [subprocess.Popen([sys.executable, str(script), str(lockenv.repo_a)], stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, text=True, cwd=str(tmp_path), env=child_env)
             for _ in range(2)]
    outs = []
    for p in procs:
        out, err = p.communicate(timeout=60)
        assert p.returncode == 0, err
        outs.append(json.loads(out))
    first, second = sorted(outs, key=lambda o: o["start"])
    assert first["end"] <= second["start"]      # one held section at a time, across processes
    assert second["wait"] >= 0.2                # the second process waited for the first
    assert first["wait"] < 0.2


# --------------------------------------------------------------- waiting is free --
def test_a_check_that_waits_is_not_cut_off_by_its_limit(lockenv):
    """2 s of waiting + a 2 s suite under the plan's 3 s limit still passes: the limit's clock starts
    once the lock is held, so the wait is never counted against it."""
    ready = threading.Event()
    holder = threading.Thread(target=_hold, args=(lockenv.wt["a1"], ready, 2.0))
    holder.start()
    try:
        assert ready.wait(5), "the holder never took the lock"
        rep, lock = _check(lockenv, "a1")
    finally:
        holder.join()
    assert lock.wait_seconds >= 1.5, lock.wait_seconds
    assert rep["ok"] is True, rep["summary"]
    assert rep["regression"]["ok"] is True
    assert "stopped after" not in rep["summary"]


def test_a_suite_that_runs_past_the_limit_is_still_cut_off(lockenv):
    """The control for the test above: the limit is live - the same check with a suite longer than its
    `test_timeout:` is stopped."""
    lockenv.write_plan(test="sleep 2", timeout="1")
    rep, lock = _check(lockenv, "a1")
    assert lock.wait_seconds < 0.5
    assert rep["ok"] is False
    assert "stopped after the 1 s limit" in rep["summary"]


# --------------------------------------------------------------- the lock's name --
def test_every_worktree_of_one_repo_resolves_to_one_lock(lockenv):
    a1, a2, b1 = (factory.repo_of_checkout(str(lockenv.wt[n]), None) for n in ("a1", "a2", "b1"))
    assert a1 == a2 == os.path.realpath(str(lockenv.repo_a))
    assert b1 == os.path.realpath(str(lockenv.repo_b)) and a1 != b1
    assert factory.repo_lock_file(a1) == factory.repo_lock_file(a2) != factory.repo_lock_file(b1)


def test_the_lock_file_sits_beside_the_plan_lock_and_is_named_by_the_repo():
    one, other = factory.repo_lock_file("/tmp/some/repo"), factory.repo_lock_file("/tmp/other/repo")
    assert one.parent == factory._lock_file(P).parent == journal.journal_dir()
    assert one.name.startswith("landing-") and one.name.endswith(".lock") and one != other
    assert factory.repo_lock_file("/tmp/some/repo/") == one        # resolved, not as spelled
    assert factory.repo_lock_file("/tmp/some/./repo") == one
    assert factory.repo_of_checkout("", {}) == "unknown"           # no repo and no checkout: one lock


def test_a_checkout_that_is_not_a_repo_falls_back_to_the_plans_repo(tmp_path):
    plain = tmp_path / "plain"
    plain.mkdir()
    named = str(tmp_path / "named-repo")
    assert factory.repo_of_checkout(str(plain), {"repo": named}) == os.path.realpath(named)


# --------------------------------------------------------------- the real landing path --
def test_the_lane_landing_holds_the_repo_lock_and_journals_the_wait(env):
    """The landing path itself (`_lane_done` -> `_landing_check`): a check that has to wait journals
    `wait_seconds` beside its verify.result, and the work still lands."""
    assert [a["did"] for a in env.tick()["actions"]] == ["sent"]
    c = env.card()
    env.board.set(c, "running")
    build(env, 3)
    env.board.builder_ships(c)
    env.board.reviewer_approves(c)
    ready = threading.Event()
    holder = threading.Thread(target=_hold, args=(env.repo, ready, 2.5))
    holder.start()
    try:
        assert ready.wait(5), "the holder never took the lock"
        r = env.tick()
    finally:
        holder.join()
    assert [a["did"] for a in r["actions"]][:3] == ["verified", "decided", "landed"], r
    v = env.kinds("verify.result")[-1]
    assert v["landing"] is True and v["ok"] is True and v["wait_seconds"] >= 0.8
    assert env.status() == "done"


def test_the_old_flow_check_takes_the_same_repo_lock(oldenv):
    """The other landing path (the old flow's `_tick`): the same lock, the same wait journaled."""
    oldenv.write_plan()
    oldenv.build_done()
    ready = threading.Event()
    holder = threading.Thread(target=_hold, args=(oldenv.repo, ready, 2.5))
    holder.start()
    try:
        assert ready.wait(5), "the holder never took the lock"
        r = factory.tick(oldenv.plan)
    finally:
        holder.join()
    assert [a["did"] for a in r["actions"]] == ["verified", "review requested"], r
    v = journal.read_entries(oldenv.plan, kinds=["verify.result"])[-1]
    assert v["ok"] is True and v["wait_seconds"] >= 0.8
