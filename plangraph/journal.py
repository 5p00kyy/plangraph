"""Durable history of plan changes, outside the vault so syncing stays quiet.

One JSONL entry per event, in $PLANGRAPH_JOURNAL_DIR (default
$XDG_DATA_HOME/plangraph/journal/, default ~/.local/share/plangraph/journal/), one file per plan. Every entry shares one
envelope: {v: 2, kind, ts, time, plan, node?, actor, ...fields}.

Kinds written today:
- `plan.apply`      each non-dry-run `service.apply` (ops, before/after effective
                    status per touched node, compact effects summary). It is also a
                    *revision*: `rev` (id), `reason` (any op's `reason` key, joined) and
                    `files` (per written file: before/after hash and the changed hunks,
                    each with its section, before/after lines and a little context), so
                    `{"op": "undo", "rev": id}` can put the text back. `undoes` names the
                    revision an undo reverted. Older entries have no `rev`/`files`.
- `card.dispatched` a Kanban card was created for a node (dispatch.dispatch). `task_role` is the
                    name of the role the card was sent on and `role_snapshot` that role as it was then
                    (roles.to_dict); a card sent by an older version has neither (factory.card_role
                    falls back to the builder). The entry's own `role` still means the run kind.
- `run.finished`    a worker run ended (one per ended run; `record_finished_runs` journals the
                    card's full run history, with role, tokens_in/out, cache_reads, tool_calls,
                    cost_usd and model — usage copied from the run's session row)
- `verify.result`, `review.verdict`, `wave.integrated`  typed helpers; callers come later
- `look.scored`     a `look:` check was scored by a vision role: score, the numbered
                    defects, the pass mark, the images and the contact sheet sent
- `decision.made`   policy.decide outcome (tier, action, mode, would, reasons)
- `risk.scored`     risk.score result for a node (journal-friendly dict)
- `owner.action`    the owner accepted / asked for changes / rejected (service.accept)

Entries written before the envelope existed have no `kind` (and no `v`); readers
treat them as `plan.apply` (`kind_of`). Readers must ignore unknown kinds.

Every writer is best effort and never raises: a journal failure must never block
the plan write or the dispatch.
"""
from __future__ import annotations

import difflib
import hashlib
import json
import os
import threading
import time
from collections.abc import Iterable
from dataclasses import replace
from pathlib import Path

from . import paths
from . import roles
from .model import sha, slugify


# Set when a record fails (the plan write still succeeded). Handy for checks and tests.
last_error: str | None = None

_SUMMARY_KEYS = ("added", "removed", "status_changed", "newly_ready", "no_longer_ready",
                 "waves", "critical_weight", "new_checks", "cleared_checks")


def journal_dir() -> Path:
    env = os.environ.get("PLANGRAPH_JOURNAL_DIR", "").strip()
    return Path(env).expanduser() if env else paths.data_dir() / "journal"


def plan_file(plan_path: str) -> Path:
    """One JSONL file per plan, named by its vault-relative path."""
    return journal_dir() / f"{slugify(plan_path)}.jsonl"


ENVELOPE_VERSION = 2
LEGACY_KIND = "plan.apply"
_RESERVED = ("v", "kind", "ts", "time", "plan", "node", "actor")


_WHO_EXACT = {
    "reviewer": "the reviewer", "reviewer_light": "the reviewer",
    "critic": "the reviewer", "critique": "the reviewer",
    "spec-writer": "the planner", "planner": "the planner", "planner-draft": "the planner",
    "cli": "You", "terminal": "You", "owner": "You", "web": "You", "you": "You",
    "steward": "Your agent", "cron": "Your agent", "agent": "Your agent", "mcp": "Your agent",
    "factory": "the factory", "autopilot": "the factory", "dispatch": "the factory", "integrate": "the factory",
    "policy": "the factory", "risk": "the factory", "verify": "the factory", "kanban": "the factory",
    "harvest": "the factory", "relink": "the factory", "engine": "the factory",
    "proposal": "the factory", "proposal-gate": "the factory",
}


