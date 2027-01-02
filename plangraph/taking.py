"""Who has which task on a shared plan: take it, hand it back, suggest it.

A task is held by the name in its `taken::` line, with `taken_at::` the UTC minute it was taken; `suggested::`
names a person someone thinks should take it and holds nothing. Every write goes through `service.apply`, so a
shared plan is pulled, edited and pushed, and the "still free" check runs on the freshly pulled text inside the
retry (`service.apply(..., guard=...)`) rather than on a stale local copy.

Taking shows the commands the task will run, each listed once in the order it first appears: every
`run:`/`test:` acceptance check (older prose lines that `parse_accept` lifts to `run:` included) plus the
plan's `test:`, `typecheck:`, `precheck:`, `ci_check:`, `setup:` and `rebuild:`. The command texts themselves
are kept in this machine's local notes, not just a hash, so a later change to them can be shown before and
after: `commands_changed` lists what differs from what was seen, and an edit this machine made itself
through `service.apply` counts as seen. The kept texts hold every command as the plan lists it, repeats
included, so a task taken before the shown list dropped a repeat compares unchanged.

One person holds at most `hold_limit:` open tasks (default 3). Only ready leaves that are not decisions can be
taken or suggested; a decision is answered by either person without taking it. Refusals raise `NotFree` (a
`ValueError`).
"""
from __future__ import annotations

import difflib
import json
from datetime import datetime, timezone
from pathlib import Path

from . import journal, localnotes, model, people, service
from . import overlays as ov
from .analysis import analyse
from .verify import parse_accept

HOLD_LIMIT_DEFAULT = 3
# Plan frontmatter keys whose value reaches a shell when a task is built or checked, in the order listed.
PLAN_COMMANDS = ("test", "typecheck", "precheck", "ci_check", "setup", "rebuild")
# Local-notes key holding the command texts seen when this machine took the task (a JSON list of strings).
NOTES_COMMANDS = "commands"
# Local-notes keys holding where those texts came from: the plan files' hashes and the plan's own journal
# position at that moment, and the split of the command texts (the node's accept commands and the plan's).
NOTES_COMMANDS_AT = "commands_at"
NOTES_COMMANDS_PARTS = "commands_parts"
# The refusal a task waits with when a command it runs changed since it was seen. It names no one: the
# person who changed the plan can be either of the two, and the plan does not record who pulled the text.
COMMANDS_CHANGED_SENTENCE = "The other person changed the commands this task runs. Look at them, then send it again"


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


def _once_each(cmds: list[str]) -> list[str]:
    """Each command once, in the order it first appears: the list `take` shows a person. The kept texts
    and the comparison for "Looks fine" stay as they were, so a repeat in them is not a change."""
    out: list[str] = []
    for c in cmds:
        if c not in out:
            out.append(c)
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


def _plan_state(plan) -> dict[str, str]:
    """The hash (`model.sha`) of every file of `plan`, keyed by plan-relative path: the state a local edit
    chains from when `commands_changed` checks whether today's plan is this machine's own work."""
    return {str(f): model.sha(t) for f, t in (plan.files or {}).items()}


def _seen_mark(rel: str, nid: str) -> tuple[dict[str, str], int]:
    """(the plan state kept beside `nid`'s seen command texts, the journal position then); ({}, 0) when
    this machine kept none."""
    raw = str((localnotes.load(rel)["nodes"].get(str(nid)) or {}).get(NOTES_COMMANDS_AT) or "")
    if not raw:
        return {}, 0
    try:
        value = json.loads(raw)
    except (TypeError, ValueError):
        return {}, 0
    if not isinstance(value, dict):
        return {}, 0
    files = value.get("files") if isinstance(value.get("files"), dict) else {}
    try:
        pos = int(value.get("journal") or 0)
    except (TypeError, ValueError):
        pos = 0
    return {str(k): str(v) for k, v in files.items()}, max(pos, 0)


