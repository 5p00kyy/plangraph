"""What is waiting on the owner across the whole vault (the pulse): decisions, checks and stopped tasks.

Reads the same plan views the web reads (no extra Kanban calls) and applies the web's rules (`ownerNeed` and
`needsAll` in web/src/plan-text.ts): a stopped task, a task a reviewer has read that needs a look, a decision or
gate the owner holds. Reasons are in the plain words the web uses.
"""
from __future__ import annotations

import copy
import json
import re
import time
from datetime import datetime
from urllib.parse import quote

from . import journal, outside, shared
from . import service as svc
from .model import find_plans
from .verify import legacy_manual

HUMAN = ("decision", "gate", "milestone")
_BOOKKEEPING = re.compile(r"^(only a person can check|risk \d|no risk score|no reviewer verdict|reviewer approved)", re.I)


def stop_reason(reasons: list[str]) -> str:
    """Why a task stopped, in words (mirrors `stopWhy` in the web)."""
    real = [x for x in reasons or [] if not _BOOKKEEPING.search(x)]
    r = real[0] if real else ""
    if re.search(r"changes again", r, re.I):
        return "the reviewer found problems on the second try too, and it only gets one retry"
    if re.match(r"tamper", r, re.I):
        return "it changed an existing test file"
    if re.search(r"verification is red|check(s)? failed", r, re.I):
        return "its checks failed"
    return r or "the checks stopped it before a reviewer saw it"


def _epoch(iso: str | None, fallback: float) -> float:
    try:
        return datetime.fromisoformat(iso).timestamp() if iso else fallback
    except ValueError:
        return fallback


def you_lines(n: dict, legacy: bool) -> list[str]:
    """The lines only the owner can check: `you:` lines (prefix stripped), or every prose line in a legacy plan."""
    from .verify import parse_accept
    out = []
    for c in parse_accept(n.get("accept") or []):
        if c.kind == "you":
            out.append(c.target or "")
        elif c.kind == "manual" and legacy:
            out.append(c.source_line)
    return out


def _need(n: dict, autonomy: str) -> tuple[str, str] | None:
    """(kind, reason) when this task waits on the owner, else None."""
    if n["children"] or n["eff"] in ("done", "dropped"):
        return None
    p = n.get("pipeline")
    if p and n["kind"] not in HUMAN:
        stage, tier = p.get("stage"), p.get("tier")
        if stage == "stopped" or (stage == "reviewing" and p.get("review") and tier == "T3"):
            return "stopped", "Stopped: " + stop_reason(p.get("reasons") or [])
        if stage == "reviewing" and p.get("review") and (tier == "T2" or autonomy != "auto"):
            return "check", "Built, checked and reviewed: waiting for your look"
        if n["eff"] == "review":
            return None           # the factory has it: checking or being reviewed
    if n["kind"] == "decision" and (not n["owner"] or re.match(r"(?i)^(you|me|owner)$", n["owner"])):
        return ("decision", "A choice only you can make") if n["eff"] in ("ready", "review", "blocked") else None
    if n["kind"] == "gate" and (not n["owner"] or re.match(r"(?i)^(you|me|owner)$", n["owner"])):
        return ("check", "Your check") if n["eff"] in ("ready", "review", "blocked") else None
    if n["eff"] == "review":
        k = (n.get("live") or {}).get("kanban") or {}
        if (n.get("live") or {}).get("worker_done") or k.get("status") == "review":
            return "check", "The worker finished: waiting for your look"
    return None


# What the factory is doing with a leaf while it is not the owner's turn.
_FACTORY_STAGES = ("building", "queued", "rework", "verifying", "reviewing")


def _owner_wait(n: dict, autonomy: str) -> str | None:
    """"check" or "answer" when this unfinished leaf is held up by the owner (a gate or decision they hold, a
    review waiting on a `you:` line, a built task waiting for their look), else None. Stopped tasks are not
    included: they already raise their own item."""
    got = _need(n, autonomy)
    if got and got[0] in ("check", "decision"):
        return "answer" if got[0] == "decision" else "check"
    if (n["eff"] == "review" and n["kind"] not in HUMAN and not got
            and ((n.get("pipeline") or {}).get("stage") or "planned") in ("planned", "landed")
            and n.get("_mine")):
        return "check"
    return None