def who_label(actor: str | None) -> str:
    """A plain label for a journal actor, for the owner to read: builder profiles (builder, lane-*) are
    'a builder', reviewers 'the reviewer', the drafting profiles 'the planner', the owner's own surfaces
    (cli, terminal, owner, the web page) 'You', the steward, cron and MCP 'Your agent', the engine's own parts 'the
    factory'. An actor we do not know is shown as written; none at all reads as 'Your agent'."""
    a = str(actor or "").strip()
    if not a:
        return "Your agent"
    k = a.lower()
    if k in _WHO_EXACT:
        return _WHO_EXACT[k]
    if k.startswith("lane-") or k.startswith("builder"):
        return "a builder"
    return a


def with_who(entry: dict) -> dict:
    """The entry plus a plain `who` label (additive: every existing key stays)."""
    return {**entry, "who": who_label(entry.get("actor"))}


def kind_of(entry: dict) -> str:
    """Entries from before the envelope have no `kind`: they are plan applies."""
    return entry.get("kind") or LEGACY_KIND


def envelope(kind: str, plan: str, actor: str = "", node: str | None = None, *, ts: float | None = None,
             **fields) -> dict:
    """The one entry shape: {v, kind, ts, time, plan, node?, actor, ...fields}.
    Envelope keys win over same-named fields."""
    now = time.time() if ts is None else float(ts)
    e = {k: val for k, val in fields.items() if k not in _RESERVED}
    e.update({"v": ENVELOPE_VERSION, "kind": kind, "ts": now,
              "time": time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(now)),
              "plan": plan, "actor": actor or "cli"})
    if node:
        e["node"] = node
    return e


# ---- parsed-journal cache -------------------------------------------------------------------------
# A busy plan's journal runs to megabytes and nearly every screen reads it whole (the factory index, the
# floor's landed digest, verify history). The file is append-only (`append` is the only writer), so the
# parsed entries are kept per file under its (device, inode); when the file has only grown, just the new
# tail is parsed. A shrink, a replaced file or a changed mtime with no growth re-reads it from the start.
# Only whole lines are consumed: a torn last line (a write in flight) is picked up on the next read.
# Callers get fresh shallow copies, so a caller tagging entries (factory.Index sets `_i`) never leaks
# into another caller's read.
_CACHE_FILES = 64
_ENTRY_CACHE: dict[str, dict] = {}
_ENTRY_LOCK = threading.Lock()


def _parse_lines(raw: bytes, out: list[dict]) -> None:
    for line in raw.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            e = json.loads(line)
        except (json.JSONDecodeError, UnicodeDecodeError):
            continue
        if isinstance(e, dict):
            out.append(e)


def _cached_entries(f: Path) -> list[dict]:
    """Every whole-line entry in `f`, from the cache when the file has not changed (shared: never mutate)."""
    try:
        st = f.stat()
    except OSError:
        return []
    key = str(f)
    ident = (st.st_dev, st.st_ino)
    with _ENTRY_LOCK:
        hit = _ENTRY_CACHE.get(key)
        if hit and hit["ident"] == ident and hit["size"] == st.st_size and hit["mtime"] == st.st_mtime_ns:
            _ENTRY_CACHE[key] = _ENTRY_CACHE.pop(key)          # most recently used last
            return hit["entries"]
        entries: list[dict] = []
        offset = 0
        if hit is not None and hit["ident"] == ident and st.st_size > hit["size"]:   # appended to: parse the tail
            entries, offset = list(hit["entries"]), hit["offset"]
        try:
            with f.open("rb") as fh:
                fh.seek(offset)
                raw = fh.read(max(0, st.st_size - offset))
        except OSError:
            return []
        cut = raw.rfind(b"\n") + 1                               # whole lines only
        _parse_lines(raw[:cut], entries)
        _ENTRY_CACHE.pop(key, None)
        _ENTRY_CACHE[key] = {"ident": ident, "size": st.st_size, "mtime": st.st_mtime_ns,
                             "offset": offset + cut, "entries": entries}
        while len(_ENTRY_CACHE) > _CACHE_FILES:
            _ENTRY_CACHE.pop(next(iter(_ENTRY_CACHE)))
        tail = raw[cut:].strip()
    if tail:                                                     # a last line with no newline yet
        extra: list[dict] = []
        _parse_lines(tail, extra)
        return entries + extra
    return entries


