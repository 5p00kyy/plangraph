"""What is sendable and what needs the owner, decided once on the server.

The web used to guess "ready to send" from `ready && !held && accept.length`, so it listed work the dispatcher then
refused (a task sharing files with one in flight, one too big for a builder, one whose only accept line is `you:`),
and the factory idled while the screen said "2 ready". Only a `builder` task (`who`, see model.Node.effective_who) can be "go": you / agent / researcher tasks are held with their own reason.
`send_verdicts` runs dispatch's own preflight rules over the
ready leaves and says, per node, whether it would go and, if not, why in plain words. `need_classes` sorts what is
waiting on the owner into problem / your check / parked, with the parked section's own reason.
"""
from __future__ import annotations

import re

from .analysis import NON_BUILDABLE, TYPED_ACCEPT_RE, owner_held, send_refusals

HUMAN = ("decision", "gate", "milestone")
_BOOKKEEPING = re.compile(r"^(only a person can check|risk \d|no risk score|no reviewer verdict|reviewer approved)", re.I)


def _is_lane(meta: dict) -> bool:
    return str((meta or {}).get("flow") or "").strip().lower() == "lane"


def _is_auto(meta: dict) -> bool:
    return str((meta or {}).get("autonomy") or "").strip().lower() == "auto"


def _short(text: str, n: int = 60) -> str:
    t = " ".join((text or "").split())
    return t if len(t) <= n else t[:n].rsplit(" ", 1)[0] + "…"


def _plain_refusals(plan, nid: str, size: str) -> tuple[str, str]:
    """(code, plain reason) for a task a builder cannot finish in one sitting."""
    codes = {r["code"] for r in send_refusals(plan, nid)}
    big = bool(codes & {"too-big", "too-many-files"})
    nocheck = "no-machine-check" in codes
    accept = plan.nodes[nid].fl("accept")
    only_you = bool(accept) and all(re.match(r"^you:", a.strip(), re.I) for a in accept)
    if big and nocheck:
        return "too_big", (f"too big for one sitting (size {size}) and no check a machine can run"
                           + (": its only “done when” line is yours" if only_you else "") + "; split it and give it a run: line")
    if big:
        return "too_big", f"too big for one sitting (size {size}): split it first"
    if only_you:
        return "no_check", "its only “done when” line is yours to check, so no worker can finish it: add a run: line"
    return "no_check", "no “done when” line a machine can run: add a run:, test:, file: or screen: line"


def send_verdicts(plan, nodes: list[dict], conflicts: list[dict]) -> dict[str, dict]:
    """`{node id: {"state": "go"|"held", "code", "why"}}` for every ready, not-yet-sent leaf, by the rules
    `dispatch.plan_cards` and the auto preflight apply (the same `_lane_clash` and `send_refusals`)."""
    from .dispatch import _lane_clash

    meta = plan.meta
    lane, auto = _is_lane(meta), _is_auto(meta)
    by = {n["id"]: n for n in nodes}
    hard: dict[str, set[str]] = {}
    for c in conflicts or []:
        if c.get("kind") == "hard":
            hard.setdefault(c["a"], set()).add(c["b"])
            hard.setdefault(c["b"], set()).add(c["a"])
    out: dict[str, dict] = {}
    taken: set[str] = set()

    def put(nid: str, state: str, code: str, why: str) -> None:
        out[nid] = {"state": state, "code": code, "why": why}

    for n in nodes:
        nid = n["id"]
        if n["children"] or nid == plan.root or not n.get("ready") or n.get("card"):
            continue
        if n["kind"] in HUMAN:
            put(nid, "held", "gate", {"gate": "your check: no builder does it",
                                      "decision": "a decision: yours to make, no worker does it",
                                      "milestone": "a milestone: it lands when what it waits on lands"}[n["kind"]])
            continue
        who = owner_held(n["owner"])
        if who:
            put(nid, "held", "yours", "yours to do by hand: owner is you, so no worker takes it")
            continue
        w = n.get("who") or ""
        if w in ("you", "agent", "researcher"):
            # who:: decides first: only a builder's task is ever sent to a worker
            put(nid, "held", "who_" + w, {
                "you": "yours to do by hand: it is not sent anywhere, you tick it off",
                "agent": "your agent's to do: you start it from the task, nothing is sent to a builder",
                "researcher": "a researcher's to do: you start it from the task, nothing is sent to a builder"}[w])
            continue
        if not n["accept"]:
            put(nid, "held", "no_accept", "no “done when” line yet: a worker could not know when it is finished")
            continue
        if lane:
            why = _lane_clash(by, hard, nid, taken)
            if why:
                # `_lane_clash` already knows which task is in the way; name it and say whether it is in flight
                # or simply goes out first in this same send
                def in_flight(o: str) -> bool:
                    d = by.get(o) or {}
                    return bool(d.get("card") and d.get("eff") not in ("done", "dropped")) or d.get("eff") in ("active", "review")
                firsts = [o for o in sorted(hard.get(nid, ())) if o in taken]
                flying = [o for o in sorted(hard.get(nid, ())) if in_flight(o)]
                if flying:
                    put(nid, "held", "clash", f"shares files with in-flight “{_short(by[flying[0]]['title'])}”: it goes after that one lands")
                else:
                    o = firsts[0]
                    put(nid, "held", "clash", f"shares files with “{_short(by[o]['title'])}”, which goes out first: it follows once that lands")
                continue
        elif n.get("held"):
            h = n["held"] or {}
            b = h.get("because")
            if h.get("reason") == "clash" and b in by:
                put(nid, "held", "turn", f"waiting its turn: shares files with “{_short(by[b]['title'])}”, which goes first")
            else:
                put(nid, "held", "turn", "goes in the next round: this round is already full")
            continue
        if auto and send_refusals(plan, nid) and n["kind"] not in NON_BUILDABLE:
            code, why = _plain_refusals(plan, nid, n["size"])
            put(nid, "held", code, why)
            continue
        if lane:
            taken.add(nid)
        put(nid, "go", "go", "")
    return out


