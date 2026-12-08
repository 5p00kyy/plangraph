"""Replay a plan's recorded decisions through today's policy.

`plangraph replay <plan>` reads the plan journal read-only: for every `decision.made` that came from a review
or a red verify, it rebuilds what `policy.decide` saw at the time (the verify report journaled before it, the
review verdict it was made from, the node's accept lines and files, the recorded risk score and risk floors)
and decides again with the current rules. Nothing is journaled, landed or dispatched.

It then labels each held card by what really happened next:
  real      a reviewer asked for changes or blocked it, the owner sent it back, or it was undone
  person    a `you:` line (holding it is the design)
  accepted  the hold ended in an accept or a landing with no rework in between (likely the gate was wrong)
  open      still waiting
and reports, per card's FIRST hold, old outcome versus new. The safety rule a policy change must pass: no
`real` hold may become land/digest. The goal: `accepted` holds that still reach the owner fall.

Recheck (phase 1): a hold whose findings a plain rerun can clear (`new["recheck"]`) is a candidate for the runner's
recheck. The journal cannot say what a rerun WOULD have found, only what a rerun that someone ran by hand found:
when a newer `verify.result` for the same card sits before the card's accept/landing, that report is decided again
(`rechecked_observed`); a hold that report clears is counted `recheck_clears_observed`. It is not subtracted from
`still_owner` (a candidate that was never rerun is unknown, not cleared); `recheck_candidates` says how many holds
the runner would try to clear before the owner sees them.

Limits, said plainly: `escalate` means a stronger machine step would be asked first; its answer is not known
from the journal, so those count as "goes to a machine step", not as landed. Lead-round counts read the whole
journal, so a `changes` verdict may count rounds that came later (it is never a landing either way).
"""
from __future__ import annotations

import json
import re

from . import journal, policy
from . import service as svc

OWNER_ACTIONS = ("you", "stop")
_FLOOR = re.compile(r"^(code graph is stale.*|owns hub file.*)$")


def _node(plan, nid: str, rel: str) -> dict:
    n = plan.nodes.get(nid)
    if not n:
        return {"id": nid, "plan": rel}
    return {"id": nid, "plan": rel, "kind": n.kind, "code": n.fl("code"), "accept": n.fl("accept"),
            "fields": {"changes_tests": n.fl("changes_tests")}}


def _risk(dec: dict) -> dict | None:
    if dec.get("risk") is None and not any(_FLOOR.match(str(r)) for r in dec.get("reasons") or []):
        return None if any(str(r) == "no risk score" for r in dec.get("reasons") or []) else {"score": 0, "floors": []}
    floors = [{"tier": "T2", "why": r} for r in dec.get("reasons") or [] if _FLOOR.match(str(r))]
    return {"score": dec.get("risk") if dec.get("risk") is not None else 0, "floors": floors}


def _label(ev: list[dict], i: int, nid: str, card: str, own_verdict: str = "", reasons=()) -> str:
    """What happened to this node after the hold at journal index i.

    real      the review this decision was made from asked for changes or blocked, or later a reviewer, lead or
              owner sent it back, a checks rework followed, or it was undone
    person    a `you:` line: holding it for the owner is the design, not a gate mistake
    accepted  accepted or landed with no rework in between: most likely a false alarm (a hand fix made in the
              owner before accepting is not visible in the journal, so read these as an upper bound)
    open      nothing yet"""
    if own_verdict in ("changes", "block"):
        return "real"
    if any(str(r).startswith("only a person can check") for r in reasons):
        return "person"
    for e in ev[i + 1:]:
        if e.get("node") != nid:
            continue
        k = e.get("kind")
        if k == "review.verdict" and e.get("verdict") in ("changes", "block") and e.get("builds_card") == card:
            return "real"
        if k == "factory.rework" and e.get("reason_by") in ("owner", "reviewer", "lead"):
            return "real"
        if k == "factory.undone":
            return "real"
        if k == "factory.landed" or (k == "owner.action" and e.get("action") == "accept"):
            return "accepted"
        if k == "factory.rework" and e.get("reason_by") == "checks":
            return "real"
    return "open"