def read_entries(plan_path: str, kinds: Iterable[str] | None = None) -> list[dict]:
    """Entries for a plan, oldest first. Missing file -> []. Torn lines are skipped.
    `kinds` keeps only those kinds (legacy entries count as `plan.apply`).
    Each entry is the caller's own (shallow) copy."""
    want = set(kinds) if kinds is not None else None
    return [dict(e) for e in _cached_entries(plan_file(plan_path)) if want is None or kind_of(e) in want]


def build_entry(plan: str, actor: str, ops: list[dict], before: dict, after: dict, res: dict) -> dict:
    e = res["effects"]
    bstat = {n["id"]: n["eff"] for n in before["nodes"]}
    astat = {n["id"]: n["eff"] for n in after["nodes"]}
    touched = {v for op in ops if isinstance(op, dict)
               for v in (op.get("node"), op.get("parent"), op.get("from"), op.get("to")) if v}
    touched |= set(e.get("added") or []) | set(e.get("removed") or [])
    if res.get("undoes"):  # an undo names no node in its op, so take them from what it changed
        touched |= {s["id"] for s in e.get("status_changed") or []}
    return envelope(
        LEGACY_KIND, plan, actor,
        ops=ops,
        statuses=[{"node": nid, "from": bstat.get(nid), "to": astat.get(nid)} for nid in sorted(touched)],
        effects={k: e.get(k) for k in _SUMMARY_KEYS},
        written=res.get("written", []),
        rev=res.get("revision") or new_rev_id(plan, ops),
        reason=res.get("reason") or "",
        files=res.get("changes") or [],
        plans=res.get("plans") or [plan],
        undoes=res.get("undoes"),
    )


def append(entry: dict, path: Path | None = None) -> None:
    f = path or plan_file(entry.get("plan", ""))
    f.parent.mkdir(parents=True, exist_ok=True)
    with f.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(entry, default=str) + "\n")
        fh.flush()
        os.fsync(fh.fileno())


def record(plan: str, actor: str, ops: list[dict], before: dict, after: dict, res: dict) -> dict | None:
    """Append one entry for a written apply. Best effort: returns None and records
    `last_error` on failure instead of raising, so the plan write is never blocked."""
    global last_error
    try:
        entry = build_entry(plan, actor, ops, before, after, res)
        append(entry)
        last_error = None
        return entry
    except Exception as exc:  # noqa: BLE001
        last_error = f"{type(exc).__name__}: {exc}"
        return None


# ------------------------------------------------------------------ events --
def emit(kind: str, plan: str, actor: str = "", node: str | None = None, **fields) -> dict | None:
    """Append one event with the shared envelope. Best effort, like `record`."""
    global last_error
    try:
        entry = envelope(kind, plan, actor, node, **fields)
        append(entry)
        last_error = None
        return entry
    except Exception as exc:  # noqa: BLE001
        last_error = f"{type(exc).__name__}: {exc}"
        return None


def _sent_role(plan: str, node: str, profile: str, run_kind: str | None = "") -> roles.Role | None:
    """The Role a card for `node` is going out on, read from the plan and Settings as they are right now.

    The send picked this card's assignee from those same two places (`dispatch.card_profile` -> `roles.role_for`),
    so the journal records the role the card really went out on. None when that would be a guess: a review card
    (`run_kind` is the entry's `role` key, 'review' -- the reviewer's own run, not a build role), no plan or no
    such node, a carrier that is not a Hermes profile, or a role whose carrier profile is not the `profile` this
    card is handed to. The reader then falls back to the builder (`factory.card_role`).

    Builder work is the one case where the card's profile is not the row's carrier: `dispatch.card_profile` hands
    a builder card to the caller's own `assignee` (the plan's `assignee:` frontmatter, the board's assignee),
    which the builder row's carrier does not always name. The snapshot freezes the builder with its carrier set
    to the `profile` the card really went to, so editing the row later cannot re-route work already in flight.
    """
    if str(run_kind or "").strip() == "review":
        return None
    try:
        from . import service      # lazily: service imports this module
        p = service.load_plan(service.VAULT, plan)
        n = p.nodes.get(node)
        if n is None:
            return None
        role, _ = roles.role_for(p.meta, n)
        sent_to = str(profile or "").strip()
        if getattr(role, "name", "") == roles.BUILDER:
            return replace(role, carrier={**role.carrier, "profile": sent_to}) if sent_to else role
        return role if roles.carrier_profile(role) == sent_to else None
    except Exception:  # noqa: BLE001  no plan, an unreadable store, a foreign carrier: no snapshot, never a raise
        return None