# ----------------------------------------------------------------------------------------- needs-you classes --
def parked_by(n: dict, by: dict[str, dict]) -> dict | None:
    """The nearest ancestor SECTION that is parked (status blocked) for a leaf held there: {id, title, reason}.
    The reason is the section's own note (its first paragraph), the words its owner wrote when parking it."""
    p = by.get(n.get("parent") or "")
    while p:
        if p["children"] and p["status"] == "blocked":
            body = (p.get("desc") or "").strip()
            first = body.split("\n\n", 1)[0].strip() if body else ""
            m = re.search(r"parked", first, re.I)
            reason = " ".join(first.split()) if first and m else (" ".join(first.split()) if first else "this section is on hold")
            return {"id": p["id"], "title": p["title"], "reason": reason}
        p = by.get(p.get("parent") or "")
    return None


def _lines(v) -> list[str]:
    """A view field value as lines: the view keeps every field as a list, but tolerate a bare string."""
    if not v:
        return []
    return [str(x) for x in v] if isinstance(v, list) else [str(v)]


def _one(v) -> str:
    ls = _lines(v)
    return ls[0].strip() if ls else ""


def _sent_held(n: dict) -> bool:
    """A task whose ticket was created held (Kanban status `blocked`) and that no worker has touched yet. Send
    creates the ticket held and starts it a moment later, and a plan sent with Start right away off waits here
    until the owner presses Start. Either way it is queued, so it must not read as a blocked task. The factory's
    own verdict (`pipeline.stage` queued) wins; a plan without one falls back to the ticket: no run ever."""
    k = ((n.get("live") or {}).get("kanban") or {})
    if not n.get("card") or k.get("missing") or k.get("status") != "blocked":
        return False
    p = n.get("pipeline")
    if p:
        return p.get("stage") == "queued"
    lr = k.get("last_run") or {}
    return not (lr.get("outcome") or lr.get("status"))


def need_class(n: dict, by: dict[str, dict]) -> dict | None:
    """What kind of thing this open leaf is for the owner, or None when it is not waiting on them.

    `problem`: a stopped or failed task (the worker or a check could not go on). `your_check`: a gate, a decision,
    or finished work that waits on a look. `parked`: blocked only because an ancestor section was parked, with
    that section's reason: nothing the factory needs from the owner today."""
    if n["children"] or n["eff"] in ("done", "dropped"):
        return None
    p = n.get("pipeline") or {}
    stopped = p.get("stage") == "stopped" or (p.get("stage") == "reviewing" and p.get("review") and p.get("tier") == "T3")
    if stopped:
        return {"class": "problem"}
    if n["kind"] in ("gate", "decision"):
        if n["eff"] not in ("ready", "review", "blocked"):
            return None
        # `turn::` says whose move it is: a check whose legwork the agent still owes, or one waiting on a date or
        # an undecided choice, is not the owner's today (it used to say "Ready for you" over "nothing yet")
        f = n.get("fields") or {}
        turn = _one(f.get("turn")).lower()
        if turn in ("agent", "waiting"):
            first = next((ln for ln in _lines(f.get("you_do")) if ln.strip()), "")
            return {"class": turn, "reason": " ".join(first.split())}
        return {"class": "your_check"}
    if n["eff"] == "review":
        k = ((n.get("live") or {}).get("kanban") or {})
        if (n.get("live") or {}).get("worker_done") or k.get("status") == "review":
            return {"class": "your_check"}
        return None
    if n["eff"] == "blocked":
        if _sent_held(n):
            return None   # queued and waiting for its start, not a worker that stopped: never a problem
        pk = parked_by(n, by)
        if pk:
            return {"class": "parked", "parked_by": pk}
        return {"class": "problem"}
    return None


def annotate(plan, nodes: list[dict], conflicts: list[dict]) -> None:
    """Attach `send` (ready leaves) and `need` (owner items) to the view's node dicts, in place."""
    by = {n["id"]: n for n in nodes}
    for nid, v in send_verdicts(plan, nodes, conflicts).items():
        by[nid]["send"] = v
    for n in nodes:
        c = need_class(n, by)
        if c:
            n["need"] = c
