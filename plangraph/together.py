"""The board's data for a shared plan: who holds what, what is free, what waits, and outside work.

`board(path)` answers `GET /api/together`:

    {shared: true, me, people: [{name, tasks: [{id, title, since, stage, quiet_days?}]}],
     free: [{id, title, stage, suggested}], waiting: [{id, title, on}], outside: [...],
     reached_at, offline_since, kept}

For any plan that is not shared the answer is just `{"shared": false}` and nothing else runs: no view, no
git, no `gh` and no `people.me()`.

`me` is `people.me()`. `people` groups every open task someone holds by the name in its `taken::` line,
this person first (with an empty `tasks` list when they hold nothing), then the others in plan order; names
compare without case, so `Bo` and `bo` are one person. A task's `since` is its `taken_at::` stamp as the plan
holds it (a UTC ISO minute) or null, and `stage` is the task's own `status::` (next, active, review, ...).
`free` is every ready open leaf nobody holds that `take` would accept (a ready decision cannot be taken, so
it is left out), with `suggested` naming the person suggested for it or "". `waiting` is every open leaf
nobody holds that cannot be taken yet because it waits on other tasks: `on` lists those task ids, the same
ids the plan view gives as `waiting_on`. Finished tasks are in none of the lists.

A held task with no push and no status change for three days carries `quiet_days`: the whole number of days
since the last activity. The last activity is the latest of when it was taken, the last plan apply journaled
on this machine that changed its status, the tip commit of a branch that is the task's (recorded by
`dispatch.branch_of`, named `<type>/<task id>` with any `-2`, `-3` suffix, or a node's `branch::`), local or
as last fetched from the origin, and the newest commit on the shared clone's `plan` branch that changed the
task's own (or inherited) `status::` line, so a status change the other person pushed counts too. A commit
whose diff touches no `status::` line is skipped without parsing the plan. `quiet_days` is only shown:
nothing here hands a task back or changes it.

`outside` is `outside.scan(rel)` when it answers quickly, else null. The scan runs in a worker thread with a
short deadline (`SCAN_TIMEOUT`), so a failing or slow `gh` or fetch does not hold up the rest of the board.
Branch times for `quiet_days` are read only after the scan has had its chance to fetch the code repo, so a
push this machine has not fetched yet still counts; a scan that fails or runs past the deadline leaves the
board with the refs already on disk. A look while a scan is still running answers None at once without
waiting for it (or uses its result if it just finished); `outside` keeps its own five-minute cache, so a
later look shows the list without asking GitHub again.

`reached_at` is when the remote was last reached (the last good copy), `offline_since` when it first could
not be reached since, both epoch seconds or null, and `kept` is the name of the file a hand edit was saved
to when the other person had changed the plan, else null. All three come from `shared.entry`.
"""
from __future__ import annotations

import re
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

from . import dispatch, journal, model, outside, people, shared
from . import service as svc

# Days a held task may have no push or status change before it is shown as quiet.
QUIET_DAYS = 3.0
# Seconds the board waits for outside.scan before answering without it.
SCAN_TIMEOUT = 2.0

# One outside.scan in flight per plan: rel -> (thread, box the thread fills with {"items"} or {"error"})
_SCANS: dict[str, tuple[threading.Thread, dict]] = {}
_SCAN_LOCK = threading.Lock()

# A changed `status::` line in a `git log -p` diff (not a file header line).
_STATUS_LINE = re.compile(r"^[+-](?!\+\+|--)\s*status\s*::")


def _now() -> float:
    """The clock, as epoch seconds (a test sets it to a fixed time)."""
    return time.time()


def _stamp_epoch(raw) -> float | None:
    """`2026-12-22T14:05Z` (or any ISO time) as epoch seconds, None when empty or unreadable."""
    s = str(raw or "").strip()
    if not s:
        return None
    iso = s[:-1] + "+00:00" if s.endswith(("Z", "z")) else s
    try:
        dt = datetime.fromisoformat(iso)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.timestamp()


# ---- quiet held tasks ---------------------------------------------------------------------------------

def _branches(repo: str) -> list[tuple[str, float]]:
    """(branch name, tip commit time) for the repo's local and fetched remote branches; [] when unreadable."""
    if not repo:
        return []
    r = outside._git(repo, "for-each-ref", "--format=%(refname)%00%(committerdate:unix)",
                     "refs/heads", "refs/remotes/origin", timeout=20)
    if r.returncode != 0:
        return []
    out: list[tuple[str, float]] = []
    for line in (r.stdout or "").splitlines():
        parts = line.split("\0")
        if len(parts) != 2:
            continue
        ref, ts = parts[0].strip(), parts[1].strip()
        if ref.startswith("refs/remotes/origin/"):
            name = ref[len("refs/remotes/origin/"):]
        elif ref.startswith("refs/heads/"):
            name = ref[len("refs/heads/"):]
        else:
            continue
        if not name or name in ("HEAD", "origin"):
            continue
        try:
            out.append((name, float(ts)))
        except ValueError:
            continue
    return out


