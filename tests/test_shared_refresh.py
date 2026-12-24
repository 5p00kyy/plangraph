"""Both screens stay current: shared.refresh_due and the background loop in api.py."""
from __future__ import annotations

import asyncio
import json
import os
import shlex
import shutil
import subprocess
import threading
import time
from contextlib import contextmanager
from pathlib import Path

import pytest
import httpx
from fastapi.testclient import TestClient

from plangraph import api, shared
from plangraph.model import sha
from tests import two_people as bench
from tests.two_people import two_people  # noqa: F401  (fixture re-export)

REL = "Shared/app.md"
SLOW = "Shared/a-slow.md"
FAST = "Shared/z-fast.md"
INITIAL = "---\ntype: plan\nproject: Demo\n---\n# Demo plan\n\nFirst step.\n"


def _git(cwd: Path, *args: str, env: dict[str, str] | None = None) -> str:
    r = subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True, env=env, timeout=120)
    assert r.returncode == 0, f"git {' '.join(args)} failed in {cwd}:\n{r.stderr}"
    return r.stdout.strip()


def _seed_plan(origin: Path, work: Path, text: str = INITIAL) -> None:
    """Put a `plan` branch holding only PLAN.md on `origin`."""
    work.mkdir(parents=True, exist_ok=True)
    home = work / "home"
    home.mkdir(exist_ok=True)
    env = bench._setup_env(home)
    seed = work / "seed"
    if seed.exists():
        shutil.rmtree(seed)
    _git(work, "clone", "-q", str(origin), str(seed), env=env)
    _git(seed, "checkout", "-q", "--orphan", shared.BRANCH, env=env)
    _git(seed, "rm", "-qrf", "--ignore-unmatch", ".", env=env)
    (seed / shared.FILE).write_text(text, encoding="utf-8")
    _git(seed, "add", shared.FILE, env=env)
    _git(seed, "-c", "user.name=seed", "-c", "user.email=seed@example.com",
         "commit", "-qm", "Start the plan", env=env)
    _git(seed, "push", "-q", "origin", f"{shared.BRANCH}:{shared.BRANCH}", env=env)


def _make_origin(base: Path, name: str) -> Path:
    """A fresh bare origin with an empty dev branch; seed it with _seed_plan."""
    home = base / f"{name}-home"
    home.mkdir(parents=True, exist_ok=True)
    env = bench._setup_env(home)
    origin = base / f"{name}.git"
    _git(base, "init", "-q", "--bare", "--initial-branch=dev", str(origin), env=env)
    _seed_plan(origin, base / f"{name}-seed")
    return origin


@pytest.fixture
def bench_plan(two_people, tmp_path):  # noqa: F811
    alice, bo, origin = two_people
    _seed_plan(origin, tmp_path / "seed-one")
    return alice, bo, origin


@pytest.fixture(autouse=True)
def _fresh_state_cache():
    shared._STATE_CACHE.clear()
    with shared._INFLIGHT_LOCK:
        shared._INFLIGHT.clear()
    yield
    shared._STATE_CACHE.clear()
    with shared._INFLIGHT_LOCK:
        shared._INFLIGHT.clear()


@contextmanager
def _as(person):
    """Switch this process to one person's folders, as two processes on one machine would."""
    keys = ("HOME", "PLANGRAPH_VAULT", "PLANGRAPH_JOURNAL_DIR", "PLANGRAPH_CONFIG",
            "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME", "XDG_CACHE_HOME",
            "GIT_CONFIG_NOSYSTEM")
    old = {k: os.environ.get(k) for k in keys}
    env = person.env
    for k in keys:
        if k in env:
            os.environ[k] = env[k]
        else:
            os.environ.pop(k, None)
    try:
        yield person
    finally:
        for k, v in old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


def _put_plan(person, rel: str = REL, text: str = INITIAL) -> Path:
    path = person.vault / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _open(person, origin, rel: str = REL, text: str = INITIAL):
    """Register the plan as this person and put its current text in their plans folder."""
    with _as(person):
        s = shared.register(rel, str(origin))
        _put_plan(person, rel, text)
        return s


def _e(rel: str = REL) -> shared.Shared:
    s = shared.entry(rel)
    assert s is not None, f"{rel} is not registered"
    return s


def _state_file(person) -> Path:
    return Path(person.env["XDG_STATE_HOME"]) / "plangraph" / "shared.json"


