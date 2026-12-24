"""Read-only live overlays joined onto plan nodes: Kanban, git, Graphify.

Nothing here writes to the repo, the Kanban databases or the vault.
"""
from __future__ import annotations

import hashlib
import json
import re
import os
import shlex
import sqlite3
import subprocess
import sys
import time
from collections import defaultdict
from functools import lru_cache
from pathlib import Path, PurePosixPath

HERMES = Path(os.environ.get("HERMES_HOME", "~/.hermes")).expanduser()
GRAPHIFY_CACHE = Path(os.environ.get("PLANGRAPH_GRAPHIFY_CACHE", "~/.cache/graphify")).expanduser()
CODE_RELS = {"calls", "uses", "imports", "imports_from", "inherits", "indirect_call", "references"}


# ---------------------------------------------------------------- Kanban -----
def kanban_dbs() -> list[tuple[str, Path]]:
    out = []
    root = HERMES / "kanban.db"
    if root.is_file():
        out.append(("default", root))
    bdir = HERMES / "kanban" / "boards"
    try:
        for b in sorted(bdir.iterdir()) if bdir.is_dir() else []:
            db = b / "kanban.db"
            if db.is_file():
                out.append((b.name, db))
    except OSError:  # no Hermes (or unreadable): there are simply no boards to show
        pass
    return out


def kanban_lookup(card_ids: list[str]) -> dict[str, dict]:
    want = {c.strip() for c in card_ids if c and c.strip().startswith("t_")}
    found: dict[str, dict] = {}
    if not want:
        return found
    for board, db in kanban_dbs():
        rest = want - set(found)
        if not rest:
            break
        try:
            con = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=2)
            q = ",".join("?" * len(rest))
            rows = con.execute(
                f"select id,title,status,assignee,branch_name,completed_at,started_at,result from tasks where id in ({q})",
                list(rest)).fetchall()
            for r in rows:
                run = con.execute(
                    "select status,outcome,summary,ended_at,started_at from task_runs where task_id=? order by id desc limit 1",
                    (r[0],)).fetchone()
                found[r[0]] = {
                    "board": board, "title": r[1], "status": r[2], "assignee": r[3], "branch": r[4],
                    "completed_at": r[5], "started_at": r[6],
                    "result": (r[7] or "")[:2000],
                    "last_run": {"status": run[0], "outcome": run[1], "summary": (run[2] or "")[:2000],
                                 "ended_at": run[3], "started_at": run[4]} if run else None,
                }
            con.close()
        except sqlite3.Error as e:
            found.setdefault("_errors", {})[board] = str(e)  # type: ignore[index]
    return found


def kanban_runs(card_ids: list[str]) -> dict[str, list[dict]]:
    """Every run attempt per card (`task_runs` has one row per attempt), read-only, oldest first.
    Cards on no board are absent; an unreadable board is skipped (the ledger falls back to journal times)."""
    want = {c.strip() for c in card_ids if c and c.strip().startswith("t_")}
    found: dict[str, list[dict]] = {}
    if not want:
        return found
    for _board, db in kanban_dbs():
        try:
            con = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=2)
            q = ",".join("?" * len(want))
            rows = con.execute(
                f"select task_id,status,outcome,started_at,ended_at from task_runs where task_id in ({q}) order by id",
                list(want)).fetchall()
            con.close()
        except sqlite3.Error:
            continue
        for tid, status, outcome, started, ended in rows:
            found.setdefault(tid, []).append({"status": status, "outcome": outcome or status,
                                              "started_at": started, "ended_at": ended})
    return found


def kanban_card_detail(card_id: str) -> dict | None:
    """Everything the timeline needs from one card, read-only: full result text (the longer of the task
    result and the newest run summary, since `result` is often just a first line), every run attempt,
    comments and attachment names. None when no readable board has the card. Missing comment or
    attachment tables (older boards) just give empty lists."""
    card_id = (card_id or "").strip()
    if not card_id.startswith("t_"):
        return None
    for _board, db in kanban_dbs():
        try:
            con = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=2)
        except sqlite3.Error:
            continue
        try:
            r = con.execute("select result,status from tasks where id=?", (card_id,)).fetchone()
            if r is None:
                continue
            text = r[0] or ""
            runs = [{"status": a, "outcome": b or a, "started_at": c, "ended_at": d, "summary": e or ""}
                    for a, b, c, d, e in con.execute(
                        "select status,outcome,started_at,ended_at,summary from task_runs where task_id=? order by id",
                        (card_id,))]
            full = next((x["summary"] for x in reversed(runs) if x["summary"].strip()), "")
            if len(full.strip()) > len(text.strip()):
                text = full
            out = {"board": _board, "status": r[1], "text": text, "runs": runs, "comments": [], "attachments": []}
            for key, sql in (("comments", "select author,body,created_at from task_comments where task_id=? order by id"),
                             ("attachments", "select filename,created_at from task_attachments where task_id=? order by id")):
                try:
                    out[key] = [list(x) for x in con.execute(sql, (card_id,))]
                except sqlite3.Error:
                    pass
            return out
        except sqlite3.Error:
            continue
        finally:
            con.close()
    return None


# Kanban event kinds -> the normalised kind plangraph reasons about. Everything else (heartbeat, claimed,
# commented, attached ...) is noise for the reconciler and is dropped. `spawn_auto_blocked` is the old name
# of `gave_up`; `block_loop_detected` is how Kanban says "routed to triage" (a same-reason re-block loop).
_EVENT_KINDS = {
    "review_requested": "review_requested", "changes_requested": "changes_requested",
    "completed": "completed", "blocked": "blocked", "gave_up": "gave_up", "spawn_auto_blocked": "gave_up",
    "crashed": "crashed", "timed_out": "crashed", "block_loop_detected": "routed_to_triage",
    "unblocked": "unblocked", "scheduled": "scheduled",
}


def _ro(db: Path) -> sqlite3.Connection:
    return sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=2)


def _board_db(board: str) -> Path | None:
    return next((db for name, db in kanban_dbs() if name == board), None)


def _json_obj(text) -> dict:
    try:
        v = json.loads(text) if text else {}
    except (TypeError, ValueError):
        return {}
    return v if isinstance(v, dict) else {}


def _normalise_event(board: str, row: tuple) -> dict | None:
    eid, card, run_id, raw_kind, payload, at = row
    kind = _EVENT_KINDS.get(raw_kind)
    if kind is None:
        return None
    p = _json_obj(payload)
    out = {"id": eid, "board": board, "card": card, "kind": kind, "raw_kind": raw_kind, "run_id": run_id, "at": at,
           "reason": "", "summary": ""}
    if kind in ("blocked", "routed_to_triage"):
        out["block_kind"] = p.get("kind")
        out["reason"] = str(p.get("reason") or "")
    elif kind == "gave_up":
        out["reason"] = str(p.get("error") or p.get("reason") or "")
        out["failures"] = p.get("failures")
    elif kind == "crashed":
        out["cause"] = raw_kind  # crashed | timed_out
        out["reason"] = str(p.get("error") or p.get("reason") or "")
    elif kind == "changes_requested":
        out["reason"] = str(p.get("reason") or "")
        out["implementer"], out["reviewer"] = p.get("implementer"), p.get("reviewer")
    elif kind == "review_requested":
        out["summary"] = str(p.get("summary") or "")
        out["implementer"], out["reviewer"] = p.get("implementer"), p.get("reviewer")
    elif kind == "completed":
        out["summary"] = str(p.get("summary") or "")
    elif kind == "scheduled":
        out["reason"] = str(p.get("reason") or "")
    return out


def card_events(board: str, card_ids: list[str], since_id: int = 0) -> list[dict]:
    """Normalised lifecycle events for `card_ids` on `board` with id > `since_id`, oldest first (read-only).

    `since_id` is the cursor: keep the last returned `id` and pass it next time. Kinds: review_requested,
    changes_requested, completed, blocked (+`block_kind`), gave_up, crashed (+`cause`: crashed|timed_out),
    routed_to_triage, unblocked, scheduled. Unknown board, unreadable db or no cards give []."""
    want = sorted({c.strip() for c in card_ids or [] if c and c.strip()})
    db = _board_db(board)
    if not want or db is None:
        return []
    raw = sorted(_EVENT_KINDS)
    try:
        con = _ro(db)
        try:
            rows = con.execute(
                f"select id,task_id,run_id,kind,payload,created_at from task_events where id>? "
                f"and task_id in ({','.join('?' * len(want))}) and kind in ({','.join('?' * len(raw))}) order by id",
                [int(since_id or 0), *want, *raw]).fetchall()
        finally:
            con.close()
    except sqlite3.Error:
        return []
    return [e for e in (_normalise_event(board, r) for r in rows) if e]