def _names(titles: list[str]) -> str:
    if len(titles) <= 3:
        return titles[0] if len(titles) == 1 else ", ".join(titles[:-1]) + " and " + titles[-1]
    return ", ".join(titles[:3]) + f" and {len(titles) - 3} more"


def stall_item(rel: str, v: dict) -> dict | None:
    """One item when an auto plan has nothing runnable and an owner check is what holds the rest back.

    Raised only when the plan is auto and not paused, nothing is ready to build, nothing is running or with
    the factory, and some unbuilt task waits (directly or through others) on a check or decision the owner holds.
    Otherwise None: a plan with work moving, or stopped on something else, says so elsewhere."""
    from .analysis import NON_BUILDABLE, owner_held
    from .factory import is_paused, mode_of
    autonomy = str(v["meta"].get("autonomy") or "").strip().lower()
    if mode_of(v["meta"]) != "auto" or is_paused(rel):
        return None
    legacy = legacy_manual(v["meta"])
    by = {n["id"]: n for n in v["nodes"]}
    leaves = [n for n in v["nodes"] if not n["children"] and n["id"] != v["root"] and n["eff"] not in ("done", "dropped")]
    for n in leaves:
        n["_mine"] = bool(you_lines(n, legacy))
    try:
        waits = {n["id"]: _owner_wait(n, autonomy) for n in leaves}
        buildable = [n for n in leaves if n["kind"] not in NON_BUILDABLE and not owner_held(n["owner"]) and waits[n["id"]] is None]
        for n in buildable:
            p = n.get("pipeline") or {}
            if n["ready"] or n["eff"] == "active" or p.get("stage") in _FACTORY_STAGES or n["eff"] == "review":
                return None                       # something can start, or is moving
            if ((n.get("live") or {}).get("kanban") or {}).get("status") in ("running", "ready", "todo", "scheduled", "triage"):
                return None
        blocking: set[str] = set()
        for n in buildable:
            if not n["waiting_on"]:
                continue
            seen, todo = set(), list(n["waiting_on"])
            while todo:
                d = todo.pop()
                if d in seen or d not in by:
                    continue
                seen.add(d)
                if waits.get(d):
                    blocking.add(d)
                todo += by[d].get("waiting_on") or []
    finally:
        for n in leaves:
            n.pop("_mine", None)
    if not blocking:
        return None
    named = [n for n in v["nodes"] if n["id"] in blocking]
    verb = "answer" if all(waits[n["id"]] == "answer" for n in named) else "check"
    first = named[0]
    since = min(_since(n) for n in named)
    return {"kind": "stalled", "plan": rel, "plan_title": v["title"], "node": first["id"], "title": first["title"],
            "reason": f"Nothing can start until you {verb} " + _names([n["title"] for n in named]),
            "since": since, "url": _url(rel, first["id"])}


def _since(n: dict) -> float:
    try:
        fallback = (svc.VAULT / n["file"]).stat().st_mtime
    except OSError:
        fallback = 0.0
    return _epoch((n.get("pipeline") or {}).get("since"), fallback)


def _url(rel: str, nid: str) -> str:
    return f"#/plan/{quote(rel, safe='/')}/{quote(nid, safe='')}"


def open_items(rel: str) -> list[dict]:
    v = svc.view(rel)
    autonomy = str(v["meta"].get("autonomy") or "").strip().lower()
    legacy = legacy_manual(v["meta"])
    out = []
    for n in v["nodes"]:
        if n["id"] == v["root"]:
            continue
        got = _need(n, autonomy)
        if not got:
            continue
        kind, reason = got
        mine = you_lines(n, legacy)
        if kind == "check" and mine and n["kind"] not in HUMAN:
            reason = "One thing only you can check: " + mine[0] + (f" (+{len(mine) - 1} more)" if len(mine) > 1 else "")
        try:
            fallback = (svc.VAULT / n["file"]).stat().st_mtime
        except OSError:
            fallback = 0.0
        since = _epoch((n.get("pipeline") or {}).get("since"), fallback)
        out.append({"kind": kind, "plan": rel, "plan_title": v["title"], "node": n["id"], "title": n["title"],
                    "reason": reason, "since": since,
                    "url": _url(rel, n["id"])})
    out += maybe_done_items(rel, v)
    out += split_items(rel, v)
    stall = stall_item(rel, v)
    if stall:
        out.append(stall)
    return out