def _alice_sees_bo_change(alice, bo, origin, rel: str, text: str) -> None:
    with _as(bo):
        shared.register(rel, str(origin))
        assert shared.push(rel, text, f"{bo.name}'s change") is True


# ---------------------------------------------------------------- refresh_due


def test_refresh_due_pulls_a_changed_plan_only_when_due(bench_plan):
    alice, bo, origin = bench_plan
    _open(alice, origin)
    path = alice.vault / REL

    with _as(alice):
        assert shared.refresh_due(every=3600) == []
        first = _e()
        assert first.checked is not None
        assert first.reached_at is not None
        assert first.offline_since is None
        checked = first.checked

    bo_text = INITIAL + "\nSecond step.\n"
    _alice_sees_bo_change(alice, bo, origin, REL, bo_text)

    with _as(alice):
        # checked within `every`: not pulled again, even though the remote moved
        assert shared.refresh_due(every=3600) == []
        assert path.read_text(encoding="utf-8") == INITIAL
        assert _e().checked == checked
        # due now: pulled, and reported because the file changed
        assert shared.refresh_due(every=0) == [REL]
        assert path.read_text(encoding="utf-8") == bo_text
        assert _e().seen == sha(bo_text)
        # fresh again: not pulled a second time
        assert shared.refresh_due(every=3600) == []
        assert path.read_text(encoding="utf-8") == bo_text


def test_refresh_due_returns_only_the_plans_that_changed(tmp_path, two_people):  # noqa: F811
    alice, bo, _ = two_people
    one = _make_origin(tmp_path, "one")
    two = _make_origin(tmp_path, "two")
    _open(alice, one, REL, INITIAL)
    _open(alice, two, "Shared/other.md", INITIAL)
    with _as(alice):
        assert shared.refresh_due(every=0) == []          # nothing moved yet
    _alice_sees_bo_change(alice, bo, one, REL, INITIAL + "\nOne changed.\n")
    with _as(alice):
        assert shared.refresh_due(every=0) == [REL]
        assert (alice.vault / REL).read_text(encoding="utf-8") == INITIAL + "\nOne changed.\n"
        assert (alice.vault / "Shared/other.md").read_text(encoding="utf-8") == INITIAL


def test_unreachable_plan_keeps_its_last_good_copy_and_records_offline_since(bench_plan):
    alice, bo, origin = bench_plan
    _open(alice, origin)
    path = alice.vault / REL
    gone = origin.with_name("origin-gone")

    with _as(alice):
        assert shared.refresh_due(every=3600) == []
        good = _e()
        assert good.reached_at is not None
        reached_before = good.reached_at

    origin.rename(gone)
    try:
        with _as(alice):
            t0 = time.time()
            assert shared.refresh_due(every=0) == []
            off = _e()
            assert off.offline_since is not None and off.offline_since >= t0
            assert off.reached_at == reached_before          # last good copy stays dated
            assert off.seen == sha(INITIAL)
            assert path.read_text(encoding="utf-8") == INITIAL
            since = off.offline_since
            time.sleep(0.01)
            assert shared.refresh_due(every=0) == []
            again = _e()
            assert again.offline_since == since             # since when it first couldn't be reached
            assert path.read_text(encoding="utf-8") == INITIAL
    finally:
        gone.rename(origin)

    bo_text = INITIAL + "\nBo's change after the outage.\n"
    _alice_sees_bo_change(alice, bo, origin, REL, bo_text)
    with _as(alice):
        assert shared.refresh_due(every=0) == [REL]
        e = _e()
        assert e.offline_since is None
        assert e.reached_at is not None and e.reached_at > reached_before
        assert path.read_text(encoding="utf-8") == bo_text


def test_one_broken_plan_does_not_stop_another(tmp_path, two_people):  # noqa: F811
    alice, bo, _ = two_people
    broken_origin = _make_origin(tmp_path, "broken")
    good_origin = _make_origin(tmp_path, "good")
    broken = _open(alice, broken_origin, SLOW, INITIAL)
    _open(alice, good_origin, FAST, INITIAL)
    shutil.rmtree(broken.clone)                              # the local clone is gone

    fast_text = INITIAL + "\nGood change.\n"
    _alice_sees_bo_change(alice, bo, good_origin, FAST, fast_text)
    with _as(alice):
        assert shared.refresh_due(every=0) == [FAST]
        assert (alice.vault / FAST).read_text(encoding="utf-8") == fast_text
        assert (alice.vault / SLOW).read_text(encoding="utf-8") == INITIAL