def _seen_parts(rel: str, nid: str) -> dict:
    """The task id and split command texts at the time they were seen, {} when
    this machine kept none."""
    raw = str((localnotes.load(rel)["nodes"].get(str(nid)) or {}).get(NOTES_COMMANDS_PARTS) or "")
    if not raw:
        return {}
    try:
        value = json.loads(raw)
    except (TypeError, ValueError):
        return {}
    if not isinstance(value, dict) or not isinstance(value.get("accept"), list) \
            or not isinstance(value.get("plan"), dict):
        return {}
    return {"id": str(value.get("id") or nid), "accept": [str(x) for x in value["accept"]],
            "plan": {str(k): str(v) for k, v in value["plan"].items()}}


def _commands_parts(plan, nid: str) -> dict:
    """The split of `commands(plan, nid)`: the node's own accept commands and the plan-wide command values,
    kept so a local edit can be replayed onto what was seen without the old plan text."""
    n = plan.nodes.get(nid)
    acc = [] if n is None else [c.cmd for c in parse_accept(n.fl("accept"))
                                if c.kind in ("run", "test") and c.cmd]
    meta: dict[str, str] = {}
    for key in PLAN_COMMANDS:
        value = str((plan.meta or {}).get(key) or "").strip()
        if value:
            meta[key] = value
    # A local rename moves the notes to the new key. Replay still needs the original id
    # for edits earlier in the journal, even earlier in the same batch.
    return {"id": nid, "accept": acc, "plan": meta}


def _local_only_since(rel: str, start: dict[str, str], end: dict[str, str], pos: int = 0) -> bool:
    """True when `end` follows `start` through this machine's own `service.apply` calls on `rel` alone.

    Each journaled apply of `rel` records, per file it changed, the hash before and after (`files`:
    `[{file, before_hash, after_hash, ...}]`), and a pull from GitHub writes the plan file without a
    journal entry. So if walking the plan's applies from `start` reaches `end`, no remote change came in
    between: the plan on disk is the result of edits made here. A pull in between breaks the chain (the
    next apply's `before_hash` is the pulled text), and a file edit made outside `service.apply` leaves
    `end` unreachable. Only applies from journal position `pos` on count: an older apply says nothing
    about the text on disk since the mark was kept.
    """
    if start == end:
        return True
    state = dict(start)
    entries = journal.read_entries(rel, kinds=["plan.apply"])
    for e in (entries[pos:] if 0 <= pos <= len(entries) else []):
        changes = [c for c in (e.get("files") or []) if isinstance(c, dict) and c.get("file") in state]
        if not changes:
            continue
        if any(state.get(c["file"]) != c.get("before_hash") for c in changes):
            continue                        # this apply started from another text: a pull came in between
        state = {**state, **{c["file"]: str(c.get("after_hash") or "") for c in changes}}
        if state == end:
            return True
    return state == end


class _ReplayUnknown(Exception):
    """An apply in the journal whose effect on the commands this replay cannot tell."""


# Ops that never change a command a task runs: status, description, links, moves, and nodes added,
# split or removed (a removed task is no longer held, so `commands_changed` returns [] before here).
_NO_COMMAND_OPS = ("status", "desc", "link", "unlink", "move", "add", "split", "remove")


def _meta_text(value) -> str:
    """A frontmatter value as the plan reader gives it back: trimmed, with one matching pair of
    surrounding quotes dropped (the reader strips them from a line like `setup: "value"`)."""
    v = str(value if value is not None else "").strip()
    if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
        v = v[1:-1]
    return v


def _targets(plan, raw_node, tracked: str) -> bool:
    """True when `raw_node` (an id or a title, as the op wrote it) names the task tracked as `tracked`."""
    raw = str(raw_node or "").strip()
    if not raw:
        return False
    if raw == tracked:
        return True
    try:
        return _resolve(plan, raw) == tracked
    except KeyError:
        return False


