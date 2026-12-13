"""Retro report: the input for improving planning over time.

Reads the plan's journal (see journal.py) and reports, for every finished leaf:
size, first-active -> done elapsed, splits, checks that fired and later cleared.
When the journal has `run.finished` / `owner.action` events (journal.py) the elapsed
time is split into worker time (run start -> end) and review wait (run end -> owner
decision), because `done` is only set at owner accept and the plain window would count
the owner's wait as work. Journals without those events report as before.
Plus size calibration (median elapsed per size) and the predicted hard code
clashes compared against which nodes were actually running at the same time.
`ledger()` answers the cost question instead: per task, builder rounds and how long
they ran, review calls, rate-limit waits, send-backs and auto-retries, and the plan
totals. The per-role block totals the journal's `run.finished` events over every run
(builds, reviews, reworks, retries): tokens in/out, cache reads, tool calls, cost and
worker wall time (rate-limit waits excluded). Its `by_role` block regroups the build
cards by the `task_role` their dispatch froze (see `ledger_by_role`): rounds, worker
time, tokens, the cost of the runs whose own session was billed per call, and the share
of that time that ran on local billing. Read-only: it changes nothing.
"""
from __future__ import annotations

import statistics
from collections import defaultdict

from . import journal, memory
from . import service as svc

DONE = {"done", "dropped"}


def _tally(entries: list[dict]):
    """Fold journal entries into per-node transition / split / check tallies."""
    trans: dict[str, list[tuple[float, str | None, str | None]]] = defaultdict(list)
    splits: dict[str, int] = defaultdict(int)
    fired: dict[str, set[str]] = defaultdict(set)
    cleared: dict[str, set[str]] = defaultdict(set)
    for e in entries:
        ts = float(e.get("ts") or 0)
        for s in e.get("statuses") or []:
            if isinstance(s, dict) and s.get("node"):
                trans[s["node"]].append((ts, s.get("from"), s.get("to")))
        for op in e.get("ops") or []:
            if not isinstance(op, dict):
                continue
            if op.get("op") == "add" and op.get("parent"):
                splits[op["parent"]] += 1
            elif op.get("op") == "split" and op.get("node"):
                splits[op["node"]] += 1
        eff = e.get("effects") or {}
        for lst, bucket in ((eff.get("new_checks"), fired), (eff.get("cleared_checks"), cleared)):
            for c in lst or []:  # check refs are "code:node"
                code, _sep, nid = str(c).rpartition(":")
                if nid:
                    bucket[nid].add(code or str(c))
    return trans, splits, fired, cleared


def _window(trans_list: list[tuple[float, str | None, str | None]]) -> tuple[float | None, float | None]:
    """First ->active to the first ->done after it; (None, None) if never both."""
    ts = sorted(trans_list, key=lambda x: x[0])
    start = next((t for t, _f, to in ts if to == "active"), None)
    if start is None:
        return None, None
    end = next((t for t, _f, to in ts if t >= start and to in DONE), None)
    return start, end


def _runs_and_reviews(entries: list[dict]):
    """Per node: distinct worker runs [(start, end)] and owner decisions [(ts, action, latency_s)]."""
    runs: dict[str, dict[tuple, tuple[float, float]]] = defaultdict(dict)
    owner: dict[str, list[tuple[float, str, float | None]]] = defaultdict(list)
    for e in entries:
        kind, nid = journal.kind_of(e), e.get("node")
        if not nid:
            continue
        if kind == "run.finished":
            try:
                s_, e_ = float(e["started_at"]), float(e["ended_at"])
            except (KeyError, TypeError, ValueError):
                continue
            if e_ >= s_:
                runs[nid][(e.get("card"), e_)] = (s_, e_)
        elif kind == "owner.action":
            lat = e.get("latency_s")
            owner[nid].append((float(e.get("ts") or 0), str(e.get("action")),
                               float(lat) if isinstance(lat, (int, float)) else None))
    return {n: sorted(r.values()) for n, r in runs.items()}, owner