# ---------------------------------------------------------------- hanging remote


def _hang_git_on(monkeypatch, tmp_path: Path, clone: Path, marker: Path | None = None,
                 until: Path | None = None):
    """Put a `git` wrapper first on PATH that hangs on fetch for one clone and runs the real git otherwise.

    When `marker` is given, the wrapper touches it just before hanging, so a test knows the fetch is in flight.
    The fetch sleeps past any timeout unless `until` is given, then it hangs only until that file exists and
    fails with exit 1, so a test can end the hang without waiting for a timeout.
    """
    real_git = shutil.which("git")
    assert real_git
    bindir = tmp_path / "fakebin"
    bindir.mkdir(exist_ok=True)
    wrapper = bindir / "git"
    touch = f"touch {shlex.quote(str(marker))}; " if marker is not None else ""
    if until is None:
        hang = "exec sleep 30"
    else:
        hang = f"while [ ! -f {shlex.quote(str(until))} ]; do sleep 0.05; done; exit 1"
    wrapper.write_text(
        "#!/bin/sh\n"
        "for a in \"$@\"; do\n"
        f"  if [ \"$a\" = {shlex.quote(str(clone))} ]; then\n"
        "    for b in \"$@\"; do\n"
        f"      if [ \"$b\" = fetch ]; then {touch}{hang}; fi\n"
        "    done\n"
        "  fi\n"
        "done\n"
        f"exec {shlex.quote(real_git)} \"$@\"\n",
        encoding="utf-8")
    wrapper.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bindir}:{os.environ.get('PATH', '')}")


def test_hanging_remote_does_not_hold_up_another_plan(tmp_path, two_people, monkeypatch):  # noqa: F811
    alice, bo, _ = two_people
    slow_origin = _make_origin(tmp_path, "slow")
    fast_origin = _make_origin(tmp_path, "fast")
    slow = _open(alice, slow_origin, SLOW, INITIAL)
    _open(alice, fast_origin, FAST, INITIAL)
    _alice_sees_bo_change(alice, bo, slow_origin, SLOW, INITIAL + "\nSlow change.\n")
    fast_text = INITIAL + "\nFast change.\n"
    _alice_sees_bo_change(alice, bo, fast_origin, FAST, fast_text)

    _hang_git_on(monkeypatch, tmp_path, slow.clone)
    monkeypatch.setattr(shared, "TIMEOUT", 1.0)              # the hang times out as Offline

    fast_path = alice.vault / FAST
    result: dict = {}
    with _as(alice):
        t0 = time.monotonic()

        def run():
            result["changed"] = shared.refresh_due(every=0)
            result["elapsed"] = time.monotonic() - t0

        t = threading.Thread(target=run, daemon=True)
        t.start()
        # The fast plan is still fetched and written while the slow one hangs.
        deadline = t0 + 0.8
        while time.monotonic() < deadline and fast_path.read_text(encoding="utf-8") != fast_text:
            time.sleep(0.01)
        fast_at = time.monotonic() - t0
        assert fast_path.read_text(encoding="utf-8") == fast_text, "the hanging plan held up the fast plan"
        assert fast_at < 0.8
        assert "changed" not in result, "refresh_due returned before the slow plan's timeout"
        assert t.is_alive()
        t.join(5)
        assert not t.is_alive()
        assert result["changed"] == [FAST]
        assert result["elapsed"] < 2.0                       # one timeout, not one per plan
        # the hanging plan kept its last good copy and recorded since when it was unreachable
        assert (alice.vault / SLOW).read_text(encoding="utf-8") == INITIAL
        off = _e(SLOW)
        assert off.offline_since is not None
        assert off.reached_at is None or off.reached_at < off.offline_since
        fresh = _e(FAST)
        assert fresh.offline_since is None and fresh.reached_at is not None


# ---------------------------------------------------------------- api background loop