def card_runs(board: str, card_id: str) -> list[dict]:
    """Every run attempt of one card on `board`, oldest first (read-only): profile, status, outcome, times,
    summary, metadata (parsed) and error. A run still going has outcome "running"."""
    db = _board_db(board)
    if db is None or not (card_id or "").strip():
        return []
    try:
        con = _ro(db)
        try:
            rows = con.execute(
                "select id,profile,status,outcome,started_at,ended_at,summary,metadata,error from task_runs "
                "where task_id=? order by id", (card_id.strip(),)).fetchall()
        finally:
            con.close()
    except sqlite3.Error:
        return []
    return [{"id": i, "board": board, "card": card_id.strip(), "profile": prof, "status": st,
             "outcome": outcome or st, "started_at": s0, "ended_at": e0, "summary": summ or "",
             "metadata": _json_obj(meta), "error": err or ""}
            for i, prof, st, outcome, s0, e0, summ, meta, err in rows]


KANBAN_TO_PLAN = {"done": "done", "archived": "done", "running": "active", "ready": "next",
                  "todo": "next", "blocked": "blocked", "review": "review", "triage": "idea",
                  "scheduled": "next"}


# While a task has an open card (the card exists and the plan has not landed the task), the card owns the
# task's state: the plan's status:: is not written and the UI shows this instead. A finished card (done or
# archived) is still "review": the work is waiting to be landed, and only landing writes status:: done.
CARD_TO_EFF = {"running": "active", "review": "review", "done": "review", "archived": "review",
               "ready": "next", "todo": "next", "scheduled": "next", "blocked": "blocked", "triage": "idea"}
LANDED = ("done", "dropped")


def card_open(plan_status: str, card: dict | None) -> bool:
    """True when `card` (a kanban_lookup row) exists and the plan has not landed or dropped the task."""
    return bool(card) and not card.get("missing") and plan_status not in LANDED


def card_eff(card_status: str) -> str | None:
    """The status the UI shows for a task whose open card is in `card_status`."""
    return CARD_TO_EFF.get(card_status)


# ------------------------------------------------------------ subagents ------
# In-session subagents (delegate_task children) have no Kanban card and no git branch: the only
# handle a plan node can carry is `agent:: <delegation_id>`. The run's live status lives in the
# originating profile's state.db (`async_delegations`): 'running'/'finalizing' are in flight,
# every other existing state ('completed', 'error', 'unknown', ...) is finished, and a missing id
# (pruned after delivery, or never existed) is unknown. A finished or unknown run must never read
# as active — that is exactly what stalls a node as a live subagent.
ACTIVE_STATES = ("running", "finalizing")


def state_dbs(home: Path | str | None = None) -> list[Path]:
    """Candidate Hermes state.db files to read subagent runs from, read-only: the home's own db,
    the sibling profiles, and — when `home` is itself a profile dir (`<root>/profiles/<name>`) —
    the root home's db above the profiles folder. Profiles live at `<home>/profiles` for a root
    home and at `<home>/..` for a profile home. Own db first; duplicates (by realpath) dropped."""
    root = Path(home).expanduser() if home else HERMES
    cands = [root / "state.db"]
    profiles_dir = root.parent if root.parent.name == "profiles" else root / "profiles"
    if profiles_dir.is_dir():
        cands += sorted(b / "state.db" for b in profiles_dir.iterdir() if b.is_dir())
    if root.parent.name == "profiles":
        cands.append(root.parent.parent / "state.db")
    out: dict[str, Path] = {}
    for p in cands:
        if p.is_file():
            out[os.path.realpath(p)] = p
    return list(out.values())


def _subagent_summary(result_json: str | None) -> str:
    """Latest non-empty task summary in a delegation's result_json: one truncated display line."""
    v = _json_obj(result_json)
    results = v.get("results")
    if isinstance(results, list):
        for r in reversed(results):
            if isinstance(r, dict):
                s = " ".join(str(r.get("summary") or "").split())
                if s:
                    return s[:300]
    s = " ".join(str(v.get("summary") or "").split())
    return s[:300]


def agent_run(run_id: str | None, *, home: Path | str | None = None) -> dict:
    """Live status of a delegate_task run recorded on a plan node as `agent:: <run_id>`.

    Returns `{"id", "status", "state", "dispatched_at", "completed_at", "summary", "db"}` with
    `status` a distinct state per case:
      "active"   — the run exists and is in flight (state running|finalizing)
      "finished" — the run exists and is terminal (completed|error|unknown|any other existing state)
      "unknown"  — no readable state.db has the id (pruned, or never existed)
    Unreadable dbs and dbs without the table are skipped; a missing `async_delegations` table
    (older Hermes) degrades to unknown, never an error."""
    run_id = (run_id or "").strip()
    unknown = {"id": run_id, "status": "unknown", "state": None,
               "dispatched_at": None, "completed_at": None, "summary": "", "db": None}
    if not run_id:
        return unknown
    for db in state_dbs(home):
        try:
            con = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=2)
            row = con.execute(
                "select state, dispatched_at, completed_at, result_json "
                "from async_delegations where delegation_id=?", (run_id,)).fetchone()
            con.close()
        except sqlite3.Error:
            continue
        if row is None:
            continue
        state, dispatched_at, completed_at, result_json = row
        return {"id": run_id, "status": "active" if state in ACTIVE_STATES else "finished",
                "state": state, "dispatched_at": dispatched_at, "completed_at": completed_at,
                "summary": _subagent_summary(result_json), "db": str(db)}
    return unknown


# ------------------------------------------------------------------- git -----
def _git(repo: str, *args: str, timeout: int = 8) -> str | None:
    try:
        r = subprocess.run(["git", "-C", repo, *args], capture_output=True, text=True, timeout=timeout)
        return r.stdout.strip() if r.returncode == 0 else None
    except (subprocess.SubprocessError, OSError):
        return None


def git_overview(repo: str | None) -> dict | None:
    if not repo or not Path(repo).is_dir():
        return None
    head = _git(repo, "rev-parse", "--short", "HEAD")
    if head is None:
        return None
    branch = _git(repo, "branch", "--show-current") or "(detached)"
    main = next((b for b in ("main", "master") if _git(repo, "rev-parse", "--verify", "-q", b)), branch)
    dirty = _git(repo, "status", "--porcelain")
    return {"repo": repo, "head": head, "branch": branch, "main": main,
            "dirty_files": len([l for l in (dirty or "").splitlines() if l.strip()]),
            "head_time": int(_git(repo, "log", "-1", "--format=%ct") or 0)}


def _own_commits(repo: str, branch: str, main: str) -> int:
    """How many commits the branch made itself, as opposed to inheriting from main.

    Counted from the branch's own reflog — "commit" and "am" entries are per-ref, so
    main's history never pollutes them, and they survive a fast-forward landing
    (where the branch's tip becomes identical to main's). Only entries that are
    still reachable from the branch tip count: if the branch was reset back to
    main, the work is gone, so those commits leave the count with it.

    When there are no such entries at all (reflog gc'd, disabled, or a clone), a
    fresh branch is indistinguishable from a landed one; the only proof that
    survives is a non-ff merge commit on main whose parent is exactly the branch's
    tip. A fast-forward landing leaves no such trace and stays quiet — quiet beats
    a false drift flag.
    """
    if branch == main:
        return 0  # main itself has no commits of its own relative to main
    reflog = _git(repo, "reflog", "show", "--format=%H %gs", branch) or ""
    shas = set()
    for line in reflog.splitlines():
        sha, _, subject = line.partition(" ")
        if subject.startswith("commit") or subject.startswith("am:"):
            shas.add(sha)
    if shas:
        reachable = set((_git(repo, "rev-list", branch) or "").split())
        return len(shas & reachable)
    tip = _git(repo, "rev-parse", "--verify", "-q", branch)
    if not tip:
        return 0
    merges = _git(repo, "rev-list", "--merges", "--parents", main, f"^{branch}") or ""
    for line in merges.splitlines():
        parts = line.split()
        if len(parts) >= 2 and tip in parts[1:]:
            return 1
    return 0


def git_branch_state(repo: str, branch: str, main: str) -> dict:
    if not _git(repo, "rev-parse", "--verify", "-q", branch):
        return {"branch": branch, "exists": False}
    ahead = _git(repo, "rev-list", "--count", f"{main}..{branch}")
    behind = _git(repo, "rev-list", "--count", f"{branch}..{main}")
    # Merged = the branch has commits of its own, and main now contains all of the
    # branch's commits (ahead == 0). A fresh branch sits on main's tip, so ancestry
    # alone can't decide it; _own_commits decides from the branch's reflog, or from
    # the merge commit on main when the reflog is gone.
    own = _own_commits(repo, branch, main)
    merged = int(ahead or 0) == 0 and own > 0
    last = _git(repo, "log", "-1", "--format=%h %cr: %s", branch)
    return {"branch": branch, "exists": True, "ahead": int(ahead or 0), "behind": int(behind or 0),
            "merged": merged, "last": last}


def git_recent_changes(repo: str, anchors: list[str], since_epoch: float) -> list[str]:
    """Commits after `since_epoch` touching any anchor (code moved since the plan was edited)."""
    if not anchors:
        return []
    out = _git(repo, "log", f"--since=@{int(since_epoch)}", "--format=%h %cr: %s", "-n", "5", "--", *anchors)
    return [l for l in (out or "").splitlines() if l.strip()]