def _command_op(plan, op: dict, state: dict) -> list[tuple]:
    """Apply one plan op to the replay `state` (`acc`, `meta`, `id`) and return the command fields it
    changed as `(kind, key, before, after)` deltas: `accept`/`id` with key None, `meta` with its key.

    Only `set accept` on this task, `meta` on one of `PLAN_COMMANDS` and a `rename` that re-ids this
    task change a command the replay follows. A `rename` of another task, a status, description, link,
    move and another task's accept give [] and leave the commands as they were. Raises `_ReplayUnknown`
    for an op whose effect on the commands this replay cannot tell (a merge).
    """
    kind = op.get("op")
    if kind == "set":
        if str(op.get("field") or "") == "accept" and _targets(plan, op.get("node"), state["id"]):
            before = list(state["acc"])
            val = op.get("value")
            vals = val if isinstance(val, list) else ([] if val is None else [val])
            after = [c.cmd for c in parse_accept([str(v) for v in vals if v is not None])
                     if c.kind in ("run", "test") and c.cmd]
            state["acc"] = after
            return [("accept", None, before, after)] if after != before else []
        return []
    if kind == "meta":
        key = str(op.get("field") or "")
        if key not in PLAN_COMMANDS:
            return []
        before = state["meta"].get(key)
        after = _meta_text(op.get("value")) or None
        if after is None:
            state["meta"].pop(key, None)
        else:
            state["meta"][key] = after
        return [("meta", key, before, after)] if after != before else []
    if kind == "rename":
        if _targets(plan, op.get("node"), state["id"]):
            old = state["id"]
            new = model.slugify(str(op.get("id"))) if op.get("id") else ""
            if new and new != old:
                state["id"] = new
                return [("id", None, old, new)]
        return []
    if kind in _NO_COMMAND_OPS:
        return []
    raise _ReplayUnknown(str(kind))


def _apply_deltas(state: dict, deltas: list[tuple], inverse: bool = False) -> None:
    """Apply `deltas` to the replay `state`, or take them back (`inverse`), newest first."""
    for kind, key, before, after in (reversed(deltas) if inverse else deltas):
        value = before if inverse else after
        if kind == "meta":
            if value is None:
                state["meta"].pop(key, None)
            else:
                state["meta"][key] = value
        elif kind == "accept":
            state["acc"] = list(value or [])
        elif kind == "id":
            state["id"] = value


def _older_revision_untouched(entry: dict | None, plan, state: dict) -> bool:
    """True when revision `entry`, made before the kept mark (so the replay state no longer holds the
    values it replaced), can have changed no command of this task. False when it may have."""
    if not entry:
        return False
    for op in entry.get("ops") or []:
        if not isinstance(op, dict):
            return False
        kind = op.get("op")
        if kind == "meta":
            if str(op.get("field") or "") in PLAN_COMMANDS:
                return False
        elif kind == "set":
            if str(op.get("field") or "") == "accept" and _targets(plan, op.get("node"), state["id"]):
                return False
        elif kind == "rename":
            if str(op.get("id") or "").strip() and _targets(plan, op.get("node"), state["id"]):
                return False
        elif kind in ("undo", "merge"):
            return False
    return True


def _replay_commands(plan, nid: str, parts: dict, entries: list[dict],
                     start: int = 0) -> tuple[list[str], bool]:
    """`(commands, True)` after replaying this machine's own applies in `entries[start:]` onto the
    seen texts in `parts`, or `([], False)` when one of them is an apply this replay cannot follow (a
    merge, or an undo of a command edit made before the kept mark).

    Only the fields that feed `commands(plan, nid)` change the answer: a `set accept` on this task
    replaces its accept commands, a `meta` on one of `PLAN_COMMANDS` replaces that plan-wide command,
    and a `rename` that re-ids this task moves the id its later ops name it by. A `rename` of another
    task and every other apply the journal holds (status, card, taken, notes, another task's accept)
    leaves the commands as they were. An `undo` takes back only what the undone revision did to those
    fields, which is nothing for a status change, and an undo of this machine's own command edit thus
    counts as an edit made here too.
    """
    state = {"acc": list(parts["accept"]), "meta": dict(parts["plan"]), "id": parts.get("id", nid)}
    by_rev = {str(e.get("rev")): e for e in entries if e.get("rev")}
    deltas_by_rev: dict[str, list[tuple]] = {}
    try:
        for e in (entries[start:] if 0 <= start <= len(entries) else []):
            deltas: list[tuple] = []
            for op in e.get("ops") or []:
                if not isinstance(op, dict):
                    raise _ReplayUnknown("op")
                if op.get("op") == "undo":
                    rev = str(op.get("rev") or "")
                    undone = deltas_by_rev.get(rev)
                    if undone is None:
                        if not _older_revision_untouched(by_rev.get(rev), plan, state):
                            raise _ReplayUnknown("undo")
                        undone = []
                    _apply_deltas(state, undone, inverse=True)
                    deltas += [(k, key, after, before) for k, key, before, after in reversed(undone)]
                else:
                    deltas += _command_op(plan, op, state)
            if e.get("rev"):
                deltas_by_rev[str(e["rev"])] = deltas
    except _ReplayUnknown:
        return [], False
    return state["acc"] + [state["meta"][k] for k in PLAN_COMMANDS if state["meta"].get(k)], True


