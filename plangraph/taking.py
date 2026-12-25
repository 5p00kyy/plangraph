"""Who has which task on a shared plan: take it, hand it back, suggest it.

A task is held by the name in its `taken::` line, with `taken_at::` the UTC minute it was taken; `suggested::`
names a person someone thinks should take it and holds nothing. Every write goes through `service.apply`, so a
shared plan is pulled, edited and pushed, and the "still free" check runs on the freshly pulled text inside the
retry (`service.apply(..., guard=...)`) rather than on a stale local copy.

Taking shows the commands the task will run: every `run:`/`test:` acceptance check (older prose lines that
`parse_accept` lifts to `run:` included) plus the plan's `test:`, `typecheck:`, `precheck:`, `ci_check:`,
`setup:` and `rebuild:`. The command texts themselves are kept in this machine's local notes, not just a hash,
so a later change to them can be shown before and after.

One person holds at most `hold_limit:` open tasks (default 3). Only ready leaves that are not decisions can be
taken; a decision is answered by either person without taking it. Refusals raise `NotFree` (a `ValueError`).
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

from . import localnotes, model, people, service
from . import overlays as ov
from .analysis import analyse
from .verify import parse_accept

HOLD_LIMIT_DEFAULT = 3
# Plan frontmatter keys whose value reaches a shell when a task is built or checked, in the order listed.
PLAN_COMMANDS = ("test", "typecheck", "precheck", "ci_check", "setup", "rebuild")
# Local-notes key holding the command texts seen when this machine took the task (a JSON list of strings).
NOTES_COMMANDS = "commands"


class NotFree(ValueError):
    """The task can't be taken (or handed back) as asked; the message is a sentence a person can read."""


# ---- reading ------------------------------------------------------------------------------------------

def holder(node) -> str:
    """The name in the node's `taken::` line, or ''."""
    if node is None:
        return ""
    return str(node.f("taken") or "").strip()


def _finished_status(plan, node) -> str:
    """`done` or `dropped` when the node is finished (its own status, or a finished ancestor's when the node
    states none, the way `analysis.analyse` reads it), else ''."""
    if node.f("status"):
        return node.status if (node.status in ov.LANDED and not node.children) else ""
    for a in plan.ancestors(node.id):
        an = plan.nodes[a]
        if an.f("status"):
            return an.status if an.status in ov.LANDED else ""
    return ""


def _open_leaf(plan, node) -> bool:
    """A leaf (not the root) whose status is not finished."""
    return not node.children and node.id != plan.root and not _finished_status(plan, node)


def held_by(plan, person) -> list[str]:
    """Open leaves of `plan` that `person` holds, in plan order. Names compare without case."""
    if not person:
        return []
    return [n.id for n in plan.walk() if _open_leaf(plan, n) and people.same(holder(n), person)]


def hold_limit(plan) -> int:
    """How many open tasks one person may hold: `hold_limit:` in the plan frontmatter, else 3."""
    raw = str((plan.meta or {}).get("hold_limit") or "").strip()
    try:
        n = int(raw)
    except ValueError:
        return HOLD_LIMIT_DEFAULT
    return n if n > 0 else HOLD_LIMIT_DEFAULT


def commands(plan, nid: str) -> list[str]:
    """Everything from the plan that reaches a shell for task `nid`: its `run:` and `test:` acceptance checks
    (including older prose lines `parse_accept` lifts to `run:`), then the plan's `test:`, `typecheck:`,
    `precheck:`, `ci_check:`, `setup:` and `rebuild:` commands, in that order."""
    if nid not in plan.nodes:
        r = model.resolve_need(plan, str(nid))
        if r is None:
            raise KeyError(nid)
        nid = r
    n = plan.nodes[nid]
    out: list[str] = []
    for c in parse_accept(n.fl("accept")):
        if c.kind in ("run", "test") and c.cmd:
            out.append(c.cmd)
    for key in PLAN_COMMANDS:
        value = str((plan.meta or {}).get(key) or "").strip()
        if value:
            out.append(value)
    return out


def _kept_raw(rel: str, nid: str) -> str:
    """The raw local-notes value for `nid`'s kept command texts ('' when this machine has kept none)."""
    return str((localnotes.load(rel)["nodes"].get(str(nid)) or {}).get(NOTES_COMMANDS) or "")


def seen_commands(rel: str, nid: str) -> list[str]:
    """The command texts kept in the local notes when this machine took `nid` ([] when none were kept)."""
    raw = _kept_raw(rel, nid)
    if not raw:
        return []
    try:
        value = json.loads(raw)
    except (TypeError, ValueError):
        return []
    return [str(x) for x in value] if isinstance(value, list) else []