def test_startup_starts_one_background_loop_off_the_event_loop(monkeypatch):
    calls = []
    entered = threading.Event()
    release = threading.Event()
    loop_thread = {}

    def fake_refresh(every=60.0):
        calls.append((threading.get_ident(), every))
        entered.set()
        release.wait(5.0)
        return []

    monkeypatch.setattr(shared, "start_due", fake_refresh)
    monkeypatch.setattr(api, "REFRESH_EVERY", 0.05)
    monkeypatch.setattr(api, "runner_on_serve", lambda: False)   # loop runs with the factory runner off
    api.stop_refresh()
    try:
        async def go():
            loop_thread["id"] = threading.get_ident()
            t0 = time.monotonic()
            await api._start_shared_refresh()
            assert time.monotonic() - t0 < 0.2              # startup did not wait for the pull
            assert await asyncio.to_thread(entered.wait, 2.0)
            # The event loop (and so the page) answers while the pull blocks.
            page = await asyncio.wait_for(
                asyncio.to_thread(lambda: TestClient(api.app, client=("127.0.0.1", 50000)).get("/api/version")),
                timeout=2.0)
            assert page.status_code == 200
            assert time.monotonic() - t0 < 2.5

        asyncio.run(go())
        assert calls and calls[0][0] != loop_thread["id"]
        assert calls[0][1] == 0.05
        first = api._REFRESH_THREAD
        assert first is not None and first.daemon is True
        assert api.start_refresh() is first                 # one loop, not two
    finally:
        api.stop_refresh()
        release.set()
        t = api._REFRESH_THREAD
        if t is not None:
            t.join(2.0)
    assert t is None or not t.is_alive()


def test_shutdown_does_not_wait_for_a_hanging_pull(monkeypatch):
    entered = threading.Event()
    release = threading.Event()

    def fake_refresh(every=60.0):
        entered.set()
        release.wait(5.0)
        return []

    monkeypatch.setattr(shared, "start_due", fake_refresh)
    api.stop_refresh()
    t = api.start_refresh(every=0.01)
    try:
        assert t.daemon is True
        assert entered.wait(2.0)
        t0 = time.monotonic()
        asyncio.run(api._stop_shared_refresh())
        assert time.monotonic() - t0 < 0.2                  # shutdown returns despite the hanging pull
        assert t.is_alive()
    finally:
        release.set()
        api.stop_refresh()
        t.join(2.0)
    assert not t.is_alive()                                  # the stop event ends the loop after the pull


def test_loop_survives_a_failed_pass_and_stops(monkeypatch):
    calls = []
    second = threading.Event()

    def fake_refresh(every=60.0):
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("damaged list of shared plans")
        second.set()
        return []

    monkeypatch.setattr(shared, "start_due", fake_refresh)
    api.stop_refresh()
    t = api.start_refresh(every=0.01)
    try:
        assert second.wait(2.0)
    finally:
        api.stop_refresh()
        t.join(2.0)
    assert len(calls) >= 2
    assert not t.is_alive()


def test_refresh_due_reads_a_record_without_the_new_fields(tmp_path, two_people):  # noqa: F811
    """A shared.json written before this change (no checked/reached_at/offline_since) is pulled on the first pass."""
    alice, bo, origin = two_people
    _seed_plan(origin, tmp_path / "seed-one")
    _open(alice, origin)
    state = _state_file(alice)
    raw = json.loads(state.read_text(encoding="utf-8"))
    assert set(raw[REL]) == {"url", "clone", "seen", "kept"}
    _alice_sees_bo_change(alice, bo, origin, REL, INITIAL + "\nChanged.\n")
    shared._STATE_CACHE.clear()
    with _as(alice):
        assert shared.refresh_due(every=3600) == [REL]
        e = _e()
        assert e.offline_since is None and e.reached_at is not None and e.checked is not None


# ---------------------------------------------------------------- the real loop and the real due check

SAVE_OP = {"op": "add", "parent": "root", "title": "Second step", "reason": "a save from the page"}


def test_background_loop_pulls_a_plan_about_once_per_interval(bench_plan, monkeypatch):
    """The real loop with the real due check: a plan is pulled about once per `every`, not once per two.

    A tick that lands just before the plan is due (its check is stamped after the fetch) must not cost a
    whole interval: the loop wakes more often than `every` and leaves the due check to shared.start_due.
    """
    alice, bo, origin = bench_plan
    _open(alice, origin)
    pulls: list[float] = []
    real_pull = shared.pull

    def counting_pull(rel):
        pulls.append(time.monotonic())
        return real_pull(rel)

    monkeypatch.setattr(shared, "pull", counting_pull)
    api.stop_refresh()
    t = None
    t0 = time.monotonic()
    try:
        with _as(alice):
            shared._STATE_CACHE.clear()
            t = api.start_refresh(every=1.0)
            deadline = t0 + 4.0
            while time.monotonic() < deadline and len(pulls) < 3:
                time.sleep(0.02)
    finally:
        api.stop_refresh()
        if t is not None:
            t.join(3.0)
    assert t is not None and not t.is_alive()
    when = [round(p - t0, 2) for p in pulls]
    assert len(pulls) >= 3, f"pulled {len(pulls)} times in 4 s at every=1.0: {when}"
    gaps = [b - a for a, b in zip(pulls, pulls[1:])]
    assert all(gap < 1.8 for gap in gaps), f"pulls were not about one every apart: {when}"