def maybe_done_items(rel: str, v: dict) -> list[dict]:
    """Ask once about each merged outside pull request that covers at least half of an open task's files.

    An item of kind `maybe_done` saying "{who} merged {title}, which changes the files {task} was going
    to. Is {task} done?" (or "which has this task's title" when only the title matched), with the pull request (`pr_url`, `pr_title`, `pr_who`) and the `choices`
    ("yes", "partly", "no" - see `outside.answer`). It goes to the person who holds the task, or to
    both people when the task is free: a task held by someone else is skipped here, because that
    person's own plangraph asks them. Reading only - the task is never ticked off here - and when the
    outside work cannot be read the list says nothing about it rather than failing.
    """
    try:
        cands = outside.candidates(rel)
    except Exception:  # noqa: BLE001 - an unreachable or broken outside scan must not hide the other items
        return []
    if not cands:
        return []
    by = {n["id"]: n for n in v["nodes"]}
    out: list[dict] = []
    for c in cands:
        n = by.get(c["node"])
        if n is None or n.get("children") or n["id"] == v["root"]:
            continue
        holder = str(n.get("taken") or "").strip()
        if holder and not n.get("mine"):
            continue                     # the other person holds it: their machine asks them
        title = n["title"]
        who = c.get("who") or "Someone"
        pt = c.get("pr_title") or ""
        what = f"{who} merged {pt}" if pt else f"{who} merged a pull request"
        why = f"which changes the files {title} was going to" if c.get("covered") else "which has this task's title"
        reason = f"{what}, {why}. Is {title} done?"
        out.append({"kind": "maybe_done", "plan": rel, "plan_title": v["title"], "node": n["id"],
                    "title": title, "reason": reason, "since": _since(n), "url": _url(rel, n["id"]),
                    "pr_url": c["url"], "pr_title": pt, "pr_who": c.get("who") or "",
                    "choices": list(outside.CHOICES)})
    return out


def split_items(rel: str, v: dict) -> list[dict]:
    """In an auto plan, a leaf that is next in line but a builder cannot finish (too big, too many files, nothing a
    machine can check) is never sent: say so, so the owner splits it or gives it a check. Items of kind `split`
    ("Split X before it can be built") and `unready` (no machine-checkable accept line)."""
    from .analysis import NON_BUILDABLE, owner_held, send_refusals
    from .factory import mode_of
    if mode_of(v["meta"]) != "auto":
        return []
    plan = svc.load_plan(svc.VAULT, rel)
    out = []
    for n in v["nodes"]:
        if (n["id"] == v["root"] or n["children"] or n["card"] or not n["ready"] or n["kind"] in NON_BUILDABLE
                or n["eff"] in ("done", "dropped") or owner_held(n["owner"])
                or (n.get("who_explicit") and n.get("who") != "builder")):   # set to you or your agent: never sent
            continue
        why = send_refusals(plan, n["id"])
        if not why:
            continue
        big = [w for w in why if w["code"] != "no-machine-check"]
        kind, reason = (("split", f"Split {n['title']} before it can be built: " + big[0]["msg"].split(": ", 1)[1].replace("split it first", "").strip())
                        if big else
                        ("unready", f"Give {n['title']} a run:, test:, file: or screen: accept line before it can be built"))
        out.append({"kind": kind, "plan": rel, "plan_title": v["title"], "node": n["id"], "title": n["title"],
                    "reason": reason, "since": _since(n), "url": _url(rel, n["id"])})
    return out


# --- a factory that has gone quiet -----------------------------------------------------------------------------
STALE_TICKS = 3          # missed passes before it is worth saying so
STALE_FLOOR_S = 60.0     # never alarm sooner than this, however short the runner's interval
DEFAULT_EVERY_S = 20.0   # the runner's default interval, for a heartbeat that did not record its own
_TAIL = 64 * 1024