# ------------------------------------------------------------- co-change ------
# Zimmermann (TSE 2005): files that change together in real history are related,
# and top co-changed files predict each other well. That is the third clash signal
# (alongside file overlap and code-graph neighbours) — and it is SOFT: it informs
# clash ranking, it never blocks dispatch.

# content-changing statuses in `git log --name-status` (rename/copy carry both or the
# new side; type-only changes and pure merges carry no content edit of either file)
_CO_CHANGE_STATUS = "AMD"


def co_change(repo: str | None, files: list[str], *, now: float | None = None,
              half_life_days: float = 90.0, max_commits: int = 400,
              max_commit_files: int = 50, top_files: int = 3) -> dict:
    """Git co-change for `files` (code:: anchors: files or directories).

    Co-change comes from real shared commits — a single NON-MERGE commit that changed
    both files' content — never from a time window ("both changed within N days"). A
    merge, a rebase replay or a repo-wide reformat touches every file at once; counting
    it would turn every leaf pair into a co-change and flood the plan with soft clashes,
    so merge commits are excluded entirely and a commit that changed more than
    `max_commit_files` files (mass reformat / mass rename) is skipped. Each commit is
    weighted toward recent history: it contributes ``0.5 ** (age_days / half_life_days)``.

    Returns ``{"scores": {(a, b): weighted shared-commit count, a < b},
    "files": {(a, b): top `top_files` concrete [file_a, file_b] pairs by weight},
    "commits": non-merge commits scanned}``. An unreadable repo or missing history
    gives empty results — analysis must not fail on a missing overlay."""
    empty = {"scores": {}, "files": {}, "commits": 0}
    if not repo or not files or not Path(repo).is_dir():
        return empty
    anchors = sorted({a.rstrip("/") for a in files if a and a.rstrip("/")})
    if not anchors:
        return empty
    out = _git(repo, "log", "--no-merges", "--name-status",
               "--format=@@%x00%H%x00%ct", "-n", str(int(max_commits)), timeout=20)
    if out is None:
        return empty
    now = float(now or time.time())
    # pass 1: split the log into non-merge commits with their recency weight and changed files
    raw: list[tuple[float, list[str]]] = []
    weight = 0.0
    cur: list[str] = []
    commits = 0
    for line in out.splitlines():
        if line.startswith("@@\x00"):
            if cur:
                raw.append((weight, cur))
            cur = []
            commits += 1
            parts = line.split("\x00")
            if len(parts) < 3:
                continue
            try:
                ct = int(float(parts[2]))
            except ValueError:
                continue
            age_days = max(0.0, (now - ct) / 86400.0)
            weight = 0.5 ** (age_days / half_life_days)
            continue
        if not line.strip():
            continue
        status, *paths = line.split("\t")
        # rename/copy lines carry both sides (`R###\told\tnew`): keep the side(s) with content
        if status and status[0] in _CO_CHANGE_STATUS:
            cur.extend(paths)
    if cur:
        raw.append((weight, cur))

    # pass 2: per commit, credit every pair of anchors it touched once (weighted),
    # and track the top concrete file pairs for the clash report
    scores: dict[tuple[str, str], float] = defaultdict(float)
    pair_files: dict[tuple[str, str], dict[tuple[str, str], float]] = defaultdict(dict)
    for w, files_in in raw:
        if not files_in or len(files_in) > max_commit_files:
            continue  # empty commit, or a mass reformat/rename: touches everything, says nothing
        touch = {a: [] for a in anchors}
        for p in files_in:
            for a in anchors:
                if p == a or p.startswith(a + "/"):
                    touch[a].append(p)
        touched = [a for a in anchors if touch[a]]
        for i, a in enumerate(touched):
            for b in touched[i + 1:]:
                key = (a, b) if a < b else (b, a)
                scores[key] += w
                pf = pair_files[key]
                for f in touch[key[0]]:
                    for g in touch[key[1]]:
                        fk = (f, g) if f < g else (g, f)
                        # keep the map bounded: the top concrete pairs are the reportable ones
                        if fk in pf or len(pf) < 64:
                            pf[fk] = pf.get(fk, 0.0) + w
    if top_files <= 0:
        files_out: dict[tuple[str, str], list] = {}
    else:
        files_out = {k: [[f, g] for (f, g), _wt in sorted(v.items(), key=lambda kv: (-kv[1], kv[0]))[:top_files]]
                     for k, v in pair_files.items() if v}
    return {"scores": dict(scores), "files": files_out, "commits": commits}


_CO_CACHE: dict[tuple, dict] = {}


def _co_change_cached(repo, files, **opts) -> dict:
    """`co_change` remembered per (repo HEAD, anchors, options): the scan reads 400 commits of git log, and a
    new commit changes HEAD, so a hit is never stale. Without a readable HEAD (or a `now=` override) it just scans."""
    head = _git(repo, "rev-parse", "HEAD") if repo and Path(repo).is_dir() else None
    if not head or "now" in opts:
        return co_change(repo, files, **opts)
    key = (repo, head, tuple(sorted({a.rstrip("/") for a in files or [] if a})), tuple(sorted(opts.items())))
    got = _CO_CACHE.get(key)
    if got is None:
        got = co_change(repo, files, **opts)
        if len(_CO_CACHE) > 16:
            _CO_CACHE.clear()
        _CO_CACHE[key] = got
    return got


def co_change_callable(repo: str | None, files: list[str], *, top_files: int = 3, **opts):
    """`analysis.analyse`'s ``co_change=`` overlay: a table for all of `files`
    (code:: anchors) pre-scanned from git, then a per-pair callable.

    Given the code anchors of two leaves it returns the weighted co-change between the
    two file sets — the sum over every (own, other) anchor pair with shared history —
    plus the top concrete co-changed file pairs for the clash report:
    ``{"score": float, "files": [[f, g], ...]}``. Score 0 means no shared non-merge commit:
    no co-change evidence. Analysis treats the result as ranking-only (soft clash, never
    a dispatch blocker); a failed or missing overlay means no signal."""
    t = _co_change_cached(repo, files, top_files=top_files, **opts)
    scores = t["scores"]
    files_map = t["files"]

    def call(anchors_a: list[str], anchors_b: list[str]) -> dict:
        fa = {a.rstrip("/") for a in (anchors_a or []) if a and a.rstrip("/")}
        fb = {a.rstrip("/") for a in (anchors_b or []) if a and a.rstrip("/")}
        if not fa or not fb:
            return {"score": 0.0, "files": []}
        total = 0.0
        top: list[tuple[float, list]] = []
        for x in fa:
            for y in fb:
                k = (x, y) if x < y else (y, x)
                s = scores.get(k, 0.0)
                if s <= 0:
                    continue
                total += s
                for fg in files_map.get(k, ()):  # already sorted by weight, desc
                    top.append((s, fg))
        if total <= 0:
            return {"score": 0.0, "files": []}
        top.sort(key=lambda t: (-t[0], t[1]))
        files_out, seen = [], set()
        for _s, fg in top:
            key = (fg[0], fg[1])
            if key in seen or len(files_out) >= top_files:
                continue
            seen.add(key)
            files_out.append(list(fg))
        return {"score": total, "files": files_out}

    return call


def anchor_exists(repo: str, anchor: str) -> bool:
    return (Path(repo) / anchor.rstrip("/")).exists()


_TREE_CACHE: dict[tuple[str, str], frozenset[str]] = {}
_SHA_CACHE: dict[tuple[str, str], tuple[float, str | None]] = {}
_SHA_TTL = 2.0


def _ref_sha(repo: str, ref: str) -> str | None:
    """The commit a ref points at, remembered for a couple of seconds so a view that asks about hundreds of
    anchors resolves it once."""
    now = time.monotonic()
    hit = _SHA_CACHE.get((repo, ref))
    if hit and now - hit[0] < _SHA_TTL:
        return hit[1]
    sha = _git(repo, "rev-parse", "--verify", "-q", f"{ref}^{{commit}}")
    _SHA_CACHE[(repo, ref)] = (now, sha or None)
    return sha or None


def _tree_paths(repo: str, sha: str) -> frozenset[str] | None:
    """Every file and directory path in a commit's tree, read with one `git ls-tree` and kept by commit id (a
    commit's tree never changes). None when git cannot list it."""
    key = (repo, sha)
    got = _TREE_CACHE.get(key)
    if got is not None:
        return got
    out = _git(repo, "ls-tree", "-r", "-t", "--name-only", "-z", sha, timeout=30)
    if out is None:
        return None
    paths = frozenset(x for x in out.split("\0") if x)
    if len(_TREE_CACHE) > 8:
        _TREE_CACHE.clear()
    _TREE_CACHE[key] = paths
    return paths


def anchor_exists_at(repo: str, anchor: str, ref: str | None = None) -> bool:
    """Whether `anchor` (a repo file or directory) exists — at `ref` (a branch or revision, the tree a
    `worktrees:<ref>` plan's work lands on) when given, else in the checkout's working tree
    (`anchor_exists`). The ref's tree is listed once per commit and cached, not asked about one path at a
    time (a plan with hundreds of anchors made hundreds of `git` calls per view). An unresolvable ref, or a
    tree git cannot read, falls back to the working tree rather than claiming nothing exists — the working
    tree is all a non-worktree plan has anyway."""
    if ref:
        a = anchor.strip().rstrip("/")
        if a:
            sha = _ref_sha(repo, ref)
            paths = _tree_paths(repo, sha) if sha else None
            if paths is not None:
                return a in paths
    return anchor_exists(repo, anchor)