def _split_times(runs: list[tuple[float, float]], decisions: list[tuple[float, str, float | None]]):
    """(worker_s, review_wait_s); either is None when the events to measure it are missing."""
    worker = round(sum(e - s for s, e in runs), 1) if runs else None
    waits = []
    for ts, _action, lat in decisions:
        if lat is not None:
            waits.append(lat)
        else:
            prior = [e for _s, e in runs if e <= ts]
            if prior:
                waits.append(ts - max(prior))
    return worker, (round(sum(waits), 1) if waits else None)


def analyse(path: str) -> dict:
    """Report data for a plan from its current view plus its journal."""
    rel = svc._safe_rel(path)
    v = svc.view(rel, overlays=False)
    return collect(v, journal.read_entries(rel))


def collect(v: dict, entries: list[dict]) -> dict:
    trans, splits, fired, cleared = _tally(entries)

    def reached_done(nid: str) -> bool:
        return any(to in DONE for _t, _f, to in trans.get(nid, []))

    runs, owner = _runs_and_reviews(entries)
    rows = []
    for n in v["nodes"]:
        if n["children"] or n["id"] == v["root"]:
            continue
        if n["eff"] not in DONE and not reached_done(n["id"]):
            continue
        start, end = _window(trans.get(n["id"], []))
        worker_s, review_wait_s = _split_times(runs.get(n["id"], []), owner.get(n["id"], []))
        rows.append({
            "id": n["id"], "title": n["title"], "size": n["size"] or "-",
            "elapsed_s": round(end - start, 1) if start is not None and end is not None else None,
            "worker_s": worker_s, "review_wait_s": review_wait_s,
            "splits": splits.get(n["id"], 0),
            "checks_fired": sorted(fired.get(n["id"], ())),
            "checks_cleared": sorted(cleared.get(n["id"], ())),
        })

    bysize: dict[str, list[float]] = defaultdict(list)
    for r in rows:
        t = r["worker_s"] if r["worker_s"] is not None else r["elapsed_s"]  # worker time when measured
        if t is not None and r["size"] != "-":
            bysize[r["size"]].append(t)
    calibration = {s: {"median_s": statistics.median(vals), "n": len(vals)}
                   for s, vals in sorted(bysize.items())}

    predicted = [{"a": c["a"], "b": c["b"], "files": c["files"]}
                 for c in v["conflicts"] if c["kind"] == "hard"]

    # Concurrency: a node with journaled worker runs counts only while a worker ran (the active -> done
    # window includes the owner's review wait); other nodes fall back to that window.
    windows: dict[str, list[tuple[float, float]]] = {}
    for nid, tr in trans.items():
        s_, e_ = _window(tr)
        if s_ is not None and e_ is not None and e_ > s_:
            windows[nid] = [(s_, e_)]
    for nid, rs in runs.items():
        if rs:
            windows[nid] = list(rs)
    concurrent = []
    ids = sorted(windows)
    for i, a in enumerate(ids):
        for b in ids[i + 1:]:
            if any(a1 < b2 and b1 < a2 for a1, a2 in windows[a] for b1, b2 in windows[b]):
                concurrent.append({"a": a, "b": b})
    pred_pairs = {frozenset((p["a"], p["b"])) for p in predicted}
    both = [p for p in concurrent if frozenset((p["a"], p["b"])) in pred_pairs]

    return {"plan": v["path"], "title": v["title"], "entries": len(entries), "leaves": rows,
            "calibration": calibration, "predicted_clashes": predicted,
            "concurrent_pairs": concurrent, "predicted_and_concurrent": both}


def _dur(s: float | None) -> str:
    if s is None:
        return "no journal record"
    s = int(round(s))
    if s < 60:
        return f"{s}s"
    if s < 3600:
        return f"{s // 60}m"
    return f"{s // 3600}h {(s % 3600) // 60}m"


def lessons(path: str) -> dict:
    """Repo-card lessons for the owner: what the journal proposes, what was approved, where the card lives."""
    return memory.lessons(svc._safe_rel(path))