def _last_of(rel: str, kind: str) -> dict | None:
    """The newest `kind` entry in a plan's journal. Reads backwards in growing windows from the end of
    the file, so a long journal costs one small read when the factory is healthy."""
    needle = kind.encode()
    try:
        with journal.plan_file(rel).open("rb") as fh:
            size = fh.seek(0, 2)
            window = _TAIL
            while True:
                start = max(0, size - window)
                fh.seek(start)
                lines = fh.read(size - start).splitlines()
                if start:
                    lines = lines[1:]          # the first line may be cut in half
                for raw in reversed(lines):
                    if needle not in raw:
                        continue
                    try:
                        e = json.loads(raw)
                    except ValueError:
                        continue
                    if isinstance(e, dict) and e.get("kind") == kind:
                        return e
                if not start:
                    return None
                window *= 4
    except OSError:
        return None


def last_heartbeat(rel: str) -> dict | None:
    """The newest `factory.heartbeat` in a plan's journal."""
    return _last_of(rel, "factory.heartbeat")


def _span(seconds: float) -> str:
    """4 minutes, 1 hour, 3 days: whole units, the largest that is at least one."""
    s = int(seconds)
    for unit, size in (("day", 86400), ("hour", 3600), ("minute", 60)):
        if s >= size:
            k = s // size
            return f"{k} {unit}{'' if k == 1 else 's'}"
    return f"{s} seconds"


def stale_factory(rel: str, title: str, mode: str, now: float | None = None) -> dict | None:
    """A needs-you item when an auto plan's last heartbeat is older than three intervals, else None.
    A plan that has never beaten says nothing: no runner has been pointed at it yet."""
    if mode != "auto" or factory_paused(rel):
        return None
    return _quiet_item(rel, title, last_heartbeat(rel), now)


def _quiet_item(rel: str, title: str, hb: dict | None, now: float | None = None) -> dict | None:
    """The quiet-factory item from an already-read heartbeat and the clock. This is the one needs line
    that moves with time rather than with a file - its age grows between heartbeats - so the per-plan
    cache keeps the facts it is built from and applies the clock on every call, instead of caching the
    item and letting it go stale between reads."""
    if not hb:
        return None
    now = time.time() if now is None else now
    try:
        ts = float(hb.get("ts") or 0)
        every = float(hb.get("every") or 0) or DEFAULT_EVERY_S
    except (TypeError, ValueError):
        return None
    if now - ts <= max(STALE_FLOOR_S, STALE_TICKS * every):
        return None
    return {"kind": "factory", "plan": rel, "plan_title": title, "node": "", "title": "The factory has stopped checking",
            "reason": f"The factory hasn't checked {title} for {_span(now - ts)}", "since": ts,
            "url": f"#/plan/{quote(rel, safe='/')}"}


def _beat_every(hb: dict) -> float:
    try:
        return float(hb.get("every") or 0) or DEFAULT_EVERY_S
    except (TypeError, ValueError):
        return DEFAULT_EVERY_S


def liveness(rel: str, now: float | None = None) -> dict:
    """Is the factory still checking this plan? Facts from the journal plus the one problem worth showing,
    so silence never reads as calm (`GET /api/liveness`).

    `state`: `ok` (checked within three runner intervals), `stale` (not for longer), `erroring` (the newest tick
    raised and nothing has beaten since), `never` (no runner has ticked it yet), `paused` / `off` (a tick is not
    expected, so quiet is fine). A lane-flow plan is ticked whatever its autonomy, so `off` does not excuse it.
    `problem` is None when there is nothing to act on, else {what, waits, press}: what happened, whether it waits
    on the owner, the one thing to press."""
    from . import factory
    st = factory.autopilot(rel)
    mode, paused = st["mode"], bool(st["paused"])
    now = time.time() if now is None else float(now)
    hb = last_heartbeat(rel)
    err = _last_of(rel, "factory.error")
    beat_ts = float(hb.get("ts") or 0) if hb else None
    err_ts = float(err.get("ts") or 0) if err else None
    limit = max(STALE_FLOOR_S, STALE_TICKS * (_beat_every(hb) if hb else DEFAULT_EVERY_S))
    age = None if beat_ts is None else max(0.0, now - beat_ts)
    if mode not in ("shadow", "auto") and st.get("flow") != "lane":
        state = "off"
    elif paused:
        state = "paused"
    elif err_ts is not None and (beat_ts is None or err_ts > beat_ts):
        state = "erroring"
    elif beat_ts is None:
        state = "never"
    elif age > limit:
        state = "stale"
    else:
        state = "ok"
    ago = lambda ts: _span(max(0.0, now - ts)) + " ago"  # noqa: E731
    problem = None
    if state == "erroring":
        problem = {"what": f"The last check failed {ago(err_ts)}: {str((err or {}).get('error') or 'no detail')[:200]}",
                   "waits": "Nobody is waiting on you. It checks again by itself on the next round.",
                   "press": "Check now"}
    elif state == "stale":
        problem = {"what": f"Nothing has looked at this plan for {_span(age)}.",
                   "waits": "Nobody is waiting on you. Anything a builder finished since is sitting unchecked.",
                   "press": "Check now"}
    elif state == "never":
        problem = {"what": "Nothing has looked at this plan yet, so a finished build would wait silently.",
                   "waits": "Nobody is waiting on you. It has simply never run here.",
                   "press": "Check now"}
    return {"state": state, "mode": mode, "paused": paused, "checked_ts": beat_ts,
            "age_s": None if age is None else round(age, 1), "stale_after_s": limit,
            "heartbeat": {k: hb.get(k) for k in ("ts", "took_ms", "every")} if hb else None,
            "error": {k: err.get(k) for k in ("ts", "error")} if err else None,
            "problem": problem}