def _later_verify(ev: list[dict], i: int, nid: str, card: str) -> dict | None:
    """The newest verify report for this card journaled after the hold at index i and before the card was accepted
    or landed: what a recheck found, when someone ran one by hand."""
    found = None
    for e in ev[i + 1:]:
        k = journal.kind_of(e)
        if e.get("node") != nid:
            continue
        if k == "verify.result" and e.get("card") == card and isinstance(e.get("report"), dict) and not e.get("landing"):
            found = e["report"]
        elif k in ("factory.landed", "factory.rework", "factory.undone") or (k == "owner.action" and e.get("action") == "accept"):
            break
    return found


def _card_probes(card: str) -> int | None:
    from . import factory
    return factory.card_probes(card)


def replay(path: str, meta_over: dict | None = None, session_probes: bool = True) -> dict:
    rel = svc._safe_rel(path)
    plan = svc.load_plan(svc.VAULT, rel)
    meta = {**plan.meta, **(meta_over or {})}
    ev = [e for e in journal.read_entries(rel) if journal.kind_of(e) != "factory.heartbeat"]
    verify: dict[str, list[tuple[int, dict]]] = {}
    verdicts: dict[str, dict] = {}
    reviews: dict[str, dict] = {}     # review card -> its card.dispatched
    rows: list[dict] = []
    seen_nodes: set[str] = set()
    for i, e in enumerate(ev):
        k = journal.kind_of(e)
        if k == "verify.result" and e.get("card"):
            verify.setdefault(e["card"], []).append((i, e))
        elif k == "review.verdict" and e.get("card"):
            verdicts[e["card"]] = e
        elif k == "card.dispatched" and e.get("role") == "review" and e.get("card"):
            reviews[e["card"]] = e
        elif k == "decision.made" and e.get("card"):
            nid, card, rc = e.get("node") or "", e["card"], e.get("review_card")
            vs = [x for j, x in verify.get(card, []) if j < i]
            rep = (vs[-1].get("report") if vs and isinstance(vs[-1].get("report"), dict) else None)
            review = None
            if rc and rc in verdicts:
                v = verdicts[rc]
                d0 = reviews.get(rc) or {}
                probes = v.get("probes")
                if not probes and session_probes:
                    # verdicts journalled before tool-43 counted only the summary text: re-read the session
                    ran = v.get("ran") if v.get("ran") is not None else _card_probes(rc)
                    probes = ran or probes
                review = {"verdict": v.get("verdict"), "lines": v.get("lines") or [], "probes": probes,
                          "card": rc, "fixes": v.get("fixes") or [], "diagnose": bool(d0.get("diagnose")),
                          "retried": d0.get("escalation") == "review_retry",
                          "heavy": d0.get("escalation") == "heavy_review"
                          or (bool(meta.get("reviewer_heavy")) and d0.get("profile") == meta.get("reviewer_heavy"))}
            node = _node(plan, nid, rel)
            node["risk"] = _risk(e)
            new = policy.decide(node, rep, review, {**meta, "autonomy": e.get("mode") or meta.get("autonomy")},
                                record=False)
            again = None
            if new.get("recheck"):
                later = _later_verify(ev, i, nid, card)
                if later is not None:
                    again = policy.decide(node, later, review, {**meta, "autonomy": e.get("mode") or meta.get("autonomy")},
                                          record=False)
            old_owner = e.get("action") in OWNER_ACTIONS and e.get("mode") == "auto"
            new_owner = new["action"] in OWNER_ACTIONS and not new.get("escalate")
            first = nid not in seen_nodes and old_owner
            if old_owner:
                seen_nodes.add(nid)
            rows.append({"node": nid, "card": card, "time": e.get("time"), "first_hold": first,
                         "old": {"tier": e.get("tier"), "action": e.get("action")},
                         "new": {"tier": new["tier"], "action": new["action"], "escalate": new.get("escalate")},
                         "old_owner": old_owner, "new_owner": new_owner,
                         "recheck": bool(new.get("recheck")),
                         "rechecked": None if again is None else {"tier": again["tier"], "action": again["action"],
                                                                   "escalate": again.get("escalate")},
                         "label": _label(ev, i, nid, card, (review or {}).get("verdict") or "",
                                         e.get("reasons") or []) if old_owner else "",
                         "new_reasons": new["reasons"]})
    holds = [r for r in rows if r["first_hold"]]
    unsafe = [r for r in holds if r["label"] == "real" and r["new"]["action"] in ("land", "digest")]
    summ = {
        "decisions": len(rows),
        "first_holds": len(holds),
        "accepted": sum(1 for r in holds if r["label"] == "accepted"),
        "person": sum(1 for r in holds if r["label"] == "person"),
        "real": sum(1 for r in holds if r["label"] == "real"),
        "open": sum(1 for r in holds if r["label"] == "open"),
        "still_owner": sum(1 for r in holds if r["new_owner"]),
        "accepted_still_owner": sum(1 for r in holds if r["label"] == "accepted" and r["new_owner"]),
        "now_lands": sum(1 for r in holds if r["new"]["action"] in ("land", "digest")),
        "now_escalates": sum(1 for r in holds if r["new"]["escalate"]),
        "real_kept": sum(1 for r in holds if r["label"] == "real" and r["new"]["action"] not in ("land", "digest")),
        "unsafe": len(unsafe),
        "recheck_candidates": sum(1 for r in holds if r["recheck"] and r["new_owner"]),
        "rechecked_observed": sum(1 for r in holds if r["recheck"] and r["rechecked"]),
        "recheck_clears_observed": sum(1 for r in holds if r["recheck"] and r["rechecked"]
                                       and r["rechecked"]["action"] in ("land", "digest")),
        "recheck_unsafe": sum(1 for r in holds if r["label"] == "real" and r["rechecked"]
                              and r["rechecked"]["action"] in ("land", "digest")),
    }
    return {"plan": rel, "summary": summ, "holds": holds, "unsafe": unsafe}


