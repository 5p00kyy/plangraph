"""Harvest: what workers notice on the plan's Kanban board lands in the plan's inbox, once each.

Two sources, both read-only through the Kanban database (never written):
- a `finding:` comment on any card the plan owns (`card::` on a node). Workers leave these instead of creating cards
  (see the plangraph-worker skill). Key: the comment id.
- a card on the plan's board that plangraph did not create and the plan does not own: not `created_by`
  plangraph, no `plangraph:` idempotency key, not a node's `card::`, and not finished (done / archived). Key: the card id.

The key is stored in the item's `source` (`kanban:<board>:comment:<id>` / `kanban:<board>:card:<id>`), and a key that
appears on ANY inbox item, whatever its status, is never harvested again: declining, accepting or snoozing an item does
not bring it back, and a second tick finds nothing new. Items are written in one locked, atomic inbox write.
"""
from __future__ import annotations

import re
import sqlite3
import time

from . import inbox, journal, overlays as ov

ACTOR = "harvest"
FINDING_RE = re.compile(r"^\s*finding:[ \t]*(.*)\Z", re.I | re.S)
FINISHED = ("done", "archived")


def _cols(con: sqlite3.Connection, table: str) -> set[str]:
    try:
        return {r[1] for r in con.execute(f"pragma table_info({table})")}
    except sqlite3.Error:
        return set()


def _clip(s: str, n: int) -> str:
    s = re.sub(r"[ \t]+", " ", (s or "").strip())
    return s if len(s) <= n else s[: n - 1].rstrip() + "…"


def _is_ours(created_by, key) -> bool:
    return (created_by or "").strip().lower() == "plangraph" or (key or "").startswith("plangraph:")


def candidates(board: str, plan_cards: list[str]) -> list[dict]:
    """Everything on `board` that could become an inbox item, oldest first: {source, kind, card, text, note}.
    No dedupe here. An unreadable board, or one without the tables it needs, gives what it can."""
    db = ov._board_db(board) if board else None
    if db is None:
        return []
    own = {c for c in plan_cards if c}
    out: list[dict] = []
    try:
        con = ov._ro(db)
    except sqlite3.Error:
        return []
    try:
        tcols = _cols(con, "tasks")
        if "id" not in tcols:
            return []
        title = "title" if "title" in tcols else "''"
        body = "body" if "body" in tcols else "''"
        by = "created_by" if "created_by" in tcols else "null"
        key = "idempotency_key" if "idempotency_key" in tcols else "null"
        status = "status" if "status" in tcols else "''"
        tasks = {r[0]: r for r in con.execute(f"select id,{title},{body},{by},{key},{status} from tasks order by rowid")}
        ccols = _cols(con, "task_comments")
        if own and {"id", "task_id", "author", "body"} <= ccols:
            q = ",".join("?" * len(own))
            for cid, tid, author, text in con.execute(
                    f"select id,task_id,author,body from task_comments where task_id in ({q}) order by id", sorted(own)):
                m = FINDING_RE.match(text or "")
                if not m or not m.group(1).strip():
                    continue
                t = tasks.get(tid)
                out.append({"source": f"kanban:{board}:comment:{cid}", "kind": "finding", "card": tid, "at": cid,
                            "text": _clip(m.group(1), inbox.MAX_TEXT),
                            "note": _clip(f"Finding from {author or 'a worker'} on card {tid}"
                                          + (f" ({t[1]})" if t and t[1] else "") + ".", inbox.MAX_NOTE)})
        if {"created_by", "idempotency_key"} <= tcols:       # without them we cannot tell whose card it is
            for tid, ttl, tbody, created_by, ikey, st in tasks.values():
                if tid in own or _is_ours(created_by, ikey) or (st or "") in FINISHED:
                    continue
                who = (created_by or "").strip() or "someone"
                note = f"Card {tid} on board {board}, created by {who}, not part of this plan."
                if (tbody or "").strip():
                    note += "\n\n" + tbody.strip()
                out.append({"source": f"kanban:{board}:card:{tid}", "kind": "card", "card": tid, "at": 0,
                            "text": _clip(ttl or tid, inbox.MAX_TEXT), "note": _clip(note, inbox.MAX_NOTE)})
    except sqlite3.Error:
        pass
    finally:
        con.close()
    return out


def harvest(rel: str, plan) -> list[dict]:
    """One idempotent pass: add an inbox item for every candidate whose key is not already on one. Returns an action
    per item added: {did: "harvested", kind: finding|card, card, item, node: None}."""
    board = (plan.meta.get("board") or "").strip()
    if not board:
        return []
    plan_cards = [n.f("card") for n in plan.nodes.values() if n.f("card")]
    cands = candidates(board, plan_cards)
    if not cands:
        return []
    now = time.time()
    added: list[tuple[dict, dict]] = []
    with inbox._locked(rel) as f:
        d = inbox._read(f)
        seen = {it.get("source") for it in d["items"]}
        for c in cands:
            if c["source"] in seen:
                continue
            seen.add(c["source"])
            it = {"id": f"i{d['next']}", "text": c["text"], "note": c["note"], "source": c["source"], "actor": ACTOR,
                  "created": now, "updated": now, "status": "open"}
            d["next"] = int(d["next"]) + 1
            d["items"].append(it)
            added.append((c, it))
        if added:
            inbox._write(f, d)
    for c, it in added:
        inbox._emit("inbox.added", rel, ACTOR, it, text=it["text"][:200], source=it["source"])
    return [{"node": None, "did": "harvested", "kind": c["kind"], "card": c["card"], "item": it["id"]} for c, it in added]