def card_dispatched(plan: str, node: str, card: str, *, pack_hash: str = "", graph_rev: str | None = None,
                    head: str | None = None, profile: str = "", model: str = "", baseline: dict | None = None,
                    sent_role: roles.Role | None = None, actor: str = "dispatch", **extra) -> dict | None:
    """A Kanban card was created for `node`. `pack_hash` identifies the exact brief handed over.

    The entry snapshots the role the card was sent on, so editing or removing a role never re-routes a card
    that is already running: `task_role` (the role's name -- the ledger groups by it, and the entry's own
    `role` key keeps meaning the run kind) and `role_snapshot` (`roles.to_dict` of the Role). A caller that
    holds the Role passes it as `sent_role`; otherwise the role is resolved from the plan and Settings as
    they are at this moment (see `_sent_role`). Neither field is written for a card that is not a role's
    build -- a review card (`extra['role']` 'review') among them: the reader then falls back to the builder
    (`factory.card_role`).
    """
    snap = sent_role if sent_role is not None else _sent_role(plan, node, profile, extra.get("role"))
    fields: dict = {}
    if snap is not None:
        try:
            fields = {"task_role": snap.name, "role_snapshot": roles.to_dict(snap)}
        except Exception:  # noqa: BLE001  a role this release cannot read: no snapshot, never a raise
            fields = {}
    return emit("card.dispatched", plan, actor, node, card=card, pack_hash=pack_hash, graph_rev=graph_rev,
                head=head, profile=profile, model=model, baseline=baseline, **fields, **extra)


def run_finished(plan: str, node: str, card: str, outcome: str | None, started_at: float | None,
                 ended_at: float | None, *, role: str = "", tokens_in: int = 0, tokens_out: int = 0,
                 cache_reads: int = 0, tool_calls: int = 0, cost_usd: float = 0.0, model: str = "",
                 actor: str = "kanban", **extra) -> dict | None:
    """One worker run ended. `started_at`/`ended_at` are Kanban epoch seconds (wall time is the
    difference); `role` is the profile that ran (builder|reviewer|...); the token/tool fields are
    this run's accounting, with `cache_reads` its own counter, separate from `tokens_in`;
    `cost_usd` is the run's cost from the session row (coalesce(actual, estimated)) and `model` the
    model it used — both zero/empty when the usage is unknown."""
    return emit("run.finished", plan, actor, node, card=card, outcome=outcome, started_at=started_at,
                ended_at=ended_at, role=role, tokens_in=tokens_in, tokens_out=tokens_out,
                cache_reads=cache_reads, tool_calls=tool_calls, cost_usd=cost_usd, model=model, **extra)


def verify_result(plan: str, node: str, ok: bool, *, criteria: Iterable[dict] = (),
                  scope_violations: Iterable[str] = (), tamper: bool = False, regression: bool = False,
                  holdout_ok: bool | None = None, actor: str = "verify", **extra) -> dict | None:
    """Outcome of checking a node's accept:: criteria. criteria items: {kind, cmd, exit, dur}."""
    return emit("verify.result", plan, actor, node, ok=bool(ok), criteria=list(criteria),
                scope_violations=list(scope_violations), tamper=bool(tamper), regression=bool(regression),
                holdout_ok=holdout_ok, **extra)