def plan_base_ref(meta: dict | None) -> str | None:
    """A plan's base branch: where the work of `workspace: worktrees:<base>` lands — the branch
    its code map, freshness and anchor checks must describe. None for dir:, worktree: and unset
    workspaces (the repo's own checkout)."""
    ws = str((meta or {}).get("workspace") or "").strip()
    if ws.startswith("worktrees:"):
        return ws[len("worktrees:"):].strip() or None
    return None


def worktree_path_of_branch(repo: str, branch: str) -> str | None:
    """The path of the worktree where `branch` is checked out (None when it is not checked out
    anywhere, including the repo's own checkout — a branch on its own is not a worktree)."""
    r = subprocess.run(["git", "-C", repo, "worktree", "list", "--porcelain"],
                       capture_output=True, text=True, timeout=30)
    if r.returncode != 0:
        return None
    path = None
    for line in r.stdout.splitlines():
        if line.startswith("worktree "):
            path = line[len("worktree "):]
        elif line.startswith("branch ") and path and line == f"branch refs/heads/{branch}":
            return path
    return None


# -------------------------------------------------------------- Graphify -----
def main_worktree_root(repo: str) -> str:
    """Main working tree of `repo`: a linked git worktree resolves to its parent repo,
    so it shares that repo's graph cache instead of being treated as a different project."""
    common = _git(repo, "rev-parse", "--path-format=absolute", "--git-common-dir")
    if common:
        return os.path.realpath(Path(common).parent)
    return os.path.realpath(repo)


def cache_key(repo: str) -> str:
    """`<basename>-<short sha1 of the main worktree realpath>`: worktrees of one repo share one key,
    two repos that merely share a folder name get different keys."""
    root = main_worktree_root(repo)
    return f"{Path(root).name}-{hashlib.sha1(root.encode()).hexdigest()[:12]}"


def branch_map_dir(repo: str, ref: str) -> Path:
    """Where the map of one base branch lives. Two plans on one repo can build on different branches; with a
    single map per repo each refresh replaced the other plan's map, so both read as stale and were rebuilt
    without end. The digest keeps `a/b` and `a-b` apart."""
    name = re.sub(r"[^A-Za-z0-9._-]+", "-", ref).strip("-.")[:60]
    return GRAPHIFY_CACHE / cache_key(repo) / "branches" / f"{name}-{hashlib.sha1(ref.encode()).hexdigest()[:8]}"


def graph_path(repo: str | None, ref: str | None = None) -> Path | None:
    """Cached graph for `repo`: keyed by real path; falls back to the legacy `<basename>/`
    location so caches built by older versions keep working. With `ref` (a plan's base branch) that
    branch's own map, else the repo's. Without `ref` the newest map the repo has, whichever branch
    it was built from."""
    if not repo:
        return None
    root = GRAPHIFY_CACHE / cache_key(repo)
    p = root / "graphify-out" / "graph.json"
    if ref:
        own = branch_map_dir(repo, ref) / "graphify-out" / "graph.json"
        if own.is_file():
            return own
    else:
        maps = [m for m in (p, *root.glob("branches/*/graphify-out/graph.json")) if m.is_file()]
        if maps:
            return max(maps, key=lambda m: m.stat().st_mtime)
    if p.is_file():
        return p
    legacy = GRAPHIFY_CACHE / Path(repo).name / "graphify-out" / "graph.json"
    return legacy if legacy.is_file() else None


def _rev_sidecar(graph_json: Path) -> Path:
    return graph_json.parent / "plangraph-rev.json"


def graph_rev(repo: str | None, ref: str | None = None, host: str = "") -> dict | None:
    """Which revision the cached graph was built from and whether the judged branch has moved
    since. With `ref` (a plan's `worktrees:<base>` branch — where its work lands) the graph is
    judged against that branch's tip: a graph built from another branch or an older tip is
    stale, and `behind_base` counts the branch's commits the graph lacks. Without `ref` the
    judgement is the checkout's HEAD, as before. None when there is no graph; rev stays unknown
    (caller falls back to graph_freshness) when the graph predates rev pinning and has no
    sidecar. An unresolvable `ref` is judged against HEAD and carries no behind_base.
    With `host` (a `repo_host:` plan) the map is read under the host's cache key and judged
    against the REMOTE checkout — key + head are one ssh call cached 60s, the ref tip and
    gap one more — so a warm call makes zero ssh calls, a dead host costs one ConnectTimeout
    per window at most, and a stale local copy of the same repo never anchors the verdict.
    """
    host = (host or "").strip()
    if not repo:
        return None
    if host:
        return _graph_rev_remote(repo, ref, host)
    p = graph_path(repo, ref)
    if not p:
        return None
    head = _git(repo, "rev-parse", "HEAD")
    tip = _git(repo, "rev-parse", "--verify", "-q", f"{ref}^{{commit}}") if ref else None
    judge = tip if tip is not None else head
    try:
        side = json.loads(_rev_sidecar(p).read_text())
    except (OSError, ValueError):
        side = None
    if not isinstance(side, dict):
        out = {"available": True, "known": False, "path": str(p), "rev": None, "dirty": None,
               "built": None, "head": head, "stale": None,
               "note": "no rev recorded; fall back to graph_freshness (mtime)"}
        if tip is not None:
            out["base_ref"], out["base_tip"] = ref, tip
        return out
    rev = str(side.get("rev") or "") or None
    stale = None if not rev or not judge else not judge.startswith(rev)
    out = {"available": True, "known": True, "path": str(p), "rev": rev,
           "dirty": bool(side.get("dirty")), "built": side.get("built"), "head": head, "stale": stale}
    if tip is not None:
        out["base_ref"], out["base_tip"] = ref, tip
        if rev:
            out["behind_base"] = int(_git(repo, "rev-list", "--count", f"{rev}..{ref}") or 0)
    return out


def write_rev_sidecar(repo: str, cache_dir: Path | str | None = None, ref: str | None = None) -> dict | None:
    """Record the git revision the cached graph was built from: the checkout's HEAD, or the
    tip of `ref` when the graph was built from that branch (a worktrees:<base> refresh). Call
    only from the explicit refresh path — overlays read paths must not write to the cache."""
    rev = (_git(repo, "rev-parse", "--verify", "-q", f"{ref}^{{commit}}") if ref
           else _git(repo, "rev-parse", "HEAD"))
    if rev is None:
        return None
    rec = {"rev": rev, "dirty": bool(_git(repo, "status", "--porcelain")),
           "built": time.strftime("%Y-%m-%dT%H:%M:%S%z")}
    out = (Path(cache_dir) if cache_dir else GRAPHIFY_CACHE / cache_key(repo)) / "graphify-out"
    out.mkdir(parents=True, exist_ok=True)
    (out / "plangraph-rev.json").write_text(json.dumps(rec))
    return rec


# -------------------------------------------------------------- remote hosts ---
# A plan whose code lives on another machine carries `repo_host:` next to `repo:`
# (for example the code is on another machine, `ssh buildbox`; the local copy named by `repo:` is
# stale, so clash and risk would judge an old tree). The map is built where the code is
# current: extract over ssh, copy back only graph.json, pin the sidecar to the REMOTE rev —
# the local checkout never anchors the graph.
# All ssh/scp goes through _remote, so a test fakes every byte of remote traffic by
# monkeypatching that one function.
REMOTE_HEAD_TTL = 60.0  # how long a remote answer stays current (graph_rev runs on every pass)
_REMOTE_STATES: dict[tuple[str, str], tuple[float, dict]] = {}           # (host, path) -> (ts, state)
_REMOTE_KEYS: dict[tuple[str, str], str] = {}                            # last key resolved while the host was up
_REMOTE_REFS: dict[tuple[str, str, str, str], tuple[float, tuple[str | None, int | None]]] = {}
_UNREACHABLE_MARKERS = (
    "could not resolve hostname", "connection timed out", "connection refused",
    "no route to host", "name or service not known", "ssh: connect to host",
    "host key verification failed",
)


def repo_host(meta: dict | None) -> str:
    """The plan's `repo_host:` frontmatter, stripped: the ssh alias (or address) whose
    checkout `repo:` names. "" for a local plan — with the host default every map function
    keeps today's behaviour."""
    return str((meta or {}).get("repo_host") or "").strip()


def _remote(host: str, args: list[str], timeout: int = 300) -> subprocess.CompletedProcess:
    """The one door to a remote host: every ssh/scp plangraph runs goes through here, so a
    test fakes all remote traffic by monkeypatching this one function. `args` is the remote
    command line; a line starting with "scp" is a file copy (its words are `host:src dest`).
    BatchMode=yes never prompts for a password; ConnectTimeout=5 fails fast on an
    unreachable host instead of hanging the analysis. Connection problems come back as
    returncode + stderr — this raises only on a local fault (no ssh, deadline hit)."""
    if args and args[0] == "scp":
        cmd = ["scp", "-o", "BatchMode=yes", "-o", "ConnectTimeout=5", *args[1:]]
    else:
        cmd = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=5", host, *args]
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)