def _command_diff(seen: list[str], now: list[str]) -> list[dict]:
    """The commands that differ between `seen` and `now` as `{before, after}` pairs, in the order `now`
    has them. A command added has `before` "", a removed one has `after` ""; a changed one is paired in
    place. Two equal lists give []."""
    out: list[dict] = []
    sm = difflib.SequenceMatcher(a=seen, b=now, autojunk=False)
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == "equal":
            continue
        olds, news = seen[i1:i2], now[j1:j2]
        if tag == "replace":
            for k in range(max(len(olds), len(news))):
                out.append({"before": olds[k] if k < len(olds) else "",
                            "after": news[k] if k < len(news) else ""})
        elif tag == "delete":
            out += [{"before": c, "after": ""} for c in olds]
        else:
            out += [{"before": "", "after": c} for c in news]
    return out


def _command_sources(rel: str, plan, nid: str) -> list[str]:
    """Local renames move the notes. A pulled rename leaves them under a missing id."""
    notes = localnotes.load(rel)["nodes"]
    if notes.get(nid, {}).get(NOTES_COMMANDS):
        return [nid]
    return [old for old, fields in notes.items() if old not in plan.nodes and fields.get(NOTES_COMMANDS)]


def commands_changed(plan, nid: str) -> list[dict]:
    """The commands task `nid` runs that differ from the ones this machine saw when it took the task, as
    `{before, after}` pairs ([] when nothing changed, when the task is not one this person holds, or when
    this machine has kept no command texts for it to compare against).

    A change made through `service.apply` on this machine is the person's own edit, so it counts as seen:
    when the plan on disk is only this machine's applies since the kept state, the kept texts move up to
    what the plan says now and nothing waits. A change that arrived by a pull, or a file edited outside
    `service.apply`, is someone else's: it is returned until `seen(rel, nid)` clears it. Plan-wide
    commands (`test:`, `setup:`, `rebuild:`, ...) are part of every task's commands, so changing one makes
    every task this person holds wait, not only the task whose own lines changed."""
    if isinstance(plan, (str, Path)):
        rel = service._require_plan(str(plan))
        plan = model.load_plan(service.VAULT, rel)
    else:
        rel = str(plan.path)
    nid = _resolve(plan, nid)
    n = plan.nodes[nid]
    me = people.me()
    if not me or not _open_leaf(plan, n) or not people.same(holder(n), me):
        return []
    sources = _command_sources(rel, plan, nid)
    if not sources:  # taken on another machine, with no local command history
        return []
    cur = commands(plan, nid)
    if len(sources) > 1:
        # Several ids disappeared. Show every current command rather than trust a guess.
        return _command_diff([], cur)
    source = sources[0]
    seen = seen_commands(rel, source)
    state, pos = _seen_mark(rel, source)
    parts = _seen_parts(rel, source)
    if parts:
        # Replay this machine's own applies since the kept mark onto the seen texts BEFORE comparing
        # with the plan: what my applies say the commands should be is the baseline, so a pulled text
        # that differs from it is the other person's change even when it happens to equal what I saw
        # when I took the task (they put back the line I replaced).
        entries = journal.read_entries(rel, kinds=["plan.apply"])
        expected, known = _replay_commands(plan, nid, parts, entries, pos)
        if known:
            if expected == cur:
                if cur != seen:
                    _remember(rel, nid, cur, plan)
                return []
            return _command_diff(expected, cur)
    now = _plan_state(plan)
    if state and _local_only_since(rel, state, now, pos):
        if cur != seen:
            _remember(rel, nid, cur, plan)
        return []
    if cur == seen:
        return []
    return _command_diff(seen, cur)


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