def look_scored(plan: str, node: str | None, *, score: int, defects: Iterable[str] = (), passed: bool,
                glob: str = "", min_score: int = 0, images: Iterable[str] = (), sheet: str = "",
                profile: str = "", note: str = "", fallback: str = "", actor: str = "look",
                **extra) -> dict | None:
    """A `look:` check was scored by a vision role: the score, the numbered defects (also in `note`), the
    pass mark it was judged against, the images scored, the contact sheet that was sent (empty when each
    image was scored in its own call, `fallback` saying why) and the profile that judged it."""
    return emit("look.scored", plan, actor, node, score=int(score), defects=[str(d) for d in defects],
                passed=bool(passed), glob=glob, min_score=int(min_score), images=[str(i) for i in images],
                sheet=sheet, profile=profile, note=note[:2000], fallback=fallback, **extra)


REVIEW_VERDICTS = ("approve", "changes", "block", "reject")  # "block" is the reviewer-card spelling; "reject" kept for older callers


def review_verdict(plan: str, node: str, verdict: str, *, reviewer: str = "", model: str = "",
                   card: str | None = None, summary: str = "", actor: str = "reviewer",
                   **extra) -> dict | None:
    """A reviewer's verdict on a node: approve / changes / reject."""
    if verdict not in REVIEW_VERDICTS:
        raise ValueError(f"verdict must be one of {REVIEW_VERDICTS}, got {verdict!r}")
    return emit("review.verdict", plan, actor, node, verdict=verdict, reviewer=reviewer, model=model,
                card=card, summary=summary[:500], **extra)


def decision_made(plan: str, node: str, *, tier: str, action: str, mode: str, would: str,
                  reasons: Iterable[str] = (), actor: str = "policy", **extra) -> dict | None:
    """policy.decide outcome. In shadow/off mode `action` is "you" and `would` is what auto would have done."""
    return emit("decision.made", plan, actor, node, tier=tier, action=action, mode=mode, would=would,
                reasons=list(reasons), **extra)


def risk_scored(plan: str, node: str, result: dict, *, actor: str = "risk", **extra) -> dict | None:
    """risk.score result for a node (score, components, floors, reasons, calibrated)."""
    return emit("risk.scored", plan, actor, node, score=result.get("score"), components=result.get("components"),
                floors=result.get("floors"), reasons=result.get("reasons"),
                calibrated=bool(result.get("calibrated")), **extra)


def wave_integrated(plan: str, wave: int | str, nodes: Iterable[str], ok: bool, *, culprit: str | None = None,
                    results: Iterable[dict] = (), actor: str = "integrate", **extra) -> dict | None:
    """A wave's nodes were integrated together. `results` are the integration command results."""
    return emit("wave.integrated", plan, actor, None, wave=wave, nodes=list(nodes), ok=bool(ok),
                culprit=culprit, results=list(results), **extra)


OWNER_ACTIONS = ("accept", "changes", "reject")


def owner_action(plan: str, node: str, action: str, *, reason_code: str | None = None,
                 latency_s: float | None = None, actor: str = "web", **extra) -> dict | None:
    """The owner's decision on finished work. `latency_s` = wait between the worker's run
    ending and this decision (None when no run end is known)."""
    if action not in OWNER_ACTIONS:
        raise ValueError(f"action must be one of {OWNER_ACTIONS}, got {action!r}")
    return emit("owner.action", plan, actor, node, action=action, reason_code=reason_code,
                latency_s=None if latency_s is None else round(float(latency_s), 1), **extra)


def last_run_end(plan: str, node: str) -> float | None:
    """Latest journaled `run.finished` end time for a node (None if none journaled)."""
    ends = [float(e["ended_at"]) for e in read_entries(plan, kinds=["run.finished"])
            if e.get("node") == node and e.get("ended_at")]
    return max(ends) if ends else None