# ---- shared refusals ----------------------------------------------------------------------------------

def _stamp() -> str:
    """Now, as a UTC ISO minute (`2026-12-22T14:05Z`)."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%MZ")


def _when(stamp: str) -> str:
    """`2026-12-22T14:05Z` -> `Wednesday 00:05` in this machine's local time (the file keeps UTC); the text
    itself when unreadable."""
    s = str(stamp or "").strip()
    if not s:
        return ""
    iso = s[:-1] + "+00:00" if s.endswith(("Z", "z")) else s
    try:
        dt = datetime.fromisoformat(iso)
    except ValueError:
        return s
    if dt.tzinfo is not None:
        dt = dt.astimezone()             # local time, the clock the person reads
    return dt.strftime("%A %H:%M")


def _held_message(node) -> str:
    name = holder(node)
    when = _when(node.f("taken_at"))
    if name and when:
        return f"{name} has had this since {when}"
    return f"{name} has this task" if name else "Nobody has this task"


def _require_me() -> str:
    me = people.me()
    if not me or not people.valid(me):
        raise ValueError("plangraph doesn't know who you are: set Your GitHub name in Settings, or sign in with gh.")
    return me


def _resolve(plan, nid: str) -> str:
    if nid in plan.nodes:
        return nid
    r = model.resolve_need(plan, str(nid))
    if r is None:
        raise KeyError(nid)
    return r


def _check_free(plan, nid: str, me: str) -> None:
    """Refuse unless `nid` can be taken by `me` on this freshly pulled plan. Raises NotFree."""
    n = plan.nodes.get(nid)
    if n is None:
        raise NotFree(f"'{nid}' is no longer in the plan.")
    h = holder(n)
    if h and not people.same(h, me):
        raise NotFree(_held_message(n))
    if n.kind == "decision":
        raise NotFree(f"'{n.title}' is a decision: either person can answer it without taking it.")
    if n.children:
        raise NotFree(f"'{n.title}' is a group, not a task; take one of its tasks.")
    finished = _finished_status(plan, n)
    if finished:
        raise NotFree(f"'{n.title}' is already {finished}.")
    an = analyse(plan)
    if nid not in an.ready:
        blocked = an.blocked_by.get(nid) or []
        for d in blocked:
            dn = plan.nodes.get(d)
            if dn is None:
                continue
            dh = holder(dn)
            if dh and not people.same(dh, me):
                raise NotFree(f"This waits on {dn.title}, which {dh} has")
            if dh and people.same(dh, me):
                raise NotFree(f"This waits on {dn.title}, which you have")
        if blocked:
            names = ", ".join(plan.nodes[d].title for d in blocked if d in plan.nodes)
            raise NotFree(f"'{n.title}' waits on {names} first.")
        raise NotFree(f"'{n.title}' is not ready to be taken ({n.status}).")
    if h:                                   # already mine: a retry or a repeated take is allowed
        return
    limit = hold_limit(plan)
    if len(held_by(plan, me)) >= limit:
        raise NotFree(f"You already have {limit} task{'s' if limit != 1 else ''}: "
                      "finish or hand one back first")


def _local_builder_on(plan, node) -> bool:
    """True when a builder of this machine is on the task: an open ticket on this machine's board for the
    node's `card::`, a process still working in the node's `worktree::`, or an in-flight subagent run in the
    node's `agent::`."""
    card = str(node.f("card") or "").strip()
    if card:
        k = ov.kanban_lookup([card]).get(card)
        if k and ov.card_open(node.status, k):
            return True
    run = str(node.f("agent") or "").strip()
    if run:
        try:
            if ov.agent_run(run).get("status") == "active":
                return True
        except Exception:  # noqa: BLE001 - a state.db read that fails must not hide the hand-back
            pass
    wt = str(node.f("worktree") or "").strip()
    if wt and Path(wt).is_dir():
        try:
            from . import factory   # lazily: factory imports this module's neighbours
            if factory.procs_in(wt):
                return True
        except Exception:  # noqa: BLE001 - a /proc check that fails must not hide the hand-back
            pass
    return False


# ---- writing ------------------------------------------------------------------------------------------

def _remember(rel: str, nid: str, cmds: list[str]) -> None:
    localnotes.set_node(rel, nid, NOTES_COMMANDS, json.dumps(list(cmds), ensure_ascii=False))