def report(path: str) -> str:
    d = analyse(path)
    out = [f"Retro: {d['title']} ({d['plan']})", f"{d['entries']} journal entries."]

    out.append("\nFinished tasks (size, first active -> done, splits, checks fired/cleared):")
    if not d["leaves"]:
        out.append("- none finished yet")
    for r in d["leaves"]:
        bits = [f"- {r['title']} [{r['id']}] size {r['size']}: {_dur(r['elapsed_s'])}"]
        if r["worker_s"] is not None or r["review_wait_s"] is not None:
            bits[0] += (f" (worker {_dur(r['worker_s'])}" if r["worker_s"] is not None else " (worker not recorded")
            bits[0] += f", review wait {_dur(r['review_wait_s'])})" if r["review_wait_s"] is not None else ")"
        if r["splits"]:
            bits.append(f"split into {r['splits']}")
        if r["checks_fired"]:
            bits.append("checks fired: " + ", ".join(r["checks_fired"]))
        if r["checks_cleared"]:
            bits.append("checks cleared: " + ", ".join(r["checks_cleared"]))
        out.append("; ".join(bits))

    out.append("\nSize calibration (median worker time where journaled, else active -> done):")
    if not d["calibration"]:
        out.append("- nothing to calibrate yet: no finished task has both a size and journal timings")
    for s, c in d["calibration"].items():
        out.append(f"- {s}: {_dur(c['median_s'])} (median of {c['n']})")

    out.append(f"\nPredicted hard clashes: {len(d['predicted_clashes'])}")
    for p in d["predicted_clashes"]:
        out.append(f"- {p['a']} x {p['b']} on {', '.join(p['files'][:3])}")
    out.append(f"Actually ran concurrently: {len(d['concurrent_pairs'])}")
    for p in d["concurrent_pairs"]:
        out.append(f"- {p['a']} x {p['b']}")
    out.append(f"Clash predictions that matched reality: {len(d['predicted_and_concurrent'])}"
               f"/{len(d['predicted_clashes'])} predicted")

    out.append("\nRepo-card lessons (retro proposes; the owner approves before anything is written):")
    les = memory.lessons(d["plan"])
    if not les["proposed"] and not les["approved"]:
        out.append("- nothing proposed yet")
    for x in les["proposed"]:
        src = ", ".join(b for b in (f"task {x['node']}" if x["node"] else "", x["card"] or "") if b)
        out.append(f"- PROPOSED: {x['lesson']}" + (f" ({src})" if src else "")
                   + f" [approve {x['ref']}]")
    for x in les["approved"]:
        out.append(f"- approved: {x['lesson']} (by {x['actor'] or '?'})")
    out.append(f"repo card: {les['card'] or 'none (no repo set on this plan)'}")
    return "\n".join(out)


# ---------------------------------------------------------------------- ledger --
# Kinds that mark a builder card as over: the fallback window for a card with no
# Kanban run rows is dispatch -> the node's earliest later event of these.
LEDGER_END_KINDS = frozenset({"run.finished", "verify.result", "review.verdict", "decision.made",
                              "factory.landed", "factory.rework", "owner.action"})


def work_wait(rows: list[dict]) -> tuple[float, float, int]:
    # a rate-limited attempt costs the wall time until the next attempt starts, not just its own minute
    work = waits = 0.0
    waits_n = 0
    rows = sorted((r for r in rows if r.get("started_at") is not None and r.get("ended_at") is not None
                   and float(r["ended_at"]) >= float(r["started_at"])), key=lambda r: float(r["started_at"]))
    for i, r in enumerate(rows):
        s_, e_ = float(r["started_at"]), float(r["ended_at"])
        if str(r.get("outcome") or "") == "rate_limited":
            nxt = float(rows[i + 1]["started_at"]) if i + 1 < len(rows) else e_
            waits += max(e_, nxt) - s_
            waits_n += 1
        else:
            work += e_ - s_
    return work, waits, waits_n


def ledger(path: str) -> dict:
    """Ledger data: what the build loop cost per task, plus plan totals (see render_ledger)."""
    rel = svc._safe_rel(path)
    v = svc.view(rel, overlays=False)
    return collect_ledger(v, journal.read_entries(rel))