def record_finished_runs(plan: str, cards: dict[str, str], *, found: dict | None = None,
                         runs: dict | None = None, actor: str = "kanban") -> list[dict]:
    """Journal `run.finished` for every ended run of `cards` not journaled yet. `cards` maps node -> card id.

    Reads Kanban state read-only: `overlays.kanban_lookup` (board, assignee, task-level start; or the
    precomputed `found`) and the card's full run history — `overlays.card_runs` when the board is
    known, whose `profile` names the profile that ran (the lookup's assignee is only the card's
    CURRENT owner and the fallback for a run with no profile, since a hand-off reassigns the card);
    else the `overlays.kanban_runs` rows (or the precomputed `runs`), so a rework's earlier runs are
    journaled, not just the latest. Each run's usage — `tokens_in`/`tokens_out`, `cache_reads`,
    `cost_usd` and `model` — is copied from its session row (the `worker_session_id` in the run's
    `task_runs.metadata`, looked up via `overlays.session_usage`), zero when the profile or db is
    missing or locked. Idempotent: a run already journaled (same card + ended_at) is skipped, so it
    is safe to call from any poll or hook. Returns the newly written entries."""
    from . import overlays as ov
    card_ids = list(cards.values())
    if found is None:
        found = ov.kanban_lookup(card_ids)
    seen = {(e.get("card"), e.get("ended_at")) for e in read_entries(plan, kinds=["run.finished"])}
    out: list[dict] = []
    pool: dict | None = None  # lazily computed: the profile-less `kanban_runs` rows, or the precomputed `runs`
    for node, card in cards.items():
        k = found.get(card)
        k = k if isinstance(k, dict) else {}
        rows = []
        if runs is None and k.get("board"):
            rows = ov.card_runs(k["board"], card)  # the board history names each run's profile
        if not rows:
            if pool is None:
                pool = ov.kanban_runs(card_ids) if runs is None else runs
            rows = pool.get(card) or []
        if not rows:  # history unreadable: fall back to the lookup's latest run
            last = k.get("last_run")
            if isinstance(last, dict) and last.get("ended_at"):
                rows = [last]
        for run in rows:
            ended = run.get("ended_at")
            if not ended or (card, ended) in seen:
                continue
            started = run.get("started_at") or k.get("started_at")  # task-level start when the run's isn't exposed
            role = run.get("profile") or k.get("assignee") or ""
            usage = _run_usage(ov, role, run)  # the run's session usage, zero when unknown
            e = run_finished(plan, node, card, run.get("outcome") or run.get("status"), started,
                             ended, actor=actor, board=k.get("board"), role=role,
                             tokens_in=usage.get("tokens_in", 0), tokens_out=usage.get("tokens_out", 0),
                             cache_reads=usage.get("cache_reads", 0), cost_usd=usage.get("cost_usd", 0.0),
                             model=usage.get("model", ""))
            if e:
                seen.add((card, ended))
                out.append(e)
    return out


def _run_usage(ov, role: str, run: dict) -> dict:
    """One run's session usage: the `worker_session_id` in its `task_runs.metadata` looked up in the
    running profile's state.db via `overlays.session_usage`. Empty (zero usage) when the run has no
    session id, or the profile/db is missing or locked — journaling never fails on usage."""
    meta = run.get("metadata")
    sid = meta.get("worker_session_id") if isinstance(meta, dict) else None
    if not sid:
        return {}
    return ov.session_usage(role, str(sid)) or {}


# ---------------------------------------------------------------- revisions --
# A revision is a `plan.apply` entry that carries `rev` and `files`. The text lives in hunks
# (line diffs of the file as written), each labelled with the section it falls in, so an
# undo can put exactly those lines back even after later edits elsewhere in the file.

CONTEXT_LINES = 2


class RevisionError(ValueError):
    """The revision can't be found or can't be undone at all (no text, already undone)."""


class UndoConflict(Exception):
    """The text the revision wrote has changed since: undoing it would clobber a later edit."""


def new_rev_id(plan: str, ops: list | None = None) -> str:
    raw = f"{time.time_ns()}|{plan}|{json.dumps(ops or [], default=str, sort_keys=True)}"
    return "r_" + hashlib.sha1(raw.encode()).hexdigest()[:8]