def _wait_inflight_empty(limit: float = 5.0) -> None:
    deadline = time.monotonic() + limit
    while time.monotonic() < deadline:
        with shared._INFLIGHT_LOCK:
            if not shared._INFLIGHT:
                return
        time.sleep(0.01)
    raise AssertionError("a shared pull was still in flight")


def test_a_plan_already_being_pulled_is_not_pulled_again(tmp_path, two_people, monkeypatch):  # noqa: F811
    """While one plan's pull hangs for longer than `every`, later looks leave it alone instead of stacking."""
    alice, bo, _ = two_people
    origin = _make_origin(tmp_path, "slow")
    s = _open(alice, origin, SLOW, INITIAL)
    release = tmp_path / "release-hang"
    _hang_git_on(monkeypatch, tmp_path, s.clone, until=release)
    attempts: list[str] = []
    real_pull = shared.pull

    def counting_pull(rel):
        attempts.append(rel)
        return real_pull(rel)

    monkeypatch.setattr(shared, "pull", counting_pull)
    try:
        with _as(alice):
            shared._STATE_CACHE.clear()
            assert shared.start_due(every=0) == [SLOW]
            deadline = time.monotonic() + 5.0
            while time.monotonic() < deadline and not attempts:
                time.sleep(0.01)
            assert attempts == [SLOW]
            # `every` has passed for a slow pull, yet neither entry point starts a second pull on it.
            t0 = time.monotonic()
            assert shared.start_due(every=0) == []
            assert shared.refresh_due(every=0) == []
            assert time.monotonic() - t0 < 0.5
            assert attempts == [SLOW]
            release.write_text("go\n", encoding="utf-8")
            _wait_inflight_empty()
            # Once the hanging pull has finished the plan can be pulled again.
            assert shared.start_due(every=0) == [SLOW]
            _wait_inflight_empty()
    finally:
        if not release.exists():
            release.write_text("go\n", encoding="utf-8")
        _wait_inflight_empty()


def test_hanging_plan_does_not_hold_up_a_healthy_plan_across_intervals(tmp_path, two_people, monkeypatch):  # noqa: F811
    """One plan's remote hanging must not delay another plan's pulls across intervals in the real loop.

    The loop looks again on every wake while a pull is stuck, so the healthy plan keeps its interval, and
    the stuck plan is not pulled a second time while its first pull is still in flight.
    """
    alice, bo, _ = two_people
    slow_origin = _make_origin(tmp_path, "slow")
    fast_origin = _make_origin(tmp_path, "fast")
    slow = _open(alice, slow_origin, SLOW, INITIAL)
    _open(alice, fast_origin, FAST, INITIAL)
    release = tmp_path / "release-hang"
    _hang_git_on(monkeypatch, tmp_path, slow.clone, until=release)
    pulls: list[tuple[str, float]] = []
    real_pull = shared.pull

    def counting_pull(rel):
        pulls.append((rel, time.monotonic()))
        return real_pull(rel)

    monkeypatch.setattr(shared, "pull", counting_pull)
    api.stop_refresh()
    t = None
    t0 = time.monotonic()
    try:
        with _as(alice):
            shared._STATE_CACHE.clear()
            t = api.start_refresh(every=1.0)
            deadline = t0 + 5.0
            while time.monotonic() < deadline and sum(1 for rel, _ in pulls if rel == FAST) < 4:
                time.sleep(0.02)
            api.stop_refresh()
            release.write_text("go\n", encoding="utf-8")
            if t is not None:
                t.join(3.0)
            _wait_inflight_empty()
    finally:
        api.stop_refresh()
        if not release.exists():
            release.write_text("go\n", encoding="utf-8")
        if t is not None:
            t.join(3.0)
    assert t is not None and not t.is_alive()
    fast_when = [at - t0 for rel, at in pulls if rel == FAST]
    shown = [round(x, 2) for x in fast_when]
    assert len(fast_when) >= 4, f"healthy plan pulled {len(fast_when)} times while another hung: {shown}"
    gaps = [b - a for a, b in zip(fast_when, fast_when[1:])]
    assert all(gap < 1.8 for gap in gaps), f"hanging plan held up the healthy one: {shown}"
    slow_pulls = [rel for rel, _ in pulls if rel == SLOW]
    assert len(slow_pulls) == 1, f"the hanging plan was pulled {len(slow_pulls)} times while its first pull hung"