def collect_ledger(v: dict, entries: list[dict]) -> dict:
    """Fold the plan's journal (+ Kanban run rows when readable) into per-task cost rows."""
    from . import overlays as ov
    cards: dict[str, dict[str, list[str]]] = defaultdict(lambda: {"build": [], "review": []})
    disp_at: dict[str, float] = {}                       # card -> its card.dispatched ts
    jr_runs: dict[str, list[tuple[float, float, str]]] = defaultdict(list)  # card -> (start, end, outcome)
    node_ends: dict[str, list[float]] = defaultdict(list)  # node -> ts of loop-over events (fallback window)
    verdicts: dict[str, int] = defaultdict(int)
    owner_rounds: dict[str, int] = defaultdict(int)
    auto_retries: dict[str, int] = defaultdict(int)
    landed_at: dict[str, float] = defaultdict(float)
    undone_at: dict[str, float] = defaultdict(float)
    last_dec: dict[str, tuple[float, str, str]] = {}     # node -> (ts, action, tier) of the newest decision
    roles: dict[str, dict] = defaultdict(lambda: {"runs": 0, "tokens_in": 0, "tokens_out": 0,
                                                  "cache_reads": 0, "tool_calls": 0, "wall_s": 0.0, "wait_s": 0.0})
    cost_by_role: dict[str, float] = defaultdict(float)   # per-role cost_usd total (run.finished entries)
    for e in entries:
        kind, nid, ts, card = journal.kind_of(e), e.get("node"), float(e.get("ts") or 0), e.get("card")
        if kind == "card.dispatched" and card and nid:
            bucket = "review" if e.get("role") == "review" else "build"
            if card not in cards[nid][bucket]:           # an idempotent re-dispatch journals twice; count once
                cards[nid][bucket].append(card)
                disp_at.setdefault(card, ts)
        elif kind == "run.finished":
            role = str(e.get("role") or "?")
            r = roles[role]
            r["runs"] += 1
            for f in ("tokens_in", "tokens_out", "cache_reads", "tool_calls"):  # cache_reads stays its own counter
                val = e.get(f)
                if isinstance(val, (int, float)) and not isinstance(val, bool):
                    r[f] += int(val)
            cost = e.get("cost_usd")
            if isinstance(cost, (int, float)) and not isinstance(cost, bool):
                cost_by_role[role] += float(cost)
            try:
                s_, e_ = float(e["started_at"]), float(e["ended_at"])
            except (KeyError, TypeError, ValueError):
                pass
            else:
                if card:
                    jr_runs[card].append((s_, e_, str(e.get("outcome") or "")))
                if e_ >= s_:
                    # rate-limit waits are not worker time (the same split work_wait does)
                    if str(e.get("outcome") or "") == "rate_limited":
                        r["wait_s"] += e_ - s_
                    else:
                        r["wall_s"] += e_ - s_
        elif kind == "review.verdict" and nid:
            verdicts[nid] += 1
        elif kind == "factory.rework" and nid:
            if e.get("reason_by") == "owner":
                owner_rounds[nid] += 1
            elif e.get("reason_by") == "checks":
                auto_retries[nid] += 1
        elif kind == "factory.landed" and nid:
            landed_at[nid] = max(landed_at[nid], ts)
        elif kind == "factory.undone" and nid:
            undone_at[nid] = max(undone_at[nid], ts)
        elif kind == "decision.made" and nid and ts >= last_dec.get(nid, (float("-inf"),))[0]:
            last_dec[nid] = (ts, str(e.get("action") or ""), str(e.get("tier") or ""))
        if nid and kind in LEDGER_END_KINDS:
            node_ends[nid].append(ts)

    all_cards = sorted({c for d in cards.values() for lst in d.values() for c in lst})
    kan_runs = ov.kanban_runs(all_cards) if all_cards else {}
    build_all = sorted({c for d in cards.values() for c in d["build"]})
    kan_info = ov.kanban_lookup(build_all) if build_all else {}

    tasks = []
    for n in v["nodes"]:
        if n["children"] or n["id"] == v["root"] or n.get("kind") in ("decision", "gate", "milestone"):
            continue  # human-owned nodes have no build loop to cost (same rule as factory.pipelines)
        nid = n["id"]
        cs = cards.get(nid, {"build": [], "review": []})
        work, source = 0.0, None
        for c in cs["build"]:
            if kan_runs.get(c):
                w, _, _ = work_wait(kan_runs[c])
                work += w
                source = "kanban"
            elif c in disp_at:                           # journal: run rows first, then the dispatch -> end window
                if jr_runs.get(c):
                    work += sum(max(0.0, e_ - s_) for s_, e_, o in jr_runs[c] if o != "rate_limited")
                else:
                    ends = [t for t in node_ends.get(nid, []) if t >= disp_at[c]]
                    if not ends:
                        continue                         # still with a worker: nothing to bill yet
                    work += min(ends) - disp_at[c]
                if source != "kanban":
                    source = "journal"
        rl_n = rl_s = 0
        node_cards = cs["build"] + cs["review"]
        if any(kan_runs.get(c) for c in node_cards):     # Kanban attempts are the source of truth when present
            _, waits, waits_n = work_wait([r for c in node_cards for r in kan_runs.get(c, [])])
            rl_n, rl_s = waits_n, waits
        else:
            for c in node_cards:
                for s_, e_, o in jr_runs.get(c, []):
                    if o == "rate_limited":
                        rl_n += 1
                        rl_s += max(0.0, e_ - s_)
        landed = landed_at.get(nid, 0.0) > undone_at.get(nid, 0.0) or n["eff"] in DONE
        dec = last_dec.get(nid)
        stopped = not landed and dec is not None and (dec[1] == "stop" or dec[2] == "T3")
        tasks.append({
            "id": nid, "title": n["title"], "size": n["size"],
            "builder_rounds": len(cs["build"]),
            "builder_s": round(work, 1) if source else None, "builder_source": source,
            "review_calls": len(cs["review"]) or verdicts.get(nid, 0),
            "rate_limit_runs": rl_n, "rate_limit_s": round(rl_s, 1),
            "owner_rounds": owner_rounds.get(nid, 0), "auto_retries": auto_retries.get(nid, 0),
            "screenshots": sum(str((kan_info.get(c) or {}).get("result") or "").lower().count(".png")
                               for c in cs["build"]),
            "state": "landed" if landed else "stopped" if stopped else "in progress",
        })
    totals = {"tasks": len(tasks)}
    for k in ("builder_rounds", "builder_s", "review_calls", "rate_limit_runs", "rate_limit_s",
              "owner_rounds", "auto_retries", "screenshots"):
        totals[k] = round(sum(t[k] or 0 for t in tasks), 1)
    totals["states"] = {s: sum(1 for t in tasks if t["state"] == s)
                        for s in ("landed", "stopped", "in progress")}
    # Token/wall totals span every journaled run — builds, reviews, reworks and retries, not only the
    # final run — grouped by the profile that ran.
    role_totals = {role: {**vals, "wall_s": round(vals["wall_s"], 1), "wait_s": round(vals["wait_s"], 1)}
                   for role, vals in sorted(roles.items())}
    for k in ("tokens_in", "tokens_out", "cache_reads", "tool_calls"):
        totals[k] = sum(v[k] for v in role_totals.values())
    totals["worker_wall_s"] = round(sum(v["wall_s"] for v in role_totals.values()), 1)
    totals["worker_wait_s"] = round(sum(v["wait_s"] for v in role_totals.values()), 1)
    costs = {role: round(v, 4) for role, v in sorted(cost_by_role.items())}
    totals["cost_usd"] = round(sum(costs.values()), 4)
    return {"plan": v["path"], "title": v["title"], "tasks": tasks, "totals": totals,
            "roles": role_totals, "costs": costs, "by_role": ledger_by_role(v, entries)}