def take(rel: str, nid: str) -> dict:
    """Take task `nid` as `people.me()`: write `taken::` and `taken_at::`, clear `suggested::`, and return
    `{node, title, taken, taken_at, commands}`. Each new hold replaces the commands in local notes with
    the commands shown to the holder. The "still free" check, the hold limit and
    readiness run on the freshly pulled plan inside `service.apply`'s retry; a refusal raises `NotFree` and
    changes nothing. Taking a task this person already holds keeps its `taken_at::` and the kept command texts,
    so a command changed between two takes still has the earlier text to compare with."""
    me = _require_me()
    rel = service._require_plan(rel)
    plan = model.load_plan(service.VAULT, rel)
    nid = _resolve(plan, nid)
    n = plan.nodes[nid]
    stamp = _stamp()
    reason = f"{me} takes {n.title}"
    ops: list[dict] = [
        {"op": "set", "node": nid, "field": "taken", "value": me, "reason": reason},
        {"op": "set", "node": nid, "field": "taken_at", "value": stamp, "reason": reason},
        {"op": "set", "node": nid, "field": "suggested", "value": "", "reason": reason},
    ]

    already_mine = False

    def guard(p) -> None:
        nonlocal already_mine
        _check_free(p, nid, me)
        n_now = p.nodes[nid]
        h = holder(n_now)
        already_mine = bool(h) and people.same(h, me)
        keep = stamp
        if already_mine:
            prev = str(n_now.f("taken_at") or "").strip()
            if prev:
                keep = prev
        for op in ops:
            if op.get("field") == "taken_at":
                op["value"] = keep

    service.apply(rel, ops, actor=me, guard=guard)
    after = model.load_plan(service.VAULT, rel)
    cmds = commands(after, nid)
    if not already_mine or not _kept_raw(rel, nid):
        _remember(rel, nid, cmds)
    final = after.nodes[nid]
    return {"node": nid, "title": final.title, "taken": me,
            "taken_at": str(final.f("taken_at") or ""), "commands": cmds}


def hand_back(rel: str, nid: str) -> dict:
    """Hand task `nid` back: clear `taken::` and `taken_at::`. Refused while someone else holds it, while it is
    finished, or while a builder of this machine is on it (an open ticket here, a process in its worktree, or
    an in-flight subagent run)."""
    me = _require_me()
    rel = service._require_plan(rel)
    plan = model.load_plan(service.VAULT, rel)
    nid = _resolve(plan, nid)
    title = plan.nodes[nid].title
    reason = f"{me} hands back {title}"

    def guard(p) -> None:
        n = p.nodes.get(nid)
        if n is None:
            raise NotFree(f"'{nid}' is no longer in the plan.")
        h = holder(n)
        if h and not people.same(h, me):
            raise NotFree(_held_message(n))
        if not h:
            raise NotFree(f"You don't have '{n.title}', so there is nothing to hand back.")
        finished = _finished_status(p, n)
        if finished:
            raise NotFree(f"'{n.title}' is already {finished}.")
        if _local_builder_on(p, n):
            raise NotFree(f"A builder on this machine is on '{n.title}', so it can't be handed back.")

    reason = f"{me} hands back {title}"
    ops: list[dict] = [
        {"op": "set", "node": nid, "field": "taken", "value": "", "reason": reason},
        {"op": "set", "node": nid, "field": "taken_at", "value": "", "reason": reason},
    ]
    service.apply(rel, ops, actor=me, guard=guard)
    localnotes.set_node(rel, nid, NOTES_COMMANDS, "")
    return {"node": nid, "title": title, "taken": "", "taken_at": ""}


def suggest(rel: str, nid: str, person: str) -> dict:
    """Suggest `person` for task `nid`: write `suggested:: <person>`. It holds nothing and is cleared when
    anyone takes the task."""
    person = str(person or "").strip()
    if not people.valid(person):
        raise ValueError(f"'{person}' is not a GitHub name.")
    me = people.me()
    rel = service._require_plan(rel)
    plan = model.load_plan(service.VAULT, rel)
    nid = _resolve(plan, nid)
    title = plan.nodes[nid].title

    def guard(p) -> None:
        n = p.nodes.get(nid)
        if n is None:
            raise NotFree(f"'{nid}' is no longer in the plan.")
        h = holder(n)
        if h:
            raise NotFree(_held_message(n))
        if n.kind == "decision":
            raise NotFree(f"'{n.title}' is a decision: either person can answer it without taking it.")
        if n.children:
            raise NotFree(f"'{n.title}' is a group, not a task; suggest one of its tasks.")
        finished = _finished_status(p, n)
        if finished:
            raise NotFree(f"'{n.title}' is already {finished}.")

    who = me or "someone"
    ops = [{"op": "set", "node": nid, "field": "suggested", "value": person,
            "reason": f"{who} suggests {person} for {title}"}]
    service.apply(rel, ops, actor=me or "cli", guard=guard)
    return {"node": nid, "title": title, "suggested": person}
