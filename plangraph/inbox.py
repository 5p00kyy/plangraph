"""Per-plan inbox: ideas and requests waiting for the owner, kept beside the journal, never in the plan file.

One JSON file per plan, `<journal dir>/<plan slug>.inbox.json` (same slug as the journal's `.jsonl`, same
$PLANGRAPH_JOURNAL_DIR). Writes are serialised by a lock file next to it and replace the file atomically.

An item is {id, text, note, source, actor, created, status, updated, ...}. `status` is one of:
- `open`       waiting for the owner
- `snoozed`    hidden until `snooze_until` (epoch seconds); `list_items` shows it as open again once that has passed
- `accepted`   the owner will act on it (optional `node`: the plan node it became). Terminal.
- `declined`   not wanted; `reason` is required. Terminal.
- `duplicate`  the same as `duplicate_of` (another inbox item id or a plan node id). Terminal.

Accepting does not edit the plan: turning an item into nodes is a normal previewed `ops.py` apply.
Every change also emits an `inbox.*` event to the journal (best effort, like every journal writer).
"""
from __future__ import annotations

import fcntl
import json
import os
import re
import time
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

from . import journal
from .model import slugify

STATUSES = ("open", "snoozed", "accepted", "declined", "duplicate")
TERMINAL = ("accepted", "declined", "duplicate")
MAX_TEXT = 2000
MAX_NOTE = 4000


def inbox_file(plan_path: str) -> Path:
    """Beside the plan's journal: <journal dir>/<slug>.inbox.json."""
    return journal.journal_dir() / f"{slugify(plan_path)}.inbox.json"


@contextmanager
def _locked(plan_path: str):
    f = inbox_file(plan_path)
    f.parent.mkdir(parents=True, exist_ok=True)
    with f.with_suffix(".lock").open("a") as lk:
        fcntl.flock(lk, fcntl.LOCK_EX)
        try:
            yield f
        finally:
            fcntl.flock(lk, fcntl.LOCK_UN)


def _read(f: Path) -> dict:
    try:
        d = json.loads(f.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"next": 1, "items": []}
    if not isinstance(d, dict) or not isinstance(d.get("items"), list):
        return {"next": 1, "items": []}
    d.setdefault("next", len(d["items"]) + 1)
    return d


def _write(f: Path, d: dict) -> None:
    tmp = f.with_suffix(".tmp")
    tmp.write_text(json.dumps(d, indent=1, default=str), encoding="utf-8")
    os.replace(tmp, f)


def _clean(value, what: str, limit: int, required: bool = False) -> str:
    s = re.sub(r"[ \t]+", " ", str(value or "").strip())
    if required and not s:
        raise ValueError(f"{what} is required")
    if len(s) > limit:
        raise ValueError(f"{what} is too long (max {limit} characters)")
    return s


def _find(d: dict, item_id: str) -> dict:
    for it in d["items"]:
        if it["id"] == item_id:
            return it
    raise KeyError(f"no inbox item {item_id!r}")


def _open_for_decision(it: dict) -> None:
    if it["status"] in TERMINAL:
        raise ValueError(f"{it['id']} is already {it['status']}")


def _emit(kind: str, plan: str, actor: str, it: dict, **fields) -> None:
    journal.emit(kind, plan, actor, item=it["id"], **fields)


def parse_until(until=None, days=None, now: float | None = None) -> float:
    """A future moment as epoch seconds, from `days` (from now), an epoch number, or an ISO date/time string."""
    now = time.time() if now is None else float(now)
    if days is not None:
        try:
            n = float(days)
        except (TypeError, ValueError):
            raise ValueError("days must be a number") from None
        if n <= 0:
            raise ValueError("days must be more than 0")
        t = now + n * 86400
    elif isinstance(until, (int, float)) and not isinstance(until, bool):
        t = float(until)
    elif isinstance(until, str) and until.strip():
        s = until.strip()
        try:
            t = float(s)
        except ValueError:
            try:
                t = datetime.fromisoformat(s).timestamp()
            except ValueError:
                raise ValueError(f"cannot read {until!r} as a date (use YYYY-MM-DD or YYYY-MM-DDTHH:MM)") from None
    else:
        raise ValueError("snooze needs `until` or `days`")
    if t <= now:
        raise ValueError("snooze time must be in the future")
    return t


def _view(it: dict, now: float) -> dict:
    """The item as shown: a snooze that has run out reads as open again."""
    out = dict(it)
    out["who"] = journal.who_label(it.get("actor"))
    if it["status"] == "snoozed" and float(it.get("snooze_until") or 0) <= now:
        out["status"] = "open"
        out["woke"] = True
    return out