text_hash = sha  # the plan's own file hash, so recorded hashes and base hashes agree


def hunks_between(before: str, after: str) -> list[dict]:
    """Line hunks turning `before` into `after`. `at`/`to` are line indexes in each text; the
    context lines come from the unchanged stretch around the hunk (so they are the same in both)."""
    a, b = before.split("\n"), after.split("\n")
    ops = difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes()
    out = []
    for k, (tag, i1, i2, j1, j2) in enumerate(ops):
        if tag == "equal":
            continue
        cb = a[max(i1 - CONTEXT_LINES, ops[k - 1][1]):i1] if k else []
        ca = a[i2:min(i2 + CONTEXT_LINES, ops[k + 1][2])] if k + 1 < len(ops) else []
        out.append({"at": i1, "to": j1, "before": a[i1:i2], "after": b[j1:j2],
                    "ctx_before": cb, "ctx_after": ca})
    return out


def _find(lines: list[str], pat: list[str]) -> list[int]:
    n = len(pat)
    return [i for i in range(len(lines) - n + 1) if lines[i:i + n] == pat]


def _locate(lines: list[str], h: dict, name: str) -> int:
    """Where in the current lines the hunk's `after` block sits (or, for a pure deletion, where
    it was cut). Tries the block with its context first, then the block alone; refuses unless
    one place stands out."""
    a, cb, ca = h["after"], h["ctx_before"], h["ctx_after"]
    # Full context first, then either side alone (a neighbour may have been edited since). The block with no
    # context at all is only trusted when there never was any: "size:: L" alone matches a different node's line.
    tiers = [(cb + a + ca, len(cb))]
    if cb and ca:
        tiers += [(cb + a, len(cb)), (a + ca, 0)] if a else [(cb, len(cb)), (ca, 0)]
    if not cb and not ca:
        tiers = [(a, 0)]
    if not any(t[0] for t in tiers):  # a deletion with nothing around it: the file was only that
        return min(h["to"], len(lines))
    for pat, off in tiers:
        if not pat:
            continue
        hits = [i + off for i in _find(lines, pat)]
        if len(hits) == 1:
            return hits[0]
        if hits:
            near = sorted(hits, key=lambda i: abs(i - h["to"]))
            if abs(near[0] - h["to"]) < abs(near[1] - h["to"]):
                return near[0]
            raise UndoConflict(f"{name}: can't tell which of {len(hits)} identical places to restore; "
                               f"edit it by hand")
    shown = " / ".join(x.strip() for x in (a or cb)[:2]) or "(nothing)"
    raise UndoConflict(f"{name} changed since that revision wrote '{shown}'. Undo the later edit first, "
                       f"or fix it by hand.")


def unapply(text: str, hunks: list[dict], *, exact: bool, name: str = "file") -> str:
    """Reverse `hunks` on `text`. `exact`: the text is byte-for-byte what the revision wrote, so
    the recorded positions are used as they are; otherwise each hunk is found by its content."""
    lines = text.split("\n")
    for h in sorted(hunks, key=lambda h: h["to"], reverse=True):
        n = len(h["after"])
        at = h["to"] if exact else _locate(lines, h, name)
        if lines[at:at + n] != h["after"]:
            raise UndoConflict(f"{name} changed since that revision wrote it.")
        lines[at:at + n] = h["before"]
    return "\n".join(lines)


def revisions(plan_path: str) -> list[dict]:
    """The plan's revisions (applies that recorded their text), oldest first."""
    return [e for e in read_entries(plan_path, kinds=[LEGACY_KIND]) if e.get("rev")]


def undone_by(plan_path: str, rev: str) -> str | None:
    """The newest revision that undid `rev` and was itself not undone since (None if `rev` stands)."""
    state = None
    for e in revisions(plan_path):
        if e.get("undoes") == rev:
            state = e["rev"]
        elif state and e.get("undoes") == state:
            state = None
    return state


