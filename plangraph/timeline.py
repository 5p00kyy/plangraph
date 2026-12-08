"""Round-by-round history of one task, folded from the plan's journal and its Kanban cards (read-only).

A round starts at each build card the plangraph dispatched for the node. `timeline()` returns the rounds
oldest first; see `collect` for the shape. Nothing here writes anywhere.
"""
from __future__ import annotations

import os
import re

from . import factory, journal, overlays as ov, retro
from . import service as svc

SUMMARY_CHARS = 400
COMMENT_CHARS = 600
_PNG = re.compile(r"[\w@%+=:,./~\\-]+\.png\b", re.I)
_LOOKED = re.compile(r"^\s*(?:[-*]\s*)?\**Looked\**\s*:\**\s*(.*\S)\s*$", re.I)
_BY = {"checks": "checks", "reviewer": "lead", "owner": "owner"}


def timeline(path: str, node: str) -> list[dict]:
    rel = svc._safe_rel(path)
    plan = svc.load_plan(svc.VAULT, rel)
    if node not in plan.nodes:
        raise KeyError(node)
    entries = journal.read_entries(rel)
    card = plan.nodes[node].f("card")
    if factory.flow_of(plan.meta) == "lane":
        rounds = _lane_rounds(plan, entries, node, card)
    else:
        rounds = collect(entries, node, detail=ov.kanban_card_detail)
    board = (plan.meta.get("board") or "").strip()
    for r in rounds:
        r["kanban"] = kanban_link(r["card"], r.get("board") or board)
    return rounds


def kanban_link(card: str, board: str = "") -> dict:
    """How to reach the raw Kanban card. The dashboard has no per-card address, so the link is the dashboard's
    Kanban tab (set PLANGRAPH_KANBAN_URL to it, e.g. http://host:9119/kanban; empty = no link) and `cmd` is
    the exact read-only command that prints the card with its comments and events."""
    url = os.environ.get("PLANGRAPH_KANBAN_URL", "").strip()
    if url and not re.match(r"https?://", url, re.I):
        url = ""
    cmd = "hermes kanban " + (f"--board {board} " if board else "") + f"show {card}"
    return {"card": card, "board": board, "url": url, "cmd": cmd}


def _lane_rounds(plan, entries: list[dict], node: str, card: str) -> list[dict]:
    """Lane flow: one card for the task's whole life, so the rounds are its runs (see `collect_lane`)."""
    if not card:
        return []
    k = ov.kanban_card_detail(card)
    board = ((k or {}).get("board") or (plan.meta.get("board") or "")).strip()
    runs = ov.card_runs(board, card) if board else []
    events = ov.card_events(board, [card]) if board else []
    return collect_lane(entries, node, card, runs, events=events, detail=k, board=board)


def _last_line(s: str) -> str:
    return next((x.strip() for x in reversed(str(s or "").splitlines()) if x.strip()), "")


def looked(text: str) -> dict:
    """The builder's `Looked:` line(s) and the PNG paths it names anywhere in its report."""
    lines = [m.group(1) for ln in (text or "").splitlines() if (m := _LOOKED.match(ln))]
    shots: list[str] = []
    for p in _PNG.findall(text or ""):
        if p not in shots:
            shots.append(p)
    return {"line": " ".join(lines)[:400], "shots": shots[:12]}


def _checked(v: dict | None) -> dict | None:
    if not v:
        return None
    rep = v.get("report") if isinstance(v.get("report"), dict) else {}
    crit = rep.get("criteria") or v.get("criteria") or []
    def bad(c): return c.get("ok") is False or (c.get("ok") is None and c.get("exit") not in (None, 0) and c.get("kind") != "manual")
    def good(c): return c.get("ok") is True or (c.get("ok") is None and c.get("exit") == 0)
    lines: list[str] = []
    for c in crit:
        if bad(c):
            head = str(c.get("source_line") or c.get("cmd") or c.get("kind") or "a check")
            tail = _last_line(c.get("out_tail"))
            lines.append(head[:160] + (f": {tail[:160]}" if tail else ""))
    outside = (rep.get("scope") or {}).get("outside") or v.get("scope_violations") or []
    if outside:
        lines.append("touched files that are not its own: " + ", ".join(map(str, outside[:4])))
    if (rep.get("tamper") or {}).get("ok") is False or v.get("tamper"):
        lines.append("edited the checks themselves")
    if (rep.get("regression") or {}).get("ok") is False or v.get("regression"):
        lines.append("the test suite is worse than before")
    return {"ok": bool(v.get("ok")), "passed": sum(1 for c in crit if good(c)), "failed": sum(1 for c in crit if bad(c)),
            "lines": lines[:5]}