def _task_branches(plan, rel: str, node) -> set[str]:
    """Branch names task `node` can have on either machine: its recorded dispatch branch, the derived
    `<type>/<task id>` name (with any numeric suffix matched by `outside._made_by_task`) and its `branch::`."""
    names: set[str] = set()
    try:
        rec = dispatch.branch_of(rel, node.id)
    except Exception:  # noqa: BLE001 - an unreadable journal entry must not hide the board
        rec = None
    if rec:
        names.add(rec)
    names.add(f"{dispatch.branch_type(node)}/{dispatch._branch_id(node.id)}")
    own = str(node.f("branch") or "").strip()
    if own:
        names.add(own)
    return names


def _pushed_at(branches: list[tuple[str, float]], plan, rel: str, node) -> float | None:
    """When a branch of task `node` was last pushed (its tip commit time), or None when it has none."""
    if not branches:
        return None
    names = _task_branches(plan, rel, node)
    times = [ts for branch, ts in branches if outside._made_by_task(branch, names)]
    return max(times) if times else None


def _plan_status_at(text: str, rel: str, nid: str) -> str | None:
    """The status of task `nid` in plan text: its own `status::`, else the nearest ancestor's; None when the
    text has no such task or cannot be read."""
    try:
        plan = model.load_plan(svc.VAULT, rel, reader=lambda rp: text if rp == rel else None)
    except Exception:  # noqa: BLE001 - an unreadable revision says nothing about the task
        return None
    if nid not in plan.nodes:
        return None
    own = str(plan.nodes[nid].f("status") or "")
    if own:
        return own
    for a in plan.ancestors(nid):
        an = plan.nodes[a]
        if an.f("status"):
            return str(an.f("status"))
    return ""


def _branch_status_times(entry, rel: str, nids: set[str], since: float) -> dict[str, float]:
    """{task id: commit time} for the task ids in `nids` whose status the shared plan branch changed in a
    commit newer than `since`. Reads the shared clone's history, so a status change the other person pushed
    counts as one here too; commits that changed no `status::` line are skipped without parsing the plan."""
    out: dict[str, float] = {}
    clone = Path(entry.clone) if entry is not None and entry.clone else None
    if not nids or clone is None or not clone.is_dir():
        return out
    try:
        log = outside._git(str(clone), "log", "--format=%x01%H %ct", "-p", "-U0",
                           f"--since=@{int(since)}", "HEAD", "--", shared.FILE, timeout=30)
    except Exception:  # noqa: BLE001 - a git call that fails leaves no commit times to report
        return out
    if log.returncode != 0:
        return out
    pending = set(nids)
    for chunk in (log.stdout or "").split("\x01"):
        if not chunk.strip():
            continue
        if not pending:
            break
        head, _, diff = chunk.partition("\n")
        bits = head.split()
        if len(bits) < 2:
            continue
        sha, stamp = bits[0], bits[1]
        try:
            ts = float(stamp)
        except ValueError:
            continue
        if not any(_STATUS_LINE.match(line) for line in diff.splitlines()):
            continue
        cur = outside._git(str(clone), "show", f"{sha}:{shared.FILE}", timeout=20)
        if cur.returncode != 0:
            continue
        par = outside._git(str(clone), "show", f"{sha}^:{shared.FILE}", timeout=20)
        before_text = par.stdout if par.returncode == 0 else ""
        after_text = cur.stdout
        for nid in list(pending):
            was, now = _plan_status_at(before_text, rel, nid), _plan_status_at(after_text, rel, nid)
            if now is not None and was is not None and was != now:
                out[nid] = ts
                pending.discard(nid)
    return out


def _status_changed_at(entries: list[dict], nid: str) -> float | None:
    """When a `plan.apply` entry last changed task `nid`'s status on this machine, or None."""
    last: float | None = None
    for e in entries:
        if not isinstance(e, dict):
            continue
        try:
            ts = float(e.get("ts") or 0)
        except (TypeError, ValueError):
            continue
        hit = any(isinstance(st, dict) and st.get("node") == nid and st.get("from") != st.get("to")
                  for st in (e.get("statuses") or []))
        if not hit:
            hit = any(isinstance(op, dict) and op.get("op") == "status" and op.get("node") == nid
                      for op in (e.get("ops") or []))
        if hit and (last is None or ts > last):
            last = ts
    return last


def _last_activity(taken_at, node, plan, rel: str, entries: list[dict],
                   branches: list[tuple[str, float]]) -> float | None:
    """When a held task last had activity this machine can date: taken, a status change journaled here, or
    a push of one of its branches. None when `taken_at::` cannot be read."""
    start = _stamp_epoch(taken_at)
    if start is None or node is None:
        return None
    last = start
    changed = _status_changed_at(entries, node.id)
    if changed is not None and changed > last:
        last = changed
    pushed = _pushed_at(branches, plan, rel, node)
    if pushed is not None and pushed > last:
        last = pushed
    return last