def find_revision(plan_path: str, ref: str) -> dict:
    """A revision by id, unique id prefix, or `last` / `latest` (newest that isn't an undo)."""
    revs = revisions(plan_path)
    ref = str(ref or "").strip()
    if ref in ("last", "latest"):
        live = [e for e in revs if not e.get("undoes")]
        if not live:
            raise RevisionError(f"{plan_path} has no revisions yet")
        return live[-1]
    hits = [e for e in revs if e["rev"] == ref] or [e for e in revs if ref and e["rev"].startswith(ref)]
    if not hits:
        raise RevisionError(f"No revision '{ref}' in {plan_path}")
    if len({e["rev"] for e in hits}) > 1:
        raise RevisionError(f"'{ref}' matches several revisions: {', '.join(e['rev'] for e in hits[:5])}")
    return hits[-1]


def sections(entry: dict) -> list[dict]:
    """The touched sections of a revision as {file, node, title, before, after}: each section's own
    text (heading, fields, description; not its children) before and after, None where it didn't exist."""
    return [{"file": g.get("file"), "node": s.get("id"), "title": s.get("title"),
             "before": s.get("before"), "after": s.get("after")}
            for g in entry.get("files") or [] for s in g.get("sections") or []]


def history(plan_path: str, node: str | None = None) -> list[dict]:
    """Newest first: one summary per revision, optionally only those touching `node`."""
    out = []
    for e in reversed(revisions(plan_path)):
        secs = sections(e)
        if node and not any(s["node"] == node for s in secs):
            continue
        out.append({"rev": e["rev"], "time": e.get("time"), "actor": e.get("actor"), "who": who_label(e.get("actor")),
                    "reason": e.get("reason") or "",
                    "files": [g.get("file") for g in e.get("files") or []],
                    "sections": sorted({s["node"] for s in secs if s["node"]}),
                    "undoes": e.get("undoes"), "undone_by": undone_by(plan_path, e["rev"]),
                    "undoable": bool(e.get("files"))})
    return out


def undo(plan: str, ref: str, *, reason: str = "", actor: str = "cli", base: dict | None = None,
         dry_run: bool = False) -> dict:
    """Undo a revision as a new revision. Goes through service.apply like any edit, so the base-hash
    guard and the atomic write apply. `base` defaults to the plan's hashes as read now."""
    from . import service
    rel = service._safe_rel(plan)
    e = find_revision(rel, ref)
    if base is None:
        base = dict(service.view(rel, overlays=False)["base"])
    op = {"op": "undo", "rev": e["rev"], "reason": reason or f"undo {e['rev']}"}
    return service.apply(rel, [op], base=base, dry_run=dry_run, actor=actor)


def main(argv: list[str] | None = None) -> int:
    """python -m plangraph.journal history <plan> [--node id] | undo <plan> <rev> [--reason ..] [--write]"""
    import argparse
    p = argparse.ArgumentParser(prog="plangraph.journal")
    sub = p.add_subparsers(dest="cmd", required=True)
    h = sub.add_parser("history")
    h.add_argument("path")
    h.add_argument("--node", default="")
    u = sub.add_parser("undo")
    u.add_argument("path")
    u.add_argument("rev")
    u.add_argument("--reason", default="")
    u.add_argument("--write", action="store_true", help="write (default is dry run)")
    a = p.parse_args(argv)
    from . import service
    from .ops import Conflict, OpError
    try:
        rel = service._safe_rel(a.path)
        if a.cmd == "history":
            for r in history(rel, a.node or None):
                tag = f"  (undone by {r['undone_by']})" if r["undone_by"] else f"  (undoes {r['undoes']})" if r["undoes"] else ""
                print(f"{r['rev']}  {r['time']}  {r['actor']}  {', '.join(r['sections']) or '-'}  {r['reason']}{tag}")
            return 0
        res = undo(rel, a.rev, reason=a.reason, actor="cli", dry_run=not a.write)
        print(("WRITTEN: " + ", ".join(res.get("written", []))) if a.write else "DRY RUN (nothing written)")
        print(res.get("diff") or "(no change)")
        return 0
    except Conflict as e:
        print(f"CONFLICT: {e}")
        return 1
    except (OpError, ValueError) as e:
        print(f"ERROR: {e}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