# ------------------------------------------------------------------ writes --
def add(plan: str, text: str, note: str = "", source: str = "", actor: str = "cli", now: float | None = None) -> dict:
    now = time.time() if now is None else float(now)
    text = _clean(text, "text", MAX_TEXT, required=True)
    note = _clean(note, "note", MAX_NOTE)
    source = _clean(source, "source", 200)
    with _locked(plan) as f:
        d = _read(f)
        it = {"id": f"i{d['next']}", "text": text, "note": note, "source": source, "actor": actor or "cli",
              "created": now, "updated": now, "status": "open"}
        d["next"] = int(d["next"]) + 1
        d["items"].append(it)
        _write(f, d)
    _emit("inbox.added", plan, actor, it, text=text[:200], source=source)
    return dict(it)


def accept(plan: str, item_id: str, node: str = "", note: str = "", actor: str = "cli",
           now: float | None = None) -> dict:
    now = time.time() if now is None else float(now)
    node = _clean(node, "node", 120)
    note = _clean(note, "note", MAX_NOTE)
    with _locked(plan) as f:
        d = _read(f)
        it = _find(d, item_id)
        _open_for_decision(it)
        it.update(status="accepted", updated=now, decided=now)
        it.pop("snooze_until", None)
        if node:
            it["node"] = node
        if note:
            it["decision_note"] = note
        _write(f, d)
    _emit("inbox.accepted", plan, actor, it, node=node or None)
    return dict(it)


def decline(plan: str, item_id: str, reason: str, actor: str = "cli", now: float | None = None) -> dict:
    now = time.time() if now is None else float(now)
    reason = _clean(reason, "reason", MAX_NOTE, required=True)
    with _locked(plan) as f:
        d = _read(f)
        it = _find(d, item_id)
        _open_for_decision(it)
        it.update(status="declined", reason=reason, updated=now, decided=now)
        it.pop("snooze_until", None)
        _write(f, d)
    _emit("inbox.declined", plan, actor, it, reason=reason[:300])
    return dict(it)


def duplicate(plan: str, item_id: str, of: str, actor: str = "cli", now: float | None = None) -> dict:
    """Mark an item as the same as `of`: another inbox item id, or a plan node id."""
    now = time.time() if now is None else float(now)
    of = _clean(of, "duplicate of", 120, required=True)
    if of == item_id:
        raise ValueError("an item cannot be a duplicate of itself")
    with _locked(plan) as f:
        d = _read(f)
        it = _find(d, item_id)
        _open_for_decision(it)
        if re.fullmatch(r"i\d+", of):
            _find(d, of)                          # an inbox id must exist
        it.update(status="duplicate", duplicate_of=of, updated=now, decided=now)
        it.pop("snooze_until", None)
        _write(f, d)
    _emit("inbox.duplicate", plan, actor, it, duplicate_of=of)
    return dict(it)


def snooze(plan: str, item_id: str, until=None, days=None, actor: str = "cli", now: float | None = None) -> dict:
    now = time.time() if now is None else float(now)
    t = parse_until(until, days, now)
    with _locked(plan) as f:
        d = _read(f)
        it = _find(d, item_id)
        _open_for_decision(it)
        it.update(status="snoozed", snooze_until=t, updated=now)
        _write(f, d)
    _emit("inbox.snoozed", plan, actor, it, until=t)
    return dict(it)


# ------------------------------------------------------------------- reads --
def get(plan: str, item_id: str, now: float | None = None) -> dict:
    now = time.time() if now is None else float(now)
    return _view(_find(_read(inbox_file(plan)), item_id), now)


def list_items(plan: str, status: str | None = None, now: float | None = None) -> list[dict]:
    """Items oldest first. Default (`status` None): what needs the owner now, i.e. open items plus snoozed
    ones whose time has come. `status="all"` shows everything; otherwise one status (a woken snooze counts
    as open, a sleeping one as snoozed)."""
    now = time.time() if now is None else float(now)
    if status not in (None, "all") and status not in STATUSES:
        raise ValueError(f"unknown status {status!r}; use one of {', '.join(STATUSES)} or all")
    items = [_view(it, now) for it in _read(inbox_file(plan))["items"]]
    if status is None:
        return [i for i in items if i["status"] == "open"]
    if status == "all":
        return items
    return [i for i in items if i["status"] == status]


def counts(plan: str, now: float | None = None) -> dict:
    now = time.time() if now is None else float(now)
    c = {s: 0 for s in STATUSES}
    for it in _read(inbox_file(plan))["items"]:
        c[_view(it, now)["status"]] += 1
    return c