def _quiet_days(last: float, now: float) -> int | None:
    """Whole days since `last`, when that is at least `QUIET_DAYS`; else None."""
    days = (now - last) / 86400.0
    if days < QUIET_DAYS:
        return None
    return int(days)


# ---- outside work -------------------------------------------------------------------------------------

def _outside(rel: str) -> list[dict] | None:
    """`outside.scan(rel)` without ever holding the board: None when it fails or runs past `SCAN_TIMEOUT`.

    One scan per plan is in flight at a time. Only the look that started the thread waits for it (up to
    `SCAN_TIMEOUT`); a look while it is still running returns None at once without waiting, and once it has
    finished the next look reads `outside`'s own cache.
    """
    started = False
    with _SCAN_LOCK:
        slot = _SCANS.get(rel)
        if slot is None or not slot[0].is_alive():
            box: dict = {}

            def work(box: dict = box) -> None:
                try:
                    box["items"] = outside.scan(rel)
                except Exception:  # noqa: BLE001 - outside work is extra: the board answers without it
                    box["error"] = True

            thread = threading.Thread(target=work, daemon=True, name="together-outside")
            thread.start()
            slot = (thread, box)
            _SCANS[rel] = slot
            started = True
    thread, box = slot
    if thread.is_alive():
        if not started:
            return None
        thread.join(SCAN_TIMEOUT)
        if thread.is_alive():
            return None
    items = box.get("items")
    return items if isinstance(items, list) else None


# ---- the board ----------------------------------------------------------------------------------------

def board(path: str) -> dict:
    """The shared plan's board (see the module docstring); `{"shared": False}` for any other plan."""
    rel = svc._require_plan(path)
    entry = shared.entry(rel)
    if entry is None:
        return {"shared": False}

    me = people.me()
    v = svc.view(rel, overlays=False, shared=True)
    plan = svc.load_plan(svc.VAULT, rel)
    leaves = [n for n in v["nodes"]
              if not n.get("children") and n["id"] != v["root"] and n.get("eff") not in ("done", "dropped")]

    try:
        entries = journal.read_entries(rel, kinds=["plan.apply"])
    except Exception:  # noqa: BLE001 - an unreadable journal leaves no status-change times
        entries = []
    # The scan fetches the code repo, so branch times are read after it has had its chance to run;
    # a failing or slow scan leaves the refs already on disk. Decided last, so its time may pass.
    outside_items = _outside(rel)
    try:
        branches = _branches(outside._repo_path(plan, entry))
    except Exception:  # noqa: BLE001 - a repo that cannot be read leaves no push times
        branches = []
    now = _now()

    groups: list[tuple[str, list[dict]]] = []

    def group_for(name: str) -> list[dict]:
        for gname, tasks in groups:
            if people.same(gname, name):
                return tasks
        groups.append((name, []))
        return groups[-1][1]

    if me:
        group_for(me)             # this person first, with an empty list when they hold nothing

    free: list[dict] = []
    waiting: list[dict] = []
    held: list[tuple[dict, str]] = []          # (task entry, node id) for the held tasks still to date
    for n in leaves:
        holder = str(n.get("taken") or "").strip()
        stage = str(n.get("status") or n.get("eff") or "")
        if holder:
            task: dict = {"id": n["id"], "title": n["title"],
                          "since": str(n.get("taken_at") or "").strip() or None, "stage": stage}
            group_for(holder).append(task)
            held.append((task, n["id"]))
            continue
        if n.get("kind") == "decision":
            continue                  # a decision is answered by either person without taking it
        if n.get("ready"):
            free.append({"id": n["id"], "title": n["title"], "stage": stage,
                         "suggested": str(n.get("suggested") or "").strip()})
        elif n.get("waiting_on"):
            waiting.append({"id": n["id"], "title": n["title"], "on": list(n.get("waiting_on") or [])})

    # quiet_days: only held tasks already quiet by this machine's own records are checked against the
    # shared plan branch's history, so a status change the other person pushed resets the clock too.
    dated: list[tuple[dict, float]] = []
    for task, nid in held:
        last = _last_activity(task["since"], plan.nodes.get(nid), plan, rel, entries, branches)
        if last is None:
            continue
        quiet = _quiet_days(last, now)
        if quiet is not None:
            dated.append((task, last))
            task["quiet_days"] = quiet
    if dated:
        times = _branch_status_times(entry, rel, {t["id"] for t, _ in dated}, min(last for _, last in dated))
        for task, last in dated:
            changed = times.get(task["id"])
            if changed is not None and changed > last:
                last = changed
                quiet = _quiet_days(last, now)
                if quiet is None:
                    task.pop("quiet_days", None)
                else:
                    task["quiet_days"] = quiet

    return {
        "shared": True,
        "me": me,
        "people": [{"name": name, "tasks": tasks} for name, tasks in groups],
        "free": free,
        "waiting": waiting,
        "outside": outside_items,
        "reached_at": entry.reached_at,
        "offline_since": entry.offline_since,
        "kept": entry.kept or None,
    }