def text(r: dict) -> str:
    s = r["summary"]
    out = [f"{r['plan']}: {s['decisions']} decisions replayed, {s['first_holds']} cards were held for the owner",
           f"  were: {s['accepted']} accepted unchanged (likely false alarms), {s['real']} real problems, "
           f"{s['person']} owner checks by design, {s['open']} still open",
           f"  now:  {s['still_owner']} still go to the owner ({s['accepted_still_owner']} of them were accepted unchanged), "
           f"{s['now_escalates']} go to a stronger machine step first, {s['now_lands']} land into the digest",
           f"  recheck: {s['recheck_candidates']} still-held cards are ones a plain rerun may clear; the journal shows a hand-run "
           f"recheck for {s['rechecked_observed']} of them ({s['recheck_clears_observed']} came back clean enough to land)\n"
           f"  safety: {s['real_kept']} of {s['real']} real holds still stop; {s['unsafe']} would now land"
           + ("  <-- FAIL" if s["unsafe"] else "")]
    for h in r["holds"]:
        new = h["new"]["action"] + (f" -> {h['new']['escalate']}" if h["new"]["escalate"] else "")
        why = "; ".join(x for x in h["new_reasons"] if not x.startswith(("reviewer approved", "risk ")) or ">=" in x)
        out.append(f"  {h['label']:5} {h['node'][:28]:28} {h['old']['tier']} {h['old']['action']:5} -> "
                   f"{h['new']['tier']} {new:20} {why[:110]}")
    return "\n".join(out)


def main_json(r: dict) -> str:
    return json.dumps(r, indent=1, default=str)