def _build_cards(entries: list[dict]) -> tuple[dict[str, str], dict[str, str]]:
    """(card -> task_role, card -> board) for the build cards the journal dispatched.

    `task_role` is the role frozen on the card's `card.dispatched` entry (journal.card_dispatched) -- the
    ledger groups by it, because that entry's own `role` key keeps meaning the run kind. An entry written
    before roles existed carries none, and its card counts as builder work (roles.BUILDER); a review card
    (run kind 'review') is not build work and is left out. The board is whatever entry for the card names
    one, so each run's session can be found (see `_run_session_kind`).
    """
    from . import roles
    task_of: dict[str, str] = {}
    boards: dict[str, str] = {}
    for e in entries:
        card = str(e.get("card") or "")
        if not card:
            continue
        if e.get("board"):
            boards.setdefault(card, str(e["board"]))
        if journal.kind_of(e) == "card.dispatched" and e.get("role") != "review":
            task_of[card] = str(e.get("task_role") or "").strip() or roles.BUILDER
    return task_of, boards


def _run_session_kind(runs: list[dict], profile: str, ended: float) -> str:
    """The billing kind of the session behind ONE run, or 'unknown' when it cannot be read.

    The run's board row (matched on its end time) names its session in `task_runs.metadata`
    (`worker_session_id`, the field journal._run_usage reads), and that session's own row decides the
    kind -- so a subscription profile's OpenRouter fallback run counts as the per_call work it really
    was. A ledger must never fail on billing: a missing board, row or session is 'unknown'.
    """
    from . import billing
    sid = ""
    for r in runs:
        try:
            if float(r.get("ended_at") or 0) != ended:
                continue
        except (TypeError, ValueError):
            continue
        meta = r.get("metadata")
        sid = str((meta or {}).get("worker_session_id") or "")
        break
    return billing.session_kind_for(profile, sid) if sid else billing.UNKNOWN