def _remote_failure(host: str, r: subprocess.CompletedProcess) -> str:
    """One-line reason a remote command failed: for an unreachable host (ssh exit 255 or the
    classic connection phrases) `<host> unreachable: ...`; otherwise the remote command's
    own output."""
    detail = " ".join((r.stderr or r.stdout or "").split()).strip() or f"exit code {r.returncode}"
    if r.returncode == 255 or any(m in (r.stderr or "").lower() for m in _UNREACHABLE_MARKERS):
        return f"{host} unreachable: {detail}"
    return f"remote command on {host} failed: {detail}"


def _remote_state(host: str, path: str, runner=None) -> dict:
    """One ssh call per (host, path) per REMOTE_HEAD_TTL seconds, fetching BOTH answers a
    remote plan needs: the main root the cache key resolves to (git-common-dir) and the
    checkout's HEAD. A warm graph_rev/code_graph makes zero ssh calls; a dead host costs
    one ConnectTimeout per window, not one per call. Returns
    {"root": <main root or "">, "head": <sha or None>, "unreachable": bool}. An unreachable
    host (ssh exit 255 or a classic connect phrase) is deliberately distinguished from a
    reachable host whose path is not a git repo: only the former may be covered by the
    last key resolved while the host was up (see remote_cache_key) — the path-key
    fallback an outage would otherwise give a worktree points at an empty room, and its
    map would read as missing for the duration of the outage. Every data word is
    shlex-quoted: a repo path with a space must survive the remote shell."""
    run = runner if runner is not None else _remote
    key = (host, path)
    now = time.monotonic()
    hit = _REMOTE_STATES.get(key)
    if hit is not None and now - hit[0] < REMOTE_HEAD_TTL:
        return hit[1]
    qpath = shlex.quote(path)
    cmd = (f"git -C {qpath} rev-parse --path-format=absolute --git-common-dir 2>/dev/null"
           f"; echo PG1=$?; git -C {qpath} rev-parse HEAD 2>/dev/null; echo PG2=$?; true")
    state = {"root": "", "head": None, "unreachable": False}
    try:
        r = run(host, [cmd], timeout=30)
    except (subprocess.SubprocessError, OSError):
        state["unreachable"] = True
        _REMOTE_STATES[key] = (now, state)
        return state
    if r.returncode == 255 or any(m in (r.stderr or "").lower() for m in _UNREACHABLE_MARKERS):
        state["unreachable"] = True
        _REMOTE_STATES[key] = (now, state)
        return state
    pg1 = pg2 = None
    body: list[str] = []
    for line in (r.stdout or "").splitlines():
        if line.startswith("PG1="):
            pg1 = line[4:].strip()
        elif line.startswith("PG2="):
            pg2 = line[4:].strip()
        else:
            body.append(line)
    if pg1 is None or pg2 is None:  # the shell didn't answer as expected: don't guess
        state["unreachable"] = True
        _REMOTE_STATES[key] = (now, state)
        return state
    if pg1 == "0" and body:
        common = body[0].strip()
        if common.endswith("/.git"):
            state["root"] = common[: -len("/.git")]
        elif "/" in common:
            state["root"] = common.rsplit("/", 1)[0]  # custom GIT_DIR: the parent, like main_worktree_root
    if pg2 == "0":
        tail = body[1:] if pg1 == "0" else body
        if tail:
            state["head"] = tail[0].strip() or None
    _REMOTE_STATES[key] = (now, state)
    return state


def remote_cache_key(host: str, path: str, runner=None) -> str:
    """Cache key for a checkout that lives on `host`: the cache_key scheme with the host
    inside the hash and the main root resolved ON the host, one ssh call per
    REMOTE_HEAD_TTL seconds — a
    remote worktree shares its repo's key (git-common-dir resolves to the main checkout),
    and the same folder name at another path or on another host gets a different key.
    While the host is up, each resolved key is remembered as the last-known key for that
    (host, path): when the host later goes dark, the same checkout still reads its map
    from that room instead of the empty room the path-key fallback would give a worktree.
    A path that is not a git repo on the host keys the path itself, like the local scheme
    keys a non-git dir. `runner` defaults to _remote; tests point it at a fake."""
    st = _remote_state(host, path, runner=runner)
    if st["root"]:
        root = st["root"]
        key = f"{Path(root).name}-{hashlib.sha1(f'{host}:{root}'.encode()).hexdigest()[:12]}"
        _REMOTE_KEYS[(host, path)] = key  # last known: survives the next outage
        return key
    if st["unreachable"]:
        known = _REMOTE_KEYS.get((host, path))
        if known:
            return known  # last known beats a wrong guess: the map is in that room
    root = path.rstrip("/") or "/"
    return f"{Path(root).name}-{hashlib.sha1(f'{host}:{root}'.encode()).hexdigest()[:12]}"


def _remote_head(host: str, repo: str, runner=None) -> str | None:
    """The remote checkout's HEAD — the head half of the state _remote_state caches for
    REMOTE_HEAD_TTL seconds (one ssh call per window, shared with the key lookup)."""
    return _remote_state(host, repo, runner=runner)["head"]


def _remote_rev(host: str, path: str) -> tuple[str | None, bool]:
    """The remote checkout's (HEAD, dirty) in one ssh call — the two facts a refresh's
    sidecar pins. Returns (None, False) when the lookup fails (dead host, non-repo,
    dead git): the caller must not install a map it cannot pin to a rev."""
    q = shlex.quote
    cmd = (f"git -C {q(path)} rev-parse HEAD 2>/dev/null; echo PG1=$?"
           f"; git -C {q(path)} status --porcelain 2>/dev/null; echo PG2=$?; true")
    try:
        r = _remote(host, [cmd], timeout=30)
    except (subprocess.SubprocessError, OSError):
        return None, False
    if r.returncode == 255 or any(m in (r.stderr or "").lower() for m in _UNREACHABLE_MARKERS):
        return None, False
    pg1 = pg2 = None
    body: list[str] = []
    for line in (r.stdout or "").splitlines():
        if line.startswith("PG1="):
            pg1 = line[4:].strip()
        elif line.startswith("PG2="):
            pg2 = line[4:].strip()
        else:
            body.append(line)
    head: str | None = None
    if pg1 == "0" and body:
        head = body[0].strip() or None
    porcelain = body[1:] if (pg1 == "0" and body) else body
    return head, bool(pg2 == "0" and any(line.strip() for line in porcelain))


def _remote_ref_info(host: str, path: str, ref: str, rev: str | None, runner=None) -> tuple[str | None, int | None]:
    """The tip of `ref` on the host and the commits `rev` is behind it: one ssh call,
    cached for REMOTE_HEAD_TTL seconds under (host, path, ref, rev) — the gap only makes
    sense against the pinned rev, so it is part of the key. A warm graph_rev(ref=...)
    therefore makes zero ssh calls. Every data word is shlex-quoted before it reaches
    the remote shell: `ref` comes from plan frontmatter and must arrive as one literal
    word, never as a command on the host. Returns (tip, behind): tip None when the ref
    doesn't resolve, behind None when the gap couldn't be counted."""
    run = runner if runner is not None else _remote
    key = (host, path, ref, rev or "")
    now = time.monotonic()
    hit = _REMOTE_REFS.get(key)
    if hit is not None and now - hit[0] < REMOTE_HEAD_TTL:
        return hit[1]
    q = shlex.quote
    qpath = q(path)
    cmd = f"git -C {qpath} rev-parse --verify -q {q(f'{ref}^{{commit}}')} 2>/dev/null; echo PG1=$?"
    if rev:
        cmd += f"; git -C {qpath} rev-list --count {q(f'{rev}..{ref}')} 2>/dev/null; echo PG2=$?"
    cmd += "; true"
    tip: str | None = None
    behind: int | None = None
    try:
        r = run(host, [cmd], timeout=30)
    except (subprocess.SubprocessError, OSError):
        pass
    else:
        if not (r.returncode == 255 or any(m in (r.stderr or "").lower() for m in _UNREACHABLE_MARKERS)):
            pg1 = pg2 = None
            body: list[str] = []
            for line in (r.stdout or "").splitlines():
                if line.startswith("PG1="):
                    pg1 = line[4:].strip()
                elif line.startswith("PG2="):
                    pg2 = line[4:].strip()
                else:
                    body.append(line)
            if pg1 == "0" and body:
                tip = body[0].strip() or None
            if rev and pg2 == "0":
                idx = 1 if tip is not None else 0
                behind = int(body[idx].strip()) if len(body) > idx and body[idx].strip().isdigit() else 0
    _REMOTE_REFS[key] = (now, (tip, behind))
    return tip, behind