def collect(entries: list[dict], node: str, detail=None) -> list[dict]:
    """Rounds for `node` from journal `entries` (oldest first). `detail(card)` reads the Kanban card
    (see overlays.kanban_card_detail); a missing card or board just leaves those fields empty."""
    detail = detail or (lambda _c: None)
    mine = [e for e in entries if e.get("node") == node]
    builds: list[dict] = []
    for e in mine:
        if journal.kind_of(e) == "card.dispatched" and e.get("role") != "review" and e.get("card") \
                and not any(b["card"] == e["card"] for b in builds):
            builds.append({"card": e["card"], "ts": float(e.get("ts") or 0), "disp": e})
    if not builds:
        return []
    rework = {e["card"]: e for e in mine if journal.kind_of(e) == "factory.rework" and e.get("card")}
    out: list[dict] = []
    for i, b in enumerate(builds):
        card, t0 = b["card"], b["ts"]
        t1 = builds[i + 1]["ts"] if i + 1 < len(builds) else float("inf")
        win = [e for e in mine if t0 <= float(e.get("ts") or 0) < t1]
        kinds = lambda k: [e for e in win if journal.kind_of(e) == k]  # noqa: E731

        rw = rework.get(card)
        by = _BY.get((rw or {}).get("reason_by"), "first") if rw else "first"
        note = "\n".join(str(x) for x in (rw or {}).get("fixes") or [])

        k = detail(card) or {}
        text = k.get("text") or ""
        runs = k.get("runs") or []
        if not runs:  # no Kanban rows: fall back to the run.finished events the journal kept
            runs = [{"outcome": e.get("outcome"), "started_at": e.get("started_at"), "ended_at": e.get("ended_at")}
                    for e in mine if journal.kind_of(e) == "run.finished" and e.get("card") == card]
        work, waits, _n = retro.work_wait(runs)
        ends = [float(r["ended_at"]) for r in runs if r.get("ended_at")]
        built = {"summary": text.strip()[:SUMMARY_CHARS], "minutes": round(work / 60, 1) if (work or ends) else None,
                 "rate_limited_minutes": round(waits / 60, 1)}

        ver = [e for e in kinds("verify.result") if e.get("card") == card]
        checked = _checked(ver[-1] if ver else None)

        rcs = {e.get("card") for e in mine if journal.kind_of(e) == "card.dispatched" and e.get("role") == "review"
               and e.get("reviews_card") == card}
        vd = [e for e in mine if journal.kind_of(e) == "review.verdict" and e.get("card") in rcs]
        lead = None
        if vd:
            v = vd[-1]
            lead = {"verdict": v.get("verdict"), "lines": [str(x) for x in (v.get("lines") or [])][:6],
                    "fixes": [str(x) for x in v.get("fixes") or []], "add_checks": [str(x) for x in v.get("add_checks") or []],
                    "card": v.get("card")}

        own = kinds("owner.action")
        you = ({"action": own[-1].get("action"), "note": str(own[-1].get("reason") or "")[:600]} if own else None)

        landed = [e for e in win if journal.kind_of(e) == "factory.landed"
                  or (journal.kind_of(e) == "owner.action" and e.get("action") == "accept")]
        undone = [e for e in kinds("factory.undone")]
        dec = [e for e in kinds("decision.made")]
        if landed and not (undone and float(undone[-1]["ts"]) > float(landed[-1]["ts"])):
            outcome = "landed"
        elif i + 1 < len(builds):
            outcome = "reworked"
        elif dec and (dec[-1].get("action") == "stop" or dec[-1].get("tier") == "T3") or \
                (own and own[-1].get("action") == "reject"):
            outcome = "stopped"
        else:
            outcome = "in progress"

        stamps = ends + [float(e.get("ts") or 0) for e in win if journal.kind_of(e) in
                         ("verify.result", "review.verdict", "decision.made", "factory.landed", "owner.action")]
        end = max(stamps) if stamps and outcome != "in progress" else None
        out.append({
            "card": card, "started": t0, "ended": end, "by": by, "note": note, "built": built,
            "looked": looked(text), "checked": checked, "lead": lead, "you": you, "outcome": outcome,
            "comments": [{"author": a, "body": str(body or "").strip()[:COMMENT_CHARS], "at": at}
                         for a, body, at in k.get("comments") or []],
            "attachments": [{"name": n, "at": at} for n, at in k.get("attachments") or []],
        })
    return out