def ledger_by_role(v: dict, entries: list[dict]) -> dict:
    """Per-task-role ledger: rounds, worker time, tokens and (where billed) cost, plus the local share.

    Build cards are grouped by the `task_role` their dispatch froze, so work sent before roles existed is
    one 'builder' row. A role's `cost_usd` is the `cost_usd` of its runs whose OWN session was billed per
    call (`billing.session_kind`), so a subscription role's fallback run is counted as what it really
    was; it is None -- never 0, which would read as free work -- for a role with no per_call run.
    `fallback_runs` counts the role's runs that fell back to a paid provider (a per_call session on a
    profile that is not itself per_call), `tokens` is the run's tokens in plus out, and `local_share` is
    the share of the grouped worker time (rate-limit waits excluded, the same split the per-role block
    makes) that ran on local billing, 0.0 when no time was measured.
    """
    from . import billing
    from . import overlays as ov
    cards, boards = _build_cards(entries)
    roles: dict[str, dict] = {name: {"name": name, "rounds": 0, "worker_seconds": 0.0, "tokens": 0,
                                     "cost_usd": None, "fallback_runs": 0}
                              for name in set(cards.values())}
    for name in cards.values():
        roles[name]["rounds"] += 1
    card_runs: dict[str, list[dict]] = {}
    profile_kind: dict[str, str] = {}
    paid: set[str] = set()
    local_s = total_s = 0.0
    for e in entries:
        if journal.kind_of(e) != "run.finished":
            continue
        card = str(e.get("card") or "")
        name = cards.get(card)
        if name is None:
            continue                       # a review run, or one no build dispatch claims
        profile = str(e.get("role") or "")
        if card not in card_runs:
            board = boards.get(card) or str(e.get("board") or "")
            card_runs[card] = ov.card_runs(board, card) if board else []
        kind = _run_session_kind(card_runs[card], profile, float(e.get("ended_at") or 0))
        row = roles[name]
        try:
            s_, e_ = float(e["started_at"]), float(e["ended_at"])
        except (KeyError, TypeError, ValueError):
            pass                             # no times journaled: no worker time to add
        else:
            if e_ >= s_ and str(e.get("outcome") or "") != "rate_limited":
                seconds = e_ - s_            # a rate-limited attempt is wait, not worker time
                row["worker_seconds"] += seconds
                total_s += seconds
                if kind == billing.LOCAL:
                    local_s += seconds
        for f in ("tokens_in", "tokens_out"):
            val = e.get(f)
            if isinstance(val, (int, float)) and not isinstance(val, bool):
                row["tokens"] += int(val)
        if kind == billing.PER_CALL:
            val = e.get("cost_usd")
            row["cost_usd"] = (row["cost_usd"] or 0.0) + (
                float(val) if isinstance(val, (int, float)) and not isinstance(val, bool) else 0.0)
            paid.add(name)
            if profile not in profile_kind:
                profile_kind[profile] = billing.billing_for_profile(profile)
            if profile_kind[profile] != billing.PER_CALL:
                row["fallback_runs"] += 1   # a paid session on a profile that is not per_call: a fallback
    out = []
    for name in sorted(roles):
        row = roles[name]
        row["worker_seconds"] = round(row["worker_seconds"], 1)
        row["cost_usd"] = round(row["cost_usd"], 4) if name in paid else None
        out.append(row)
    return {"roles": out, "local_share": round(local_s / total_s, 4) if total_s else 0.0}