def _remote_graphify_bin() -> str:
    """The graphify executable to run ON the host: $PLANGRAPH_REMOTE_GRAPHIFY (the caller
    decides where graphify lives remotely) or ~/.local/bin/graphify, where pipx puts it
   . A leading `~` is deliberately NOT expanded here: the
    remote shell expands it to the REMOTE user's home, which is what matters."""
    env = (os.environ.get("PLANGRAPH_REMOTE_GRAPHIFY") or "").strip()
    return env or "~/.local/bin/graphify"


def _remote_word(w: str) -> str:
    """One word for the remote shell: shlex-quoted, except a leading `~` — a quoted tilde
    stays literal, so `~/bin/graphify` must reach the remote shell unquoted and let it
    expand the tilde."""
    if w.startswith("~") and " " not in w:
        return w
    return shlex.quote(w)


def _refresh_graph_remote(repo: str, ref: str | None, timeout: int, host: str) -> dict:
    """A map for a checkout that lives on `host`: run graphify THERE (the machine with the
    current code), copy back only graph.json under the host-scoped key, and pin the sidecar
    to the REMOTE rev — never the local checkout's. The map is installed atomically: the copy lands under a temp name and is
    renamed into place only once the remote rev is known — a refresh whose rev lookup
    fails installs nothing and reports the failure, because a map pinned to no rev is
    never judged stale and dispatch would never retry it. Never raises: every failure,
    including an unreachable host, is an ok:False result."""
    t0 = time.time()
    try:
        key = remote_cache_key(host, repo)
    except (subprocess.SubprocessError, OSError) as e:
        return {"ok": False, "host": host, "error": f"{host} unreachable: {type(e).__name__}: {e}"}
    tmp = f"/tmp/graphify-remote-map/{key}"  # one room per repo: two refreshes never stomp
    q = shlex.quote
    extract = (f"rm -rf {q(tmp)} && mkdir -p {q(tmp)} && cd {q(tmp)} && "
               f"{_remote_word(_remote_graphify_bin())} extract {q(repo)} "
               f"--code-only --no-cluster --max-workers 4 --out {q(tmp)}")
    try:
        r = _remote(host, [extract], timeout=timeout)
    except subprocess.TimeoutExpired:
        return {"ok": False, "host": host, "error": f"remote extract on {host} timed out after {timeout}s"}
    except OSError as e:
        return {"ok": False, "host": host, "error": f"ssh failed to run: {e}"}
    if r.returncode != 0:
        return {"ok": False, "host": host, "error": _remote_failure(host, r)}
    out = GRAPHIFY_CACHE / key / "graphify-out"
    out.mkdir(parents=True, exist_ok=True)
    pending = out / f"graph.json.{os.getpid()}"  # temp name: the map isn't live yet
    try:
        c = _remote(host, ["scp", f"{host}:{tmp}/graphify-out/graph.json", str(pending)], timeout=timeout)
    except (subprocess.TimeoutExpired, OSError) as e:
        return {"ok": False, "host": host,
                "error": f"copying graph.json back from {host} failed: {type(e).__name__}: {e}"}
    if c.returncode != 0:
        return {"ok": False, "host": host,
                "error": f"copying graph.json back from {host} failed: {_remote_failure(host, c)}"}
    head, dirty = _remote_rev(host, repo)
    if not head:
        pending.unlink(missing_ok=True)  # an unpinned map is never installed: report it, dispatch retries
        return {"ok": False, "host": host, "rev": None,
                "error": f"remote rev lookup on {host} failed: head unknown; nothing installed "
                         f"(a map pinned to no rev is never judged stale)"}
    (out / "plangraph-rev.json").write_text(json.dumps({"rev": head, "dirty": dirty,
                                                       "built": time.strftime("%Y-%m-%dT%H:%M:%S%z")}))
    os.replace(pending, out / "graph.json")  # atomic: readers never see an unpinned graph.json
    st = dict(_REMOTE_STATES.get((host, repo),
                                 (time.monotonic(), {"root": "", "head": None, "unreachable": False}))[1])
    st["head"], st["unreachable"] = head, False  # the fresh answer supersedes the cache
    _REMOTE_STATES[(host, repo)] = (time.monotonic(), st)
    _load_graph.cache_clear()
    tail = (r.stdout + r.stderr).strip().splitlines()[-3:]
    res = {"ok": True, "seconds": round(time.time() - t0, 1), "log": tail, "host": host, "key": key, "rev": head}
    if ref:
        res["base_ref"] = ref
    return res


def _graph_rev_remote(repo: str, ref: str | None, host: str) -> dict | None:
    """Which rev the remote map was built from, judged against the REMOTE checkout: a local
    copy of the same repo is stale and must not anchor the verdict. The state lookup (key + HEAD) is one ssh call cached
    REMOTE_HEAD_TTL seconds, and the ref tip + gap one more — a warm call makes zero ssh
    calls, and a dead host costs at most the one ConnectTimeout its state lookup pays per
    window. An unreachable host degrades to unknown (stale None) — never a raise, never a
    false fresh. None when there is no map under the host's key."""
    st = _remote_state(host, repo)
    key = remote_cache_key(host, repo)  # the state is already cached: no extra ssh
    p = GRAPHIFY_CACHE / key / "graphify-out" / "graph.json"
    if not p.is_file():
        return None
    head = st["head"]
    try:
        side = json.loads(_rev_sidecar(p).read_text())
    except (OSError, ValueError):
        side = None
    if not isinstance(side, dict):
        return {"available": True, "known": False, "path": str(p), "rev": None, "dirty": None,
                "built": None, "head": head, "stale": None, "host": host,
                "note": "no rev recorded; fall back to graph_freshness (mtime)"}
    rev = str(side.get("rev") or "") or None
    tip: str | None = None
    behind: int | None = None
    if ref and not st["unreachable"] and st["root"]:
        tip, behind = _remote_ref_info(host, repo, ref, rev)
    judge = tip if tip is not None else head
    stale = None if not rev or not judge else not judge.startswith(rev)
    out = {"available": True, "known": True, "path": str(p), "rev": rev,
           "dirty": bool(side.get("dirty")), "built": side.get("built"), "head": head,
           "stale": stale, "host": host}
    if tip is not None:
        out["base_ref"], out["base_tip"] = ref, tip
        if rev:
            out["behind_base"] = behind if behind is not None else 0
    return out


# -------------------------------------------------------------- noise --------
# package `__init__.py` and manifest file nodes (package.json, lock files)
# are referenced by nearly every file in a project, so their edges are map noise —
# plangraph/__init__.py showed up as a neighbour of nearly every task, and a task that
# anchored web/package.json would soft-clash with every web task. risk._Weighted applies
# the same rules when scoring (drops __init__, down-weights references/indirect_call);
# these are the shared copies the file-level CodeGraph uses, so neighbours, hubs and
# impact never surface the noise.
SOFT_EDGE = 0.4   # weight of over-approximate edges (risk.py down-weights them the same way)
SOFT_RELS = {"references", "indirect_call"}
MANIFEST_NAMES = {  # manifest/lock files: one node every file in the project touches
    "package.json", "package-lock.json", "yarn.lock", "pnpm-lock.yaml",
    "poetry.lock", "uv.lock", "cargo.lock", "composer.lock", "go.sum",
    "pipfile.lock", "manifest.json", "pom.xml",
}


def _norm(p: str) -> str:
    """Repo-relative form of a graph file or anchor: `./` stripped, no trailing slash."""
    p = (p or "").strip().replace("\\", "/")
    while p.startswith("./"):
        p = p[2:]
    return p.rstrip("/")


def is_init_path(p: str) -> bool:
    """A package `__init__.py`: every module in the package imports through it, so its
    edges say nothing about which files touch which (risk.py drops it from fan-in)."""
    return PurePosixPath(_norm(p)).name == "__init__.py"


def is_manifest_path(p: str) -> bool:
    """A manifest or lock file (package.json, *.lock, …): one node every file in the
    project touches, so it reads as a neighbour of every task."""
    return PurePosixPath(_norm(p)).name.lower() in MANIFEST_NAMES


def is_generated_path(p: str) -> bool:
    """Built output the map should not rank: web_dist bundles and minified *.min.js /
    *.min.css files (regenerated by the build, never edited by hand)."""
    pp = PurePosixPath(_norm(p))
    name = pp.name.lower()
    return "web_dist" in pp.parts or name.endswith((".min.js", ".min.css"))


def is_noise_path(p: str) -> bool:
    """A graph file whose nodes pollute neighbours and hubs: a package __init__, a
    manifest/lock file, or a generated bundle."""
    return is_init_path(p) or is_manifest_path(p) or is_generated_path(p)