def factory_paused(rel: str) -> bool:
    from . import factory
    return bool(factory.autopilot(rel)["paused"])


# --- the per-plan cache ---------------------------------------------------------------------------------
# needs() reads every plan in the vault on every call - the view build, the parse the split refusals need,
# the journal tail for the heartbeat: seconds across a vault, and Home asks on first paint. The answer only
# changes when something the items read changes, so each plan's items are kept under the same key the view
# cache uses (the plan's files, its journal, autopilot.json, the Kanban databases and the repo's
# HEAD/index/refs - mtime and size), and every hit is revalidated against that key however old the entry
# is: the key watches every file an item is built from, so a vault that has not changed cannot change the
# answer - Home's first paint stays warm however long the vault sat still. The one line that moves with
# the clock rather than with a file - the quiet-factory item, whose age grows between heartbeats - is kept
# out of the cache: the facts it is built from (the plan's mode, whether the factory is paused, the last
# beat, all under the key) are cached, and the item is recomputed from them on every call, so it appears on
# time and its wording stays true while the entry itself stays warm. Like the view cache it is off for
# library callers (the CLI, the factory loop, tests that fake Kanban in-process: a fake the key cannot see
# would be served stale); the API server turns it on, where every change goes through a file the key watches.
# The key is read before each build, as the view cache reads it, so a change landing mid-build drops the
# entry instead of being cached as fresh.
_NEEDS_CACHE: dict[str, dict] = {}
_NEEDS_CACHE_MAX = 160         # one entry per plan: room for a whole vault


def _outside_stamp(rel: str) -> str:
    """What the maybe_done items were built from: the outside scan kept for this plan, '' when not shared.

    A non-shared plan has no outside work, so its stamp never changes and the cache stays warm. The
    outside scan's kept answer lives for five minutes, so a shared plan's stamp names the kept
    answer's time while it is fresh and turns "stale" (one bucket per minute) once it has aged out:
    the cache entry is then rebuilt, and the build asks `outside.scan` again, so a newly merged pull
    request shows up in the list without the plan file changing. A scan that failed leaves no kept
    answer; its stamp names the failure's time while it is inside `outside.FAIL_TTL`, so the cache
    stays warm and gh is not asked again at once, and turns "miss" once that has passed so the next
    read tries again even when no file has moved.
    """
    try:
        if shared.entry(rel) is None:
            return ""
        now = outside._now()
        hit = outside._CACHE.get(rel)
        if hit is not None and now - hit[0] < outside.TTL:
            return f"kept:{hit[0]:.3f}"
        failed = outside.failed_at(rel)
        if failed is not None:
            return f"failed:{failed:.3f}"
        if hit is not None:
            return f"stale:{int(now // 60)}"
        return "miss"
    except Exception:  # noqa: BLE001 - an unreadable shared list is simply not a stamp
        return ""