def render_ledger(d: dict) -> str:
    head = ["TASK", "ROUNDS", "BUILDER", "REVIEWS", "RATE-LIMIT", "OWNER", "RETRIES", "SHOTS", "STATE"]

    def _rl(n, s):
        return "-" if not n else f"{n} x {_dur(s)}"

    rows = [[f"{t['title']} [{t['id']}]", str(t["builder_rounds"]),
             _dur(t["builder_s"]) if t["builder_s"] is not None else "-",
             str(t["review_calls"]), _rl(t["rate_limit_runs"], t["rate_limit_s"]),
             str(t["owner_rounds"]), str(t["auto_retries"]), str(t["screenshots"]), t["state"]]
            for t in d["tasks"]]
    tot = d["totals"]
    st = tot["states"]
    rows.append(["TOTAL", str(tot["builder_rounds"]), _dur(tot["builder_s"]), str(tot["review_calls"]),
                 _rl(tot["rate_limit_runs"], tot["rate_limit_s"]), str(tot["owner_rounds"]),
                 str(tot["auto_retries"]), str(tot["screenshots"]),
                 ", ".join(f"{st[s]} {s}" for s in ("landed", "stopped", "in progress") if st[s])])
    w = [max(len(r[i]) for r in [head] + rows) for i in range(len(head))]
    line = lambda r: "  ".join((r[i].ljust(w[i]) if i in (0, len(head) - 1) else r[i].rjust(w[i]))  # noqa: E731
                               for i in range(len(r))).rstrip()
    out = [f"Ledger: {d['title']} ({d['plan']})", line(head)] + [line(r) for r in rows]
    if any(t["builder_source"] == "journal" for t in d["tasks"]):
        out.append("builder time for some tasks falls back to journal timestamps (no Kanban run rows)")
    roles = d.get("roles") or {}
    if roles:
        out.append("")
        out.append("Per-role totals (every worker run, incl. rework and retries):")
        costs = d.get("costs") or {}
        for role, r in roles.items():
            bits = [f"- {role}: {r['runs']} runs, {r['tokens_in']:,} tokens in / {r['tokens_out']:,} out",
                    f"cache reads {r['cache_reads']:,}", f"{r['tool_calls']} tool calls",
                    f"wall {_dur(r['wall_s'])}", f"cost ${costs.get(role, 0.0):.4f}"]
            if r["wait_s"]:
                bits.append(f"rate-limit waits {_dur(r['wait_s'])}")
            out.append(", ".join(bits))
        t = d["totals"]
        out.append(f"TOTAL: {t['tokens_in']:,} tokens in / {t['tokens_out']:,} out, "
                   f"cache reads {t['cache_reads']:,}, worker wall {_dur(t['worker_wall_s'])}, "
                   f"cost ${t.get('cost_usd', 0.0):.4f}")
    by_role = d.get("by_role") or {}
    if by_role.get("roles"):
        out.append("")
        out.append("By task role (build cards, grouped by the role each was sent on):")
        for r in by_role["roles"]:
            cost = (f"cost ${r['cost_usd']:.4f}" if r["cost_usd"] is not None
                    else "no per-call cost")
            line = (f"- {r['name']}: {r['rounds']} round{'' if r['rounds'] == 1 else 's'}, "
                    f"{_dur(r['worker_seconds'])} worker, {r['tokens']:,} tokens, {cost}")
            if r["fallback_runs"]:
                line += f", {r['fallback_runs']} fallback run{'' if r['fallback_runs'] == 1 else 's'}"
            out.append(line)
        out.append(f"Local share of worker time: {float(by_role.get('local_share') or 0.0) * 100:.1f}%")
    return "\n".join(out)
