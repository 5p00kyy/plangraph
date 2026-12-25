"""The factory runner: a long-lived loop that ticks every plan whose autonomy is shadow or auto and not paused, and
every lane-flow plan (`flow: lane`, whatever its autonomy: the reconciler's reassign/raise/round-cap pass is always on).
A plan that is off or paused is not ticked, but a merged task of it that still owes its plan tick to GitHub is
retried every pass (`service.retry_owed`).

    plangraph factory run [--plans GLOB] [--every 20] [--once]

Each plan is ticked on its own, inside its own try: whatever goes wrong (a bad plan file, a failing check
runner, even an ImportError while loading the factory) is journaled as `factory.error` with the tail of the
traceback and the loop moves on to the next plan. `factory.tick` takes the plan's lock, so a second runner or an
API call that arrives mid-tick is skipped instead of racing it.

Journal events this module writes:
  factory.heartbeat {took_ms, every}     a tick that ran to the end (not one that was skipped or raised);
                                         `every` is the loop's interval in seconds, so needs.py can tell how
                                         long is too long without being told the interval again
  factory.error     {error, traceback}   a tick that raised; `traceback` is the last lines of it
"""
from __future__ import annotations

import fnmatch
import importlib
import signal
import threading
import time
import traceback

from . import journal
from . import service as svc
from .model import find_plans

DEFAULT_EVERY = 20.0
TRACE_TAIL_LINES = 12
ACTIVE_MODES = ("shadow", "auto")


def _factory():
    # imported by name at call time so even an import failure lands inside the per-plan try
    return importlib.import_module(f"{__package__}.factory")


def _traceback_tail(exc: BaseException, lines: int = TRACE_TAIL_LINES) -> str:
    text = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__)).rstrip().splitlines()
    return "\n".join(text[-lines:])


def tick_plan(rel: str, every: float = DEFAULT_EVERY) -> dict:
    """Tick one plan if it is on, shadow or auto, and not paused. Never raises.

    Returns {"plan", "result"} for a tick that ran, {"plan", "skipped": why} for one that did not,
    {"plan", "error": msg} for one that raised (already journaled as factory.error)."""
    started = time.monotonic()
    try:
        factory = _factory()
        st = factory.autopilot(rel)
        if st["mode"] not in ACTIVE_MODES and st.get("flow") != "lane":   # a lane plan always gets its housekeeping pass
            return _skipped(rel, f"autonomy is {st['mode']}")
        if st["paused"]:
            return _skipped(rel, "paused")
        result = factory.tick(rel)
        if result.get("skipped"):
            return {"plan": rel, "skipped": result["skipped"]}
        if st["mode"] == "auto" and not result.get("paused"):
            _recheck(factory, rel, result)
        journal.emit("factory.heartbeat", rel, "runner", took_ms=int((time.monotonic() - started) * 1000),
                     every=every)
        return {"plan": rel, "result": result}
    except Exception as exc:  # noqa: BLE001 - one plan's failure must never stop the others
        msg = f"{type(exc).__name__}: {exc}"
        journal.emit("factory.error", rel, "runner", error=msg, traceback=_traceback_tail(exc))
        return {"plan": rel, "error": msg}


def _skipped(rel: str, why: str) -> dict:
    """A plan the loop leaves alone this pass. A merged task still owing its plan tick (`status:: done` that
    couldn't reach GitHub, see `service.retry_owed`) is retried whatever the autonomy or pause, and nothing
    else is done for the plan: the actions are reported only when there are any."""
    res = {"plan": rel, "skipped": why}
    owed = svc.retry_owed(rel)
    return {**res, "actions": owed} if owed else res


def _recheck(factory, rel: str, result: dict) -> None:
    """After the pass: rerun, without a model, every card held only on a reason a rerun can clear (red checks, a
    red suite, a lapsed declared test edit), once per card per new state of its worktree. The newer verify makes
    the next tick decide the card again. Never raises: a failed recheck is journaled and the hold stays."""
    try:
        done = factory.recheck_held(rel)
    except Exception as exc:  # noqa: BLE001 - a recheck is a bonus pass; the holds it would have cleared stay held
        journal.emit("factory.error", rel, "runner", error=f"recheck: {type(exc).__name__}: {exc}",
                     traceback=_traceback_tail(exc))
        return
    result.setdefault("actions", []).extend(done)


def plan_paths(pattern: str = "") -> list[str]:
    """Vault-relative paths of the live plans, optionally narrowed by a glob (`*` also crosses folders)."""
    out = []
    for p in find_plans(svc.VAULT):
        if p.get("superseded_by"):
            continue
        if pattern and not fnmatch.fnmatch(p["path"], pattern):
            continue
        out.append(p["path"])
    return sorted(out)


def run_pass(pattern: str = "", every: float = DEFAULT_EVERY) -> list[dict]:
    """One pass over the vault: tick each plan that is on. Plans that are off, paused or busy are reported, not run."""
    try:
        paths = plan_paths(pattern)
    except Exception as exc:  # noqa: BLE001 - an unreadable vault ends this pass, not the loop
        return [{"plan": "", "error": f"{type(exc).__name__}: {exc}"}]
    return [tick_plan(rel, every) for rel in paths]


def _line(r: dict) -> str:
    if r.get("error"):
        return f"{r['plan'] or '(vault)'}: ERROR {r['error']}"
    if r.get("skipped"):
        return f"{r['plan']}: skipped, {r['skipped']}"
    res = r.get("result") or {}
    return f"{r['plan']}: ticked, {len(res.get('actions') or [])} action(s)"


def run(pattern: str = "", every: float = DEFAULT_EVERY, once: bool = False, stop: threading.Event | None = None,
        out=print) -> int:
    """The loop. `once` runs a single pass. Otherwise it passes every `every` seconds until `stop` is set
    (SIGTERM and SIGINT set it when run from the command line)."""
    stop = stop or threading.Event()
    if not once and threading.current_thread() is threading.main_thread():
        for sig in (signal.SIGTERM, signal.SIGINT):
            signal.signal(sig, lambda *_: stop.set())
    while True:
        for r in run_pass(pattern, every):
            if not r.get("skipped") or once:
                out(_line(r))
        if once or stop.wait(max(0.0, every)):
            return 0