def _plan_items(p: dict) -> list[dict]:
    """One plan's items (open owner items, then a quiet-factory item when the factory has gone quiet).
    A plan that cannot be read says nothing - and, as before, skips the quiet item too - and is not
    cached, so a plan that starts reading again simply starts speaking again. A cache hit returns a
    copy: no caller can disturb what is kept."""
    rel = p["path"]
    title = p.get("title") or rel
    hit = _NEEDS_CACHE.get(rel) if svc.CACHE_VIEWS else None
    if (hit is not None and svc._view_key(rel, hit["files"], hit["repo"]) == hit["key"]
            and hit.get("outside") == _outside_stamp(rel)):
        # nothing the items read has changed, however old the entry: the quiet item is the one line the
        # clock moves, so it is recomputed from the cached facts instead of re-reading the plan
        hit["at"] = time.monotonic()
        items = copy.deepcopy(hit["items"])
        quiet = _quiet_item(rel, title, hit["beat"]) if hit["mode"] == "auto" and not hit["paused"] else None
        if quiet:
            items = items + [quiet]
        return items
    # the key is read BEFORE the build, as service.view does: a change landing mid-build leaves a key
    # that no longer matches, so the next read rebuilds instead of serving items older than their key.
    # (Read after the build it would match the new files while the items came from the old ones - and
    # with no clock ceiling the stale items would be served for good.)
    files = repo = key = None
    if svc.CACHE_VIEWS:
        try:
            parsed = svc.load_plan(svc.VAULT, rel)
            files, repo = sorted(parsed.files), svc._repo(parsed)
            key = svc._view_key(rel, files, repo)
        except Exception:  # noqa: BLE001 - a plan that cannot be keyed is simply not cached
            files = repo = key = None
    try:
        base = open_items(rel)
    except Exception:  # noqa: BLE001 - one broken plan must not hide the others
        return []
    facts = None
    try:
        from . import factory
        plan = svc.load_plan(svc.VAULT, rel)
        facts = (factory.mode_of(plan.meta), factory.is_paused(rel), last_heartbeat(rel))
    except Exception:  # noqa: BLE001 - without the quiet facts the open items still stand
        facts = None
    quiet = _quiet_item(rel, title, facts[2]) if facts and facts[0] == "auto" and not facts[1] else None
    if svc.CACHE_VIEWS and key is not None:
        try:
            # if the build read a different set of files than the pre-build parse, re-key onto the set
            # it actually read, as service.view re-keys from the view it built. open_items builds the
            # view through svc.view, which leaves the set it read in the view cache; a missing entry
            # (eviction under load) keeps the pre-build key, which is still safe: a vault that changed
            # during the build fails the next read's key check and rebuilds.
            built = (svc._VIEW_CACHE.get((rel, True)) or {}).get("files")
            if built is not None:
                built = sorted(built)
                if built != files:
                    files, key = built, svc._view_key(rel, built, repo)
            # what is kept is the file-driven part only, and a copy: the quiet item is recomputed on
            # every hit from the cached facts, and a caller that annotates an item in place must not be
            # able to taint what is kept
            _NEEDS_CACHE[rel] = {"at": time.monotonic(), "items": copy.deepcopy(base), "files": files,
                                 "repo": repo, "key": key,
                                 "mode": facts[0] if facts else None, "paused": facts[1] if facts else None,
                                 "beat": facts[2] if facts else None, "outside": _outside_stamp(rel)}
            if len(_NEEDS_CACHE) > _NEEDS_CACHE_MAX:
                _NEEDS_CACHE.pop(min(_NEEDS_CACHE, key=lambda k: _NEEDS_CACHE[k]["at"]))
        except Exception:  # noqa: BLE001 - an unreadable plan is simply not cached
            pass
    return base + ([quiet] if quiet else [])


def needs() -> list[dict]:
    """Every plan's open owner items, oldest first. A plan that cannot be read is skipped, not fatal;
    a plan marked `superseded_by:` is skipped too (its open items were replaced, not forgotten). In the
    served process each plan's items are cached by mtime, like the views: a repeat call answers without
    re-reading the vault, and any watched change rebuilds that plan."""
    items: list[dict] = []
    for p in find_plans(svc.VAULT):
        if p.get("superseded_by"):
            continue
        items += _plan_items(p)
    return sorted(items, key=lambda x: (x["since"], x["plan"], x["node"]))