# ---------------------------------------------------------------- a save while the background pull hangs


async def _call_while_the_loop_answers(url: str, payload: dict):
    """POST `url` in a task, then measure how long a 0.1 s sleep and a GET take while it is in flight."""
    transport = httpx.ASGITransport(app=api.app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as c:
        t0 = time.monotonic()
        call = asyncio.create_task(c.post(url, json=payload))
        await asyncio.sleep(0.1)
        page = await c.get("/api/version")
        answered = time.monotonic() - t0
        r = await call
        return answered, page.status_code, r.status_code, r.json()


def _hang_plan(tmp_path, two_people, monkeypatch, rel):  # noqa: F811
    """One shared plan for alice whose clone hangs on fetch, with TIMEOUT shortened. Returns (alice, marker)."""
    alice, bo, _ = two_people
    origin = _make_origin(tmp_path, "slow")
    s = _open(alice, origin, rel, INITIAL)
    marker = tmp_path / "fetch-started"
    _hang_git_on(monkeypatch, tmp_path, s.clone, marker=marker)
    monkeypatch.setattr(shared, "TIMEOUT", 1.5)
    monkeypatch.setattr(api.svc, "VAULT", alice.vault)
    return alice, marker


def _wait_in_flight(marker: Path) -> None:
    deadline = time.monotonic() + 5.0
    while time.monotonic() < deadline and not marker.exists():
        time.sleep(0.01)
    assert marker.exists(), "the background pull never reached git fetch"


def test_a_save_during_a_hanging_background_pull_leaves_the_event_loop_answering(tmp_path, two_people, monkeypatch):  # noqa: F811
    """The background pull holds the plan lock inside a git timeout; a save to that plan must not freeze the page."""
    alice, marker = _hang_plan(tmp_path, two_people, monkeypatch, SLOW)
    path = alice.vault / SLOW
    api.stop_refresh()
    t = None
    try:
        with _as(alice):
            shared._STATE_CACHE.clear()
            t = api.start_refresh(every=600)          # one immediate pass, then not due again
            _wait_in_flight(marker)
            answered, page_status, status, body = asyncio.run(
                _call_while_the_loop_answers("/api/apply", {"path": SLOW, "ops": [SAVE_OP]}))
            offline = _e(SLOW).offline_since
            text = path.read_text(encoding="utf-8")
    finally:
        api.stop_refresh()
        if t is not None:
            t.join(4.0)
    assert answered < 0.8, f"the event loop was blocked for {answered:.2f} s by a save to the hanging plan"
    assert page_status == 200
    assert status == 400 and "GitHub" in body["detail"]    # the save itself failed cleanly, offline
    assert text == INITIAL                                  # the last good copy stayed on disk
    assert offline is not None


def test_proposal_accept_during_a_hanging_background_pull_leaves_the_event_loop_answering(tmp_path, two_people, monkeypatch):  # noqa: F811
    """Accepting a proposal writes the shared plan, so it takes the same lock; it must not freeze the page either."""
    from plangraph import proposals
    alice, marker = _hang_plan(tmp_path, two_people, monkeypatch, SLOW)
    path = alice.vault / SLOW
    api.stop_refresh()
    t = None
    try:
        with _as(alice):
            shared._STATE_CACHE.clear()
            pid = proposals.create(SLOW, [SAVE_OP], reason="a proposal", actor="web", source="web")["id"]
            t = api.start_refresh(every=600)
            _wait_in_flight(marker)
            answered, page_status, status, body = asyncio.run(
                _call_while_the_loop_answers("/api/proposal/accept", {"path": SLOW, "id": pid}))
            text = path.read_text(encoding="utf-8")
            still_open = proposals.get(SLOW, pid)["status"]
    finally:
        api.stop_refresh()
        if t is not None:
            t.join(4.0)
    assert answered < 0.8, f"the event loop was blocked for {answered:.2f} s by a proposal accept"
    assert page_status == 200
    assert status == 400 and "GitHub" in body["detail"]
    assert text == INITIAL
    assert still_open == "open"