class CodeGraph:
    """File-level view of a Graphify graph.json, with the noise rules applied.

    Noise nodes — package `__init__.py`, manifest/lock files (package.json, *.lock …) and
    generated bundles (web_dist, *.min.js / *.min.css) — are dropped from `files`,
    `neighbours` and the hub fan-in (`inn`), since they are referenced by nearly every
    file in a project and their edges say nothing about which files touch which. Soft edges —
    `references`, `indirect_call` and INFERRED-confidence edges — are kept but weigh
    `SOFT_EDGE` (0.4) in `edge_w`, the same down-weighting risk.py applies.
    Noise paths still resolve as anchors, though: `expand()` matches them (directly or
    by directory prefix), so an anchor on one is not reported unresolved — it simply
    contributes no neighbours, no hub fan-in and no impact layers.
    """

    def __init__(self, path: Path):
        self.path = path
        self.mtime = path.stat().st_mtime
        g = json.loads(path.read_text())
        nodes = {n["id"]: n for n in g.get("nodes", [])}
        self.files: set[str] = set()
        self.noise: set[str] = set()  # noise files the raw graph carried: resolve as anchors, rank nowhere
        self.symbols: dict[str, list[dict]] = defaultdict(list)
        for n in nodes.values():
            sf = n.get("source_file")
            if not sf:
                continue
            if is_noise_path(sf):
                self.noise.add(sf)
                continue
            self.files.add(sf)
            kind = (n.get("metadata") or {}).get("kind")
            if kind in ("class", "function", "method") or n.get("label", "").endswith("()"):
                self.symbols[sf].append({"label": n.get("label"), "loc": n.get("source_location")})
        self.out: dict[str, set[str]] = defaultdict(set)   # file -> files it depends on
        self.inn: dict[str, set[str]] = defaultdict(set)   # file -> files depending on it (hub fan-in)
        self.edge_w: dict[tuple[str, str], float] = {}     # (source, target) -> 1.0 or SOFT_EDGE
        for e in g.get("edges", []):
            if e.get("relation") not in CODE_RELS:
                continue
            s, t = nodes.get(e.get("source")), nodes.get(e.get("target"))
            if not s or not t:
                continue
            sf, tf = s.get("source_file"), t.get("source_file")
            if not sf or not tf or sf == tf or is_noise_path(sf) or is_noise_path(tf):
                continue
            self.out[sf].add(tf)
            self.inn[tf].add(sf)
            soft = e.get("relation") in SOFT_RELS or str(e.get("confidence", "")).upper() == "INFERRED"
            w = SOFT_EDGE if soft else 1.0
            if w > self.edge_w.get((sf, tf), 0.0):
                self.edge_w[(sf, tf)] = w
        self.node_count = len(nodes)
        self.edge_count = len(g.get("edges", []))

    def edge_weight(self, src: str, tgt: str) -> float:
        """Weight of the `src -> tgt` edge: 1.0 for hard edges, `SOFT_EDGE` (0.4) for
        over-approximate references / indirect_call / INFERRED edges — the same
        down-weighting risk.py applies. 0.0 when there is no such edge (or it was
        dropped as noise)."""
        return self.edge_w.get((src, tgt), 0.0)

    def expand(self, anchors: list[str]) -> set[str]:
        """Files the anchors name: an exact file (real or noise) or every file under a
        directory anchor. A noise path still resolves here — the file is in the graph, so
        callers that treat an empty expansion as "not in the code graph" (service brief
        notes, Gaps `unresolved_anchors`) stay correct — but the noise contributes
        nothing else: no `neighbours`, no hub fan-in, no `impact` layers."""
        files: set[str] = set()
        for a in anchors:
            a = a.strip().rstrip("/")
            if a in self.files or a in self.noise:
                files.add(a)
                continue
            files.update(f for f in self.files if f.startswith(a + "/"))
            files.update(f for f in self.noise if f.startswith(a + "/"))
        return files

    def neighbours(self, anchors: list[str]) -> set[str]:
        fs = self.expand(anchors)
        out: set[str] = set()
        for f in fs:
            out |= self.out.get(f, set()) | self.inn.get(f, set())
        return out - fs

    def impact(self, anchors: list[str], depth: int = 2) -> dict:
        """Reverse-dependency blast radius. An anchor on a noise path resolves (it does
        not land in `unresolved`) but contributes no blast radius: the resolved set is
        stripped of noise before the walk, so noise never appears in `files`, the
        `dependents` layers or `uses`."""
        base = self.expand(anchors) - self.noise
        seen = set(base)
        layers = []
        frontier = set(base)
        for _ in range(depth):
            nxt = {x for f in frontier for x in self.inn.get(f, ())} - seen
            if not nxt:
                break
            layers.append(sorted(nxt))
            seen |= nxt
            frontier = nxt
        return {"files": sorted(base), "dependents": layers,
                "uses": sorted({x for f in base for x in self.out.get(f, ())} - base),
                "symbols": {f: self.symbols.get(f, [])[:12] for f in sorted(base)[:8]},
                "unresolved": [a for a in anchors if not self.expand([a])]}


@lru_cache(maxsize=8)
def _load_graph(path: str, mtime: float) -> CodeGraph:
    return CodeGraph(Path(path))


def code_graph(repo: str | None, host: str = "", ref: str | None = None) -> CodeGraph | None:
    """The cached graph for `repo`, of the branch `ref` when given (`graph_path`). With `host` (a `repo_host:` plan) it reads the
    host-scoped key's copy — the remote refresh's output — never the stale local
    checkout's."""
    host = (host or "").strip()
    if host:
        if not repo:
            return None
        try:
            key = remote_cache_key(host, repo)
        except (subprocess.SubprocessError, OSError):
            return None
        p = GRAPHIFY_CACHE / key / "graphify-out" / "graph.json"
        if not p.is_file():
            return None
    else:
        p = graph_path(repo, ref)
        if not p:
            return None
    return _load_graph(str(p), p.stat().st_mtime)


def graph_freshness(repo: str | None, ref: str | None = None) -> dict | None:
    p = graph_path(repo, ref)
    if not p:
        return {"available": False, "reason": "no graph in cache; run refresh"} if repo else None
    gv = git_overview(repo)
    built = p.stat().st_mtime
    # For a worktrees:<base> plan the map must describe the base branch: its tip's commits and
    # the worktree that has it checked out (uncommitted changes there make the map lie too).
    probe = "HEAD"
    wt = None
    if ref and _git(repo, "rev-parse", "--verify", "-q", f"{ref}^{{commit}}"):  # type: ignore[arg-type]
        probe = ref
        wt = worktree_path_of_branch(repo, ref)  # type: ignore[arg-type]
    stale_commits = 0
    if gv:
        cnt = _git(repo, "rev-list", "--count", f"--since=@{int(built)}", probe)  # type: ignore[arg-type]
        stale_commits = int(cnt or 0)
    dirty = gv["dirty_files"] if gv else 0
    if wt and (wgv := git_overview(wt)):
        dirty = wgv["dirty_files"]
    g = code_graph(repo, ref=ref)
    res = {"available": True, "path": str(p), "built": built, "age_s": int(time.time() - built),
           "commits_since": stale_commits, "dirty_files": dirty,
           "nodes": g.node_count if g else 0, "edges": g.edge_count if g else 0}
    if ref:
        res["base_ref"] = ref
    rev = graph_rev(repo, ref)
    if rev and rev.get("known"):
        res.update({"rev": rev["rev"], "rev_dirty": rev["dirty"], "rev_built": rev["built"]})
        res["stale"] = bool(rev["stale"]) if rev["stale"] is not None else stale_commits > 0
        if "behind_base" in rev:
            res["behind_base"] = rev["behind_base"]
    else:
        res["stale"] = stale_commits > 0  # no sidecar: mtime-based fallback
    return res


def graphify_bin() -> str:
    """The graphify executable. plangraph depends on graphifyy, so its command lives in plangraph's own
    environment: pipx and `uv tool` keep a dependency's scripts off PATH, and a systemd user unit has no
    useful PATH, so the order is $PLANGRAPH_GRAPHIFY, then the `graphify` script next to this Python, then
    PATH, then ~/.local/bin. Returns the bare name when none exists (running it then fails loudly)."""
    import shutil
    env = os.environ.get("PLANGRAPH_GRAPHIFY", "").strip()
    if env:
        return os.path.expanduser(env)
    # not .resolve(): in a venv that would follow the symlink to the base interpreter and lose the venv's bin folder
    sibling = Path(sys.executable).parent / "graphify"
    if sibling.is_file() and os.access(sibling, os.X_OK):
        return str(sibling)
    found = shutil.which("graphify")
    if found:
        return found
    local = Path("~/.local/bin/graphify").expanduser()
    return str(local) if local.exists() else "graphify"


def graphify_installed() -> bool:
    """True when the graphify executable `graphify_bin` names can be run here: the one in plangraph's own
    environment, on PATH, in ~/.local/bin, or the path $PLANGRAPH_GRAPHIFY points at. Only a lookup, nothing is run."""
    import shutil
    b = graphify_bin()
    return bool(shutil.which(b)) or (os.path.isabs(b) and os.path.isfile(b) and os.access(b, os.X_OK))