def _check_ready(plan, nid: str, n, me: str) -> None:
    """Refuse unless task `nid` is ready on `plan`: a task still waiting on another gets the same sentence
    `take` gives, naming the task it waits on and who holds it. Raises NotFree."""
    an = analyse(plan)
    if nid in an.ready:
        return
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
    _check_ready(plan, nid, n, me)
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

def _remember(rel: str, nid: str, cmds: list[str], plan) -> None:
    """Keep `cmds` as the command texts seen for `nid`, with where the plan was when they were seen: its
    files' hashes, the plan's journal position and the split of the texts."""
    mark = {"files": _plan_state(plan),
            "journal": len(journal.read_entries(rel, kinds=["plan.apply"]))}
    localnotes.set_node(rel, nid, NOTES_COMMANDS, json.dumps(list(cmds), ensure_ascii=False))
    localnotes.set_node(rel, nid, NOTES_COMMANDS_AT, json.dumps(mark, ensure_ascii=False))
    localnotes.set_node(rel, nid, NOTES_COMMANDS_PARTS,
                        json.dumps(_commands_parts(plan, nid), ensure_ascii=False))


def take(rel: str, nid: str) -> dict:
    """Take task `nid` as `people.me()`: write `taken::` and `taken_at::`, clear `suggested::`, and return
    `{node, title, taken, taken_at, commands}`, each command listed once in the order it first appears.
    Each new hold replaces the commands in local notes with the commands the task runs, repeats included,
    as before, so a task taken earlier compares unchanged for "Looks fine". The "still free" check, the hold
    limit and readiness run on the freshly pulled plan inside `service.apply`'s retry; a refusal raises
    `NotFree` and changes nothing. Taking a task this person already holds keeps its `taken_at::` and the
    kept command texts, so a command changed between two takes still has the earlier text to compare with."""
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
    if not already_mine or not _command_sources(rel, after, nid):
        _remember(rel, nid, cmds, after)
    final = after.nodes[nid]
    return {"node": nid, "title": final.title, "taken": me,
            "taken_at": str(final.f("taken_at") or ""), "commands": _once_each(cmds)}


def seen(rel: str, nid: str) -> dict:
    """Mark the commands task `nid` runs as seen on this machine, clearing the wait for a changed command:
    returns `{node, title, commands, changed: []}`. Only the person holding the task can do this. The texts
    the plan has now and the plan state they were seen at go into this machine's local notes; nothing is
    written to the plan and GitHub is not asked, so a local copy that is behind marks only what it shows."""
    me = _require_me()
    rel = service._require_plan(rel)
    plan = model.load_plan(service.VAULT, rel)
    nid = _resolve(plan, nid)
    n = plan.nodes[nid]
    h = holder(n)
    if h and not people.same(h, me):
        raise NotFree(_held_message(n))
    if not h:
        raise NotFree(f"You don't have '{n.title}', so there is nothing to look at.")
    cmds = commands(plan, nid)
    _remember(rel, nid, cmds, plan)
    return {"node": nid, "title": n.title, "commands": cmds, "changed": []}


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
    localnotes.set_node(rel, nid, NOTES_COMMANDS_AT, "")
    localnotes.set_node(rel, nid, NOTES_COMMANDS_PARTS, "")
    return {"node": nid, "title": title, "taken": "", "taken_at": ""}


def suggest(rel: str, nid: str, person: str) -> dict:
    """Suggest `person` for task `nid`: write `suggested:: <person>`. It holds nothing and is cleared when
    anyone takes the task. A task that can't be taken (held, finished, or still waiting on another) is
    refused and nothing is written."""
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
        _check_ready(p, nid, n, me or "")

    who = me or "someone"
    ops = [{"op": "set", "node": nid, "field": "suggested", "value": person,
            "reason": f"{who} suggests {person} for {title}"}]
    service.apply(rel, ops, actor=me or "cli", guard=guard)
    return {"node": nid, "title": title, "suggested": person}