def _clip(s, n=SUMMARY_CHARS) -> str:
    return str(s or "").strip()[:n]


def _lines(s: str) -> list[str]:
    return [x.strip() for x in str(s or "").splitlines() if x.strip()]


def _bullet(s: str) -> str:
    return re.sub(r"^(?:[-*]|\d+[.)])\s*", "", s).strip()


def collect_lane(entries: list[dict], node: str, card: str, runs: list[dict], events: list[dict] | None = None,
                 detail: dict | None = None, board: str = "") -> list[dict]:
    """Rounds of a lane-flow task from its single Kanban card, oldest first. `runs` are `overlays.card_runs` rows.

    A round starts at a build run (the first one, or the first after the card was closed by a reviewer's
    answer or a plain completion) and takes in every run until the card is closed again. A build run that ends
    `review_requested` hands the card to the reviewer: the runs that follow are the reviewer's, until one ends
    `changes_requested` (changes asked: next round) or `completed` (approved). Same shape as `collect` plus
    `board` and `runs`: [{role: build|review, profile, outcome, started, ended, summary}], so the UI can show
    each run. Journal entries add the checks, the owner's actions and the landing; a missing board is just empty."""
    runs = sorted(runs or [], key=lambda r: (float(r.get("started_at") or 0), r.get("id") or 0))
    if not runs:
        return []
    k = detail or {}
    by_run = {e.get("run_id"): e for e in events or [] if e.get("kind") == "changes_requested"}
    mine = [e for e in entries if e.get("node") == node]
    rounds: list[dict] = []
    cur: dict | None = None
    phase = "build"
    for r in runs:
        role = "review" if phase == "review" else "build"
        if role == "build" and (cur is None or cur["closed"]):
            cur = {"runs": [], "closed": False, "verdict": None}
            rounds.append(cur)
        oc = str(r.get("outcome") or r.get("status") or "")
        text = r.get("summary") or ""
        if oc == "changes_requested" and not text.strip():
            text = (by_run.get(r.get("id")) or {}).get("reason") or ""
        cur["runs"].append({"role": role, "profile": r.get("profile") or "", "outcome": oc, "text": text,
                            "started": r.get("started_at"), "ended": r.get("ended_at"), "err": r.get("error") or ""})
        if role == "build":
            if oc == "review_requested":
                phase = "review"
            elif oc == "completed":
                cur["closed"] = True
        elif oc in ("changes_requested", "completed"):
            cur["closed"], cur["verdict"], phase = True, ("changes" if oc == "changes_requested" else "approve"), "build"

    starts = [min(float(x["started"] or 0) for x in c["runs"]) for c in rounds]
    comments = k.get("comments") or []
    attach = k.get("attachments") or []
    out: list[dict] = []
    for i, c in enumerate(rounds):
        t0 = starts[i] if i else 0.0                      # the first round also owns anything before its first run
        t1 = starts[i + 1] if i + 1 < len(rounds) else float("inf")
        win = [e for e in mine if t0 <= float(e.get("ts") or 0) < t1 and (i or float(e.get("ts") or 0) >= 0)]
        kinds = lambda kk: [e for e in win if journal.kind_of(e) == kk]  # noqa: E731
        builds = [x for x in c["runs"] if x["role"] == "build"]
        reviews = [x for x in c["runs"] if x["role"] == "review"]

        report = next((x["text"] for x in reversed(builds) if x["outcome"] in ("review_requested", "completed") and x["text"].strip()),
                      next((x["text"] for x in reversed(builds) if x["text"].strip() and x["outcome"] != "rate_limited"), ""))
        if not report and i == len(rounds) - 1 and not reviews:
            report = k.get("text") or ""
        rows = [{"outcome": x["outcome"], "started_at": x["started"], "ended_at": x["ended"]} for x in builds]
        work, waits, _n = retro.work_wait(rows)
        ends = [float(x["ended"]) for x in builds if x["ended"]]
        built = {"summary": _clip(report), "minutes": round(work / 60, 1) if (work or ends) else None,
                 "rate_limited_minutes": round(waits / 60, 1)}

        ver = [e for e in kinds("verify.result") if not e.get("card") or e.get("card") == card]
        checked = _checked(ver[-1] if ver else None)

        lead = None
        closing = next((x for x in reversed(reviews) if x["outcome"] in ("changes_requested", "completed")), None)
        if closing:
            ls = _lines(closing["text"])
            changes = closing["outcome"] == "changes_requested"
            lead = {"verdict": "changes" if changes else "approve", "lines": ls[:6],
                    "fixes": [_bullet(x) for x in ls] if changes else [], "add_checks": [], "card": card}

        own = kinds("owner.action")
        you = ({"action": own[-1].get("action"), "note": str(own[-1].get("reason") or "")[:600]} if own else None)

        rw = next((e for e in kinds("factory.rework") if e.get("reason_by")), None)
        if i == 0:
            by, note = "first", ""
        elif rw:
            by, note = _BY.get(rw.get("reason_by"), "lead"), "\n".join(str(x) for x in rw.get("fixes") or [])
        else:
            prev = out[-1]
            prev_own = prev["you"] and prev["you"]["action"] == "changes"
            by = "owner" if prev_own else "lead" if prev["lead"] and prev["lead"]["verdict"] == "changes" \
                else "checks" if prev["checked"] and not prev["checked"]["ok"] else "lead"
            note = (prev["you"] or {}).get("note", "") if by == "owner" else "\n".join((prev["lead"] or {}).get("fixes") or [])

        landed = [e for e in win if journal.kind_of(e) == "factory.landed"
                  or (journal.kind_of(e) == "owner.action" and e.get("action") == "accept")]
        undone = kinds("factory.undone")
        dec = kinds("decision.made")
        last_oc = c["runs"][-1]["outcome"]
        if landed and not (undone and float(undone[-1]["ts"]) > float(landed[-1]["ts"])):
            outcome = "landed"
        elif i + 1 < len(rounds):
            outcome = "reworked"
        elif (dec and (dec[-1].get("action") == "stop" or dec[-1].get("tier") == "T3")) or (own and own[-1].get("action") == "reject") \
                or (k.get("status") == "blocked" and last_oc not in ("running", "rate_limited")):
            outcome = "stopped"
        else:
            outcome = "in progress"

        stamps = [float(x["ended"]) for x in c["runs"] if x["ended"]] + [
            float(e.get("ts") or 0) for e in win if journal.kind_of(e) in
            ("verify.result", "decision.made", "factory.landed", "owner.action")]
        end = max(stamps) if stamps and outcome != "in progress" else None
        lo = starts[i]
        out.append({
            "card": card, "board": board, "started": lo, "ended": end, "by": by, "note": note, "built": built,
            "looked": looked(report), "checked": checked, "lead": lead, "you": you, "outcome": outcome,
            "runs": [{"role": x["role"], "profile": x["profile"], "outcome": x["outcome"], "started": x["started"],
                      "ended": x["ended"], "summary": _clip(x["text"] or x["err"])} for x in c["runs"]],
            "comments": [{"author": a, "body": str(body or "").strip()[:COMMENT_CHARS], "at": at}
                         for a, body, at in comments if (at or 0) >= (lo if i else 0) and (at or 0) < t1],
            "attachments": [{"name": n, "at": at} for n, at in attach if (at or 0) >= (lo if i else 0) and (at or 0) < t1],
        })
    return out