def refresh_graph(repo: str, ref: str | None = None, timeout: int = 300, host: str = "") -> dict:
    """Code-only AST extraction into the cache (no LLM, writes nothing into the repo). With
    `ref` (a worktrees:<base> plan's base branch) the extraction runs from the worktree that has
    the branch checked out, so the map describes the branch the work lands on, and it is kept
    apart from the maps of other branches (`branch_map_dir`); a branch
    checked out nowhere is extracted from the main checkout, and the result says where. On
    success the rev sidecar pins the graph to the revision it was built from.
    With `host` the whole thing runs there: graphify extract on the machine that has the
    current code, only graph.json copied back, the sidecar pinned to the REMOTE rev — the
    stale local checkout is never read. An
    unreachable host is an ok:False result, never a raise."""
    host = (host or "").strip()
    if host:
        return _refresh_graph_remote(repo, ref, timeout, host)
    source = repo
    if ref and (wt := worktree_path_of_branch(repo, ref)):
        source = wt
    out = branch_map_dir(repo, ref) if ref else GRAPHIFY_CACHE / cache_key(source)
    out.mkdir(parents=True, exist_ok=True)
    t0 = time.time()
    try:
        r = subprocess.run([graphify_bin(), "extract", source, "--code-only", "--no-cluster", "--max-workers", "4",
                            "--out", str(out)], capture_output=True, text=True, timeout=timeout, cwd=str(out))
    except subprocess.TimeoutExpired:
        res = {"ok": False, "error": f"graphify timed out after {timeout}s"}
    except FileNotFoundError:
        res = {"ok": False, "error": "graphify not installed"}  # a fault: plangraph depends on it; the doctor says how to fix
    else:
        if r.returncode == 0:
            write_rev_sidecar(source, cache_dir=out, ref=ref)  # pin the graph to the revision it was built from
        _load_graph.cache_clear()
        tail = (r.stdout + r.stderr).strip().splitlines()[-3:]
        res = {"ok": r.returncode == 0, "seconds": round(time.time() - t0, 1), "log": tail}
    if ref:
        res["base_ref"] = ref
        res["extracted_from"] = source
    return res


def _summarise_call(name: str, args: dict) -> str:
    """One short, content-free line per tool call: what the worker is doing, never file bodies."""
    p = args.get("path") or args.get("file_path") or ""
    short = lambda s, n=90: (s[: n - 1] + "…") if len(s) > n else s  # noqa: E731
    if name in ("write_file",):
        return f"writing {p}"
    if name in ("patch", "edit_file"):
        return f"editing {p}"
    if name in ("read_file",):
        return f"reading {p}"
    if name in ("search_files",):
        return f"searching for {short(str(args.get('pattern', '')), 50)}"
    if name == "terminal":
        cmd = " ".join(str(args.get("command", "")).split())
        cmd = re.sub(r"^cd\s+\S+\s*&&\s*", "", cmd)  # the working folder is always the repo; drop the noise
        return f"$ {short(cmd)}"
    if name.startswith("kanban_"):
        return {"kanban_show": "reading its brief", "kanban_complete": "reporting done", "kanban_block": "stopping to ask",
                "kanban_heartbeat": "still working", "kanban_comment": "leaving a note",
                "kanban_request_review": "asking for review"}.get(name, name)
    return name.replace("_", " ")


def worker_activity(card_ids: list[str], limit: int = 40) -> dict[str, dict]:
    """Live view of what each card's worker is doing, read-only from the worker profile's session log.
    Kanban records which session runs a card (`owner_admitted`); that session's messages are the trace."""
    out: dict[str, dict] = {}
    want = {c for c in card_ids if c and c.startswith("t_")}
    if not want:
        return out
    for board, db in kanban_dbs():
        rest = want - set(out)
        if not rest:
            break
        try:
            con = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=2)
            q = ",".join("?" * len(rest))
            rows = con.execute(f"select task_id, payload from task_events where kind='owner_admitted' and task_id in ({q}) "
                               "order by id", list(rest)).fetchall()
            con.close()
        except sqlite3.Error:
            continue
        for tid, payload in rows:  # later rows (retries) overwrite earlier ones
            try:
                p = json.loads(payload or "{}")
                out[tid] = {"board": board, "db": p["db"], "session": p["session_id"]}
            except (ValueError, KeyError):
                pass
    for tid, info in list(out.items()):
        try:
            con = sqlite3.connect(f"file:{info.pop('db')}?mode=ro", uri=True, timeout=2)
            s = con.execute("select model, tool_call_count, input_tokens, output_tokens, started_at, last_activity_at "
                            "from sessions where id=?", (info["session"],)).fetchone()
            msgs = con.execute("select role, tool_calls, tool_name, content, reasoning, timestamp from messages "
                               "where session_id=? order by id desc limit ?", (info["session"], limit * 2)).fetchall()
            con.close()
        except sqlite3.Error as e:
            out[tid] = {"error": str(e)}
            continue
        steps: list[dict] = []
        results: dict[str, str] = {}
        for role, calls, tname, content, reasoning, ts in reversed(msgs):
            if role == "assistant":
                if reasoning and reasoning.strip():
                    steps.append({"t": ts, "kind": "think", "text": " ".join(reasoning.split())[:220]})
                for c in json.loads(calls or "[]") if calls else []:
                    fn = c.get("function") or {}
                    try:
                        args = json.loads(fn.get("arguments") or "{}")
                    except ValueError:
                        args = {}
                    steps.append({"t": ts, "kind": "tool", "tool": fn.get("name", ""), "text": _summarise_call(fn.get("name", ""), args)})
                if content and content.strip() and not calls:
                    steps.append({"t": ts, "kind": "say", "text": " ".join(content.split())[:220]})
            elif role == "tool" and tname == "terminal" and steps:
                # mark test runs as passing or failing so progress is visible without reading output
                c = content or ""
                if "ℹ fail" in c:
                    m = re.search(r"ℹ pass (\d+)\D+ℹ fail (\d+)", c, re.S)
                    if m:
                        for st in reversed(steps):
                            if st.get("tool") == "terminal":
                                st["result"] = f"{m.group(1)} pass, {m.group(2)} fail"
                                st["ok"] = m.group(2) == "0"
                                break
        info.update({"model": s[0] if s else None, "tools": s[1] if s else 0, "tokens_in": s[2] if s else 0,
                     "tokens_out": s[3] if s else 0, "started": s[4] if s else None, "last": s[5] if s else None,
                     "steps": steps[-limit:]})
        _ = results
    return out


def _profile_db(profile: str) -> Path | None:
    """The running profile's state.db: <HERMES>/state.db for `default`,
    <HERMES>/profiles/<profile>/state.db otherwise. None for an unusable profile name."""
    prof = str(profile or "").strip()
    if not prof or prof in (".", "..") or "/" in prof or "\\" in prof:
        return None
    return HERMES / "state.db" if prof == "default" else HERMES / "profiles" / prof / "state.db"


# tools that run something (a probe); reading a file or the board is not one
PROBE_TOOLS = ("terminal", "execute_code", "browser_exec", "process")


def session_probes(profile: str, session_id: str) -> int | None:
    """How many commands a worker session actually ran (terminal / execute_code / browser calls), read-only
    from the running profile's state.db. A reviewer's Kanban summary is 1-3 sentences, so its commands are
    often only here: 10 of 10 "approved without running a probe" holds had run 1-3 commands.
    None when the session or db is unknown or unreadable (callers then keep the text count)."""
    sid = str(session_id or "").strip()
    db = _profile_db(profile)
    if not sid or db is None or not db.is_file():
        return None
    try:
        con = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=2)
        try:
            if con.execute("select 1 from sessions where id=?", (sid,)).fetchone() is None:
                return None
            rows = con.execute("select tool_calls from messages where session_id=? and tool_calls is not null "
                               "and tool_calls != ''", (sid,)).fetchall()
        finally:
            con.close()
    except sqlite3.Error:
        return None
    n = 0
    for (tc,) in rows:
        try:
            calls = json.loads(tc)
        except (TypeError, ValueError):
            continue
        for c in calls if isinstance(calls, list) else []:
            name = str(((c or {}).get("function") or {}).get("name") or (c or {}).get("name") or "")
            if name in PROBE_TOOLS or name.startswith("browser_"):
                n += 1
    return n


def session_usage(profile: str, session_id: str) -> dict | None:
    """One session's usage from the running profile's state.db (read-only, mode=ro, 2 s timeout):
    `model`, `tokens_in`/`tokens_out` (the session's input/output tokens), `cache_reads` (its own
    counter, never folded into `tokens_in`) and `cost_usd` (coalesce(actual, estimated)).
    None when the profile or session is unknown, or the db is missing or locked — a ledger must
    never fail on usage."""
    sid = str(session_id or "").strip()
    if not sid:
        return None
    db = _profile_db(profile)
    if db is None or not db.is_file():
        return None
    try:
        con = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=2)
        try:
            row = con.execute(
                "select model, input_tokens, output_tokens, cache_read_tokens, "
                "coalesce(actual_cost_usd, estimated_cost_usd) from sessions where id=?", (sid,)).fetchone()
        finally:
            con.close()
    except sqlite3.Error:
        return None
    if row is None:
        return None
    model, tin, tout, cache, cost = row

    def num(v) -> float:
        return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else 0.0

    return {"model": str(model or ""), "tokens_in": int(num(tin)), "tokens_out": int(num(tout)),
            "cache_reads": int(num(cache)), "cost_usd": round(num(cost), 6)}
