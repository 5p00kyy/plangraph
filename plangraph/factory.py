"""The factory loop: build -> verify -> review -> policy -> land (or rework, or stop).

Everything here is deterministic code over live sources (plan files, Kanban, git, the journal).
Models only appear as the workers on the cards it creates. `tick()` is an idempotent state
machine: calling it twice in a row does nothing the second time.

Journal events this module writes (all carry `card` = the builder card of that round):
  verify.result      (role factory)        decision.made     (with review_card)
  review.verdict     (from the review card's result text)
  factory.landed     {commit, tier}        factory.undone    {commit, revert}
  factory.rework     {old_card, card, reason_by, round, fixes}   reason_by: checks | reviewer | owner
  factory.checks_added {card, checks}   (ADD-CHECK lines from the lead, appended to the node as accept::)
  factory.review_retry {card, review_card, old_card}   a review answer with no verdict line gets one fresh review
  factory.lead_approved {card, lead_card, lines}   (the lead answered a Send back note with `approve`: no rework)
  (a rework from a Send back also carries owner_note, lead_restated and lead_card)

Mode comes from plan frontmatter `autonomy: off|shadow|auto` (default off). In shadow the loop
verifies, reviews and decides but never lands or reworks: every decision goes to the owner.
Red checks (no tamper, no scope violation) go back to the builder by themselves, up to `retries:` times
(default 3), without a review. The same failing checks twice in a row go to the reviewer once as a
diagnose request. The reviewer's `changes` verdict carries numbered fixes (and maybe ADD-CHECK lines) that
the loop routes to a builder, up to `lead_rounds:` verdicts (default 2). Tamper and scope reds always stop.
Send back with a note (autonomy shadow or auto) goes to a lead first, not to a builder: the lead card (flagged
`from_owner`, never counted as a lead round) restates the problem, adds failing checks and numbers the fixes; the
next tick appends the checks and sends the fixes to a builder. A lead that answers with `approve` says there is
nothing to fix: no builder card, and the work goes back to the owner to accept. With autonomy off there is no loop
to read the lead, so the note goes straight to a builder.
  factory.skipped    {reason}   a tick that found the plan's lock held (see `tick`)
  factory.idle       {reason, reasons}                 the auto send found nothing it could send: `reason` is the first
                                                          skip reason (what the status line shows); `reasons` lists every
                                                          {node, why, blocked_by} the dry run would not send. The journal
                                                          stays append-only: an entry is appended only when the reasons
                                                          change, identical repeats collapse into a `count` the factory
                                                          keeps in its idle state (autopilot.json, written under the
                                                          tick lock), and `autopilot()["idle"]` reports first reason
                                                          plus that count. A plan with no idle reason recorded -- one
                                                          that has never idled, and every `flow: lane` plan, whose
                                                          reconciler never idles as a whole -- reports the first task
                                                          waiting on the owner instead (`_owner_waits`: a card the
                                                          factory raised, or a reviewer-approved T2 hold), so the status
                                                          line says why nothing is moving rather than that the factory
                                                          is running
Pause ("Stop the line") lives in <journal dir>/autopilot.json: `paused` is false, true / "sending" (Stop sending: no new
cards, running work finishes; a lane plan's finished cards are still reviewed and landed through
`_tick_lane(finished_only=True)`) or "now" (Stop now, lane plans: open cards parked with `schedule`, their recorded
workers terminated once the spawn fingerprint matches, never `block`; resume unblocks what it parked, listed under
`parked`).
  factory.paused {level}    factory.resumed {unblocked, failed}    factory.stopped_now {cards, failed, left}

Lane flow (`flow: lane`, see `_tick_lane`) is the reconciler: one pass per tick over a plan whose tasks each have ONE
Kanban card that runs build, review and rework itself. It sends ready tasks, reassigns review cards that sit with
the wrong profile, lands an approved `done` (verify on the exact worktree state, policy, merge, `status:: done`) and
raises what needs the owner. Its journal events (all carry `card`):
  verify.result      {landing: true, fingerprint, head, wait_seconds}   the verify run on the approved
                                                          state; `wait_seconds` is how long the check
                                                          waited for another landing check on the repo
  factory.reassigned {from_profile, to}                   a review card handed to the plan's reviewer
  factory.look       {event, passed, scored, failed, scores, note}  a finished card's `look:` lines were
                                                          scored before its review (plangraph.look, one call
                                                          per line, `scored` lines, `failed` of them under
                                                          their pass mark): `passed` False sends the card back
                                                          to the profile that carries its role
                                                          (`_lane_send_back`) with `note` = the score and the
                                                          numbered defects of the lines that failed, or, when
                                                          Kanban cannot move it, holds it for the owner
                                                          (`factory.raised`). Once per hand-off (`event` = the
                                                          `review_requested` event id)
  factory.raised     {what, event, reason}                blocked | gave_up | routed_to_triage | crashed (event = the
                                                          Kanban event id), self_review | wrong_reviewer | unreviewed
                                                          (event = the completed event id), look (event = the
                                                          hand-off event id): once per event.
                                                          land_failed carries the failed worktree state
                                                          (`fingerprint`): once per state, so a repeat on the
                                                          identical state raises and notifies once, not every tick
  factory.notified   {key, target, text}                 the owner was told this plan stopped work: one `hermes send`
                                                          per key (notify.once), with the #/plan link
  factory.notify_failed {key, error}                     a message could not go out (hermes missing or failing):
                                                          journaled once per key; the tick carries on
  factory.notify_skipped {key, reason}                   nothing was sent because notify is off: the plan's notify:
                                                          line or the notify.target setting says off / none / false;
                                                          once per key (the same seen-check notify.once uses)
  decision.made      {card, event, fingerprint, ...}      policy.decide on the verified approved state
  factory.round_cap  {rounds, cap, blocked, error?, reason}  the reviewer asked for changes more than `max_rounds:`
                                                          times (default 2); `blocked` says whether the card was stopped
  factory.dollar_hold {role, profile, spent, limit, reason, blocked, ended, left, error?}   a running card spent its
                                                          role's dollar limit: its workers were stopped (`ended` is the
                                                          count, `left` names what could not be stopped safely) and the
                                                          card was held for the owner with `reason`. Once per card: a
                                                          held card is no longer running, so a later tick skips it
  factory.land_failed {error}                             the merge or the plan write failed; never retried, and
                                                          raised for the owner (see factory.raised) once per failed
                                                          worktree state
  factory.owed       {node, status}                      the work merged but GitHub couldn't be reached for its
                                                          `status::` tick: the tick is kept in this machine's local
                                                          notes (`owed: [{node, status}]`) and retried on each tick
  factory.owed_landed   {node, status, revision, written}  an owed tick landed once GitHub answered
  factory.owed_dropped  {node, status, reason}          an owed tick was dropped because the task is no longer in
                                                          the plan (never recreated, never retried again)
  factory.owed_failed {node, status, error}              an owed tick was refused for another reason; kept for the
                                                          next tick, journaled once per distinct error
  factory.leftover_ended {card, worktree, ended, workers, in_tree, spared, left, event}   a card reached done (or landed, or
                                                          was held for the owner, or was stopped for it): the
                                                          workers Kanban recorded for it, and any process still
                                                          working inside its copy, were ended (SIGTERM, then
                                                          SIGKILL after 5 s). `ended` is the count, `left` names
                                                          what could not be stopped safely, and `spared` names
                                                          the pids the sweep left alone because a landing was
                                                          running as them: a `git push`, a `gh` command, a
                                                          holder of the repo's landing lock, and the processes
                                                          in the copy that share their tree. `event` is the Kanban
                                                          event the cleanup is keyed on - the finish hand-off event
                                                          for a `done` card, the stop event for one raised as
                                                          stopped - or 0 for an old-flow landing, which has neither.
                                                          Written only when the sweep ended (or could not end)
                                                          something, except by `_lane_done`, which writes it on
                                                          every finish: its entry is the marker that stops a later
                                                          tick from cleaning the same card again
  factory.pr_opened  {pr, url, branch, commit, subject, body}  `land: pr`: the card's pull request is open; it lands
                                                          once merged, squashed into one commit of `subject` and `body`
  factory.kept_copy  {worktree, where, pids, processes, message, event?}   a working copy was NOT removed because
                                                          processes are still working in it (`procs_in`): `where` is
                                                          send (dispatch) or landing (factory), `processes` the count.
                                                          Nothing is removed until the copy is free, and the send or
                                                          landing is retried on a later tick, so this repeats while a
                                                          process sits in the copy.
  factory.stale_leftover_restored {base, files}          a leftover in the card's working copy for a `generated:`
                                                          path the task does not own, when the base branch changed
                                                          that path after the task's branch point: it is an older
                                                          build of output the base already redid, so it is restored
                                                          from the card's branch instead of committed onto it
                                                          (`_restore_stale_leftovers`, before the landing commit)
  factory.sent_back   {note, from_status, rounds, did, to}  the owner's Send back on the card (`_lane_send_back`): the note went onto the
                                                          card as a comment and the card went back to the profile that carries its
                                                          role (`card_role`; `to`), not to the plan's builder, no new card.
                                                          `rounds` = changes_requested events so far; the round cap counts from there.
                                                          did: sent back | commented | answered; an `answered` (a card stopped in triage)
                                                          carries needs_promote + question: the answer is on the card, the card still
                                                          needs promoting in Kanban (no model-free triage -> todo verb).
                                                          The factory's own look send-back carries `look: true`: that entry is what
                                                          counts one review round on the card's role, so a verb Kanban refused
                                                          (no entry) burns none
  factory.pre_switch  {cards, nodes, reason}              cards created before the plan went `flow: lane` (their `card.dispatched`
                                                          carries no `flow: lane`): the reconciler never judges them (no card switches
                                                          flow mid-build) - they wait on an old-flow decision, listed once per distinct set
  review.answered     {reviewer, event, verdict, light}   who answered a hand-off: the reviewer's profile (from the Kanban run),
                                                          the hand-off event id, verdict approve | changes, light = answered by a profile
                                                          other than the plan's main reviewer; once per event, both kinds
  factory.reroute     {from_role, to_role, rounds, mode, applied, reason, held?, waiting?, blocked?, proposal?,
                                                          gates, skipped, unblocked?, via?, refused?, restarted?}
                                                          the lead moved a task that failed `REROUTE_ROUNDS` review rounds on
                                                          one role to another: `applied` = the plan's `role::` was edited
                                                          (autonomy auto, or the owner accepted the lead's proposal -- then
                                                          `via: proposal` and `unblocked` says the wait was released); else a
                                                          proposal was written for the owner and the card is held for the
                                                          decision (`waiting`); `held` = no other role fits, or the owner did
                                                          not take the proposed move up (`refused`); once per card per role

Stall check (`_stall_check`, both flows): a running builder that shows no progress for `stall_minutes()` is parked
and the task re-sent; `PLANGRAPH_STALL_MINUTES` or Settings `limits.stall_minutes` sets it (default 30). Progress is
the newer of a worktree change and the card's newest Kanban event that is not a `heartbeat` (a comment, a hand-off,
a run starting): heartbeats prove a live process, not progress, so they never reset the clock on their own. A card
in `review` status, or one assigned to the plan's `reviewer` or `reviewer_light`, is never judged - a review run
writes no files. Its events:
  card.progress       {state}                             the card worktree state (`_tree_fingerprint` id) when it last changed;
                                                          the stall clock measures "unchanged since" from the newest one
  card.stalled        {minutes, state, blocked}           a running builder showed no progress for the limit: parked with `schedule`
                                                          and re-sent (blocked false), or - after STALL_LIMIT stalls - `block`ed
                                                          for the owner (blocked true)
"""
from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import signal
import sqlite3
import subprocess
import sys
import time
from dataclasses import replace
from pathlib import Path
from urllib.parse import quote

from . import billing, journal, localnotes, overlays as ov
from . import roles
from .model import slugify
from . import service as svc

PAUSE_LEVELS = ("sending", "now")
FINISHED_CARD = ("done", "review")          # a worker has handed the card back
RUNNING_CARD = ("running", "ready", "todo", "scheduled", "triage")
HUMAN_KINDS = ("decision", "gate", "milestone")

# ------------------------------------------------------------------ quiet loop --
# Failure mode: `factory run --every 30` printed "ticked, 0 action(s)" for over an
# hour while the journal took no heartbeats and four finished cards went unjudged until
# a manual `--once`. The process's per-tick view had no work and its own heartbeats
# never reached the journal (journal writes failed in that process, or its journal dir
# was elsewhere) - and nothing could tell, because `journal.emit` swallows failures and
# the runner ignores the return: the loop's one liveness signal died silently. Two
# guards, both process-local (this state never leaves the running process):
#
#   1. `BlindKanbanError` - a kanban read that fails to return a card the journal proves
#      the factory itself made (`card.dispatched`), or that carries board-level
#      `_errors`, is a fault, not an empty board: the tick raises it, so the runner's
#      `factory.error` line names the broken board instead of the pass "succeeding"
#      with zero visible cards.
#   2. quiet exit - only a tick driven by the factory runner (the `factory run` loop,
#      the sole writer of `factory.heartbeat`) may end the process: before each pass it
#      re-reads the plan's own beat from the journal, and >=2 consecutive *completed*
#      ticks without a new beat, under a beat stale per needs.py's threshold, with the
#      last completed pass quiet (no work), raise SystemExit(QUIET_EXIT_CODE=3). A pass
#      that raised - a blind read or anything else - did not owe a beat (the runner
#      writes the heartbeat only after a successful tick), so it resets the streak and
#      never trips the exit: one plan with unreadable cards stays loud (a
#      `factory.error` line every pass) and never takes the other plans down. The web
#      API, the autopilot loop and one-shot `factory tick`/`--once` call `factory.tick`
#      without the runner on the stack: they can tick a stale plan as often as they
#      like and never take their process down (a stopped runner is not the web
#      server's failure).

QUIET_EXIT_CODE = 3           # 1 = tick error, 2 = busy lock; 3 = the loop gave up proving itself
_QUIET: dict[str, dict] = {}  # rel -> {"ticks", "missed", "hb_seen", "quiet"}


def _runner_driven() -> bool:
    """Whether this tick is driven by the factory runner (`plangraph factory run`).

    The runner is the only writer of `factory.heartbeat` and the only caller whose
    process may exit when the beat goes stale; the web API and the one-shot CLI call
    `factory.tick` directly, without the runner, and must keep running whatever a stale
    beat says. The check reads the current thread's stack: a tick called from
    `runner.tick_plan` carries that frame."""
    frame = sys._getframe(1)
    while frame is not None:
        if frame.f_code.co_name == "tick_plan" and (frame.f_globals.get("__name__") or "").endswith(".runner"):
            return True
        frame = frame.f_back
    return False


# ------------------------------------------------------------------ state --
def _state_file() -> Path:
    return journal.journal_dir() / "autopilot.json"


def _read_state() -> dict:
    try:
        return json.loads(_state_file().read_text())
    except (OSError, ValueError):
        return {}


def autopilot(path: str) -> dict:
    rel = svc._safe_rel(path)
    plan = svc.load_plan(svc.VAULT, rel)
    out = {"mode": mode_of(plan.meta), "paused": bool(_read_state().get(rel, {}).get("paused"))}
    if flow_of(plan.meta) == "lane":
        out["flow"] = "lane"     # additive: only lane plans carry it (the runner ticks them whatever their mode)
    if pause_level(rel) == "now":
        out["pause"] = "now"     # additive: absent for Stop sending and for the old boolean pause
    idle = _first_idle_reason(rel) or _live_idle_reason(rel, plan)
    if idle:
        out["idle"] = idle       # additive: why nothing is being sent; the status line shows the first reason
    return out


def _idle_count(value) -> int:
    """A repeat count read from factory state or a journal entry, tolerant of junk: 1 when it can't be read."""
    try:
        n = int(value)
    except (TypeError, ValueError):
        return 1
    return n if n >= 1 else 1


def _first_idle_reason(rel: str) -> dict | None:
    """The first reason nothing is being sent ({node, why, blocked_by, count}), or None when the plan has
    never idled (or only idled to entries from before reasons were recorded): what the status line shows as
    the reason nothing is being sent. The repeat `count` lives in the factory's idle state beside the
    journal (collapsing never rewrites the journal, so the entry itself can't carry it); entries journaled
    before that state existed fall back to the journal entry's own count. A `cleared` marker (work went
    out since the last idle) stops that fallback: the plan sent, so the old journal reason is stale, and
    the next idle starts a fresh entry instead of reviving it."""
    st = _read_state().get(rel, {}).get("idle")
    if isinstance(st, dict) and st.get("reasons"):
        first = dict(st["reasons"][0])
        first["count"] = _idle_count(st.get("count"))
        return first
    if isinstance(st, dict) and "cleared" in st:
        return None
    entries = journal.read_entries(rel, ["factory.idle"])
    reasons = (entries[-1].get("reasons") or []) if entries else []
    if not reasons:
        return None
    first = dict(reasons[0])
    first["count"] = _idle_count(entries[-1].get("count"))
    return first


def _live_idle_reason(rel: str, plan=None) -> dict | None:
    """Why nothing is moving right now, for a plan with no idle reason recorded: the first task waiting on
    the owner (`_owner_waits`), in the shape `_first_idle_reason` returns, or None when nothing waits.

    An idle reason is journalled when the auto send finds nothing it can send, so a plan that has never
    idled has none to show -- and a `flow: lane` plan never journals one at all (its reconciler sends and
    lands task by task; it never idles as a whole). A card the owner has to accept is why nothing is moving
    on either, and `factory status` has to say so instead of reporting a running factory. Cheap to skip: a
    plan with no open card has nothing waiting on the owner."""
    plan = plan if plan is not None else svc.load_plan(svc.VAULT, rel)
    if not any(n.f("card") and n.status not in ("done", "dropped") for n in plan.nodes.values()):
        return None
    waits = _owner_waits(rel)
    if not waits:
        return None
    first = waits[0]
    return {"node": first["node"], "why": first["why"], "blocked_by": first.get("blocked_by") or [], "count": 1}


def _clear_idle(rel: str) -> None:
    """Stop the status line reporting an idle reason once the factory has sent something or has work in
    flight: the old reason no longer describes the plan. Writes a `cleared` marker rather than deleting
    the key, so `_first_idle_reason` does not resurrect the stale reason from the append-only journal,
    and the next idle starts a fresh entry at count 1 instead of merging into the old one. Writes only
    when the plan actually carries idle state to clear. Under the tick's flock like every other state
    write; best effort, like every other state write."""
    try:
        st = _read_state()
        entry = (st.get(rel) or {}).get("idle")
        if isinstance(entry, dict) and entry.get("reasons"):
            st.setdefault(rel, {})["idle"] = {"cleared": time.time()}
            _write_state(st)
    except Exception:  # noqa: BLE001 - a state write must never fail a tick
        pass


def is_paused(rel: str) -> bool:
    """Whether the owner paused this plan's factory (rel is the plan's vault-relative path)."""
    return bool(_read_state().get(rel, {}).get("paused"))


def pause_level(rel: str) -> str | None:
    """None | "sending" | "now". The stored `paused` is a bool (the old format, read as "sending") or the level name."""
    v = _read_state().get(rel, {}).get("paused")
    return "now" if v == "now" else "sending" if v else None


def set_paused(path: str, paused) -> dict:
    """`True`/`"sending"`: Stop sending (the reconciler creates no cards; running work finishes). `"now"`: also park every
    open card and stop its workers (lane plans only, see `_stop_now`). `False`: resume (parked cards are unblocked)."""
    rel = svc._safe_rel(path)
    if isinstance(paused, str):
        if paused not in PAUSE_LEVELS:
            raise ValueError(f"unknown pause level {paused!r}: use one of {', '.join(PAUSE_LEVELS)}")
        value = paused
    else:
        value = bool(paused)
    plan = svc.load_plan(svc.VAULT, rel)
    if value == "now" and flow_of(plan.meta) != "lane":
        raise ValueError("Stop now needs a plan set to flow: lane")
    st = _read_state()
    st.setdefault(rel, {})["paused"] = value
    _write_state(st)
    journal.emit("factory.paused" if value else "factory.resumed", rel, "web", **({"level": value if isinstance(value, str) else "sending"} if value else {}))
    out = autopilot(rel)
    if value == "now":
        res = _stop_now(rel, plan, wait=_STOP_LOCK_WAIT, actor="web")
        out.update({"parked": res["parked"], "stop_now": res})
    elif not value:
        res = _resume_parked(rel, plan)
        if res["unblocked"] or res["failed"]:
            out["resumed"] = res
            journal.emit("factory.resumed", rel, "web", unblocked=res["unblocked"], failed=res["failed"])
    return out


def _write_state(st: dict) -> None:
    f = _state_file()
    f.parent.mkdir(parents=True, exist_ok=True)
    tmp = f.with_suffix(".tmp")
    tmp.write_text(json.dumps(st, indent=1))
    tmp.replace(f)


def mode_of(meta: dict) -> str:
    m = str((meta or {}).get("autonomy") or "off").strip().lower()
    return m if m in ("off", "shadow", "auto") else "off"


# ------------------------------------------------------------- journal index --
class Index:
    """One pass over the plan's journal, keyed the way the loop asks questions."""

    def __init__(self, rel: str):
        self.rel = rel
        self.verify: dict[str, dict] = {}      # builder card -> latest verify.result
        self.review_card: dict[str, dict] = {}  # builder card -> latest review card.dispatched
        self.verdict: dict[str, dict] = {}     # review card -> review.verdict
        self.decision: dict[str, dict] = {}    # review card (or builder card for red verify) -> decision.made
        self.landed: dict[str, dict] = {}      # node -> latest factory.landed / owner accept with commit
        self.undone: dict[str, float] = {}     # node -> ts of latest undo
        self.rounds: dict[str, int] = {}       # node -> builder rounds dispatched by plangraph
        self.reworks: dict[str, int] = {}      # node -> rework cards created
        self.rework_cards: set[str] = set()
        self.checks_from: dict[str, str] = {}  # card made by a checks rework -> the card it replaced
        self.last_ts: dict[str, float] = {}    # node -> latest event ts
        self.builder_of: dict[str, dict] = {}  # builder card -> its card.dispatched
        self.owner_lead: dict[str, dict] = {}  # builder card -> latest lead card.dispatched asked for by the owner
        self.node_reviews: dict[str, list[dict]] = {}  # node -> every review card.dispatched, in journal order
        self.tick_reviews: set[str] = set()    # review cards the tick dispatched itself (`by_tick`)
        self.lead_done: set[str] = set()       # owner lead cards whose fixes have gone to a builder
        self.acts: dict[str, list[dict]] = {}  # node -> landings, undos and reworks, in journal order
        self.review_retry: dict[str, int] = {}  # builder card -> retries of its review re-dispatched
        self.retried: set[str] = set()         # review cards an unreadable answer replaced with a fresh one
        self.raised: dict[str, dict] = {}      # lane: card -> {kanban event id: factory.raised}
        self.capped: dict[str, int] = {}       # lane: card -> most rounds a factory.round_cap was recorded at
        self.land_failed: dict[str, dict] = {}  # lane: card -> latest factory.land_failed
        self.pr_opened: dict[str, dict] = {}    # lane, `land: pr`: card -> latest factory.pr_opened
        self.sent_back: dict[str, int] = {}    # lane: card -> changes_requested count at the owner's latest Send back
        # the reviewer a card was handed to is FROZEN in the journal at dispatch (card.dispatched.reviewer):
        # editing `reviewer:` or `reviewer_light:` mid-flight does not re-route cards already in flight - they
        # stay with the profile their card body named, and an answer by another profile raises (wrong_reviewer)
        self.lane_reviewer: dict[str, str] = {}  # lane: builder card -> the reviewer its card.dispatched named (the light profile for T0 work, else the plan's)
        self.review_answered: dict[str, set] = {}  # lane: card -> the hand-off event ids its review.answered covered (approve and changes answers)
        self.card_role_name: dict[str, str] = {}   # card -> the role name its newest card.dispatched went out on (the round counter's key)
        self.role_rounds: dict[str, dict[str, int]] = {}  # card -> {role name: review rounds burned} (the reroute trigger reads it)
        self.leftover: dict[str, set] = {}     # lane: card -> the finish event ids its factory.leftover_ended cleanup ran for (once per card per finish)
        self.look: dict[str, dict] = {}        # lane: card -> {hand-off event id: factory.look} (its `look:` lines were scored)
        self.lead_approved: dict[str, dict] = {}  # owner lead card -> factory.lead_approved (nothing to fix)
        self.pre_switch: dict | None = None   # lane: latest factory.pre_switch (the set of pre-switch cards listed so far)
        self.progress: dict[str, dict] = {}   # card -> latest card.progress (the worktree state its stall clock runs from)
        self.stalls: dict[str, int] = {}      # node -> card.stalled count (the re-send limit)
        for i, e in enumerate(journal.read_entries(rel)):
            e["_i"] = i                       # journal order: two events in the same second still compare
            k, nid, ts = journal.kind_of(e), e.get("node"), float(e.get("ts") or 0)
            if nid:
                self.last_ts[nid] = max(self.last_ts.get(nid, 0), ts)
            card = e.get("card")
            if k == "card.dispatched":
                if e.get("from_owner"):
                    if nid:
                        self.node_reviews.setdefault(nid, []).append(e)
                    if e.get("for_card") and card:
                        self.owner_lead[e["for_card"]] = e
                elif e.get("role") == "review":
                    if nid:
                        self.node_reviews.setdefault(nid, []).append(e)
                    if e.get("by_tick") and card:
                        self.tick_reviews.add(card)
                    # a review card belongs to the first build it reviewed; an idempotent re-dispatch that handed
                    # back the same card for a later build must not count as that build's review
                    if e.get("reviews_card") and not any(x.get("card") == card and x.get("reviews_card") != e["reviews_card"]
                                                         for x in self.review_card.values()):
                        self.review_card[e["reviews_card"]] = e
                elif card:
                    self.builder_of[card] = e
                    self.rounds[nid] = self.rounds.get(nid, 0) + 1
                    if e.get("task_role"):
                        self.card_role_name[card] = str(e["task_role"]).strip()   # the role the card went out on
                    if e.get("reviewer"):
                        self.lane_reviewer[card] = e["reviewer"]   # the reviewer this card was handed to (light for T0, else the plan's)
            elif k == "verify.result" and card:
                self.verify[card] = e
            elif k == "review.verdict" and card:
                self.verdict[card] = e  # a later re-read of the same review card supersedes the earlier one
            elif k == "decision.made" and (e.get("review_card") or card):
                self.decision[e.get("review_card") or card] = e
            elif k == "factory.held" and (e.get("review_card") or card):
                # a decision whose landing or rework was refused for changed commands did not happen: it is
                # not consumed, and the next tick decides again once the holder has looked (`taking.seen`)
                self.decision.pop(e.get("review_card") or card, None)
            elif k == "factory.landed" or (k == "owner.action" and e.get("action") == "accept" and e.get("commit")):
                self.landed[nid] = e
                if nid:
                    self.acts.setdefault(nid, []).append({"i": i, "kind": "landed"})
            elif k == "factory.undone":
                self.undone[nid] = ts
                if nid:
                    self.acts.setdefault(nid, []).append({"i": i, "kind": "undone"})
            elif k == "factory.lead_approved" and e.get("lead_card"):
                self.lead_approved[e["lead_card"]] = e
                self.lead_done.add(e["lead_card"])   # the lead answered: nothing more to send to a builder
            elif k == "factory.rework":
                self.reworks[nid] = self.reworks.get(nid, 0) + 1
                if nid:
                    self.acts.setdefault(nid, []).append({"i": i, "kind": "rework", "lead_card": e.get("lead_card") or ""})
                if e.get("lead_card"):
                    self.lead_done.add(e["lead_card"])
                if card:
                    self.rework_cards.add(card)
                    if e.get("reason_by") == "checks" and e.get("old_card"):
                        self.checks_from[card] = e["old_card"]
            elif k == "factory.review_retry" and card:
                self.review_retry[card] = self.review_retry.get(card, 0) + 1
                if e.get("old_card"):
                    self.retried.add(e["old_card"])
            elif k == "factory.raised" and card:
                self.raised.setdefault(card, {})[e.get("event")] = e
            elif k == "factory.round_cap" and card:
                self.capped[card] = max(self.capped.get(card, 0), int(e.get("rounds") or 0))
            elif k == "factory.land_failed" and card:
                self.land_failed[card] = e
            elif k == "factory.pr_opened" and card:
                self.pr_opened[card] = e
            elif k == "factory.sent_back" and card:
                self.sent_back[card] = int(e.get("rounds") or 0)
                if e.get("look"):
                    # a look line under its pass mark sent the card back to its role: that send-back is one
                    # review round on the role the card went out on, the count the reroute trigger reads.
                    # Counted on the send-back, not on `factory.look`: a send-back Kanban refused journals
                    # nothing and burns no round
                    name = self.card_role_name.get(card) or roles.BUILDER
                    d = self.role_rounds.setdefault(card, {})
                    d[name] = d.get(name, 0) + 1
            elif k == "review.answered" and card:
                self.review_answered.setdefault(card, set()).add(int(e.get("event") or 0))
                if e.get("verdict") == "changes":
                    # the rounds a card burns on a role: keyed by the role name it went out on, so a reroute
                    # that re-sends the task on another role starts that role's count at zero
                    name = self.card_role_name.get(card) or roles.BUILDER
                    d = self.role_rounds.setdefault(card, {})
                    d[name] = d.get(name, 0) + 1
            elif k == "factory.leftover_ended" and card:
                self.leftover.setdefault(card, set()).add(int(e.get("event") or 0))
            elif k == "factory.look" and card:
                self.look.setdefault(card, {})[int(e.get("event") or 0)] = e   # scored once per hand-off
            elif k == "factory.pre_switch":
                self.pre_switch = e            # the latest listing wins: it carries the set listed so far
            elif k == "card.progress" and card:
                self.progress[card] = e        # the last worktree state we saw this card in
            elif k == "card.stalled" and nid:
                self.stalls[nid] = self.stalls.get(nid, 0) + 1

    def streak(self, card: str) -> int:
        """Automatic check-fix reworks in a row that led to this builder card."""
        n, seen = 0, {card}
        while card in self.checks_from and self.checks_from[card] not in seen:
            card = self.checks_from[card]
            seen.add(card)
            n += 1
        return n

    def pending_lead(self, card: str, nid: str = "") -> dict | None:
        """The owner-requested lead card for this builder card, while its fixes have not gone to a builder.

        The `for_card` key first, then the newest lead card the node still owes an answer for: an owner's note
        (or a hand `dispatch_review(owner_note=...)`) names the build they had in hand, which is not always the
        card the plan points at. Keying on the plan's `card::` alone lost those answers.
        """
        cands = [self.owner_lead.get(card)] + (list(reversed(self.node_reviews.get(nid, []))) if nid else [])
        for e in cands:
            if e and e.get("from_owner") and e.get("card") and e["card"] not in self.lead_done \
                    and not self.acted_since(e, nid):
                return e
        return None

    def acted_since(self, e: dict, nid: str = "") -> bool:
        """Has the node been acted on since this review card was sent, outside the tick?

        A hand or owner-note review can be answered without the tick: the owner applies its fixes by hand (a
        `factory.rework` no lead card was named on), accepts the work (`factory.landed`), or undoes it. Sending
        those same fixes again would be a duplicate builder card. A rework
        that names a lead card answers *that* lead, not this one: a second unread lead still waits its turn.
        """
        here = int(e.get("_i", -1))
        for a in self.acts.get(e.get("node") or nid, []):
            if a["i"] <= here:
                continue
            if a["kind"] == "rework" and a.get("lead_card"):
                continue
            return True
        return False

    def unread_reviews(self, nid: str) -> list[dict]:
        """Every review card the journal made for this node that the tick has not answered yet, oldest first.

        A review card created outside the tick (an owner note, a hand `dispatch_review`, the web's send to review)
        is the tick's business as much as one it dispatched itself.
        """
        return [e for e in self.node_reviews.get(nid, [])
                if e.get("card") and not self.answered(e["card"])]

    def answered(self, rc: str) -> bool:
        """A review card the tick has read and acted on: a decision was made from it, or its fixes went out."""
        return rc in self.decision or rc in self.lead_done or rc in self.retried

    def review_for(self, card: str, nid: str = "") -> dict | None:
        """The review card to read for this build.

        1. the card the journal keyed to this build, 2. any review card made for this build outside the tick (a
        hand `dispatch_review`, the web's send to review), 3. the oldest review card for *another* build that was
        dispatched outside the tick and is finished and still unread: that is the verdict nobody acted on
       . A card the
        tick made itself for an older build is never read here: a rework has superseded that build, so its verdict
        is about work that is already gone. A card for an older build that is still running never shadows the
        build in front of us either.
        """
        e = self.review_card.get(card)
        if e is not None and not self.answered(e.get("card") or ""):
            return e
        mine, other = [], []
        for x in self.node_reviews.get(nid, []) if nid else []:
            rc = x.get("card")
            if not rc or self.answered(rc):
                continue
            if x.get("reviews_card") == card:
                mine.append(x)             # a review of this build, hand-made or the tick's own
            elif (x.get("from_owner") or rc not in self.tick_reviews) and not self.acted_since(x, nid):
                other.append(x)            # a review of another build, made outside the tick, nobody has acted on
        if mine:
            return mine[0]
        for x in other:
            if (ov.kanban_lookup([x["card"]]).get(x["card"]) or {}).get("status") in FINISHED_CARD:
                return x
        return e

    def report(self, card: str) -> dict | None:
        e = self.verify.get(card)
        return (e.get("report") if isinstance(e.get("report"), dict) else
                {"ok": e.get("ok"), "summary": e.get("summary")}) if e else None


def card_role(rel: str, card: str) -> roles.Role:
    """The role a card was sent on, as it was at send time. Never the live rows.

    The newest `card.dispatched` entry for `card` carries the snapshot its send wrote (`role_snapshot`,
    `roles.to_dict` of the Role, next to `task_role`). Reading that snapshot is the point: editing a role's
    profile in Settings > Roles, or removing the role, must never re-route work already in flight.

    A card with no snapshot -- one sent by an older version -- is builder work: the builder row of
    Settings > Roles, carried by the profile the entry recorded the card was handed to (that profile is the
    plan's own `assignee:`, which the builder row's carrier does not always name). With no entry at all, or
    a broken store, it is still the builder.
    """
    from . import settings      # lazily: settings imports roles
    entry, snap = None, None
    for e in journal.read_entries(rel, kinds=["card.dispatched"]):
        if e.get("card") == card:
            entry, snap = e, e.get("role_snapshot")      # the newest entry for this card wins
    if isinstance(snap, dict):
        try:
            return roles.from_dict(snap)
        except (KeyError, TypeError):
            pass                     # a snapshot this release cannot read: the builder, as below
    builder = settings.get_role(roles.BUILDER)
    if builder is None:              # an empty or unreadable store still answers with the builder
        builder = roles.Role(name=roles.BUILDER, purpose=settings.BUILDER_PURPOSE,
                             carrier={"kind": "hermes", "profile": settings.role(roles.BUILDER)})
    sent_to = str((entry or {}).get("profile") or "").strip()
    try:
        carried = roles.carrier_profile(builder)
    except ValueError:               # a builder row carried by something that is not a Hermes profile
        carried = ""
    if sent_to and carried != sent_to:
        builder = replace(builder, carrier={**builder.carrier, "profile": sent_to})
    return builder


def role_carrier(role) -> str:
    """The Hermes profile a Role is carried by, '' when it is carried by something else.

    `roles.carrier_profile` raises for a carrier that is not a Hermes profile: a hand-broken row must not
    take a tick down, so this answers '' and the caller falls back to the profile the card was handed to.
    """
    try:
        return roles.carrier_profile(role).strip()
    except (ValueError, AttributeError):
        return ""


def card_role_profile(rel: str, card: str) -> str:
    """The profile that carries the role a card was sent on (`card_role`), '' when there is none to read.

    Everything that sends a card back to a worker reads the card's role from here: a task sent on
    'designer' is picked up again by designer's profile -- never by the plan's builder, and never by
    whatever the live rows of Settings > Roles say now (the snapshot its send froze is the card's role).
    """
    try:
        return role_carrier(card_role(rel, card))
    except Exception:  # noqa: BLE001 - a broken store answers '', never a crashed tick
        return ""


def role_rounds(rel: str, card: str) -> dict[str, int]:
    """The review rounds a card has burned, by the role name it was sent on: `{role name: rounds}`.

    The round counter is kept per card per role name (the reroute node reads it): every `changes` answer
    the reconciler journaled for this card (`review.answered`) counts against the role the card went out
    on (`card_role`), so a card a reroute re-sends on another role starts that role's count at zero. `{}`
    for a card no reviewer has asked changes on.
    """
    return dict(Index(rel).role_rounds.get(card) or {})


def lane_reviewer_for(rel: str, plan, nid: str) -> str:
    """The reviewer this task's card is handed to, chosen now the way its dispatch chose it.

    One reviewer reviews every role's work: the plan's `reviewer:`, and its optional `reviewer_light:`
    for the T0 (lowest-risk) hand-offs -- the tier logic is `dispatch.light_reviewer`, unchanged. A card
    whose send froze a reviewer is judged by that one (`Index.lane_reviewer`); this is the answer for a
    card whose `card.dispatched` named none (one sent by an older version, or made by hand), so the
    hand-off, the reassignment and the landing check all agree.
    """
    from . import dispatch
    lane_cfg, _ = dispatch.lane_settings(plan.meta)
    return dispatch.light_reviewer(lane_cfg, dispatch.handoff_tier(rel, nid))


# ---------------------------------------------------------------- the reroute --
# A task that fails two review rounds on one role is moved to another one. The lead -- the factory
# itself, which is what decides what happens to a failed card in the lane flow -- picks the row (see
# `reroute_pick`), then either applies the `role::` edit itself (`autonomy: auto`) or writes a proposal
# for the owner to accept (off and shadow, and auto when a gate fires: the adversarial case, the edit is
# never applied directly). The task is then sent fresh: the card goes to the new role's profile and a
# fresh `card.dispatched` freezes the new role snapshot, so the new role's round counter starts at zero
# (`role_rounds`). With no row to move to, the card is held for the owner with the reason "failed N rounds
# on <role>, no other role fits".
#
# A proposed move is settled the same way, later: the card is held while the proposal is open (blocked,
# so the role that just failed it twice cannot take it a third time), and the next pass that sees the card
# again reads the owner's decision -- accepted sends the task fresh on the role the proposal set
# (`_reroute_send`, unblocking the card), dropped or accepted onto another role leaves it held
# (`_reroute_after`). The `factory.reroute` entry is the once-per-card-per-role marker and carries the
# proposal id, so no pass moves a task twice.
#
# The trigger is the count the reconciler keeps per card per role name (`Index.role_rounds`): a card whose
# role has burned `REROUTE_ROUNDS` review rounds. `_lane_reroute` asks for it for every ready card, and
# `_lane_reroute_settle` for a card the wait blocked; `reroute` refuses a card below the trigger and a
# card it has already moved on this role, so asking twice never moves a task twice.
REROUTE_ROUNDS = 2


def reroute_rounds(rel: str, card: str, ix: "Index | None" = None) -> tuple[str, int]:
    """The role a card is on now and the review rounds it has burned there: `(role name, rounds)`.

    The role is the one the card's send froze (`card_role`), never the live rows of Settings > Roles, and
    the rounds are the `changes` answers the reconciler journaled against that role (`role_rounds`). A card
    a reroute has re-sent on another role starts that role's count at zero. `ix` is the caller's own pass
    over the journal, when it has one (`_lane_reroute` does): without it the journal is read here.
    """
    name = (ix.card_role_name.get(card) if ix is not None else "") or card_role(rel, card).name
    rounds = (ix.role_rounds if ix is not None else Index(rel).role_rounds).get(card) or {}
    return name, int(rounds.get(name, 0))


def _size_rank(size: str) -> int | None:
    """Where a size sits on the engine's one scale (`analysis.SIZE_ORDER`), None for a size it does not know."""
    from .analysis import SIZE_ORDER
    s = str(size or "").strip().upper()
    return SIZE_ORDER.index(s) if s in SIZE_ORDER else None


def _self_review_problem(plan, role) -> str | None:
    """Why a card on this role could not be sent: the profile that would review it is the one carrying it.

    One reviewer reviews every role's work -- the plan's `reviewer:`, and its `reviewer_light:` for the T0
    hand-offs -- so a row carried by either profile would be signed off by the profile that built it. The
    send refuses that card (`dispatch.self_review_problem`), so such a row is no move at all.
    """
    from . import dispatch
    profile = role_carrier(role)
    if not profile:
        return None
    light = str(plan.meta.get("reviewer_light") or "").strip()
    for who in (str(plan.meta.get("reviewer") or "").strip(), light):
        if who:
            why = dispatch.self_review_problem(profile, role, who, light)
            if why:
                return why
    return None


def reroute_pick(plan, nid: str, failing) -> dict:
    """The role the lead moves this task to: `{"failing": name, "role": Role | None, "why": str}`.

    The rules (the plan's `reroute` node):
      - a different carrier profile from the role that failed;
      - a `max_size` at least the task's size (a size the engine does not know is left to the send gate,
        which refuses a task above its role's size anyway);
      - the builder first when the failing role is not the builder, then the other rows in Settings order.
    A row carried by something that is not a Hermes profile, and one whose profile is the profile that
    would review it (`_self_review_problem`), is skipped: there is nowhere to send those cards. `role` is
    None when no row fits, and `why` says so in plain words; `skipped` carries the plain reason for each
    row that was passed over, for the journal.
    """
    from . import settings
    n = plan.nodes.get(nid)
    size = _size_rank(getattr(n, "size", "") if n is not None else "")
    try:
        from_profile = roles.carrier_profile(failing)
    except (ValueError, AttributeError):
        from_profile = ""
    try:
        rows = settings.all_roles()
    except ValueError:
        rows = []                  # a hand-broken store: no row to move to, never a crashed tick
    cands = [r for r in rows if r.name != failing.name]
    if failing.name != roles.BUILDER:
        cands.sort(key=lambda r: 0 if r.name == roles.BUILDER else 1)   # stable: the others keep row order
    skipped: list[str] = []
    for r in cands:
        profile = role_carrier(r)
        if not profile:
            skipped.append(f"{r.name} is not carried by a Hermes profile")
            continue
        if profile == from_profile:
            skipped.append(f"{r.name} is carried by '{profile}', the profile that already failed it")
            continue
        cap = _size_rank(getattr(r, "max_size", ""))
        if size is not None and cap is not None and size > cap:
            skipped.append(f"the task's size is above the {r.name} role's max size {r.max_size}")
            continue
        why = _self_review_problem(plan, r)
        if why:
            skipped.append(why)
            continue
        return {"failing": failing.name, "role": r, "why": "", "skipped": skipped}
    return {"failing": failing.name, "role": None, "why": "no other role fits", "skipped": skipped}


def _reroute_marker(rel: str, card: str, from_role: str) -> dict | None:
    """The `factory.reroute` entry already made for this card on this role: the once-per-card-per-role marker."""
    for e in reversed(journal.read_entries(rel, kinds=["factory.reroute"])):
        if e.get("card") == card and str(e.get("from_role") or "") == from_role:
            return e
    return None


def _reroute_send(rel: str, plan, n, card: str, role, from_name: str) -> dict:
    """Send a rerouted task fresh on its new role. -> {to_profile, moved, errors}.

    The card goes to the new role's profile (`dispatch.card_profile`, so builder work keeps the plan's own
    `assignee:`), and a fresh `card.dispatched` entry freezes the new role snapshot -- the snapshot
    `card_role` reads, and what starts the new role's round count at zero. The entry copies the flow and the
    reviewer the card's send froze, so the lane reconciler still judges the card and hands its work to the
    reviewer it was promised. `assign` refuses a running card, so a card a worker holds keeps its worker and
    only the journal records the move.
    """
    from . import dispatch
    board = (plan.meta.get("board") or "").strip()
    assignee = (plan.meta.get("assignee") or "").strip()
    try:
        profile = dispatch.card_profile(role, assignee)
    except ValueError:                     # a carrier that is not a Hermes profile: nowhere to send it
        profile = role_carrier(role)
    prev = None
    for e in journal.read_entries(rel, kinds=["card.dispatched"]):
        if e.get("card") == card:
            prev = e                        # the newest entry for this card wins
    extra = {k: prev[k] for k in ("flow", "reviewer", "reviewer_model", "reviewer_provider", "board", "parents")
             if prev and prev.get(k) not in (None, "", [])}
    moved, errors = "", []
    live = (ov.kanban_lookup([card]).get(card) or {}) if board else {}
    who = str(live.get("assignee") or "").strip()
    if board and profile and live.get("status") != "running" and who != profile:
        ok, err = _kanban(board, "assign", card, profile)
        if ok:
            moved = profile
            journal.emit("factory.reassigned", rel, "factory", n.id, card=card, from_profile=who, to=profile,
                         reason=f"the lead moved it to the {role.name} role")
        else:
            errors.append(f"the card is still with {who or 'nobody'}, not {profile}: {err}")
    journal.card_dispatched(rel, n.id, card, profile=profile, sent_role=role, reroute=True, reroute_from=from_name,
                            **extra)
    return {"to_profile": profile, "moved": moved, "errors": errors}


def _reroute_proposal(rel: str, pid: str) -> dict | None:
    """The reroute proposal `pid` as the store holds it now, None when there is none to read.

    A hand-broken or emptied store answers None, and the caller reads that as a move the owner did not take
    up (the card is held for them), never as a crashed tick.
    """
    from . import proposals
    try:
        return proposals.get(rel, pid)
    except Exception:  # noqa: BLE001 - a store we cannot read is a decision we do not have
        return None


def _reroute_blocked_before(rel: str, card: str) -> bool:
    """Whether the lead already blocked this card for a reroute: a card is held (blocked) at most once.

    Kanban counts a re-block of the same kind after an unblock as an unblock loop and routes the card to
    triage at the second one (`BLOCK_RECURRENCE_LIMIT`), and the owner putting the card back in front of its
    worker is their own decision anyway (the same way an owner Send back starts the round cap again): the
    lead records the hold, it does not fight the owner's action by blocking a second time.
    """
    for e in journal.read_entries(rel, kinds=["factory.reroute"]):
        if e.get("card") == card and e.get("blocked"):
            return True
    return False


def _reroute_wait_recorded(rel: str, card: str, pid: str) -> bool:
    """Whether the lead already recorded the owner putting this card back in front of its worker.

    A card the wait blocked, and that the owner puts back to `ready` while the proposal is open, is recorded
    once (`restarted`): the owner's action stands, and from then on the lead leaves the card to the round
    cap, so a further failed round on the failing role is still stopped and the journal does not grow an
    entry per tick.
    """
    for e in journal.read_entries(rel, kinds=["factory.reroute"]):
        if e.get("card") == card and str(e.get("proposal") or "") == pid and e.get("restarted"):
            return True
    return False


def _reroute_hold(rel: str, plan, n, card: str, reason: str, *, from_role: str, rounds: int, mode: str,
                  to_role: str | None = None, pid: str = "", held: bool = True, actor: str = "factory",
                  skipped: list | None = None, **extra) -> dict:
    """Hold a `ready` card for the owner with `reason`, journalled as a `factory.reroute` entry.

    A card a worker is running is never blocked (that would orphan its worker), and a card the lead already
    blocked for a reroute is not blocked again (`_reroute_blocked_before`); the journal records the hold
    either way, and the entry is the once-per-card-per-role marker. `held` marks the end of the road (no
    other role fits, or the owner did not take the proposed move up); a card waiting on a proposal nobody
    has decided yet is journalled with `waiting` instead, so a later pass still knows to settle it.
    """
    board = (plan.meta.get("board") or "").strip()
    live = (ov.kanban_lookup([card]).get(card) or {}) if board else {}
    blocked, err = False, ""
    if board and live.get("status") == "ready" and not _reroute_blocked_before(rel, card):
        blocked, err = _kanban(board, "block", "--kind", "needs_input", card, reason)
    journal.emit("factory.reroute", rel, actor, n.id, card=card, from_role=from_role, to_role=to_role,
                 rounds=rounds, mode=mode, applied=False, held=bool(held), blocked=bool(blocked), reason=reason,
                 skipped=skipped or [], **({"proposal": pid} if pid else {}),
                 **({} if blocked or not err else {"error": err}), **extra)
    out = {"node": n.id, "card": card, "from_role": from_role, "rounds": rounds, "did": "held", "ok": True,
           "to_role": to_role, "reason": reason, "blocked": bool(blocked)}
    return {**out, **({} if blocked or not err else {"errors": [err]})}


def _reroute_unblock(rel: str, plan, n, card: str, reason: str) -> tuple[bool, str]:
    """Put a card the lead held for a proposal back to `ready`, now the owner has decided it.

    `unblock` is the only verb that returns a blocked card to ready, and the factory uses it here for the
    owner's own decision -- they accepted the move, so the card goes back to work on the new role. A card
    that is not blocked (a worker has it, or the wait never blocked it) is left alone.
    """
    board = (plan.meta.get("board") or "").strip()
    live = (ov.kanban_lookup([card]).get(card) or {}) if board else {}
    if not board or live.get("status") != "blocked":
        return False, ""
    return _kanban(board, "unblock", card, f"--reason={reason[:300]}")


def _reroute_sent(rel: str, plan, n, card: str, to, from_name: str, rounds: int, mode: str, *,
                  pid: str = "", gates: list | None = None, skipped: list | None = None, unblock: bool = False,
                  reason: str = "", actor: str = "factory") -> dict:
    """Send the card fresh on `to` and journal the move as applied -- the lead's own, or the owner's accept.

    The send assigns the new role's profile and freezes the new role snapshot (`_reroute_send`); `unblock`
    also releases a card the wait had blocked, which is what an accepted proposal needs. A failed verb is
    reported, never raised: the journal still records the move.
    """
    sent = _reroute_send(rel, plan, n, card, to, from_name)
    released, uerr = _reroute_unblock(rel, plan, n, card, reason) if unblock else (False, "")
    errs = list(sent.get("errors") or []) + ([uerr] if uerr else [])
    journal.emit("factory.reroute", rel, actor, n.id, card=card, from_role=from_name, to_role=to.name,
                 rounds=rounds, mode=mode, applied=True, proposal=pid or None, gates=list(gates or []),
                 reason=reason, to_profile=sent.get("to_profile") or None, skipped=skipped or [],
                 **({"unblocked": True} if released else {}), **({"via": "proposal"} if pid else {}),
                 **({"errors": errs} if errs else {}))
    return {"node": n.id, "card": card, "from_role": from_name, "rounds": rounds, "did": "rerouted", "ok": True,
            "to_role": to.name, "applied": True, "proposal": pid or None, "mode": mode, "reason": reason,
            "to_profile": sent.get("to_profile"), "moved": sent.get("moved"), "unblocked": bool(released),
            **({"errors": errs} if errs else {})}


def _reroute_after(rel: str, plan, n, card: str, from_name: str, entry: dict) -> dict | None:
    """The next step for a card whose reroute the journal already recorded (the `factory.reroute` marker).

    None when the marker is the end of the road: the lead applied the move itself, or the card was held.
    Otherwise the marker carries a proposal and this settles it, from what the owner did with it:
      - still open: the card waits for them -- it is held (blocked) so the role that just failed it twice
        cannot take it a third time while the decision is pending; a card the owner has since put back in
        front of its worker is recorded once (`restarted`), reported as nothing, and then left alone, so
        the round cap stops a further round on that role and no pass journals the same wait again;
      - accepted, and the plan's `role::` now names the role the proposal set: the task is sent fresh on
        that role (`_reroute_send`), and a card the wait had blocked is put back to `ready`;
      - dropped, accepted onto another role than the proposal named, or gone from the store: the move did
        not happen, so the card is held for the owner like a task with nowhere to go.
    """
    pid = str(entry.get("proposal") or "")
    to_name = str(entry.get("to_role") or "")
    rounds = int(entry.get("rounds") or 0)
    if not pid or not to_name or entry.get("applied") or entry.get("held"):
        return None                    # the move was applied, or the card was held: nothing left to do
    mode = str(entry.get("mode") or mode_of(plan.meta))
    skipped = list(entry.get("skipped") or [])
    st = str((_reroute_proposal(rel, pid) or {}).get("status") or "")
    if st == "open":
        board = (plan.meta.get("board") or "").strip()
        live = (ov.kanban_lookup([card]).get(card) or {}) if board else {}
        if entry.get("waiting") and live.get("status") != "ready":
            return None                # already held on this proposal: nothing left to do this pass
        if _reroute_wait_recorded(rel, card, pid):
            return None                # the owner has the card back in front of its worker: the wait is
                                       # recorded, and the round cap is what a further round gets
        reason = (f"failed {rounds} rounds on {from_name}: the lead proposes moving this task to "
                  f"'{to_name}' (proposal {pid}); it needs your decision")
        _reroute_hold(rel, plan, n, card, reason, from_role=from_name, rounds=rounds, mode=mode,
                      to_role=to_name, pid=pid, held=False, waiting=True, restarted=True,
                      gates=list(entry.get("gates") or []), skipped=skipped)
        return None                    # recorded, not acted on: the round cap applies to this pass
    if st == "accepted" and (n.f("role") or "").strip() == to_name:
        from . import settings
        to = settings.get_role(to_name)
        if to is not None:
            reason = (f"the task failed {rounds} review rounds on '{from_name}'; the owner accepted the move "
                      f"to '{to_name}' (proposal {pid})")
            return _reroute_sent(rel, plan, n, card, to, from_name, rounds, mode, pid=pid, unblock=True,
                                 reason=reason, skipped=skipped)
        reason = (f"failed {rounds} rounds on {from_name}: proposal {pid} moved the task to '{to_name}', a "
                  f"role that is no longer in Settings > Roles; it needs your decision")
        return _reroute_hold(rel, plan, n, card, reason, from_role=from_name, rounds=rounds, mode=mode,
                             to_role=to_name, pid=pid, refused="role gone", skipped=skipped)
    reason = (f"failed {rounds} rounds on {from_name}: the proposed move to '{to_name}' (proposal {pid}) "
              f"was not taken up; it needs your decision")
    return _reroute_hold(rel, plan, n, card, reason, from_role=from_name, rounds=rounds, mode=mode,
                         to_role=to_name, pid=pid, refused=st or "gone", skipped=skipped)


def reroute(rel: str, nid: str, card: str = "", *, plan=None, ix: "Index | None" = None,
            actor: str = "factory") -> dict:
    """Move a task that has failed `REROUTE_ROUNDS` review rounds on its role to another role.

    The lead picks another role (`reroute_pick`) and then either applies the `role::` edit itself --
    `autonomy: auto`, journalled as `factory.reroute` with both role names -- or writes a proposal
    through `proposals.py` for the owner to accept (off, shadow, and auto when a gate fires). The task is
    sent fresh (`_reroute_send`); a proposed move waits: the card is held (blocked) until the owner decides,
    and the pass that sees it again reads their decision (`_reroute_after`: accepted sends the task fresh on
    the new role, dropped leaves the card held). With no row that fits, the card is held with the reason
    "failed N rounds on <role>, no other role fits".

    `plan`/`ix` are the caller's own reads when it has them (`_lane_reroute` passes the tick's), so a pass
    does not re-read the plan and the journal once per ready card.

    Never moves a task twice on one role: the journal's `factory.reroute` entry for this card and this role
    is the marker, so a card below the trigger, or one already moved (or held) on this role, is left alone.
    `did` is one of: no reroute | rerouted | proposed | held | reroute failed.
    """
    plan = plan if plan is not None else svc.load_plan(svc.VAULT, rel)
    n = plan.nodes.get(nid)
    if n is None:
        return {"node": nid, "did": "reroute failed", "ok": False, "errors": [f"no task '{nid}' in {rel}"]}
    card = (card or n.f("card") or "").strip()
    if not card:
        return {"node": nid, "did": "no reroute", "ok": True, "why": "the task has no card yet"}
    if n.status in ov.LANDED:
        return {"node": nid, "did": "no reroute", "ok": True, "card": card, "why": f"the task is {n.status}"}
    failing_name, rounds = reroute_rounds(rel, card, ix)
    base = {"node": nid, "card": card, "from_role": failing_name, "rounds": rounds}
    if rounds < REROUTE_ROUNDS:
        return {**base, "did": "no reroute", "ok": True,
                "why": f"failed {rounds} of {REROUTE_ROUNDS} rounds on '{failing_name}'"}
    done = _reroute_marker(rel, card, failing_name)
    if done is not None:
        step = _reroute_after(rel, plan, n, card, failing_name, done)
        return step if step is not None else {
            **base, "did": "no reroute", "ok": True, "to_role": done.get("to_role"),
            "why": "this card was already moved or held on this role"}
    pick = reroute_pick(plan, nid, card_role(rel, card))
    mode = mode_of(plan.meta)
    if pick["role"] is None:
        reason = f"failed {REROUTE_ROUNDS} rounds on {failing_name}, no other role fits"
        held = _reroute_hold(rel, plan, n, card, reason, from_role=failing_name, rounds=rounds, mode=mode,
                             actor=actor, skipped=pick.get("skipped") or [])
        return {**base, "did": "held", "ok": True, "to_role": None, "reason": reason,
                "blocked": held["blocked"], **({} if held.get("errors") else {})}
    to = pick["role"]
    op = {"op": "set", "node": nid, "field": "role", "value": to.name}
    reason = f"the task failed {rounds} review rounds on '{failing_name}'; the lead moves it to '{to.name}'"
    applied, pid, gates = False, "", []
    try:
        if mode == "auto":
            res = svc.apply_or_propose(rel, [op], actor=actor, source="factory", reason=reason)
            applied = bool(res.get("applied"))
            if not applied:                # a gate fired (finished work, a plan switch): the owner decides
                pid = str((res.get("proposal") or {}).get("id") or "")
                gates = list(res.get("gates") or [])
        else:
            from . import proposals
            pid = str((proposals.create(rel, [op], reason=reason, actor=actor, source="factory")).get("id") or "")
    except Exception as e:  # noqa: BLE001 - ProposalError, OpError, Conflict, a broken store: report, never crash a tick
        return {**base, "did": "reroute failed", "ok": False, "to_role": to.name, "errors": [str(e)]}
    if applied:
        return _reroute_sent(rel, plan, n, card, to, failing_name, rounds, mode, gates=gates, actor=actor,
                             reason=reason, skipped=pick.get("skipped") or [])
    if not pid:
        # no proposal to settle: the card is held rather than left to the role that just failed it twice
        reason = (f"failed {rounds} rounds on {failing_name}: the move to '{to.name}' could not be proposed; "
                  f"it needs your decision")
        held = _reroute_hold(rel, plan, n, card, reason, from_role=failing_name, rounds=rounds, mode=mode,
                             to_role=to.name, gates=gates, actor=actor, skipped=pick.get("skipped") or [])
        return {**base, "did": "held", "ok": True, "to_role": to.name, "reason": reason, "gates": gates,
                "blocked": held["blocked"], **({} if held.get("errors") else {})}
    # the move is the owner's to make: the card waits on the proposal, blocked, so the role that just
    # failed it twice cannot take it a third time before the decision lands
    wait_reason = (f"failed {rounds} rounds on {failing_name}: the lead proposes moving this task to "
                   f"'{to.name}' (proposal {pid}); it needs your decision")
    held = _reroute_hold(rel, plan, n, card, wait_reason, from_role=failing_name, rounds=rounds, mode=mode,
                         to_role=to.name, pid=pid, held=False, waiting=True, gates=gates, actor=actor,
                         skipped=pick.get("skipped") or [])
    return {**base, "did": "proposed", "ok": True, "to_role": to.name, "applied": False, "proposal": pid,
            "gates": gates, "mode": mode, "reason": wait_reason, "blocked": held["blocked"],
            **({} if held.get("errors") else {})}


def _lane_reroute(rel: str, plan, n, card: str, ix: Index) -> list[dict]:
    """The lead moves a ready card that has failed `REROUTE_ROUNDS` rounds on its role to another role.

    One step of the lane reconciler, for a `ready` card (the card is back with its role's worker after a
    failed round): it asks `reroute` once per card per role -- the journal entry is the marker -- and
    reports what it did. `reroute` also settles a proposal the owner has decided since (accepted sends the
    task fresh on the new role, dropped holds it), so a card put back in front of its worker while a
    proposal was open is settled here too. Skipped while Settings > Roles lists no role besides the
    builder: with nowhere to move a task to, the round cap is what a twice-failed card gets, and a plan
    that uses no roles keeps exactly the sending and stopping it had before roles existed.
    """
    from . import settings
    try:
        if len(settings.all_roles()) < 2:
            return []
    except ValueError:
        return []                      # a hand-broken store: never a crashed tick
    r = reroute(rel, n.id, card, plan=plan, ix=ix)
    return [r] if r.get("did") in ("rerouted", "proposed", "held") else []


def _lane_reroute_settle(rel: str, plan, n, card: str, ix: Index) -> list[dict]:
    """The owner decided the reroute proposal a card was held on: the accepted move is sent fresh here.

    A card the wait blocked is not `ready`, so `_lane_reroute` never sees it: this is the other end of the
    same step, for a card whose role already has a `factory.reroute` entry. A card with no such entry -- one
    blocked by the round cap, a stop, or the owner -- is not this step's business and reports nothing.
    """
    from . import settings
    try:
        if len(settings.all_roles()) < 2:
            return []
    except ValueError:
        return []
    failing_name, _rounds = reroute_rounds(rel, card, ix)
    if _reroute_marker(rel, card, failing_name) is None:
        return []
    r = reroute(rel, n.id, card, plan=plan, ix=ix)
    return [r] if r.get("did") in ("rerouted", "held") else []


def _policy():
    from . import policy
    return policy


def _memory():
    from . import memory   # lazily: memory imports service
    return memory


def _iso(ts: float | None) -> str | None:
    return time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(ts)) if ts else None


def card_text(card: str) -> str:
    """Full result text of a card (the review verdict), read-only. kanban_lookup trims to 300 chars."""
    for _board, db in ov.kanban_dbs():
        try:
            con = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=2)
            r = con.execute("select result from tasks where id=?", (card,)).fetchone()
            if r is None:
                con.close()
                continue
            text = r[0] or ""
            # `result` is often just the first line ("VERDICT: approve"); the run summary holds the evidence.
            s = con.execute("select summary from task_runs where task_id=? and summary is not null and summary != '' "
                            "order by id desc limit 1", (card,)).fetchone()
            full = (s[0] if s else "") or ""
            if len(full.strip()) > len(text.strip()):
                text = full
            con.close()
            return text
        except sqlite3.Error:
            continue
    return ""


def card_probes(card: str) -> int | None:
    """Commands the card's last worker session ran (`overlays.session_probes`), via the run's
    `worker_session_id`. None when unknown (an older run, a pruned session): the text count stands."""
    for _board, db in ov.kanban_dbs():
        try:
            con = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=2)
            try:
                r = con.execute("select profile, metadata from task_runs where task_id=? order by id desc limit 1",
                                (card,)).fetchone()
            finally:
                con.close()
        except sqlite3.Error:
            continue
        if r is None:
            continue
        try:
            meta = json.loads(r[1] or "{}")
        except (TypeError, ValueError):
            return None
        sid = meta.get("worker_session_id") if isinstance(meta, dict) else None
        return ov.session_probes(str(r[0] or ""), str(sid or "")) if sid else None
    return None


def with_session_probes(rv: dict, card: str) -> dict:
    """A verdict whose text shows no command gets the reviewer's real command count from its session
    (`ran`). Never lowers a text count; `ran` is journalled either way so replay and metrics can see it."""
    ran = card_probes(card)
    rv["ran"] = ran
    if ran and not rv.get("probes"):
        rv["probes"] = ran
        rv["probes_from"] = "session"
    return rv


def _shots(ix: Index, card: str) -> list[str]:
    """PNG files the last build, its screen run and the lead reported for this build (that exist), newest sources last."""
    from . import shots
    found: list[str] = []
    e = ix.verify.get(card) or {}
    re_ = ix.review_card.get(card)
    lead = ix.owner_lead.get(card)
    for src in (e.get("shots") or [], shots.screen_pngs(e.get("report")),
                (ix.verdict.get((re_ or {}).get("card")) or {}).get("shots") or [],
                (ix.verdict.get((lead or {}).get("card")) or {}).get("shots") or []):
        found += [x for x in src if isinstance(x, str) and x not in found and shots.is_png(x)]
    return found[:shots.MAX_SHOTS]


# -------------------------------------------------------------- pipeline --
def flow_of(meta: dict) -> str:
    """`flow: lane` in plan frontmatter opts the plan into the same-card review lane; anything else is the old flow."""
    return "lane" if str((meta or {}).get("flow") or "").strip().lower() == "lane" else "old"


def pipelines(rel: str, plan, nodes: list[dict], kan: dict) -> dict[str, dict]:
    """Factory state per leaf, for service.view. Old flow: only for plans with autonomy shadow/auto, and for the
    leaves whose merged task still owes its plan tick (`owed`) when autonomy is off. Lane flow: always (the stage
    is read off the card, so it needs no autonomy mode)."""
    if flow_of(plan.meta) == "lane":
        return _lane_pipelines(rel, plan, nodes, kan)
    mode = mode_of(plan.meta)
    if mode == "off" and not any(d.get("owed") for d in nodes):
        return {}
    ix = Index(rel)
    review_cards = [e["card"] for e in list(ix.review_card.values()) + list(ix.owner_lead.values()) if e.get("card")]
    rk = ov.kanban_lookup(review_cards) if review_cards else {}
    out = {}
    for d in nodes:
        if d["children"] or d["id"] == plan.root or d.get("kind") in HUMAN_KINDS:
            continue
        if mode == "off" and not d.get("owed"):     # an autonomy-off plan shows only its merged work waiting to be told
            continue
        out[d["id"]] = _stage(d, ix, kan, rk, auto=mode == "auto")
    return out


def _stage(d: dict, ix: Index, kan: dict, rk: dict, auto: bool = False) -> dict:
    nid, card = d["id"], d.get("card")
    p = {"stage": "planned", "tier": None, "reasons": [], "summary": None, "verify": None, "review": None,
         "commit": None, "landed_at": None, "since": _iso(ix.last_ts.get(nid))}
    land = ix.landed.get(nid)
    if land and ix.undone.get(nid, 0) < float(land.get("ts") or 0):
        p.update(commit=land.get("commit"), landed_at=land.get("time"), tier=land.get("tier"))
    if d["status"] in ("done", "dropped"):
        p["stage"] = "landed"
        p["summary"] = (land or {}).get("summary")
        return p
    if d.get("owed"):
        # merged, but the plan tick is owed until GitHub answers (service.retry_owed)
        p.update(stage="landed", reasons=[svc.OWED_MESSAGE], summary=(land or {}).get("summary"))
        return p
    if not card:
        return p
    k = kan.get(card) or {}
    st = k.get("status")
    rework = card in ix.rework_cards
    if not k:
        p.update(stage="building", reasons=["its ticket isn't visible on any board"])
        return p
    if st in ("todo", "ready", "scheduled", "triage"):  # ticket exists but no worker has it yet (lane busy)
        p.update(stage="queued", reasons=["waiting for a free worker" + (" (second try)" if rework else "")])
        return p
    if st in RUNNING_CARD:
        p["stage"] = "rework" if rework else "building"
        return p
    if st == "blocked":
        lr = k.get("last_run") or {}
        if lr.get("outcome") or lr.get("status"):
            p.update(stage="stopped", tier="T3", reasons=[f"the worker stopped: {(lr.get('summary') or lr.get('outcome') or 'see the ticket')[:STOP_CAP]}"])
        else:
            p["stage"] = "queued"
        return p
    if st not in FINISHED_CARD:
        p["stage"] = "building"
        return p
    lead = ix.pending_lead(card, nid)
    if lead:   # the owner sent it back: a lead is turning the note into checks and fixes
        p.update(stage="reviewing", reasons=["a lead is turning your note into checks and fixes" if (rk.get(lead["card"]) or {}).get("status") == "running"
                                              else "your note is waiting for a lead"])
        return p
    appr = ix.lead_approved.get((ix.owner_lead.get(card) or {}).get("card") or "")
    if appr:  # the lead read the owner's note and approved: nothing to fix, so the work is the owner's to accept
        rep0 = ix.report(card) or {}
        p.update(verify=rep0 or None, summary=rep0.get("summary"), shots=_shots(ix, card), stage="reviewing", tier="T2",
                 reasons=["a lead read your note and found nothing to fix: accept it or send it back"])
        p["review"] = {"verdict": "approve", "lines": appr.get("lines") or [], "card": appr.get("lead_card") or "",
                       "model": ""}
        return p
    rep = ix.report(card)
    if not rep:
        p["stage"] = "verifying"
        return p
    p.update(verify=rep, summary=rep.get("summary"))
    p["shots"] = _shots(ix, card)
    dec_red = ix.decision.get(card)
    re_ = ix.review_card.get(card)
    if rep.get("ok") is False and not (re_ and re_.get("diagnose")):
        if auto and not dec_red and _policy().checks_only_red(rep):
            p.update(stage="rework", reasons=["checks failed; it goes back to the builder"])
            return p
        p.update(stage="stopped", tier=(dec_red or {}).get("tier", "T3"),
                 reasons=(dec_red or {}).get("reasons") or ["checks failed"])
        return p
    if not re_:
        p["stage"] = "reviewing"
        p["reasons"] = ["checks passed; waiting for a reviewer"]
        return p
    rc = re_["card"]
    v = ix.verdict.get(rc)
    if not v:
        p["stage"] = "reviewing"
        p["reasons"] = ["a reviewer is reading it" if (rk.get(rc) or {}).get("status") == "running" else "waiting for a reviewer"]
        return p
    p["review"] = {"verdict": v.get("verdict"), "lines": v.get("lines") or [], "card": rc, "model": v.get("model") or ""}
    dec = ix.decision.get(rc)
    if not dec:
        p["stage"] = "reviewing"
        return p
    p.update(tier=dec.get("tier"), reasons=dec.get("reasons") or [])
    act = dec.get("action")
    # an unreadable review verdict (no VERDICT: line, already retried once) is a visible stop for the owner,
    # not a silent wait
    p["stage"] = ("stopped" if act == "stop" or dec.get("tier") == "T3" or dec.get("verdict") == "unknown"
                  else "rework" if act == "rework" else "reviewing")
    return p


# ----------------------------------------------------------- lane flow stage --
# Lane flow keeps one card per task for its whole life: build, review and rework are runs on it. The stage is read
# from the card's status, its lifecycle events (review_requested / changes_requested / completed / blocked ...) and
# its runs, never from the journal. Output is the same dict as `_stage` (the UI reads `stage`), plus two additive keys:
#   lane_stage  building | checking | reviewing | changes asked | approved | stopped   (planned/queued/landed otherwise)
#   round       1 for the first build, +1 for every time the reviewer asked for changes
# `stage` stays inside the UI's Stage type: changes asked -> rework (building lane), approved -> verifying (checking
# lane: the landing step re-runs the checks on the approved commit before it merges).
_LANE_STOPS = ("blocked", "gave_up", "routed_to_triage", "crashed")
HELD_WORDS = "queued, not started: press Start"
HELD_REASON = "initial_status"   # the block Kanban records on a card created held (`--initial-status blocked`)
ROUND_CAP = "round cap"   # starts the block reason the reconciler gives a card that used up its review rounds
STOP_CAP = 2000          # a stop reason is kept whole: it is the question the owner is asked, cut anywhere it loses the options


def _is_held(k: dict, evs: list[dict]) -> bool:
    """A card sent held and not started yet: Kanban status `blocked`, no run ever, and its only stop event is the\n    creation-time `initial_status` block. That is a queued task waiting for Start, not a stopped worker."""
    if k.get("status") != "blocked":
        return False
    lr = k.get("last_run") or {}
    if lr.get("outcome") or lr.get("status"):
        return False
    stops = [e for e in evs if e["kind"] in _LANE_STOPS]
    return all(e["kind"] == "blocked" and (e.get("reason") or "").strip() == HELD_REASON for e in stops)


def _is_lane_card(ix: Index, card: str) -> bool:
    """Whether the lane reconciler judges this card.

    `dispatch` tags `card.dispatched` with `flow: lane` only when the plan was already `flow: lane` at
    dispatch time, so a tagged card was created in lane flow. A card whose dispatch event carries no tag
    was created while the plan ran the old flow - no card switches flow mid-build (the Hermes-native
    rule), so the lane never judges it: it is listed as pre-switch instead and keeps its old-flow life.
    A card with no `card.dispatched` at all was made outside plangraph's dispatch (the owner's own cards
    on a plan that has been lane all along) and is judged as it always has been."""
    e = ix.builder_of.get(card)
    if e is None:
        return True
    return str(e.get("flow") or "").strip().lower() == "lane"


def _lane_pre_switch(rel: str, nodes: list, ix: Index) -> list[dict]:
    """The plan's cards that were created while it ran the old flow (see `_is_lane_card`).

    They wait on an old-flow decision; the pass lists them once per distinct set as
    `factory.pre_switch` so the owner sees what is still waiting from before the switch. A changed set
    lists again, an unchanged one never repeats, and an emptied set (every card resolved) lists nothing."""
    if not nodes:
        return []
    cards = [n.f("card") for n in nodes]
    if ix.pre_switch and {c for c in ix.pre_switch.get("cards") or []} == set(cards):
        return []
    reason = ("from before the switch: created while the plan ran the old flow; they wait on an old-flow "
              "decision, the factory does not judge them")
    e = journal.emit("factory.pre_switch", rel, "factory", None, cards=cards, nodes=[n.id for n in nodes], reason=reason)
    if e:
        ix.pre_switch = e
    return [{"node": None, "did": "pre-switch listed", "cards": cards, "nodes": [n.id for n in nodes], "reason": reason}]


def _lane_pipelines(rel: str, plan, nodes: list[dict], kan: dict) -> dict[str, dict]:
    ix = Index(rel)
    board = (plan.meta.get("board") or "").strip()
    cards = sorted({d["card"] for d in nodes if d.get("card")})
    by_card: dict[str, list[dict]] = {}
    for e in (ov.card_events(board, cards) if board and cards else []):
        by_card.setdefault(e["card"], []).append(e)
    ctx = {"board": board, "events": by_card, "reviewer": (plan.meta.get("reviewer") or "").strip(),
           "plan": plan}
    out = {}
    for d in nodes:
        if d["children"] or d["id"] == plan.root or d.get("kind") in HUMAN_KINDS:
            continue
        out[d["id"]] = _lane_stage(d, ix, kan, ctx)
    return out


def _first_line(text: str, limit: int = 140) -> str:
    for line in (text or "").splitlines():
        if line.strip():
            return line.strip()[:limit]
    return ""


LAND_REASON_LINES = 3       # the raised reason and the owner's message carry the first lines of the error


def _first_lines(text: str, limit: int = LAND_REASON_LINES, width: int = 300) -> str:
    """The first `limit` non-empty lines of `text`, joined and cut to `width`.

    A landing error is often a wall of git or hook output; the owner needs its opening lines (what failed),
    not the whole thing."""
    lines: list[str] = []
    for line in (text or "").splitlines():
        if line.strip():
            lines.append(line.strip())
            if len(lines) >= limit:
                break
    return "\n".join(lines)[:width]


def _lane_stage(d: dict, ix: Index, kan: dict, ctx: dict) -> dict:
    nid, card = d["id"], d.get("card")
    p = {"stage": "planned", "tier": None, "reasons": [], "summary": None, "verify": None, "review": None,
         "commit": None, "landed_at": None, "since": _iso(ix.last_ts.get(nid)), "lane_stage": "planned", "round": 1}
    land = ix.landed.get(nid)
    if land and ix.undone.get(nid, 0) < float(land.get("ts") or 0):
        p.update(commit=land.get("commit"), landed_at=land.get("time"), tier=land.get("tier"))
    if d["status"] in ("done", "dropped"):
        p.update(stage="landed", lane_stage="landed", summary=(land or {}).get("summary"))
        return p
    if d.get("owed"):
        # merged, but the plan tick is owed until GitHub answers (service.retry_owed)
        p.update(stage="landed", lane_stage="landed", reasons=[svc.OWED_MESSAGE],
                 summary=(land or {}).get("summary"))
        return p
    if not card:
        return p

    def put(stage: str, lane_stage: str, *reasons: str, tier: str | None = None) -> dict:
        p.update(stage=stage, lane_stage=lane_stage, reasons=[r for r in reasons if r], tier=tier)
        return p

    k = kan.get(card) or {}
    st = k.get("status")
    evs = ctx["events"].get(card, [])
    if evs:
        p["since"] = _iso(evs[-1]["at"]) or p["since"]
    asked = [e for e in evs if e["kind"] == "changes_requested"]
    life = [e for e in evs if e["kind"] in ("review_requested", "changes_requested", "completed")]
    last = life[-1] if life else None
    p["round"] = len(asked) + 1
    again = " (second try)" if asked else ""
    if not _is_lane_card(ix, card):
        # created before the plan went `flow: lane`: it keeps its old-flow life and never wears a stop the
        # lane reconciler would have fabricated (no card switches flow mid-build); the owner decides
        st = k.get("status")
        why = ("pre-switch: created before the plan went `flow: lane`; it waits on an old-flow decision, "
               "the factory does not judge it")
        if not k:
            return put("queued", "pre-switch", why + "; its ticket isn't visible on any board")
        if st in ("review", "done"):
            return put("reviewing", "pre-switch", why)
        if st == "running":
            return put("building", "pre-switch", why)
        if _is_held(k, evs):
            return put("queued", "pre-switch", why, HELD_WORDS)
        if st in ("blocked", "triage"):
            stop = next((e for e in reversed(evs) if e["kind"] in _LANE_STOPS), None)
            lr = k.get("last_run") or {}
            if stop:
                return put("stopped", "pre-switch", "pre-switch, and the worker stopped: "
                           + (stop.get("reason") or stop["kind"].replace("_", " "))[:STOP_CAP])
            if lr.get("outcome") or lr.get("status"):
                return put("stopped", "pre-switch", "pre-switch, and the worker stopped: "
                           + (lr.get("summary") or lr.get("outcome") or "see the ticket")[:STOP_CAP])
        return put("queued", "pre-switch", why)
    if not k:
        return put("building", "building", "its ticket isn't visible on any board")
    if last and last["kind"] == "changes_requested" and st in ("running", "ready", "todo", "scheduled", "triage"):
        p["review"] = {"verdict": "changes", "lines": [l.strip() for l in last["reason"].splitlines() if l.strip()],
                       "card": card, "model": ""}
    if _is_held(k, evs):                 # sent held: queued until the owner presses Start, not a problem
        return put("queued", "building", HELD_WORDS)
    if st == "blocked" or (st == "triage" and any(e["kind"] == "routed_to_triage" for e in evs)):
        stop = next((e for e in reversed(evs) if e["kind"] in _LANE_STOPS), None)
        lr = k.get("last_run") or {}
        if stop:
            why = stop["reason"] or stop["kind"].replace("_", " ")
            if why.startswith(ROUND_CAP):   # our own block: say it as it is, the worker did not stop
                return put("stopped", "stopped", why[:STOP_CAP], tier="T3")
            return put("stopped", "stopped", f"the worker stopped: {why[:STOP_CAP]}", tier="T3")
        if lr.get("outcome") or lr.get("status"):
            return put("stopped", "stopped", f"the worker stopped: {(lr.get('summary') or lr.get('outcome') or 'see the ticket')[:STOP_CAP]}", tier="T3")
        return put("queued", "building", "held until it is sent")
    if st in ("todo", "ready", "scheduled", "triage"):
        if last and last["kind"] == "changes_requested":
            return put("rework", "changes asked", "the reviewer asked for changes: " + (_first_line(last["reason"]) or "see the ticket"),
                       "waiting for the builder to pick it up again")
        return put("queued", "building", "waiting for a free worker" + again)
    if st == "running":
        if last and last["kind"] == "review_requested":     # the builder's run ended in review_requested: a running card is the reviewer's run
            return put("reviewing", "reviewing", "a reviewer is reading it")
        if last and last["kind"] == "changes_requested":
            return put("rework", "changes asked", "the reviewer asked for changes: " + (_first_line(last["reason"]) or "see the ticket"),
                       "the builder is fixing them")
        return put("building", "building")
    if st == "review":
        who = (k.get("assignee") or "").strip()
        # the reviewer this card's role hands its work to: the one its send froze, else chosen now
        plan = ctx.get("plan")
        want = ix.lane_reviewer.get(card) or (lane_reviewer_for(ix.rel, plan, nid) if plan else ctx["reviewer"])
        wrong = want and who and who != want
        return put("reviewing", "reviewing", f"waiting for the reviewer; it is assigned to {who}, not {want}" if wrong
                   else "waiting for a reviewer")
    if st == "done":
        # approved = the card was completed straight after a review request (a reviewer's run ends in kanban_complete);
        # a completed that follows changes_requested, or no review at all, is a build handed back without review
        approved = bool(last and last["kind"] == "completed" and len(life) > 1 and life[-2]["kind"] == "review_requested")
        eid = last["id"] if last else 0
        stuck = ix.raised.get(card, {}).get(eid)           # self-review / unreviewed: raised by the reconciler
        if stuck:
            return put("stopped", "stopped", stuck.get("reason") or "it needs your look", tier="T3")
        lf = ix.land_failed.get(card)
        if approved and lf and lf.get("event") == eid:
            return put("stopped", "stopped", "landing failed: " + str(lf.get("error") or "see the journal")[:200], tier="T3")
        pr = ix.pr_opened.get(card)
        if approved and pr and pr.get("event") == eid:
            return put("verifying", "pull request", f"pull request #{pr.get('pr')} is open; it lands when its checks pass",
                       tier=pr.get("tier"))
        rep = ix.report(card)
        if (ix.verify.get(card) or {}).get("landing") and (ix.verify[card].get("event") != eid):
            rep = None                                       # a report on an earlier hand-off, not this one
        if approved:
            runs = ov.card_runs(ctx["board"], card) if ctx["board"] else []
            done_run = next((r for r in reversed(runs) if r["outcome"] == "completed"), {})
            lines = [l.strip() for l in (done_run.get("summary") or last.get("summary") or "").splitlines() if l.strip()]
            p["review"] = {"verdict": "approve", "lines": lines, "card": card,
                           "model": str((done_run.get("metadata") or {}).get("model") or "")}
        if rep:
            p.update(verify=rep, summary=rep.get("summary"), shots=_shots(ix, card))
            if rep.get("ok") is False:
                return put("stopped", "stopped", "checks failed" + (" on the approved commit" if approved else ""), tier="T3")
        if approved:
            dec = ix.decision.get(card)
            if rep and dec and dec.get("event") == eid:     # policy has looked at the verified commit
                reasons = list(dec.get("reasons") or [])
                if dec.get("action") == "stop" or dec.get("tier") == "T3":
                    return put("stopped", "stopped", *(reasons or ["policy stopped it"]), tier=dec.get("tier") or "T3")
                return put("reviewing", "approved", *reasons, tier=dec.get("tier"))
            return put("verifying", "approved", "approved by the reviewer; its tests run once more before it lands")
        return put("verifying", "checking", "built, no reviewer asked yet; its tests run next")
    return put("building", "building")


def _retry_review(rel: str, n, card: str, rc: str, ix: Index, rep: dict) -> dict:
    """Re-dispatch a review whose answer had no verdict line - once per build: a fresh card with its own
    idempotency key and the same parent, so the reviewer looks at the build again (journal:
    `factory.review_retry`). -> {"card": tid} on success, else {"errors": [..]} and the factory stops
    the node for the owner instead of waiting silently."""
    from . import dispatch, registry
    plan = svc.load_plan(svc.VAULT, rel)
    board = (plan.meta.get("board") or "").strip()
    reviewer = (plan.meta.get("reviewer") or _plan_default("roles.reviewer", "reviewer") or "reviewer").strip()
    if not board:
        return {"errors": ["the plan has no board: the review cannot be re-sent"]}
    if ix.review_retry.get(card, 0):
        return {"errors": [f"the review for this build has already been re-sent once ({rc})"]}
    problems = list(registry.check(reviewer, board))
    if problems:
        return {"errors": problems}
    body = dispatch.review_brief(rel, n.id, verify=rep, builder=card)
    args = ["--board", board, "create", f"Review: {n.title} (retry)", "--body-file", "-",
            "--assignee", reviewer, "--idempotency-key", f"plangraph:{rel}:{n.id}:review-retry:{card}",
            "--created-by", "plangraph", "--json", "--parent", card]
    try:
        r = dispatch._hermes(*args, input=body)
    except subprocess.TimeoutExpired:
        return {"errors": ["hermes kanban create timed out"]}
    if r.returncode != 0:
        return {"errors": [(r.stderr or r.stdout).strip()[-300:]]}
    try:
        data = json.loads(r.stdout)
        tid = data.get("id") or data.get("task", {}).get("id") or data.get("task_id")
    except json.JSONDecodeError:
        m = re.search(r"\bt_[0-9a-f]{6,}\b", r.stdout)
        tid = m.group(0) if m else None
    if not tid:
        return {"errors": [f"no task id in output: {r.stdout[:200]}"]}
    head, grev = dispatch._repo_state(rel)
    journal.card_dispatched(rel, n.id, tid, pack_hash=hashlib.sha256(body.encode()).hexdigest()[:16],
                            graph_rev=grev, head=head, profile=reviewer, board=board,
                            baseline=dispatch._baseline(body), parents=[card],
                            role="review", reviews_card=card, by_tick=True)
    journal.emit("factory.review_retry", rel, "factory", n.id, card=card, review_card=tid, old_card=rc,
                 reason="the reviewer's answer had no verdict line")
    return {"card": tid}


ESCALATION_NOTES = {
    "review_retry": ("## Why you are asked again\nA reviewer approved this build without running anything. An approval "
                     "only counts when it is backed by commands you ran: run the acceptance checks and at least one "
                     "probe of your own (show each command and its exit code), then give your VERDICT."),
    "heavy_review": ("## Why you are asked\nYou are the senior reviewer. This build passed its checks and a first "
                     "review, but it is higher risk (it touches widely used files or a lot of the system), so it "
                     "needs a careful second look before it lands. Run the acceptance checks and probes of your own "
                     "(show each command and its exit code), look for what could break elsewhere, then give your "
                     "VERDICT."),
}


def _escalate_review(rel: str, n, card: str, rc: str, rep: dict, step: str, meta: dict) -> dict:
    """Ask the next step of the ladder instead of the owner: one fresh review card for this
    build, to the same reviewer (`review_retry`) or the plan's `reviewer_heavy:` (`heavy_review`). Its own
    idempotency key, so Kanban never hands back the first review. -> {"card": tid} or {"errors": [..]}."""
    from . import dispatch, registry
    board = (meta.get("board") or "").strip()
    who = ((meta.get("reviewer_heavy") if step == "heavy_review" else meta.get("reviewer")) or "").strip()
    if not board or not who:
        return {"errors": [f"the plan names no {'reviewer_heavy' if step == 'heavy_review' else 'reviewer'}"]}
    problems = list(registry.check(who, board))
    if problems:
        return {"errors": problems}
    body = dispatch.review_brief(rel, n.id, verify=rep, builder=card) + "\n\n" + ESCALATION_NOTES[step] + "\n"
    title = f"Review: {n.title} ({'senior review' if step == 'heavy_review' else 'run the checks'})"
    args = ["--board", board, "create", title, "--body-file", "-", "--assignee", who,
            "--idempotency-key", f"plangraph:{rel}:{n.id}:{step}:{card}", "--created-by", "plangraph", "--json",
            "--parent", card]
    try:
        r = dispatch._hermes(*args, input=body)
    except subprocess.TimeoutExpired:
        return {"errors": ["hermes kanban create timed out"]}
    if r.returncode != 0:
        return {"errors": [(r.stderr or r.stdout).strip()[-300:]]}
    try:
        data = json.loads(r.stdout)
        tid = data.get("id") or data.get("task", {}).get("id") or data.get("task_id")
    except json.JSONDecodeError:
        m = re.search(r"\bt_[0-9a-f]{6,}\b", r.stdout)
        tid = m.group(0) if m else None
    if not tid or tid == rc:
        return {"errors": [f"no new task id in output: {r.stdout[:200]}"]}
    head, grev = dispatch._repo_state(rel)
    journal.card_dispatched(rel, n.id, tid, pack_hash=hashlib.sha256(body.encode()).hexdigest()[:16],
                            graph_rev=grev, head=head, profile=who, board=board, baseline=dispatch._baseline(body),
                            parents=[card], role="review", reviews_card=card, by_tick=True, escalation=step,
                            escalated_from=rc)
    return {"card": tid}


# ------------------------------------------------------------ lane reconciler --
LANE_HANDOFFS = ("review_requested", "changes_requested", "completed")
DEFAULT_MAX_ROUNDS = 2


def _rebuild_generated(plan, wt: str, nid: str = "", rel: str = "") -> bool:
    """Run the plan's `rebuild:` in the card worktree before the landing check, so built output (`generated:`,
    e.g. plangraph's web_dist) matches the card's source and lands with it. Without this a card that changed
    the web source landed a stale bundle and the next card's landing failed `test_web_dist`.
    True when the rebuild ran clean; a failed rebuild is left for the checks to report. Raises
    `verify.CommandsChanged` before running the rebuild when a held task's commands changed since seen
    (shared plan): `nid` names the task, else the one whose `worktree::` is `wt`."""
    from . import verify
    if rel:
        try:
            plan = svc.load_plan(svc.VAULT, rel)      # fresh text: a pull may have changed the command mid-tick
        except Exception:  # noqa: BLE001 - an unreadable plan falls back to the caller's copy, as before
            pass
    cmd = str(plan.meta.get("rebuild") or "").strip()
    if not cmd or not wt or not os.path.isdir(wt):
        return False
    if not nid:
        nid = verify.node_at_worktree(plan, wt)
    if nid:
        verify.refuse_commands_changed(plan, nid, rel or str(getattr(plan, "path", "") or ""))
    try:
        r = subprocess.run(cmd, shell=True, cwd=wt, capture_output=True, text=True, errors="replace", timeout=600)
    except subprocess.TimeoutExpired:
        return False
    return r.returncode == 0


def _tree_fingerprint(wt: str) -> dict:
    """{id, head} of a card worktree's exact state: HEAD, every uncommitted change and every untracked file's
    bytes. Builders leave their work uncommitted (landing commits it), so the HEAD sha alone would not name
    what the reviewer approved. Same state, same id; an empty id when there is no worktree."""
    if not wt or not os.path.isdir(wt):
        return {"id": "", "head": ""}

    def git(*a: str) -> str:
        r = subprocess.run(["git", "-C", wt, *a], capture_output=True, text=True, errors="replace", timeout=60)
        return r.stdout if r.returncode == 0 else ""
    head = git("rev-parse", "HEAD").strip()
    h = hashlib.sha256()
    h.update(head.encode())
    h.update(git("diff", "HEAD").encode())
    for f in sorted(x for x in git("ls-files", "--others", "--exclude-standard", "-z").split("\0") if x):
        h.update(f.encode())
        try:
            h.update(Path(wt, f).read_bytes())
        except OSError:
            pass
    return {"id": h.hexdigest()[:16], "head": head[:12]}


def _kanban(board: str, *args: str) -> tuple[bool, str]:
    """One `hermes kanban` verb through dispatch (the only writer): (ok, error text)."""
    from . import dispatch
    try:
        r = dispatch._hermes("--board", board, *args)
    except Exception as e:  # noqa: BLE001 - a missing hermes or a timeout is a failed verb, not a crashed tick
        return False, f"{type(e).__name__}: {e}"
    return r.returncode == 0, (r.stderr or r.stdout or "").strip()[-300:]


# --------------------------------------------------------------- stall check --
# A builder can loop: re-reading the same files and changing nothing for hours while its Kanban heartbeat stays
# healthy, so nothing else in the factory notices. The worktree's exact state (`_tree_fingerprint`) is the honest
# progress signal: a card that wrote anything has a new id. But a file write is not the only progress: a worker that
# commented, handed off or started a run is doing something, so the clock also resets on the card's newest Kanban
# event that is not a `heartbeat` - and a reviewer, whose run writes no files, is never judged at all.
STALL_MINUTES = 30   # default minutes of no worktree change after which a running builder is parked and re-sent
STALL_LIMIT = 2      # a node that has stalled this many times is blocked for the owner instead of re-sent


def stall_minutes() -> float:
    """Minutes of no worktree change after which the factory parks a running builder and re-sends the task.
    `PLANGRAPH_STALL_MINUTES` wins (a value that is not a number falls through; zero or negative turns the check
    off), then Settings `limits.stall_minutes`, then the module default (`STALL_MINUTES`, 30)."""
    raw = os.environ.get("PLANGRAPH_STALL_MINUTES", "").strip()
    if raw:
        try:
            return float(raw)
        except ValueError:
            pass
    try:
        from . import settings
        return float(settings.get("limits.stall_minutes"))
    except Exception:  # noqa: BLE001
        return float(STALL_MINUTES)


def _card_activity(board: str, card: str) -> float | None:
    """The newest Kanban event time for `card` whose kind is not `heartbeat`, epoch seconds, or None.

    A file write is not the only progress: a comment, a hand-off, a run starting - any of these says a worker is
    doing something, so the stall clock resets on them. `heartbeat` is excluded on purpose: heartbeats prove a
    live process, not progress, so a builder that only heartbeats for the limit with an unchanged worktree is
    still parked. None when the board has no database here, the card has no such events, or the read fails: the
    clock then falls back to the worktree alone, as before.
    """
    db = ov._board_db(board)
    if db is None:
        return None
    try:
        con = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=2)
        try:
            row = con.execute("select max(created_at) from task_events where task_id=? and kind!='heartbeat'",
                              (card,)).fetchone()
        finally:
            con.close()
    except sqlite3.Error:
        return None
    try:
        return float(row[0]) if row and row[0] is not None else None
    except (TypeError, ValueError):
        return None


def _stall_check(rel: str, plan) -> list[dict]:
    """Park a running builder that has shown no progress for `stall_minutes()`.

    The card worktree's exact state (`_tree_fingerprint`) is journaled as `card.progress` the moment it differs
    from the last state on record, so "unchanged since" survives a factory restart - the journal is the only state
    that crosses processes, and a card's healthy Kanban heartbeat says nothing about whether it is making progress.
    A file write is not the only progress, though: the clock also resets on the card's newest Kanban event that is
    not a `heartbeat` (`_card_activity`) - a comment, a hand-off, a run starting - because a worker that is doing
    something is making progress even when no file changed, while heartbeats alone never reset it. A card in
    `review` status, or one assigned to the plan's reviewer or light reviewer, is never judged: a review run
    writes no files, so the worktree alone would park a reviewer mid-run.
    A running card whose progress has stood still past the limit is commented, stopped with `schedule` (the verb the
    pause path uses on a running card; `block` would orphan the worker), its `card::` is cleared through ops and
    `card.stalled` is journaled - the next tick's normal dispatch re-sends the task with a fresh card, which is
    what breaks the loop. Once a node has stalled `STALL_LIMIT` times it is `block`ed for the owner instead, so a
    task that keeps stalling stops burning workers and asks for a person (the round cap's move). Only cards that
    have a worktree with a real state id are judged. The clock starts the first time a state is seen (at or after
    the card's own start), so a just-dispatched card can never be judged, and a card that keeps working keeps
    resetting it.
    """
    limit = stall_minutes()
    if limit <= 0:
        return []
    board = (plan.meta.get("board") or "").strip()
    if not board:
        return []
    # the profiles that judge nothing: a review-phase run writes no files, so the worktree alone would park it
    reviewers = {x for x in ((plan.meta.get("reviewer") or "").strip(),
                             (plan.meta.get("reviewer_light") or "").strip()) if x}
    nodes = [n for n in plan.nodes.values() if not n.children and n.id != plan.root and n.kind not in HUMAN_KINDS
             and n.f("card") and n.f("worktree").strip() and n.status not in ("done", "dropped")]
    if not nodes:
        return []
    kan = ov.kanban_lookup([n.f("card") for n in nodes])
    ix = Index(rel)
    actions: list[dict] = []
    now = time.time()
    for n in nodes:
        card = n.f("card")
        k = kan.get(card)
        if not isinstance(k, dict) or k.get("status") != "running":
            continue
        if (k.get("assignee") or "").strip() in reviewers:
            continue                                        # the reviewer's run: it writes no files by design
        fp = _tree_fingerprint(n.f("worktree").strip())["id"]
        if not fp:
            continue                                       # no worktree, or not a git tree: nothing to watch
        last = ix.progress.get(card)
        if last and last.get("state") == fp:
            since = float(last.get("ts") or 0)             # the state has stood still since we last saw it
        else:                                              # the state moved (or we first look): start the clock now
            since = now
            journal.emit("card.progress", rel, "factory", n.id, card=card, state=fp, ts=since)
        act = _card_activity(board, card)                  # fresh worker activity is progress too - comments,
        if act is not None and act > since:                # hand-offs, run starts; heartbeats alone are not
            since = act
        minutes = max(0.0, (now - since) / 60.0)
        if minutes < limit:
            continue
        this_stall = ix.stalls.get(n.id, 0) + 1
        if this_stall >= STALL_LIMIT:
            actions.append(_stall_block(rel, n, card, board, minutes, fp, this_stall - 1))
        else:
            actions.append(_stall_park(rel, n, card, board, minutes, fp))
    return actions


def _stall_park(rel: str, n, card: str, board: str, minutes: float, state: str) -> dict:
    """Park a stalled card and clear its `card::` so the next tick sends the task again with a fresh card."""
    mins = int(minutes)
    _kanban(board, "comment", card, f"NO PROGRESS: this card's worktree has not changed in {mins} minutes. A "
            "builder re-reading files in a loop leaves the worktree exactly as it found it, so the factory is "
            "stopping this card and sending the task to a fresh builder.", "--author", "plangraph")
    ok, err = _kanban(board, "schedule", card, f"no progress for {mins} minutes")
    if not ok:
        journal.emit("card.stalled", rel, "factory", n.id, card=card, minutes=mins, state=state, blocked=False, error=err)
        return {"node": n.id, "did": "stall park failed", "card": card, "minutes": mins, "errors": [err]}
    try:
        svc.apply(rel, [{"op": "set", "node": n.id, "field": "card", "value": ""}], actor="factory")
    except Exception as e:  # noqa: BLE001 - a parked card must not keep a `card::` the plan no longer means
        journal.emit("card.stalled", rel, "factory", n.id, card=card, minutes=mins, state=state, blocked=False,
                     error=f"{type(e).__name__}: {e}")
        return {"node": n.id, "did": "stall clear failed", "card": card, "minutes": mins, "errors": [str(e)[:200]]}
    journal.emit("card.stalled", rel, "factory", n.id, card=card, minutes=mins, state=state, blocked=False)
    return {"node": n.id, "did": "stalled", "card": card, "minutes": mins, "blocked": False}


def _stall_block(rel: str, n, card: str, board: str, minutes: float, state: str, prior: int) -> dict:
    """A node that keeps stalling: stop the card for the owner instead of re-sending the task yet again."""
    mins = int(minutes)
    reason = (f"no progress: its worktree has not changed in {mins} minutes and the task has already been "
              f"re-sent {prior} time(s); it needs your decision before another worker takes it")
    _kanban(board, "comment", card, "NO PROGRESS: " + reason, "--author", "plangraph")
    ok, err = _kanban(board, "block", "--kind", "needs_input", card, reason)
    journal.emit("card.stalled", rel, "factory", n.id, card=card, minutes=mins, state=state, blocked=ok, reason=reason,
                 **({} if ok else {"error": err}))
    return {"node": n.id, "did": "stall blocked" if ok else "stall block failed", "card": card, "minutes": mins,
            "blocked": ok, **({} if ok else {"errors": [err]})}


# ------------------------------------------------------------- dollar limit --
# A role may carry a `dollar_limit` for work billed per call. The card's spend is read from its own sessions
# (`overlays.card_runs` -> the run's session -> `overlays.session_usage`): the session id Hermes stamped on a
# run when its worker handed off, or - for the run still going, and one that ended by blocking, crashing or
# timing out, which Hermes never stamps - the profile's `source='kanban'` session whose cwd is the card's
# worktree and which started inside the run's window (`_kanban_sessions`). Only the sessions that really
# billed per call count (`billing.session_kind_for`): a subscription role that fell back to a paid provider is
# limited, but the subscription sessions it ran are not dollars. The gate is `billing.may_bill` of the role's
# carrier profile, so a role whose profile cannot spend money - local, unknown, or subscription with no paid
# fallback - is never held for cost, whatever `dollar_limit` is stored against it.


def card_spend(board: str, card: str, profile: str = "", workspace: str = "") -> float:
    """What one card's own sessions cost, in dollars: `overlays.session_usage` cost_usd summed over the
    sessions whose `billing.session_kind` is per_call, rounded to 6 decimals like each session's own cost.

    A session belongs to the profile that ran it (`task_runs.profile`; `profile` is the fallback for a run row
    that names none) and is read from that profile's state.db. Hermes stamps `worker_session_id` on a run only
    when the worker hands off (`kanban_complete` / `kanban_request_review`), so a run still going - and one
    that ended by blocking, crashing or timing out - carries no stamp at all: for those the run's sessions are
    the `source='kanban'` sessions of `workspace` (the card's worktree) that started inside the run's own
    window (`_run_sessions`). That is what lets the limit reach a worker that is spending right now, instead
    of only the money a hand-off already recorded.

    A run whose session cannot be found, an unreadable profile or state.db, and a session that billed as
    anything but per_call all add nothing: the limit never fires on usage it cannot read. Each session is
    counted once, however many of the card's runs point at it.
    """
    total = 0.0
    seen: set[tuple[str, str]] = set()
    for run in (ov.card_runs(board, card) if board else []):
        who = str(run.get("profile") or "").strip() or profile
        for sid in _run_sessions(who, run, workspace):
            if (who, sid) in seen:
                continue
            seen.add((who, sid))
            if billing.session_kind_for(who, sid) != billing.PER_CALL:
                continue
            total += float((ov.session_usage(who, sid) or {}).get("cost_usd") or 0.0)
    return round(total, 6)


def _run_sessions(profile: str, run: dict, workspace: str) -> list[str]:
    """The session ids one run of a card ran under: the one Hermes stamped on the run when the worker handed
    off, else the run's own `source='kanban'` sessions in `profile`'s state.db, found by the card's worktree
    and the run's window. Read by `card_spend`."""
    meta = run.get("metadata")
    sid = str((meta.get("worker_session_id") if isinstance(meta, dict) else "") or "").strip()
    if sid:
        return [sid]
    return _kanban_sessions(profile, workspace, run.get("started_at"), run.get("ended_at"))


def _kanban_sessions(profile: str, workspace: str, started_at, ended_at) -> list[str]:
    """The sessions a run of `profile` may have billed under when Hermes stamped none on the run: the
    profile's `source='kanban'` sessions whose `cwd` is the card's worktree (`workspace`) and whose own
    `started_at` falls inside the run's window (the run's start, and its end when it has one).

    The cwd is what ties a session to one card: two cards of one plan run in different worktrees, so their
    sessions never mix, and the window keeps a worktree's earlier, landed card out of a later one's total.
    [] when the workspace is unknown, the profile has no state.db, or the db predates the `source`/`cwd`
    columns - the limit never fires on what it cannot read. Read by `_run_sessions`.
    """
    ws = str(workspace or "").strip()
    db = ov._profile_db(profile)
    if not ws or db is None or not db.is_file():
        return []
    try:
        con = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=2)
        try:
            rows = con.execute("select id, started_at from sessions where source='kanban' and cwd=?",
                               (ws,)).fetchall()
        finally:
            con.close()
    except sqlite3.Error:
        return []
    lo = float(started_at or 0)
    hi = float(ended_at) if ended_at else None
    out: list[str] = []
    for sid, s0 in rows:
        t = float(s0 or 0)
        if t < lo or (hi is not None and t >= hi):
            continue
        out.append(str(sid))
    return out


def _dollar_hold(rel: str, plan) -> list[dict]:
    """Hold every running card that has spent its role's dollar limit, on this tick's pass.

    Per open card the board says is `running`: the role its send froze (`card_role`) must carry a
    `dollar_limit`, and `billing.may_bill` of that role's carrier profile must be true (a subscription profile
    with a paid fallback may bill too). The card's per-call spend (`card_spend` over the card's own sessions -
    the run Hermes has not stamped included, found by the card's worktree) at or over the limit stops its
    workers and holds the card for the owner. A role with no limit, and one whose profile cannot spend money,
    is left alone; so is a card that is not running (a card waiting for a worker has spent nothing yet).

    The hold is journalled `factory.dollar_hold`, and the card it blocks is no longer `running`, so the check
    cannot fire on the same card twice.
    """
    board = (plan.meta.get("board") or "").strip()
    nodes = [n for n in plan.nodes.values() if not n.children and n.id != plan.root
             and n.kind not in HUMAN_KINDS and n.f("card") and n.status not in ("done", "dropped")]
    if not nodes:
        return []
    kan = ov.kanban_lookup([n.f("card") for n in nodes])
    out: list[dict] = []
    for n in nodes:
        card = n.f("card")
        k = kan.get(card)
        if not isinstance(k, dict) or k.get("status") != "running":
            continue
        role = card_role(rel, card)
        limit = role.dollar_limit
        if limit is None:
            continue
        profile = role_carrier(role)
        if not profile or not billing.may_bill(profile):
            continue
        spent = card_spend(board, card, profile, n.f("worktree").strip())
        if spent < float(limit):
            continue
        out.append(_dollar_hold_card(rel, n, card, board, role, profile, spent, float(limit)))
    return out


def _dollar_hold_card(rel: str, n, card: str, board: str, role, profile: str, spent: float,
                      limit: float) -> dict:
    """Stop one card's workers, then hold it for the owner with the reason the owner reads.

    The stop comes first on purpose: `block` on a card a worker is still running would orphan that worker (the
    reason the reroute hold refuses a running card), and a spent limit has to stop the spend before it holds
    the card. Read by `_dollar_hold`.
    """
    workers = _stop_workers(_card_workers(board, card) if board else [])
    ended = [w for w in workers if w.get("result") in ("terminated", "killed")]
    left = [dict(w) for w in workers if _is_left(w)]
    reason = f"spent ${spent:.2f} of ${limit:.2f} limit on role {role.name}"
    ok, err = (_kanban(board, "block", "--kind", "needs_input", card, reason) if board
               else (False, "the plan names no board"))
    journal.emit("factory.dollar_hold", rel, "factory", n.id, card=card, role=role.name, profile=profile,
                 spent=spent, limit=limit, reason=reason, blocked=bool(ok), ended=len(ended), left=left,
                 **({} if ok or not err else {"error": err}))
    return {"node": n.id, "card": card, "did": "held" if ok else "dollar hold failed", "role": role.name,
            "spent": spent, "limit": limit, "reason": reason, "blocked": bool(ok),
            **({} if ok or not err else {"errors": [err]})}


def _tick_lane(rel: str, plan, mode: str, finished_only: bool = False, owed_retry: bool = True) -> dict:
    """The reconciler's pass for a `flow: lane` plan. Idempotent: every step journals what it did and checks
    that journal (and the card's own events) before doing it again.

    Per open card, by its Kanban state: `review` assigned to anyone but its card's reviewer (the light profile for
    T0 work, else the plan's) is reassigned; a stop
    (blocked, gave_up, triage-routed) is raised once per Kanban event, unless the card was waiting on a
    reroute proposal the owner has now decided (`_lane_reroute_settle`: accepted sends the task fresh on the
    new role); a `ready` card that has failed
    `REROUTE_ROUNDS` review rounds on its role is moved to another one first (`_lane_reroute`), and one whose
    reviewer has asked for changes more than `max_rounds:` times (default 2) is blocked for the owner; a `done` card that a reviewer
    approved gets its checks re-run on the exact worktree state, a policy decision and, in auto mode, the merge
    and `status:: done`. Every review answer is journaled as `review.answered` (the answering profile from the
    Kanban run, the hand-off event, verdict approve | changes, the light flag) - once per event, both kinds, as a
    side effect with no action. A `done` card nobody reviewed, or one the builder approved itself, is raised,
    never landed. Cards made while the plan ran the old flow (their `card.dispatched` carries no `flow: lane`) are
    never judged; the open set is listed once per distinct set as `factory.pre_switch`. Then, in auto mode,
    ready tasks are sent. Autonomy `off` keeps to the housekeeping (reassign,
    raise, round cap); `shadow` also verifies and decides but never lands or sends.
    The reviewer a card was handed to is frozen in the journal at dispatch (see `Index.lane_reviewer`): editing
    `reviewer:` or `reviewer_light:` mid-flight does not re-route cards already in flight.
    ``finished_only=True`` - the Stop sending pause - processes only the ``done`` cards through their finishing
    step (the same ``_lane_done``) and sends nothing: the reassign, the stop raises, the round cap, the pre-switch
    listing, the harvest and the send all wait for the resume."""
    from . import policy
    board = (plan.meta.get("board") or "").strip()
    reviewer = (plan.meta.get("reviewer") or "").strip()
    cap = policy.meta_int(plan.meta, "max_rounds", int(_plan_default("plans.max_rounds", DEFAULT_MAX_ROUNDS)))
    actions: list[dict] = []
    if owed_retry:
        owed = svc.retry_owed(rel)
        if owed:
            actions += owed
            plan = svc.load_plan(svc.VAULT, rel)
    owed_nodes = _owed_nodes(rel)
    nodes = [n for n in plan.nodes.values() if not n.children and n.id != plan.root and n.kind not in HUMAN_KINDS
             and n.f("card") and n.status not in ("done", "dropped") and n.id not in owed_nodes]
    cards = [n.f("card") for n in nodes]
    kan = ov.kanban_lookup(cards) if cards else {}
    events: dict[str, list[dict]] = {}
    for e in (ov.card_events(board, cards) if board and cards else []):
        events.setdefault(e["card"], []).append(e)
    ix = Index(rel)
    _kanban_blind(rel, ix, kan, cards)
    pre_nodes: list = []
    for n in nodes:
        card = n.f("card")
        if not _is_lane_card(ix, card):
            pre_nodes.append(n)                    # made before the switch: the lane never judges it
            continue
        k = kan.get(card)
        if not isinstance(k, dict) or k.get("missing"):
            continue
        st, evs = k.get("status"), events.get(card, [])
        if finished_only and st != "done":
            continue                        # Stop sending: only finished lanes move; open cards wait
        # the reviewer this card's role hands its work to: the one its send froze (its card.dispatched),
        # else chosen for it now the way dispatch chose it (`lane_reviewer_for`)
        want = ix.lane_reviewer.get(card) or lane_reviewer_for(rel, plan, n.id)
        _lane_answered_changes(rel, n, card, evs, ix, board, reviewer)   # journal which reviewer asked for changes (once per event)
        # a finished card's `look:` lines are scored before its review is acted on: a line that fails sends
        # the card back to its role here (once per hand-off), so the reviewer never gets to approve it. A
        # card the reviewer already claimed, or one already `done`, is scored here and held by `_lane_done`
        # instead - the reviewer's run can be over before this tick.
        looked = _look_gate(rel, plan, n, card, st, evs, ix)
        if looked:
            actions += looked
            continue
        if st == "review" and want and (k.get("assignee") or "").strip() != want:
            actions.append(_lane_reassign(rel, n, card, board, want, (k.get("assignee") or "").strip()))
        elif st in ("blocked", "triage"):
            rr = _lane_reroute_settle(rel, plan, n, card, ix)   # the owner decided a reroute proposal
            actions += rr
            if not rr:                                          # nothing settled: a stop is raised as always
                actions += _lane_raise_stop(rel, n, card, evs, ix, k, board=board, wt=n.f("worktree").strip())
        elif st == "ready":
            rr = _lane_reroute(rel, plan, n, card, ix)      # the lead moves a twice-failed task to another role
            actions += rr
            if not rr:                                      # a move (or a hold) settles the card this tick
                actions += _lane_round_cap(rel, n, card, board, evs, ix, cap)
        elif st == "done":
            actions += _lane_done(rel, plan, n, k, evs, ix, mode, board, reviewer)
    if not finished_only:
        actions += _lane_pre_switch(rel, pre_nodes, ix)
        actions += _lane_harvest(rel, plan)
        if mode == "auto":
            actions += _lane_send(rel)
    return {"mode": mode, "paused": False, "actions": actions}


def _lane_harvest(rel: str, plan) -> list[dict]:
    """`finding:` comments and strangers' cards on the plan's board become inbox items, once each (see harvest.py).
    A failure here must never stop the rest of the pass."""
    from . import harvest
    try:
        return harvest.harvest(rel, plan)
    except Exception as e:  # noqa: BLE001
        return [{"node": None, "did": "harvest failed", "errors": [f"{type(e).__name__}: {e}"[:300]]}]


def _lane_reassign(rel: str, n, card: str, board: str, reviewer: str, who: str) -> dict:
    """A card in `review` sitting with the builder (it named no reviewer) or with nobody goes to its card's
    reviewer (the light profile for T0 work, else the plan's).
    `assign` refuses only a card a worker is running; a card in review is not running."""
    ok, err = _kanban(board, "assign", card, reviewer)
    if not ok:
        return {"node": n.id, "did": "reassign failed", "card": card, "errors": [err]}
    journal.emit("factory.reassigned", rel, "factory", n.id, card=card, from_profile=who, to=reviewer)
    return {"node": n.id, "did": "reassigned", "card": card, "to": reviewer}


def _look_specs(n) -> list:
    """The task's `look:` accept lines as `LookSpec`s, in the order the lines are written.

    `verify.parse_accept` types every `look:` line (a malformed one keeps the kind and carries the raw
    value as its target), and `verify.parse_look` reads the glob and the pass mark out of the source line.
    A line the plan check already reports (`look-bad-glob` / `look-bad-min`) names no usable glob, so it is
    left out here rather than taking a tick down.
    """
    from . import verify
    out = []
    for c in verify.parse_accept(n.fl("accept")):
        if c.kind != "look":
            continue
        try:
            out.append(verify.parse_look(c.source_line))
        except verify.LookError:
            continue
    return out


def _look_note(failed: list) -> str:
    """The note a failed look check sends the card back with: `look score S/10 (min M):` and the numbered
    defects, one such block per line that failed. A line that passed contributes nothing - not its score,
    not its defects (a passing score can still name a nit) - so the note carries only what is wrong.
    """
    from .verify import LOOK_SCORE_MAX
    blocks = []
    for spec, res in failed:
        lines = [f"look score {res.score}/{LOOK_SCORE_MAX} (min {spec.min_score}):"]
        defects = [str(d).strip() for d in res.defects if str(d).strip()]
        lines += [f"{i}. {d}" for i, d in enumerate(defects, 1)]
        if not defects:
            lines.append("the look check named no defects")
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks)


def _lane_look(rel: str, plan, n, card: str, evs: list[dict], ix: Index) -> dict | None:
    """Score a finished card's `look:` lines, once per hand-off, and return what was recorded.

    The screenshots the task left in its worktree are scored by a vision role, one `look.run_look` call per
    `look:` line (`plangraph.look`), on the first tick that sees the card's newest hand-off - whatever the
    card's status by then (`review`, `running` under a reviewer who claimed it, or already `done`). The
    result is `factory.look` and comes back as `{"passed": bool, "note": str}`: `note` is the score and the
    numbered defects of the lines that failed, and nothing from a line that passed.

    Keyed on the hand-off event id, so the vision call is spent once per hand-off and a caller that runs
    again (a later tick, `_lane_done`) reads the entry rather than scoring twice. None when there is nothing
    to look at: no `look:` accept line, no usable one, no worktree, or no `review_requested` hand-off yet.
    The look call itself never raises (`look.run_look` turns every failure into a failed result).
    """
    from . import look
    specs = _look_specs(n)
    wt = (n.f("worktree") or "").strip()
    hand = [e for e in evs if e["kind"] == "review_requested"]
    if not specs or not wt or not hand:
        return None
    eid = hand[-1]["id"]
    scored = ix.look.get(card, {}).get(eid)
    if scored is None:                       # the first tick to see this hand-off spends the look calls
        results = [(spec, look.run_look(Path(wt), spec, (n.desc or n.title).strip(), plan=rel, node=n.id,
                                        actor="factory")) for spec in specs]
        failed = [(spec, res) for spec, res in results if not res.passed]
        note = _look_note(failed) if failed else ""
        journal.emit("factory.look", rel, "factory", n.id, card=card, event=eid, passed=not failed,
                     scored=len(specs), failed=len(failed), scores=[res.score for _s, res in results],
                     note=note[:_NOTE_LIMIT])
        scored = {"passed": not failed, "note": note}
        ix.look.setdefault(card, {})[eid] = scored
    return scored


def _look_gate(rel: str, plan, n, card: str, st: str | None, evs: list[dict], ix: Index) -> list[dict]:
    """The look check on the tick: score the newest hand-off's `look:` lines and send a failed card back.

    A card still in `review` whose look failed goes back to the profile that carries its role
    (`_lane_send_back`, once per hand-off - a verb Kanban refuses is retried from the recorded note without a
    second vision call), so the reviewer never gets to approve it. A card that has left `review` (the
    reviewer claimed it, or it is already `done`) is scored here and left to `_lane_done`, which refuses to
    land it and raises it for the owner: a card a reviewer answers inside the tick interval must not slip
    past the look check. Returns the actions taken; [] when there is nothing to look at, the look passed, or
    the card is somewhere this gate does not act (`ready` / `blocked` / `triage`: it is with its role or the
    owner).
    """
    if st not in ("review", "running", "done"):
        return []
    scored = _lane_look(rel, plan, n, card, evs, ix)
    if not scored or scored.get("passed") or st != "review":
        return []
    out = _lane_send_back(rel, plan, n.id, str(scored.get("note") or ""), look=True)
    return [{**out, "look": True}]


def _plan_url(rel: str, node_id: str | None) -> str:
    """The web app's `#/plan/<path>/<node>` link, the shape needs.py builds for the same nodes."""
    return f"#/plan/{quote(rel, safe='/')}/{quote(node_id or '', safe='')}"


def _notify_owner(rel: str, node_id: str | None, key: str, why: str) -> None:
    """Tell the owner a task stopped, once per `key` (`notify.once`), with the plan link. The plan's `notify:`
    frontmatter names the target (`telegram`, `telegram:123`, ...); absent it is the `notify.target` setting
    (Settings > General), and absent that the home channel, where a plan's first message says that no place is
    set and how to change it (`notify.NO_PLACE_SET`). `off`, `none` or `false` - the plan's or the
    setting's - sends nothing and journals `factory.notify_skipped` once per key instead (`notify.skipped`).
    A real YAML `false` is one of those values, and a real `true` names no channel, so it is the setting
    (and then the home channel) that decides. Never raises: a message that cannot go out is journaled
    `factory.notify_failed` and the tick carries on."""
    from . import notify, settings
    plan_value = None
    try:
        plan_value = svc.load_plan(svc.VAULT, rel).meta.get("notify")   # no notify: line -> None: the setting decides
    except Exception:  # noqa: BLE001 - an unreadable plan means the setting, never a dead tick
        plan_value = None
    off = notify.is_off(plan_value)                                     # a real False is off, a blank line is not
    # a blank notify: line says nothing and a real bool is a switch rather than a target, so neither names a
    # channel here: the setting decides. False is off (above); True is not off, and is no target either.
    value = None if isinstance(plan_value, bool) or not str(plan_value or "").strip() else plan_value
    if value is None and not off:                                       # off is a value, not a missing one
        try:
            value = str(settings.get("notify.target") or "").strip() or None
        except Exception:  # noqa: BLE001 - a settings file we cannot read means the home channel
            value = None
    if off or notify.is_off(value):
        notify.skipped(key, rel, node_id, "notify is off")
        return
    target = str(value or "").strip() or None
    text = f"{why} — {_plan_url(rel, node_id)}"
    try:
        if target is None and not journal.read_entries(rel, kinds=["factory.notified"]):
            text += f"\n{notify.NO_PLACE_SET}"
        notify.once(key, text, plan=rel, node=node_id, target=target)
    except Exception:  # noqa: BLE001 - the message is best effort; the tick is not
        pass


def _tell_stopped(rel: str, plan, actions: list[dict]) -> None:
    """Old flow, auto mode: tell the owner about every task this tick left waiting for them, once per card.

    A stop that rerunning the checks could clear is not theirs yet: the runner reruns those by itself
    (`recheck_held`), so the message waits until a rerun has come back red."""
    waiting = {a["node"] for a in actions if a.get("did") == "stopped"
               or (a.get("did") == "decided" and a.get("action") in ("you", "stop"))}
    if not waiting:
        return
    ix = Index(rel)
    newest = {e.get("node"): e for e in journal.read_entries(rel, ["decision.made"])}
    for nid in sorted(waiting):
        n, dec = plan.nodes[nid], newest.get(nid) or {}
        card = n.f("card")
        if dec.get("recheck") and not (ix.verify.get(card) or {}).get("recheck"):
            continue
        why = "; ".join(str(x) for x in (dec.get("reasons") or [])[:3]) or "see the task"
        _notify_owner(rel, nid, f"stopped:{card}", f"plangraph: “{n.title}” stopped and needs you: {why[:300]}")


def _lane_raise_stop(rel: str, n, card: str, evs: list[dict], ix: Index, k: dict,
                     board: str = "", wt: str = "") -> list[dict]:
    """A blocked / gave_up / triage-routed card is the owner's: journal it once per Kanban event (the stage and
    the pulse read it off the card). Our own round-cap block is already recorded as such.

    The stop also ends what the card left running in its copy: Kanban stopped it, so the worker that was building
    it (or a shell it started) must not keep sitting in a copy nobody will work in again. Once per stop event -
    the `ix.raised` marker the raise itself writes - and journaled only when it ended (or could not end)
    something, the way `_lane_land`'s pre-merge sweep is. `board` and `wt` come from the caller (`_tick_lane`,
    which reads them off the plan); a caller that names neither ends nothing."""
    stop = next((e for e in reversed(evs) if e["kind"] in _LANE_STOPS), None)
    if not stop or _is_held(k, evs) or stop["id"] in ix.raised.get(card, {}) or (stop["reason"] or "").startswith(ROUND_CAP):
        return []
    reason = stop["reason"] or stop["kind"].replace("_", " ")
    journal.emit("factory.raised", rel, "factory", n.id, card=card, what=stop["kind"], event=stop["id"], reason=reason[:STOP_CAP])
    _notify_owner(rel, n.id, f"raised:{card}:{stop['id']}", f"plangraph: “{n.title}” is held for you ({stop['kind']}): {reason[:300]}")
    ix.raised.setdefault(card, {})[stop["id"]] = {"kind": stop["kind"], "reason": reason}
    # a dollar hold stopped the card's recorded workers itself before blocking it; signalling them again would
    # hit pids that are gone or, worse, reused. Its copy is still swept for anything they left behind.
    held_for_cost = any(e.get("card") == card and e.get("reason") == stop["reason"]
                        for e in journal.read_entries(rel, ["factory.dollar_hold"]))
    out = _end_leftover(rel, n.id, card, wt, board, stop_workers=not held_for_cost)
    if out["ended"] or out["left"]:
        _journal_leftover(rel, n.id, card, stop["id"], out)
    return [{"node": n.id, "did": "raised", "card": card, "kind": stop["kind"], "reason": reason[:STOP_CAP]}]


def _lane_round_cap(rel: str, n, card: str, board: str, evs: list[dict], ix: Index, cap: int) -> list[dict]:
    """The reviewer has asked for changes more than `cap` times and the card is back in `ready` (a worker has not
    claimed it): block it for the owner, once for these rounds. Never a running card (blocking would orphan its
    worker) and never one in `review` (Kanban cannot block it; its next verdict is an approval or one more ask,
    and the ask lands it here)."""
    rounds = sum(1 for e in evs if e["kind"] == "changes_requested")
    counted = rounds - min(ix.sent_back.get(card, 0), rounds)    # an owner Send back starts the count again
    if counted <= cap or ix.capped.get(card, 0) >= rounds:
        return []
    now = ov.kanban_lookup([card]).get(card) or {}    # a worker may have claimed it since the pass began
    if now.get("status") != "ready":
        return []
    reason = (f"{ROUND_CAP}: the reviewer has asked for changes {counted} times (the cap is {cap}); "
              "it needs your decision before the builder tries again")
    ok, err = _kanban(board, "block", "--kind", "needs_input", card, reason)
    journal.emit("factory.round_cap", rel, "factory", n.id, card=card, rounds=rounds, counted=counted, cap=cap, blocked=ok,
                 reason=reason, **({} if ok else {"error": err}))
    ix.capped[card] = rounds
    return [{"node": n.id, "did": "round cap", "card": card, "rounds": rounds, "cap": cap, "blocked": ok,
             **({} if ok else {"errors": [err]})}]


def _lane_answered_changes(rel: str, n, card: str, evs: list[dict], ix: Index, board: str, reviewer: str) -> None:
    """Journal `review.answered` for the card's latest `changes_requested` hand-off: the goal is "journal which
    reviewer answered" and a changes ask is an answer too (on a T0 card it is the light profile's, and those
    rounds are what `reviewer_light:` is being tried on). The answering profile comes from the Kanban run
    (`ov.card_runs`); the event is the changes_requested Kanban event id. Once per event (idempotent), and the
    journal is the observable - like the approval path, this adds no action, so a tick still reports nothing.
    A run not visible yet (no profile) is journaled by a later tick."""
    last = next((e for e in reversed(evs) if e["kind"] == "changes_requested"), None)
    if not last or last["id"] in ix.review_answered.get(card, ()):
        return
    runs = ov.card_runs(board, card) if board else []
    chg = next((r for r in reversed(runs) if r.get("outcome") == "changes_requested"), {}) or {}
    who = str(chg.get("profile") or "").strip()
    if not who:
        return                                             # the answering run is not visible yet: the next tick journals it
    journal.emit("review.answered", rel, "factory", n.id, card=card, reviewer=who, event=last["id"],
                 verdict="changes", light=bool(who and reviewer and who != reviewer))
    ix.review_answered.setdefault(card, set()).add(last["id"])


def _node_done_now(rel: str, nid: str) -> bool:
    """Is this node `done` in the plan FILE right now?

    The tick's plan was read when the pass started, and a landing check can wait minutes for the repo's landing
    lock (`LandingLock`), so the owner can accept the node - or its pull request can merge - while the card
    waits for its finishing step. Re-read before spending a landing check on finished work. A plan that cannot
    be read is no proof the node is done: the check runs as usual."""
    try:
        node = svc.load_plan(svc.VAULT, rel).nodes.get(nid)
    except Exception:  # noqa: BLE001 - an unreadable plan must never pass as "already done"
        return False
    return bool(node is not None and node.status == "done")


def _handoff_summary(runs: list[dict], ev: dict | None) -> str:
    """The builder's full hand-off summary for a `review_requested` event.

    The event payload carries only the lead paragraph; the whole text - and the `COMMIT:` block sits at its
    end - lives on the run the event names (`task_runs.summary`). Read it by `run_id`, else the newest run
    that handed the card over. `runs` is `ov.card_runs(board, card)` (each has `id`, `outcome`, `summary`)."""
    if ev:
        rid = ev.get("run_id")
        if rid is not None:
            hit = next((r for r in runs if r.get("id") == rid), None)
            if hit and (hit.get("summary") or "").strip():
                return hit["summary"]
    newest = next((r for r in reversed(runs) if r.get("outcome") == "review_requested"), None)
    return (newest or {}).get("summary") or ""


def _lane_done(rel: str, plan, n, k: dict, evs: list[dict], ix: Index, mode: str, board: str, reviewer: str) -> list[dict]:
    from . import policy, risk
    card = n.f("card")
    life = [e for e in evs if e["kind"] in LANE_HANDOFFS]
    last = life[-1] if life else None
    eid = last["id"] if last else 0
    # the card has reached done: its run is over, but the worker (or a shell it started) can still be sitting
    # in its copy. Stop them here, whatever the factory decides about the work next - landed, held for the
    # owner, or left for a later tick. Once per finish, keyed on the hand-off event `eid`: `_lane_done` runs on
    # every tick the card stays in done (autonomy off, or a tier that holds it for the owner), so an unkeyed
    # cleanup would SIGKILL whatever the owner opened in the held copy to look at it, and journal again each
    # time. The marker is the journal event itself (`Index.leftover`), so it survives across ticks. `_lane_land`
    # keeps its own pre-merge sweep: the landing checks take seconds and the merge must not race a writer.
    if eid not in ix.leftover.get(card, ()):
        out = _end_leftover(rel, n.id, card, n.f("worktree").strip(), board)
        _journal_leftover(rel, n.id, card, eid, out)
        ix.leftover.setdefault(card, set()).add(eid)
    approved = bool(last and last["kind"] == "completed" and len(life) > 1 and life[-2]["kind"] == "review_requested")
    # a raise recorded for this hand-off holds the card. A landing-failure raise (it carries the failed
    # worktree state, see `_raise_land_failure`) does not: the landing steps below decide again, so a state
    # the owner changed is tried once more, a pull request is still followed to its merge, and the raise
    # itself stays once per failed state.
    held = ix.raised.get(card, {}).get(eid)
    if held and not held.get("fingerprint"):
        return []

    def raise_(kind: str, why: str) -> list[dict]:
        journal.emit("factory.raised", rel, "factory", n.id, card=card, what=kind, event=eid, reason=why)
        _notify_owner(rel, n.id, f"raised:{card}:{eid}", f"plangraph: “{n.title}” is held for you ({kind}): {why[:300]}")
        return [{"node": n.id, "did": "raised", "card": card, "kind": kind, "reason": why}]

    if not approved:
        return raise_("unreviewed", "the work was handed over without a review; nothing lands until a reviewer approves it")
    # The look check gates the landing: a card whose newest hand-off failed its `look:` lines is never
    # verified or merged, however it got here. The lines are scored here too (once per hand-off, so the tick's
    # own gate already scored them), because a reviewer that claims and answers the card inside one tick
    # interval is the common case - it would never be seen in `review`. Sending it back needs Kanban to move
    # it, which a `done` card refuses: that card is raised for the owner with the look note as the reason, the
    # way a self-review or an unreviewed card is, and never landed.
    look = _lane_look(rel, plan, n, card, evs, ix)
    if look and not look.get("passed"):
        out = _lane_send_back(rel, plan, n.id, str(look.get("note") or ""), look=True)
        if out.get("ok"):
            return [{**out, "look": True}]         # it moved: the card is back with its role, nothing lands
        # the whole note is the reason (every defect); `_notify_owner` cuts the message it sends
        return raise_("look", "the look check failed and the card could not be sent back: "
                              f"{str(look.get('note') or '').strip()}")
    runs = ov.card_runs(board, card) if board else []
    done_run = next((r for r in reversed(runs) if r["outcome"] == "completed"), {})
    who = (done_run.get("profile") or k.get("assignee") or "").strip()
    # The profile that built this card is the one carrying the role its send froze (`card_role`): a designer
    # card approved by designer's profile is a self-review even when the hand-off named no implementer and
    # the plan's own `assignee:` is the builder. The plan's assignee is only the last fallback.
    frozen = card_role(rel, card)
    built_by = (life[-2].get("implementer") or "").strip()
    builder = built_by or role_carrier(frozen) or (plan.meta.get("assignee") or "").strip()
    # The reviewer this card's role hands its work to: one reviewer reviews every role, the plan's quick
    # reviewer for a T0 hand-off. The reviewer the card's send froze wins (`Index.lane_reviewer`); a card
    # whose entry named none is judged by the reviewer chosen for it now, the way dispatch chose it.
    expected = ix.lane_reviewer.get(card) or lane_reviewer_for(rel, plan, n.id)
    if who and who == builder:
        return raise_("self_review", f"{who} approved its own work (role '{frozen.name}'); "
                                     f"the reviewer ({expected}) has not looked at it")
    if expected and who and who != expected:
        return raise_("wrong_reviewer", f"approved by {who}, not this task's reviewer ({expected})")
    if eid not in ix.review_answered.get(card, ()):
        # journal which reviewer answered this hand-off (the light profile's T0 answers are the point of
        # reviewer_light:), once per hand-off event
        journal.emit("review.answered", rel, "factory", n.id, card=card, reviewer=who, event=eid,
                     verdict="approve", light=bool(who and reviewer and who != reviewer))
        ix.review_answered.setdefault(card, set()).add(eid)
    if mode == "off":
        return []
    wt = n.f("worktree").strip()
    pr = ix.pr_opened.get(card)
    if pr and pr.get("event") == eid:                      # `land: pr`: its pull request is open, follow it
        a = _lane_pr(rel, plan, n, card, pr, eid, ix, wt)
        return [a] if a else []
    fp = _tree_fingerprint(wt)
    lf = ix.land_failed.get(card)
    if lf and lf.get("event") == eid and lf.get("fingerprint") == fp["id"] and not _ci_base_moved(plan, lf):
        # landing failed on exactly this state: the owner changes it first. It is the owner's card now, the way
        # a blocked one is: raised (and the owner told) once per failed state, so the card no longer sits in
        # `done` holding every task that shares its files with nobody looking at it.
        _raise_land_failure(rel, n, card, eid, str(lf.get("fingerprint") or ""), str(lf.get("error") or ""))
        return []
    if _node_done_now(rel, n.id):
        # the node finished while the card waited for its finishing step (the owner accepted it, or its pull
        # request merged): there is nothing left to check and nothing to announce. A landing check on finished
        # work is a false alarm - the owner hears "the landing checks failed" about work they already accepted.
        journal.emit("factory.landing_skipped", rel, "factory", n.id, card=card, event=eid,
                     reason="node already done")
        return []
    actions: list[dict] = []
    prev = ix.verify.get(card) or {}
    if prev.get("landing") and prev.get("event") == eid and prev.get("fingerprint") == fp["id"]:
        rep = ix.report(card) or {}
    else:                                                  # 1. the checks, on the state that was approved
        from . import verify
        try:
            rebuilt = _rebuild_generated(plan, wt, nid=n.id, rel=rel)
        except verify.CommandsChanged as e:
            # a refused check, not a red one: nothing ran, the work stays, and the task waits for its holder
            # to look (`taking.seen`); the next tick carries on from here
            return [{"node": n.id, "did": "held", "card": card, "reason": str(e)}]
        if rebuilt:
            fp = _tree_fingerprint(wt)                     # built output is part of what lands
        waited = 0.0                                       # seconds this check spent waiting for the repo's lock
        try:
            rep, lock = _landing_check(rel, n.id)
            waited = lock.wait_seconds
        except verify.CommandsChanged as e:
            return [{"node": n.id, "did": "held", "card": card, "reason": str(e)}]
        except (ValueError, KeyError, OSError, RuntimeError, subprocess.SubprocessError) as e:
            rep = {"ok": False, "summary": f"could not verify: {e}", "criteria": [], "manual": [],
                   "scope": {"ok": True}, "tamper": {"ok": True}, "regression": {"ok": None}}
        e = journal.verify_result(rel, n.id, rep["ok"], criteria=rep.get("criteria") or [],
                                  scope_violations=(rep.get("scope") or {}).get("outside") or [],
                                  tamper=(rep.get("tamper") or {}).get("ok") is False,
                                  regression=(rep.get("regression") or {}).get("ok") is False,
                                  summary=rep.get("summary"), report=rep, card=card, actor="factory", landing=True,
                                  event=eid, fingerprint=fp["id"], head=fp["head"], wait_seconds=waited)
        ix.verify[card] = e or {"report": rep, "landing": True, "event": eid, "fingerprint": fp["id"]}
        actions.append({"node": n.id, "did": "verified", "card": card, "ok": rep["ok"], "summary": rep.get("summary")})
    if rep.get("ok") is False:
        # the landing check failed on the approved state: the owner hears once
        _notify_owner(rel, n.id, f"landing:{card}:{eid}",
                      f"plangraph: the landing checks failed for “{n.title}”: {str(rep.get('summary') or '')[:300]}")
        return actions                                     # red on the approved state: the stage stops it for the owner
    lines = [l.strip() for l in (done_run.get("summary") or last.get("summary") or "").splitlines() if l.strip()]
    # a summary written in plain sentences names no command: the reviewer's own session says what it ran
    review = with_session_probes({"verdict": "approve", "lines": lines, "card": card,
                                  "probes": sum(1 for l in lines if policy._COMMAND_LINE.search(l))}, card)
    dec = ix.decision.get(card) or {}
    if dec.get("event") == eid and dec.get("fingerprint") == fp["id"] and dec.get("mode") == mode:
        d = {"tier": dec.get("tier"), "action": dec.get("action"), "reasons": dec.get("reasons") or []}
    else:                                                  # 2. policy
        node = dict(next((x for x in svc.view(rel, overlays=False)["nodes"] if x["id"] == n.id), {"id": n.id}))
        node["plan"] = rel
        try:
            node["risk"] = risk.score(rel, n.id)
        except Exception:  # noqa: BLE001 - no risk means the policy caps the tier, never lands blind
            node["risk"] = None
        d = policy.decide(node, rep, review, plan.meta, record=False)
        journal.decision_made(rel, n.id, tier=d["tier"], action=d["action"], mode=d["mode"], would=d["would"],
                              reasons=d["reasons"], card=card, event=eid, fingerprint=fp["id"],
                              risk=(node["risk"] or {}).get("score"), verdict="approve", actor="factory")
        actions.append({"node": n.id, "did": "decided", "card": card, "tier": d["tier"], "action": d["action"],
                        "would": d["would"]})
    if mode == "auto" and d["action"] in ("land", "digest"):   # 3. merge, then status
        # The builder wrote the commit message in its own hand-off summary (a `COMMIT:` block at the end).
        # The `review_requested` event payload carries only the lead paragraph, so the whole hand-off is read
        # from the run that event names (`_handoff_summary`); the event payload and `card_text` (the task_runs
        # reader the factory already uses) are later fallbacks for a board that stored no run summary.
        full = (svc.handoff_message(_handoff_summary(runs, life[-2]))
                or svc.handoff_message(life[-2].get("summary") or "")
                or svc.handoff_message(card_text(card)))
        actions.append(_lane_land(rel, n, card, d, rep, eid, wt, full))
    return actions


def _land_failure_raised(rel: str, card: str, eid: int, fp: str) -> bool:
    """Whether this exact failed worktree state was already raised for the owner."""
    return any(e.get("card") == card and e.get("event") == eid and e.get("fingerprint") == fp
               for e in journal.read_entries(rel, ["factory.raised"]))


def _raise_land_failure(rel: str, n, card: str, eid: int, fp: str, error: str) -> None:
    """A landing refused after the reviewer approved it is the owner's, the way a blocked card is: journal
    `factory.raised` (the card, the hand-off event and the first lines of the error) and tell the owner, once
    per failed worktree state. `fp` is the `_tree_fingerprint` id the `factory.land_failed` entry carries - the
    state `_lane_done` compares before it tries the landing again - so a repeat on the identical state raises
    and notifies once, not every tick, while a state the owner changes fails again and raises again. Called from
    `_lane_done`'s once-per-state branch (the merge or the plan write was refused) and from `_lane_pr`'s `fail`
    (the pull request was refused), and takes no action of its own: the tick that tried the landing already
    reported it. The raised card reads as held for the owner in the plan view (`_lane_stage` turns a raise into
    a stopped stage) and the idle reason names it (`_held_for_owner`)."""
    if not fp or _land_failure_raised(rel, card, eid, fp):
        return
    first = _first_lines(error) or "see the journal"
    journal.emit("factory.raised", rel, "factory", n.id, card=card, what="land_failed", event=eid,
                 fingerprint=fp, reason=f"the landing failed: {first}")
    _notify_owner(rel, n.id, f"raised:{card}:{eid}:{fp}",
                  f"plangraph: “{n.title}” is held for you (landing failed): {first}")


def _lane_land(rel: str, n, card: str, d: dict, rep: dict, eid: int, wt: str,
               full: dict | None = None) -> dict:
    """Commit the node's files in the card worktree and merge them onto the base branch (service.commit_owned),
    and only then write `status:: done`. `message` is the builder's own (subject, body) for the commit, when it
    wrote one. A failure at either step is journaled against the exact worktree state, raised for the owner
    (`_lane_done`'s once-per-state branch, see `_raise_land_failure`) and not retried until that state
    changes."""
    def fail(msg: str, **more) -> dict:
        keep = 3000 if more.get("ci") else 300      # a CI failure's excerpt is the point: keep enough to act on
        journal.emit("factory.land_failed", rel, "factory", n.id, card=card, event=eid,
                     fingerprint=_tree_fingerprint(wt)["id"], error=msg[:keep], **more)
        return {"node": n.id, "did": "land failed", "card": card, "errors": [msg[:300]], **more}
    from . import prland
    plan = svc.load_plan(svc.VAULT, rel)
    # the merge is the last thing this card does: nothing may still be running in the copy being committed.
    # Not deduped like the `_lane_done` cleanup - the landing checks take seconds and a writer can appear in
    # that window - so it is journaled only when it actually ends (or cannot end) something.
    out = _end_leftover(rel, n.id, card, wt, (plan.meta.get("board") or "").strip())
    if out["ended"] or out["left"]:
        _journal_leftover(rel, n.id, card, eid, out)
    pr_mode = prland.land_mode(plan.meta) == "pr"
    # the last line of defence for public text: the hand-off gate already refused a thin or tool-flavoured message
    # in the builder's session, so this only catches a hand-off that bypassed it. Nothing thin is published.
    problems = svc.message_problems(full, n.title, n.id) if pr_mode else []
    if problems:
        return fail("the commit message is not ready to publish: " + "; ".join(problems))
    message = (full["subject"], full["body"]) if full else None
    if pr_mode:
        return _lane_open_pr(rel, plan, n, card, d, rep, eid, wt, fail, message, (full or {}).get("testing") or "")
    # the runner's own dirty generated output in the landing checkout is committed, then the landing tried once more
    commit = _commit_owned_retry(rel, n.id, card, message=message)
    if isinstance(commit, dict) and commit.get("commands_changed"):
        # a refused check, not a failed landing: the work is kept and the task stays with its holder until a look
        return {"node": n.id, "did": "held", "card": card, "reason": commit["commands_changed"]}
    if isinstance(commit, dict) and commit.get("ci"):
        return _ci_refused(rel, n, card, commit, fail)
    if isinstance(commit, dict):
        return fail(commit.get("error") or "the merge failed")
    sha = commit if isinstance(commit, str) else None
    try:
        done = svc.tick_done(rel, n.id, actor="factory")
    except Exception as e:  # noqa: BLE001
        return fail(f"merged{' as ' + sha if sha else ''}, but the plan could not be updated: {e}")
    owed = bool(done.get("owed"))
    why = safe_word(d)
    ev = journal.emit("factory.landed", rel, "factory", n.id, card=card, commit=sha, tier=d["tier"], why=why,
                      summary=rep.get("summary"), verdict="approve", event=eid,
                      **({"owed": True} if owed else {}))
    _memory().note_landing(ev, card)
    _refresh_after_landing(rel)
    out = {"node": n.id, "did": "landed", "card": card, "commit": sha, "tier": d["tier"], "why": why}
    return {**out, "owed": True, "message": svc.OWED_MESSAGE} if owed else out


def _lane_open_pr(rel: str, plan, n, card: str, d: dict, rep: dict, eid: int, wt: str, fail,
                  message: tuple[str, str] | None = None, testing: str = "") -> dict:
    """`land: pr`: commit the node's files in its card worktree, push the branch and open a pull request into the
    base branch. The pull request carries the builder's own words: the commit's subject as its title, and the
    commit body followed by the testing paragraph as its description. No comment is posted: the checks on the pull
    request are the public record, and why the work may land is the owner's business, not the reader's. The squash
    commit later gets the subject and body only (`_lane_pr`). The task is not done yet: `_lane_pr`
    follows the pull request on later ticks and lands it once GitHub has merged it. A failure is journaled
    against the committed state, so it is not retried in a loop."""
    from . import prland, verify
    repo, base = svc._repo(plan), svc._plan_base(plan)
    if not repo or not base or not wt:
        return fail("land: pr needs repo: and workspace: worktrees:<base> in the plan")
    try:
        _restore_stale_leftovers(rel, n.id, card)
    except Exception:  # noqa: BLE001; a guard that cannot read the state must not fail the landing
        pass
    try:
        commit = svc.commit_owned(rel, n.id, land=False, message=message)
    except verify.CommandsChanged as e:
        return {"node": n.id, "did": "held", "card": card, "reason": str(e)}
    except Exception as e:  # noqa: BLE001
        return fail(f"{type(e).__name__}: {e}")
    if isinstance(commit, dict):
        return fail(commit.get("error") or "the commit failed")
    subject, body = message if message else (n.title, "")
    description = "\n\n".join(p for p in (body.strip(), testing.strip()) if p)
    try:
        r = prland.open_pr(repo, wt, base, subject, description)
    except (OSError, subprocess.SubprocessError) as e:
        r = {"error": f"{type(e).__name__}: {e}"}
    if r.get("error"):
        return fail(r["error"])
    journal.emit("factory.pr_opened", rel, "factory", n.id, card=card, event=eid, pr=r["pr"], url=r["url"],
                 branch=r["branch"], commit=commit if isinstance(commit, str) else None, tier=d.get("tier"),
                 why=safe_word(d), summary=rep.get("summary"), subject=subject, body=body)
    return {"node": n.id, "did": "pr opened", "card": card, "pr": r["pr"], "url": r["url"]}


def _lane_pr(rel: str, plan, n, card: str, pr: dict, eid: int, ix: Index, wt: str) -> dict | None:
    """Follow a `land: pr` task's pull request. Running checks: wait. Behind its base: bring it up to date. Green
    and mergeable: squash-merge it. Merged (by us or by hand): sync the local base, mark the task done, journal
    `factory.landed`. Red checks, a conflict or a closed pull request stop the task for the owner, once per
    distinct problem; a fix pushed to the pull request is picked up on a later tick."""
    from . import prland
    repo, base, num = svc._repo(plan), svc._plan_base(plan), int(pr.get("pr") or 0)

    def fail(msg: str) -> dict | None:
        lf = ix.land_failed.get(card)
        if lf and lf.get("event") == eid and lf.get("pr") == num and lf.get("error") == msg[:300]:
            return None                                    # already said: wait for the owner or the next push
        fp = _tree_fingerprint(wt)["id"]                   # the state the pull request was refused on
        e = journal.emit("factory.land_failed", rel, "factory", n.id, card=card, event=eid, pr=num,
                         fingerprint=fp, error=msg[:300])
        ix.land_failed[card] = e or {"event": eid, "pr": num, "error": msg[:300]}
        _raise_land_failure(rel, n, card, eid, fp, msg)
        return {"node": n.id, "did": "land failed", "card": card, "pr": num, "errors": [msg[:300]]}

    try:
        st = prland.status(repo, num)
        if st["state"] == "OPEN" and not st["pending"] and not st["failed"] and st["merge_state"] in prland.MERGEABLE:
            subject = str(pr.get("subject") or "").strip()
            err = prland.merge(repo, num, f"{subject} (#{num})" if subject else None,
                               str(pr.get("body") or "") if subject else None)
            if err:
                return fail(f"merging pull request #{num} failed: {err}")
            st = prland.status(repo, num)
    except (RuntimeError, OSError, subprocess.SubprocessError) as e:
        return fail(str(e))
    if st["state"] == "MERGED":
        return _lane_pr_landed(rel, plan, n, card, pr, eid, st, wt)
    if st["state"] == "CLOSED":
        _notify_owner(rel, n.id, f"pr:{num}:closed", f"plangraph: pull request #{num} “{n.title}” was closed without merging")
        return fail(f"pull request #{num} was closed without merging")
    if st["failed"]:
        _notify_owner(rel, n.id, f"pr:{num}:red", f"plangraph: pull request #{num} “{n.title}” has red checks: {', '.join(st['failed'][:4])}")
        return fail(f"pull request #{num}: checks failed: {', '.join(st['failed'][:4])}")
    if st["merge_state"] == "DIRTY":
        return fail(f"pull request #{num} conflicts with {base}; fix it on the pull request")
    if st["merge_state"] == "BEHIND" and not st["pending"]:
        err = prland.update_branch(repo, num)
        if err:
            return fail(f"updating pull request #{num} from {base} failed: {err}")
        journal.emit("factory.pr_updated", rel, "factory", n.id, card=card, event=eid, pr=num)
        return {"node": n.id, "did": "pr updated", "card": card, "pr": num}
    return None                                            # checks running, or GitHub still deciding: wait


def _lane_pr_landed(rel: str, plan, n, card: str, pr: dict, eid: int, st: dict, wt: str) -> dict:
    """A merged pull request finishes the card: `status:: done`, then the card worktree and its local branch go.

    A copy with a process still working in it is kept (`procs_in`) and nothing else happens: the work is on
    origin already, but a writer in the copy means the copy is not ours to delete, and the task must not read
    as finished while its copy is in use. The tick journals `factory.kept_copy` and returns; the landing is
    retried on the next tick, which takes this same path again (the PR is MERGED, so nothing merges twice)
    until the copy is free - then the status write, the `factory.landed` line and the removal happen, once."""
    busy = procs_in(Path(wt)) if str(wt or "").strip() else []
    if busy:
        journal_kept_copy(rel, n.id, wt, busy, "landing", card=card, event=eid)
        return {"node": n.id, "did": "kept copy", "card": card, "worktree": wt, "pids": busy}
    from . import prland
    repo, base = svc._repo(plan), svc._plan_base(plan)
    sync = prland.sync_base(repo, base)
    sha = (st.get("merge_commit") or "")[:7] or None
    try:
        done = svc.tick_done(rel, n.id, actor="factory")
    except Exception as e:  # noqa: BLE001
        msg = f"pull request #{pr.get('pr')} merged, but the plan could not be updated: {e}"
        journal.emit("factory.land_failed", rel, "factory", n.id, card=card, event=eid, pr=pr.get("pr"), error=msg[:300])
        return {"node": n.id, "did": "land failed", "card": card, "errors": [msg[:300]]}
    owed = bool(done.get("owed"))
    ev = journal.emit("factory.landed", rel, "factory", n.id, card=card, commit=sha, tier=pr.get("tier"),
                      why=pr.get("why"), summary=pr.get("summary"), verdict="approve", event=eid, pr=pr.get("pr"),
                      url=pr.get("url"), sync=sync or None, **({"owed": True} if owed else {}))
    if wt and Path(wt).is_dir():   # the work is on origin now: the card worktree and its local branch go
        subprocess.run(["git", "-C", repo, "worktree", "remove", "--force", wt], capture_output=True, text=True, timeout=60)
        subprocess.run(["git", "-C", repo, "worktree", "prune"], capture_output=True, text=True, timeout=60)
    if pr.get("branch"):
        subprocess.run(["git", "-C", repo, "branch", "-D", pr["branch"]], capture_output=True, text=True, timeout=20)
    _memory().note_landing(ev, card)
    _refresh_after_landing(rel)
    out = {"node": n.id, "did": "landed", "card": card, "commit": sha, "tier": pr.get("tier"), "why": pr.get("why"),
           "pr": pr.get("pr")}
    if owed:
        out.update({"owed": True, "message": svc.OWED_MESSAGE})
    return {**out, "note": sync} if sync else out


def _ci_base_moved(plan, lf: dict) -> bool:
    """A landing the CI check refused is tried again when the integration branch has moved since (the red may have
    been the other side's, and the merge result is new), never for the same card state on the same tip."""
    if not lf.get("ci") or not lf.get("ci_base"):
        return False
    from . import cigate
    base = svc._plan_base(plan)
    return bool(base) and cigate.base_head(str(plan.meta.get("repo") or ""), base) not in ("", lf["ci_base"])


def _ci_refused(rel: str, n, card: str, commit: dict, fail) -> dict:
    """The project's CI check was red on the card merged onto the integration branch: nothing was merged. The failing
    step and its output go onto the card as a comment (the builder's own thread, read on any later run) and into
    `factory.land_failed`, which stops the card for the owner like any refused landing. Kanban has no verb that
    reopens a finished card, so the hand-off gate (verify.gate) is where a builder fixes this in-session."""
    plan = svc.load_plan(svc.VAULT, rel)
    board = (plan.meta.get("board") or "").strip()
    text = ("CI CHECK RED AT LANDING: nothing was merged into the integration branch.\n"
            f"Tested: this card's branch merged onto integration {commit.get('ci_base') or '?'}.\n\n"
            + str(commit.get("error") or "")[:3000])
    if board and card:
        _kanban(board, "comment", card, text, "--author", "plangraph")
    return fail(str(commit.get("error") or "CI check red"), ci=True, ci_base=commit.get("ci_base"))


SAFE_WORDS = {"T0": "checked", "T1": "watched"}


def safe_word(d: dict) -> str:
    """One plain word for why landed work was safe, for the digest line.

    `checked` - its checks passed, the reviewer approved and its risk was low (the usual case);
    `sampled` - it landed with the one-in-five audit sample on it;
    `watched` - it landed with the digest's eye on it anyway (a middle risk score, or no risk score yet).
    It is the digest's whole explanation, so it never grows into a sentence."""
    d = d or {}
    if any("audit sample" in str(r) for r in d.get("reasons") or []):
        return "sampled"
    return SAFE_WORDS.get(str(d.get("tier")), "watched")


def _lane_send(rel: str) -> list[dict]:
    """auto mode: send every ready task that has no card yet. Unlike the old flow this does not wait for the tasks
    already in flight: Kanban's own caps pace the builders, and plan_cards holds back a task that shares code with one
    in flight. Tasks too big for one builder are left to the pulse (needs.split_items), not reported here."""
    from . import dispatch, registry
    plan = svc.load_plan(svc.VAULT, rel)
    if str(plan.meta.get("autosend", "true")).strip().lower() in ("false", "no", "0"):
        return []
    board, assignee = (plan.meta.get("board") or "").strip(), (plan.meta.get("assignee") or "").strip()
    if not (board and assignee):
        return []
    v = svc.view(rel)
    ready = [d["id"] for d in v["nodes"] if d["ready"] and not d["card"] and not d["children"] and d["id"] != v["root"]
             and d["kind"] not in HUMAN_KINDS]
    if not ready:
        return []
    try:
        prev = dispatch.dispatch(rel, board, assignee, nodes=ready, dry_run=True, auto=True)
    except registry.HermesMissing as e:
        return [{"node": None, "did": "send refused", "errors": [str(e)]}]
    if prev.get("refused"):
        return [{"node": None, "did": "send refused", "errors": [e["error"] for e in prev.get("errors") or []]}]
    out: list[dict] = [{"node": c["node"], "did": "send refused", "errors": [m["msg"] for m in c["accept_problems"]]}
                       for c in prev.get("cards") or [] if c.get("accept_problems") and not c.get("refused")]
    todo = [c["node"] for c in prev.get("cards") or [] if not c.get("skip") and not c.get("accept_problems")]
    if not todo:
        return out
    r = dispatch.dispatch(rel, board, assignee, nodes=todo, dry_run=False, hold=False, auto=True)
    journal.emit("factory.sent", rel, "factory", None, nodes=[c["node"] for c in r.get("created") or []],
                 errors=r.get("errors") or [])
    return out + [{"node": c["node"], "did": "sent", "card": c["card"]} for c in r.get("created") or []] + \
        [{"node": e.get("node"), "did": "send failed", "errors": [e.get("error")]} for e in r.get("errors") or []]


# ------------------------------------------------------------------ pause --
# Stop sending: a lane plan's tick runs the reconciler's finished-lane step only (`_tick_lane(finished_only=True)`:
# a `done` card is reviewed, decided and landed), so no card is created and running work finishes; an old-flow plan's
# `_tick` returns before the reconciler runs.
# Stop now (lane plans): every open card is parked with `schedule` (never `block`: a second block of the same kind
# routes to triage), THEN its recorded workers are terminated, in this order:
#   1. the submitter (tasks/task_runs.worker_pid, spawn fingerprint in worker_started_at): TERM, 5 s, KILL;
#      its gateway-owned agent exits with it within ~1 s, because it watches the run's pid;
#   2. the agent (the `worker_bound` event's pid), only if it is still alive after 2 s and its command line is
#      `agent.managed_worker`: the same TERM/KILL. (If only `schedule` ran, the dispatcher's reaper later nulls the
#      run's pid and the agent is orphaned for good, so the kill must follow the park straight away.)
# A pid is signalled only when the live process fingerprint equals the recorded one. A recycled pid is left alone (the
# worker is gone), a worker with no verified fingerprint is never signalled and is reported in `left`.
# Resume = `unblock` of the cards Stop now parked (and only while they are still `scheduled`). Their list lives in
# autopilot.json under `parked`.
_STOP_LOCK_WAIT = 15.0        # seconds set_paused("now") waits for a running tick to finish
_TERM_WAIT, _TERM_STEP, _AGENT_WAIT = 5.0, 0.5, 2.0
_KILL_WAIT = 1.0              # after SIGKILL, the kernel needs a moment to tear a process down before it reads as gone
_PARK_STATES = ("todo", "ready", "running")   # review/blocked/triage have no worker to stop and keep their meaning
_AGENT_CMD = "agent.managed_worker"


class _Proc:
    """The only reader of /proc and the only caller of os.kill in this module; tests swap it for a fake table."""

    @staticmethod
    def _stat(pid: int) -> list[str] | None:
        try:
            tail = Path(f"/proc/{int(pid)}/stat").read_text().rsplit(")", 1)[1].split()
        except (OSError, IndexError, ValueError):
            return None
        return tail

    def alive(self, pid: int) -> bool:
        st = self._stat(pid)
        return st is not None and st[0] != "Z"

    def fingerprint(self, pid: int) -> str | None:
        """`<boot id>:<pid 1 start>|<start ticks>`: the form Hermes records at spawn."""
        st = self._stat(pid)
        if st is None or len(st) < 20:
            return None
        boot = pid1 = ""
        try:
            boot = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
        except OSError:
            pass
        try:
            pid1 = Path("/proc/1/stat").read_text().rsplit(")", 1)[1].split()[19]
        except (OSError, IndexError):
            pass
        return f"{boot}:{pid1}|{st[19]}" if (boot or pid1) else f"|{st[19]}"

    def cmdline(self, pid: int) -> str:
        try:
            return Path(f"/proc/{int(pid)}/cmdline").read_bytes().replace(b"\0", b" ").decode(errors="replace").strip()
        except OSError:
            return ""

    def ppid(self, pid: int) -> int | None:
        """The pid's parent, None when /proc will not say (a dead pid, another uid's). The walk that finds the
        shell a landing started from reads this; pid 1 ends that walk, so a cycle cannot loop it."""
        st = self._stat(pid)
        if st is None or len(st) < 2:
            return None
        try:
            return int(st[1])
        except ValueError:
            return None

    def cwd(self, pid: int) -> str | None:
        """The pid's resolved working directory, None when /proc will not say (a dead pid, another uid's).
        A copy the process was working in has been deleted reads as `<path> (deleted)`, which matches no path."""
        try:
            return str(Path(os.readlink(f"/proc/{int(pid)}/cwd")).resolve())
        except (OSError, ValueError):
            return None

    def uid(self, pid: int) -> int | None:
        """The uid that owns the pid, None when /proc will not say."""
        try:
            return os.stat(f"/proc/{int(pid)}").st_uid
        except OSError:
            return None

    def pids(self) -> list[int]:
        """Every pid /proc lists, lowest first. Read-only; unreadable entries are skipped."""
        try:
            return sorted(int(e.name) for e in Path("/proc").iterdir() if e.name.isdigit())
        except OSError:
            return []

    def locks(self) -> list[str]:
        """The kernel's file lock table (`/proc/locks`), one row per lock. Read-only; a kernel or a container
        that will not show it reads as no locks, so the sweep still runs."""
        try:
            return [ln.strip() for ln in Path("/proc/locks").read_text(errors="replace").splitlines() if ln.strip()]
        except OSError:
            return []

    def signal(self, pid: int, sig) -> None:
        if int(pid) <= 1:
            raise ValueError(f"refusing to signal pid {pid}")
        os.kill(int(pid), sig)

    def sleep(self, seconds: float) -> None:
        time.sleep(seconds)


_PROC = _Proc()


def _fp_state(pid: int, recorded) -> str:
    """match | recycled | unverified. No recorded fingerprint (legacy or failed capture) is never permission to signal."""
    if recorded is None or str(recorded).strip() in ("", "unverified"):
        return "unverified"
    live = _PROC.fingerprint(pid)
    if live is None:
        return "recycled"
    rec = str(recorded).strip()
    if "|" in rec:
        return "match" if live == rec else "recycled"
    return "match" if live.rsplit("|", 1)[-1] == rec else "recycled"      # integer form: start ticks only


def _worker_gone(pid: int, recorded) -> bool:
    return not _PROC.alive(pid) or _fp_state(pid, recorded) == "recycled"


def _card_workers(board: str, card: str) -> list[dict]:
    """The pids of the card's running run, read BEFORE the card is parked: the submitter (run row) and the agent
    (latest `worker_bound` event of that run). Read-only."""
    db = ov._board_db(board)
    if db is None:
        return []
    try:
        con = ov._ro(db)
        try:
            run = con.execute("select id,worker_pid,worker_started_at from task_runs where task_id=? and status='running' "
                              "order by id desc limit 1", (card,)).fetchone()
            bound = con.execute("select payload from task_events where task_id=? and run_id=? and kind='worker_bound' "
                                "order by id desc limit 1", (card, run[0])).fetchone() if run else None
        finally:
            con.close()
    except sqlite3.Error:
        return []
    out: list[dict] = []
    if run and run[1]:
        out.append({"role": "submitter", "pid": int(run[1]), "fp": run[2]})
    b = ov._json_obj(bound[0]) if bound else {}
    try:
        apid = int(b.get("pid") or 0)
    except (TypeError, ValueError):
        apid = 0
    if apid > 0 and apid not in {w["pid"] for w in out}:
        out.append({"role": "agent", "pid": apid, "fp": b.get("started_at")})
    return out


def _stop_worker(w: dict) -> dict:
    """Terminate one recorded worker if (and only if) it still is the process Hermes spawned."""
    pid, fp, res = w["pid"], w.get("fp"), {"role": w["role"], "pid": w["pid"]}
    if not _PROC.alive(pid):
        return {**res, "result": "gone"}
    state = _fp_state(pid, fp)
    if state == "recycled":
        return {**res, "result": "recycled"}
    if state == "unverified":
        return {**res, "result": "refused", "reason": "no verified fingerprint: not signalled"}
    if w["role"] == "agent" and _AGENT_CMD not in _PROC.cmdline(pid):
        return {**res, "result": "refused", "reason": f"not a {_AGENT_CMD} process: not signalled"}
    try:
        _PROC.signal(pid, signal.SIGTERM)
    except ProcessLookupError:
        return {**res, "result": "gone"}
    except OSError as e:
        return {**res, "result": "refused", "reason": f"{type(e).__name__}: {e}"}
    for _ in range(int(_TERM_WAIT / _TERM_STEP)):
        if _worker_gone(pid, fp):
            return {**res, "result": "terminated"}
        _PROC.sleep(_TERM_STEP)
    try:
        _PROC.signal(pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    except OSError as e:
        return {**res, "result": "refused", "reason": f"{type(e).__name__}: {e}"}
    if _worker_gone(pid, fp):
        return {**res, "result": "killed"}
    return {**res, "result": "survived", "reason": "still alive after SIGKILL"}


def _stop_workers(workers: list[dict]) -> list[dict]:
    out: list[dict] = []
    for w in workers:
        if w["role"] == "agent" and out and out[0]["result"] in ("terminated", "killed"):
            for _ in range(int(_AGENT_WAIT / _TERM_STEP)):      # it normally exits with its submitter
                if _worker_gone(w["pid"], w.get("fp")):
                    break
                _PROC.sleep(_TERM_STEP)
        out.append(_stop_worker(w))
    return out


def procs_in(path: Path | str) -> list[int]:
    """Every pid whose /proc/<pid>/cwd resolves to `path` or to a directory inside it. Read-only: it signals nothing.

    Both sides are resolved and compared with `Path.is_relative_to`, never a string prefix, so a process in
    `wt-10` is not mistaken for one in `wt-1`. Unreadable /proc entries are skipped. An empty path (''), and one
    /proc cannot resolve, matches nothing. This is the widest reading of "in use": every process counts, whoever
    owns it, because a working copy must never be removed under one (see `journal_kept_copy`). The caller that
    signals narrows it with `_procs_in`, which takes the str form older callers pass."""
    raw = str(path).strip() if path is not None else ""
    if not raw:
        return []
    try:
        root = Path(raw).resolve()
    except (OSError, ValueError):
        return []
    out: list[int] = []
    for pid in _PROC.pids():
        try:
            cwd = _PROC.cwd(pid)
        except (OSError, ValueError):
            continue
        if not cwd:
            continue
        try:
            if Path(cwd).is_relative_to(root):
                out.append(pid)
        except (OSError, ValueError):
            continue
    return out


def journal_kept_copy(rel: str, node: str | None, path: str, pids: list[int], where: str,
                      card: str | None = None, **more) -> dict | None:
    """One journal line for a working copy left in place because processes are still running in it (`procs_in`).

    Both removal sites journal the same event (`where`: "send" for dispatch, "landing" for the factory), so the
    owner reads one shape whatever kept the copy. The removal is retried on a later tick, so this repeats until
    the copy is free. Returns the journal entry (`journal.emit` is best effort and may return None)."""
    n = len(pids)
    return journal.emit("factory.kept_copy", rel, "factory", node or None, card=card or None, worktree=path,
                        where=where, pids=list(pids), processes=n,
                        message=f"kept working copy, {n} process{'es' if n != 1 else ''} still running", **more)


def _procs_in(path) -> list[int]:
    """`procs_in` narrowed to the pids this factory may signal: never pid 1, this process or its parent, and never
    another uid's process - a finished card must not take the factory (or anyone else) down with its leftovers."""
    skip = {1, os.getpid(), os.getppid()}
    me = os.getuid()
    return [p for p in procs_in(path) if p not in skip and _PROC.uid(p) == me]


# -------------------------------------------------- a landing in progress in the copy --
# A card's copy can hold a landing that is still running: the script that pushed the branch and is waiting on
# the pull request, with the copy as its working directory. The sweep that ends what a finished card left
# behind (`_end_in_tree`) found it by working directory and SIGTERMed it - twice in one day. A landing is not a
# leftover: it is the card's own work on its way out, and ending it is not the copy's to do. So the sweep
# leaves a `git push`, a `gh` command and anything holding the repo's landing lock (`LandingLock`) alone,
# together with the processes in the copy that share their tree - the shell that started the push, a helper
# the push runs - because ending any of those ends the landing too. `_end_leftover` names them under `spared`.

def _is_landing_cmd(cmd: str) -> bool:
    """True for what a landing runs while it waits on the pull request: a `git push`, or any `gh` command.

    `cmd` is `/proc/<pid>/cmdline` as `_PROC.cmdline` reads it (NULs already spaces), so the words split on
    whitespace. `git push` is argv[0] named git with `push` as its first argument: a `git` command that is not
    a push (`git status`, `git log`) is a leftover like any other."""
    argv = (cmd or "").split()
    if not argv:
        return False
    name = os.path.basename(argv[0])
    return name == "gh" or (name == "git" and len(argv) > 1 and argv[1] == "push")


def _landing_lock_holders(wt: str) -> set[int]:
    """The pids holding the landing lock of the repo this copy belongs to, read from `/proc/locks`.

    The lock is named by the repo, so every worktree of one repo names the same lock (`repo_lock_file`); a repo
    whose lock file does not exist has no holder, and that costs one stat. A row that is not an flock is
    skipped, and so is one that names no pid (-1, an OFD lock): `LandingLock` holds an flock, and so does the
    lock a landing script takes for itself."""
    try:
        st = os.stat(repo_lock_file(repo_of_checkout(wt)))
    except OSError:
        return set()
    token = f"{os.major(st.st_dev):02x}:{os.minor(st.st_dev):02x}:{st.st_ino}"
    out: set[int] = set()
    for row in _PROC.locks():
        f = row.split()
        # <id>: FLOCK  ADVISORY  WRITE  <pid>  <dev>:<inode>  <start>  <end>
        if len(f) >= 6 and f[1] == "FLOCK" and f[4].isdigit() and f[5] == token:
            out.add(int(f[4]))
    return out


def _ancestors(pid: int) -> list[int]:
    """Every ancestor of `pid`, nearest first, ending at pid 1 (or at a repeat, which /proc cannot have)."""
    out: list[int] = []
    seen, cur = {int(pid)}, _PROC.ppid(pid)
    while cur and cur > 1 and cur not in seen:
        out.append(cur)
        seen.add(cur)
        cur = _PROC.ppid(cur)
    return out


def _spared_pids(pids: list[int], wt: str) -> set[int]:
    """The pids among `pids` (all found by working directory) that a landing running in the copy needs.

    A pid is the landing when it is a `git push`, a `gh` command or a holder of the repo's landing lock; it is
    part of the landing when it shares their tree inside the copy, either way round: the shell that started
    the push is the landing's ancestor, a helper the push runs is its descendant. Everything else in `pids` is
    a leftover and is ended as before. The task's own recorded workers are not in `pids`: `_stop_workers`
    stops them whatever they are."""
    found = set(pids)
    landing = {p for p in found if _is_landing_cmd(_PROC.cmdline(p))} | (_landing_lock_holders(wt) & found)
    if not landing:
        return set()
    spared = set(landing)
    for p in landing:                                   # up: the shell that started the landing
        spared |= {a for a in _ancestors(p) if a in found}
    for p in found - spared:                            # down: what the landing runs, under it or under that shell
        if any(a in spared for a in _ancestors(p)):
            spared.add(p)
    return spared


def _end_in_tree(wt: str) -> dict:
    """End every process still working inside a finished card's copy: SIGTERM, then SIGKILL after `_TERM_WAIT`.

    `{"pids": every pid found, "ended": the ones now gone, "left": the ones that survived SIGKILL,
    "spared": the pids left alone because a landing is running in the copy}` - a survivor is named for the
    owner rather than retried, and a spared pid is named rather than ended (`_spared_pids`). One /proc pass, so
    a pid started after it is not touched (the next tick, or the worktree guard, deals with that). A killed
    process reads as alive for a few ms while the kernel tears it down, so the KILL is given `_KILL_WAIT`
    before a survivor is reported. A copy with nothing to end (no pid, or /proc unreadable) returns the first
    three keys alone: there is nothing it could have spared."""
    try:
        pids = _procs_in(wt)
    except Exception:  # noqa: BLE001 - reading /proc must never fail a tick
        return {"pids": [], "ended": [], "left": []}
    if not pids:
        return {"pids": [], "ended": [], "left": []}
    spared = _spared_pids(pids, wt)
    ending = [p for p in pids if p not in spared]
    for pid in ending:
        try:
            _PROC.signal(pid, signal.SIGTERM)
        except (ProcessLookupError, OSError, ValueError):
            pass
    for _ in range(int(_TERM_WAIT / _TERM_STEP)):
        if not any(_PROC.alive(p) for p in ending):
            break
        _PROC.sleep(_TERM_STEP)
    for pid in [p for p in ending if _PROC.alive(p)]:
        try:
            _PROC.signal(pid, signal.SIGKILL)
        except (ProcessLookupError, OSError, ValueError):
            pass
    for _ in range(int(_KILL_WAIT / _TERM_STEP)):
        if not any(_PROC.alive(p) for p in ending):
            break
        _PROC.sleep(_TERM_STEP)
    return {"pids": pids, "ended": [p for p in ending if not _PROC.alive(p)],
            "left": [p for p in ending if _PROC.alive(p)], "spared": sorted(spared)}


def _end_leftover(rel: str, node: str, card: str, wt: str, board: str, stop_workers: bool = True) -> dict:
    """A card has finished (done, landed or abandoned): stop the workers Kanban recorded for it
    (`_card_workers`), then every process still working inside its copy (`_end_in_tree`).

    One /proc pass, so a process started after it is not touched. Read-only on the journal: the caller decides
    whether to record the count (`_journal_leftover`), because the two callers key it differently - the tick
    loop once per finish event, the pre-merge sweep on every landing attempt. `stop_workers=False` skips the recorded
    workers (a caller that already stopped them) and sweeps the copy only. `spared` names the pids a landing
    running in the copy kept (`_spared_pids`), so the journal line carries them beside the count ended."""
    workers = _stop_workers(_card_workers(board, card)) if board and stop_workers else []
    ended = [w for w in workers if w["result"] in ("terminated", "killed")]
    left = [{**w, "where": "recorded worker"} for w in workers if _is_left(w)]
    tree = _end_in_tree(wt)
    left += [{"role": "worktree", "pid": p, "result": "survived", "where": wt,
              "reason": "still alive after SIGKILL in the card's copy"} for p in tree["left"]]
    return {"card": card, "node": node, "worktree": wt, "ended": len(ended) + len(tree["ended"]),
            "workers": [{k: v for k, v in w.items()} for w in workers], "in_tree": tree["ended"],
            "spared": list(tree.get("spared") or []), "left": left}


def _journal_leftover(rel: str, node: str, card: str, event: int, out: dict) -> None:
    """Record the count ended, keyed on the finish event `event`: `Index.leftover` reads it back, so a card
    already cleaned is skipped on later ticks (once per card per finish). `ended` is the count; `left` names
    what could not be stopped safely."""
    journal.emit("factory.leftover_ended", rel, "factory", node or None, event=event,
                 **{k: v for k, v in out.items() if k != "node"})


def _is_left(r: dict) -> bool:
    return r["result"] in ("refused", "survived")


def _open_cards(plan) -> list:
    """The plan's tasks whose card could have a worker (same selection as the reconciler)."""
    return [n for n in plan.nodes.values() if not n.children and n.id != plan.root and n.kind not in HUMAN_KINDS
            and n.f("card") and n.status not in ("done", "dropped")]


def _park_and_stop(rel: str, plan) -> dict:
    """Park every open card that is todo/ready/running with `schedule`, then stop its workers. Idempotent: a card
    already `scheduled` is skipped; a card that comes back ready (a late send, a rework) is parked again. A failed
    `schedule` kills nothing (a kill on a running card books a crash and respawns it). Needs the plan lock."""
    board = (plan.meta.get("board") or "").strip()
    nodes = _open_cards(plan)
    kan = ov.kanban_lookup([n.f("card") for n in nodes]) if nodes else {}
    st = _read_state()
    parked: dict = dict(st.get(rel, {}).get("parked") or {})
    out: dict = {"parked": [], "failed": [], "left": [], "cards": []}
    for n in nodes:
        card = n.f("card")
        k = kan.get(card)
        if not isinstance(k, dict) or k.get("missing") or k.get("status") not in _PARK_STATES:
            continue
        workers = _card_workers(board, card) if board else []
        ok, err = _kanban(board, "schedule", card, "plangraph paused")
        if not ok:
            out["failed"].append({"card": card, "node": n.id, "error": err})
            continue
        results = _stop_workers(workers)
        left = [{**r, "card": card} for r in results if _is_left(r)]
        parked[card] = {"node": n.id, "at": time.time(), "left": left}
        out["parked"].append(card)
        out["left"] += left
        out["cards"].append({"card": card, "node": n.id, "workers": results})
    # a worker left standing earlier that has since died (or whose pid was reused) is no longer news
    for card, rec in parked.items():
        keep = [w for w in rec.get("left") or [] if not _worker_gone(w["pid"], _recorded_fp(w))]
        if card not in out["parked"]:
            rec["left"] = keep
            out["left"] += keep
    st.setdefault(rel, {})
    if parked:
        st[rel]["parked"] = parked
    else:
        st[rel].pop("parked", None)
    _write_state(st)
    if out["cards"] or out["failed"]:
        journal.emit("factory.stopped_now", rel, "factory", cards=out["cards"], failed=out["failed"], left=out["left"])
    return out


def _recorded_fp(w: dict):
    """A refused worker stays listed only while it could be the process we meant: no fingerprint means no way to tell."""
    return w.get("fp") if w.get("fp") is not None else "unverified"


def _stop_now(rel: str, plan, wait: float, actor: str = "web") -> dict:
    """Stop now from the owner: take the plan's tick lock (waiting up to `wait` seconds), park and stop. If a tick
    is still running afterwards the pause is already recorded, and the next tick (`_tick_stop_now`) does the parking."""
    lock = _lock_file(rel)
    lock.parent.mkdir(parents=True, exist_ok=True)
    with lock.open("a") as fh:
        deadline = time.monotonic() + wait
        while True:
            try:
                fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                if time.monotonic() >= deadline:
                    return {"parked": [], "failed": [], "left": [], "cards": [],
                            "deferred": "a check is still running: the next one parks the open tasks"}
                time.sleep(min(0.25, max(0.0, deadline - time.monotonic())))
        try:
            return _park_and_stop(rel, plan)
        finally:
            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)


def _tick_stop_now(rel: str, plan, mode: str) -> dict:
    """What a tick does while the plan is stopped now: park whatever came back to todo/ready/running, nothing else."""
    res = _park_and_stop(rel, plan)
    actions = [{"node": c["node"], "did": "parked", "card": c["card"]} for c in res["cards"]]
    actions += [{"node": None, "did": "park failed", "card": f["card"], "errors": [f["error"]]} for f in res["failed"]]
    return {"mode": mode, "paused": True, "pause": "now", "actions": actions}


def _resume_parked(rel: str, plan) -> dict:
    """`unblock` every card Stop now parked that is still `scheduled`; a card someone already moved is just forgotten."""
    st = _read_state()
    parked = dict(st.get(rel, {}).get("parked") or {})
    out: dict = {"unblocked": [], "failed": []}
    if not parked:
        return out
    board = (plan.meta.get("board") or "").strip()
    kan = ov.kanban_lookup(list(parked))
    for card in list(parked):
        k = kan.get(card)
        if not isinstance(k, dict) or k.get("missing") or k.get("status") != "scheduled":
            del parked[card]
            continue
        ok, err = _kanban(board, "unblock", card)
        if ok:
            out["unblocked"].append(card)
            del parked[card]
        else:
            out["failed"].append({"card": card, "error": err})
    if parked:
        st[rel]["parked"] = parked
    else:
        st[rel].pop("parked", None)
    _write_state(st)
    return out


# ------------------------------------------------------------------ tick --
_KEEP_RE = re.compile(r"^\s*(?:[-*]\s*)?KEEP:\s*(.+?)\s*$", re.I)


def keep_lessons(text: str) -> list[str]:
    """The reviewer's `KEEP: <lesson>` lines (max 3): the lessons this run proved worth merging.
    Everything the reviewer did not mark KEEP is dropped silently."""
    return [m.group(1) for line in (text or "").splitlines() if (m := _KEEP_RE.match(line))][:3]


SKIPPED_BUSY = "another tick is running"


def _lock_file(rel: str) -> Path:
    """One lock per plan, next to its journal: <journal dir>/<plan slug>.lock."""
    return journal.journal_dir() / f"{slugify(rel)}.lock"


# ------------------------------------------------- one landing check per repo --
# A landing check runs the plan's own `test:` suite (verify.run). Two checks on ONE repo - two plans, or
# two cards of a `worktrees:` plan, each in its own worktree - put those suites on the same machine, and
# they slow each other down until one hits its `test_timeout:` and a good landing reads as a false alarm.
# So the check holds a lock named by the REPO (every worktree of one repo resolves to the same path), and
# the plan's time limit starts once the lock is held: the wait for another check to finish is free.

class LandingLock:
    """The repo's landing lock, held for one landing check.

    `wait_seconds` is how long the lock took to get, and `started`/`ended` (time.monotonic) bound the
    section it was held for. A second check on the same repo blocks until the first releases, so two
    landing checks never overlap; the OS drops the lock if the holder dies, so a crashed check cannot
    wedge the repo."""

    def __init__(self, repo: str) -> None:
        self.repo = repo
        self.path = repo_lock_file(repo)
        self.wait_seconds = 0.0
        self.started = 0.0
        self.ended: float | None = None
        self._fh = None

    def __enter__(self) -> "LandingLock":
        self.path.parent.mkdir(parents=True, exist_ok=True)
        t0 = time.monotonic()
        self._fh = self.path.open("a")
        fcntl.flock(self._fh.fileno(), fcntl.LOCK_EX)      # blocking on purpose: waiting is free
        self.started = time.monotonic()
        self.wait_seconds = self.started - t0
        return self

    def __exit__(self, *exc) -> bool:
        self.ended = time.monotonic()
        if self._fh is not None:
            fcntl.flock(self._fh.fileno(), fcntl.LOCK_UN)
            self._fh.close()
            self._fh = None
        return False


def repo_lock_file(repo: str) -> Path:
    """One landing check per repo: <journal dir>/landing-<hash of the repo path>.lock, beside the plan's
    own lock. The repo path is resolved first, so one repo is one lock however it is spelled."""
    digest = hashlib.sha256(os.path.realpath(repo).encode("utf-8", "replace")).hexdigest()[:16]
    return journal.journal_dir() / f"landing-{digest}.lock"


def repo_of_checkout(ws: str, meta: dict | None = None) -> str:
    """The repo a landing check's checkout belongs to.

    git's own common dir first, so every worktree of one repo (each card has its own) resolves to the one
    path; else the plan's `repo:`; else the checkout itself."""
    ws = os.path.realpath(ws) if ws else ""
    if ws:
        try:
            r = subprocess.run(["git", "-C", ws, "rev-parse", "--git-common-dir"], capture_output=True,
                               text=True, errors="replace", timeout=15)
        except (OSError, subprocess.SubprocessError):
            r = None
        common = (r.stdout or "").strip() if r is not None and r.returncode == 0 else ""
        if common:
            if not os.path.isabs(common):
                common = os.path.join(ws, common)
            repo = os.path.dirname(os.path.realpath(common))
            if repo:
                return repo
    named = str((meta or {}).get("repo") or "").strip()
    for pre in ("dir:", "worktree:"):
        if named.startswith(pre):
            named = named[len(pre):].strip()
    if named:
        return os.path.realpath(os.path.expanduser(named))
    return ws or "unknown"


def _landing_check(rel: str, nid: str, **kw) -> tuple[dict, LandingLock]:
    """The landing check for one node: `verify.run` under the repo's landing lock.

    Returns the report and the lock, whose `wait_seconds` the caller journals with the result. The plan's
    own limit (`test_timeout:`, read by `verify.plan_test_timeout`) is applied INSIDE the lock, so the
    clock that can cut the suite off starts once the lock is held - the wait for another landing check is
    never counted against it."""
    from . import verify
    plan = svc.load_plan(svc.VAULT, rel)
    ws = verify.owned_and_checkout(plan, nid)[1] or ""
    lock = LandingLock(repo_of_checkout(ws, plan.meta))
    with lock:
        rep = verify.run(rel, nid, journal_result=False,
                         test_timeout=verify.plan_test_timeout(plan.meta), **kw)
    return rep, lock


class BlindKanbanError(RuntimeError):
    """A kanban read the tick depends on came back blind for a card the factory itself made.

    `overlays.kanban_lookup` swallows per-board failures into `"_errors"` and skips those
    boards, so a broken board reads as an empty board and the pass "succeeds" with zero
    visible cards.
    Raising turns that shape into the runner's `factory.error` line - loud - instead of
    another silent quiet pass."""


def _kanban_blind(rel: str, ix: Index, kan: dict, cards: list[str]) -> None:
    """Raise `BlindKanbanError` when the pass's kanban read is blind for work it proves exists.

    Only cards the journal proves the factory made (`card.dispatched`, i.e. in
    `ix.builder_of`) count: a card the owner set by hand has no dispatch entry, so its
    absence may be legitimate. Board-level failures (`kan["_errors"]`) blind everything
    on those boards and always raise."""
    errs = kan.get("_errors") if isinstance(kan, dict) else None
    if errs:
        raise BlindKanbanError(
            "kanban blind: board reads failed - "
            + "; ".join(f"{b}: {e}" for b, e in sorted(errs.items())[:5]))
    missing = [c for c in cards if c and c in ix.builder_of and c not in kan]
    if missing:
        more = f" (+{len(missing) - 5} more)" if len(missing) > 5 else ""
        raise BlindKanbanError(
            "kanban blind: the journal says this factory made " + ", ".join(missing[:5]) + more
            + " but the kanban lookup returned none of them - a board read failed")


def _quiet_watchdog(rel: str) -> None:
    """Exit with `QUIET_EXIT_CODE` when the runner loop can no longer prove the plan is checked.

    Fires only when ALL hold, each read fresh from the journal on this pass: the tick is
    runner-driven (see `_runner_driven` - the web API, the autopilot loop and one-shot
    `factory tick`/`--once` call `factory.tick` without the runner and never exit the
    process this way); the plan has a heartbeat (a plan that never beat has nothing to
    go stale - `needs.py` agrees); this process has completed >=2 ticks on the plan (a
    one-shot pass never exits); >=2 consecutive ticks since the newest beat was observed
    (a healthy loop lands one beat per pass, so it never accumulates; a beat landing
    between ticks resets the count); the last *completed* pass was quiet - no work (a
    loop that is doing work stays up: its work is visible in the runner's stdout and on
    the board); and the newest beat is older than needs.py's stale threshold. A pass
    that raised - a blind-kanban error or anything else - did not owe a beat (the runner
    writes the heartbeat only after a successful tick), so `_note_tick` resets the
    streak: one plan with unreadable cards stays loud and never trips the exit."""
    if not _runner_driven():
        return
    st = _QUIET.get(rel)
    if not st:
        return
    from . import needs
    hb = needs.last_heartbeat(rel)
    if not hb:
        st["missed"] = 0
        return
    ts = float(hb["ts"])
    if ts > st["hb_seen"]:
        st["hb_seen"], st["missed"] = ts, 0       # a beat we haven't seen: the loop can still write
        return
    st["missed"] += 1
    if st["ticks"] < 2 or st["missed"] < 2 or not st["quiet"]:
        return
    now = time.time()
    every = float(hb.get("every") or needs.DEFAULT_EVERY_S)
    limit = max(needs.STALE_FLOOR_S, needs.STALE_TICKS * every)
    if now - ts <= limit:
        return
    reason = (f"the loop's own heartbeat went stale: {st['missed']} ticks in a row with no new beat, "
              f"the last beat is {int(now - ts)}s old (stale after {int(limit)}s) and the passes were "
              f"quiet - the loop can no longer prove the plan is being checked")
    try:
        journal.emit("factory.quiet", rel, "factory", reason=reason)
    except Exception:  # noqa: BLE001  a dead journal must not block the exit
        pass
    print(f"factory: {rel}: {reason}; exiting {QUIET_EXIT_CODE}", file=sys.stderr)
    raise SystemExit(QUIET_EXIT_CODE)


def _note_tick(rel: str, exc: BaseException | None, res: dict | None) -> None:
    """One completed (non-skipped) tick: count it and mark whether the pass was audible.

    A quiet pass is one that completed with no actions; a pass with actions is audible,
    so a loop that is doing work stays up even if its journal writes die. A tick that
    raised did not owe a beat (the runner writes the heartbeat only after a successful
    tick), so it is not a miss: it resets the streak and is never marked quiet - one
    plan with unreadable cards stays loud (its `factory.error` line every pass) and
    never trips the exit or takes the other plans down. The first tick on a plan
    baselines `hb_seen` at the newest beat already on disk, so the runner's first beat
    after this pass is what the next tick looks for."""
    from . import needs
    st = _QUIET.setdefault(rel, {"ticks": 0, "missed": 0, "hb_seen": 0.0, "quiet": True})
    if st["ticks"] == 0:
        hb = needs.last_heartbeat(rel)
        st["hb_seen"] = float(hb["ts"]) if hb else 0.0
    st["ticks"] += 1
    if exc is not None:
        st["missed"] = 0
        st["quiet"] = False
    else:
        st["quiet"] = not (res and res.get("actions"))


# ------------------------------------------------------- code map freshness --
# The map only ever refreshed when dispatch sent a card, so landings and owner merges
# (which no card sends) left it stale between dispatches and relink/clash/risk ran on an old
# picture. After each tick, start the same background refresh dispatch uses when the plan has
# a local repo and its map is behind its base ref: the journal carries the outcome
# (graph.refreshed / graph.refresh_failed), one refresh per repo at a time, and the tick never
# blocks on it.
def _refresh_map(rel: str) -> bool:
    """Start the plan's repo code-map refresh in the background if the map is stale or missing.

    Reuses dispatch's helper, which owns the switch (auto-off under the pytest harness), the
    due-check (``overlays.graph_rev`` behind the plan's base ref), the "local repo only" check
    and the one-refresh-per-repo guard. Never raises and never blocks the tick: any failure
    here is swallowed - a refresh must never get in the way of the loop."""
    try:
        plan = svc.load_plan(svc.VAULT, rel)
        repo = svc._repo(plan)
        if not repo:
            return False
        from . import dispatch
        return bool(dispatch.kickoff_map_refresh(rel, repo, plan))
    except Exception:  # noqa: BLE001
        return False


def tick(path: str) -> dict:
    """Move every finished build one step along, one tick per plan at a time.

    The plan's lock (flock, non-blocking) covers the runner, the API and the CLI alike: a second caller gets
    {"skipped": "another tick is running"}, journals one `factory.skipped` and does nothing else. The OS drops
    the lock if the holder dies, so a crashed tick can never wedge the plan.

    Before the pass, the quiet watchdog may end the process (`QUIET_EXIT_CODE`) - but only
    from a tick driven by the factory runner, when the plan's own heartbeat is stale and
    the recent passes were quiet (see `_quiet_watchdog`); API and one-shot callers never
    exit this way.
    """
    rel = svc._safe_rel(path)
    lock = _lock_file(rel)
    lock.parent.mkdir(parents=True, exist_ok=True)
    with lock.open("a") as fh:
        try:
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            journal.emit("factory.skipped", rel, "factory", reason=SKIPPED_BUSY)
            return {"skipped": SKIPPED_BUSY}
        try:
            _quiet_watchdog(rel)
            try:
                res = _tick(rel)
            except BaseException as exc:
                _note_tick(rel, exc, None)
                raise
            _note_tick(rel, None, res)
            _refresh_map(rel)          # background map refresh after the tick: never blocks or fails it
            return res
        finally:
            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)


def _owed_nodes(rel: str) -> set[str]:
    """Nodes whose merged task still owes its plan tick (see `service.retry_owed`); never sent or landed again."""
    try:
        return {str(o.get("node")) for o in localnotes.owed(rel)}
    except Exception:  # noqa: BLE001 - unreadable notes must not stop a tick
        return set()


def _with_owed(res: dict, owed: list[dict]) -> dict:
    """Put the owed-tick actions a tick took in front of its own (a tick with work to show is not quiet)."""
    if owed:
        res = {**res, "actions": list(owed) + list(res.get("actions") or [])}
    return res


def _tick(path: str) -> dict:
    """Move every finished build one step along. Idempotent; journals what it does."""
    from . import dispatch, policy, risk, shots, verify
    rel = svc._safe_rel(path)
    owed = svc.retry_owed(rel)      # merged work whose `status:: done` couldn't reach GitHub yet, tried again
    plan = svc.load_plan(svc.VAULT, rel)
    mode = mode_of(plan.meta)
    st = autopilot(rel)
    if st["paused"]:
        if st.get("pause") == "now":
            return _with_owed(_tick_stop_now(rel, plan, mode), owed)
        if flow_of(plan.meta) == "lane":
            # Stop sending still finishes finished work: a `done` card goes through the reconciler's
            # finishing step (_lane_done - the review answer recorded, the landing checks, the policy
            # decision, the merge). Nothing new is sent: the send step, the harvest and the housekeeping
            # on open cards all wait for the resume.
            out = _tick_lane(rel, plan, mode, finished_only=True, owed_retry=False)
            return _with_owed({"mode": mode, "paused": True, "actions": out["actions"]}, owed)
        return _with_owed({"mode": mode, "paused": True, "actions": []}, owed)
    if flow_of(plan.meta) == "lane":   # opt-in per plan; the old flow below is untouched
        out = _tick_lane(rel, plan, mode, owed_retry=False)
        # the dollar limit is housekeeping, not autonomy: a running card that has spent its role's limit is
        # stopped and held in every mode, the way the lane pass blocks for the owner in every mode
        out["actions"] = out["actions"] + _dollar_hold(rel, plan)
        if mode != "off":              # parking a card is an action; with autonomy off the owner is driving
            out["actions"] = out["actions"] + _stall_check(rel, plan)
        return _with_owed(out, owed)
    held = _dollar_hold(rel, plan)   # housekeeping, not autonomy: a card past its role's limit is held in every mode
    if mode == "off":
        return _with_owed({"mode": mode, "paused": False, "actions": held,
                           "note": "autonomy is off for this plan"}, owed)
    board = (plan.meta.get("board") or "").strip()
    reviewer = (plan.meta.get("reviewer") or _plan_default("roles.reviewer", "reviewer") or "reviewer").strip()
    actions: list[dict] = list(held)
    ix = Index(rel)
    owed_nodes = _owed_nodes(rel)
    leaves = [n for n in plan.nodes.values() if not n.children and n.id != plan.root
              and n.kind not in HUMAN_KINDS and n.status not in ("done", "dropped")
              and n.id not in owed_nodes
              and (n.f("card") or ix.unread_reviews(n.id))]
    kan = ov.kanban_lookup([n.f("card") for n in leaves if n.f("card")])
    _kanban_blind(rel, ix, kan, [n.f("card") for n in leaves if n.f("card")])
    view_nodes = None
    for n in leaves:
        card = n.f("card")
        k = kan.get(card) or {}
        if ix.pending_lead(card, n.id):  # the owner sent it back: nothing else moves until the lead has answered
            actions += _owner_lead(rel, plan, n, card, ix)
            continue
        if k.get("status") not in FINISHED_CARD:
            continue
        rep = ix.report(card)
        if rep is not None:   # a report journaled under older rules is read under today's (declared edits, generated:)
            from . import findings as fnd
            rep = fnd.restate(rep, fnd.globs_of(plan.meta.get("generated"), n.fl("generated")))
        if rep is None:  # 1. checks
            waited = 0.0   # seconds this check spent waiting for the repo's lock
            try:
                rep, lock = _landing_check(rel, n.id)
                waited = lock.wait_seconds
            except verify.CommandsChanged as e:
                # a refused check, not a red one: nothing ran, the work stays and the task waits for its
                # holder to look (`taking.seen`); the next tick runs the check again
                actions.append({"node": n.id, "did": "held", "card": card, "reason": str(e)})
                continue
            except (ValueError, KeyError) as e:
                rep = {"ok": False, "summary": f"could not verify: {e}", "criteria": [], "manual": [],
                       "scope": {"ok": True}, "tamper": {"ok": True}, "regression": {"ok": None}}
            journal.verify_result(rel, n.id, rep["ok"], criteria=rep.get("criteria") or [],
                                  scope_violations=(rep.get("scope") or {}).get("outside") or [],
                                  tamper=(rep.get("tamper") or {}).get("ok") is False,
                                  regression=(rep.get("regression") or {}).get("ok") is False,
                                  summary=rep.get("summary"), report=rep, card=card, actor="factory",
                                  shots=shots.png_paths(card_text(card), plan.meta.get("repo", "")),
                                  wait_seconds=waited)
            actions.append({"node": n.id, "did": "verified", "ok": rep["ok"], "summary": rep.get("summary")})
        why = verify.commands_refusal(plan, n.id, rel)
        if why:
            # a refused check: no red result, decision, rework or landing while the commands wait for their
            # holder to look; the next tick decides again on the same evidence after `taking.seen`
            actions.append({"node": n.id, "did": "held", "card": card, "reason": why})
            continue
        if rep.get("ok") is False and not (ix.review_card.get(card) or {}).get("diagnose"):
            # red: never spend a review on broken work, except one diagnose request for a repeated failure.
            # A verify newer than the stop (a recheck) is decided again: still red goes back to the builder or
            # stops again; green falls through to the review below.
            d0 = ix.decision.get(card)
            if d0 is None or float(d0.get("ts") or 0) < float((ix.verify.get(card) or {}).get("ts") or 0):
                actions += _red(rel, plan, n, card, rep, ix, mode, board, reviewer)
            continue
        re_ = ix.review_for(card, n.id)   # the journal's review for this build, else one made outside the tick
        if not re_:  # 2. independent review
            if not board:
                actions.append({"node": n.id, "did": "waiting", "why": "plan has no board: for review cards"})
                continue
            r = dispatch.dispatch_review(rel, n.id, board, assignee=reviewer, builder_card=card, dry_run=False,
                                         hold=False, verify=rep, by_tick=True)
            actions.append({"node": n.id, "did": "review requested", "card": (r.get("created") or {}).get("card"),
                            "errors": r.get("errors")})
            continue
        rc = re_["card"]
        v0 = ix.verdict.get(rc) or {}
        if rc not in ix.verdict or (not v0.get("probes") and not v0.get("evidence_checked")):
            # 3. read the verdict once the reviewer hands the card back (re-read once if the
            # recorded verdict shows no evidence: `result` is often just the verdict line)
            rk = ov.kanban_lookup([rc]).get(rc) or {}
            if rk.get("status") not in FINISHED_CARD:
                continue
            rtxt = card_text(rc)
            rv = with_session_probes(policy.parse_verdict(rtxt, card=rc), rc)
            journal.emit("review.verdict", rel, "reviewer", n.id, verdict=rv["verdict"], card=rc, builds_card=card,
                         lines=rv["lines"][:20], probes=rv["probes"], ran=rv["ran"], parsed=rv["parsed"],
                         evidence_checked=True,
                         fixes=rv["fixes"][:20], add_checks=rv["add_checks"],
                         shots=shots.png_paths(rtxt, plan.meta.get("repo", "")),
                         summary="\n".join(rv["lines"][:6])[:500])
            # lessons the reviewer kept (KEEP: lines): collected now, merged into repo notes is a later task
            for lesson in keep_lessons(rtxt):
                journal.emit("lesson.proposed", rel, "reviewer", n.id, lesson=lesson, card=rc)
            ix.verdict[rc] = {"verdict": rv["verdict"], "lines": rv["lines"], "probes": rv["probes"],
                               "fixes": rv["fixes"], "add_checks": rv["add_checks"],
                               "shots": shots.png_paths(rtxt, plan.meta.get("repo", "")),
                               "ts": time.time(), "evidence_checked": True}
            actions.append({"node": n.id, "did": "review read", "verdict": rv["verdict"]})
            if rv["verdict"] == "unknown":
                # no VERDICT: line: offer one retry (a fresh review card); if the retry is unreadable too,
                # the decision below stops it for the owner - never a silent wait
                retried = _retry_review(rel, n, card, rc, ix, rep)
                if retried.get("card"):
                    actions.append({"node": n.id, "did": "review re-sent", "card": retried["card"], "old_card": rc})
                    continue
                actions.append({"node": n.id, "did": "review unreadable",
                                "errors": retried.get("errors") or ["no more review retries"]})
        dec = ix.decision.get(rc)
        # decide again when newer evidence exists: a newer verdict, or a newer verify (a recheck after a rule fix
        # or a hand fix). Before only a newer verdict counted, so a held card could never come off by
        # itself and most accepts were someone rerunning checks by hand.
        if dec and float(dec.get("ts") or 0) >= max(float(ix.verdict[rc].get("ts") or 0),
                                                     float((ix.verify.get(card) or {}).get("ts") or 0)):
            continue
        if dec and dec.get("action") == "escalate":
            continue   # already handed to a stronger step: its own review card answers next
        try:
            fresh = svc.load_plan(svc.VAULT, rel)  # a pull may have changed a command since this tick read it
        except Exception:  # noqa: BLE001 - an unreadable plan is judged on the copy this tick loaded
            fresh = plan
        why = verify.commands_refusal(fresh, n.id, rel)
        if why:
            # refused before the decision is journaled: the next tick decides again after `taking.seen`
            actions.append({"node": n.id, "did": "held", "card": card, "reason": why})
            continue
        v = ix.verdict[rc]
        review = {"verdict": v.get("verdict"), "lines": v.get("lines") or [], "probes": v.get("probes"), "card": rc,
                  "fixes": v.get("fixes") or [], "add_checks": v.get("add_checks") or [],
                  "diagnose": bool(re_.get("diagnose")),
                  "retried": re_.get("escalation") == "review_retry",
                  "heavy": re_.get("escalation") == "heavy_review"}
        if view_nodes is None:
            view_nodes = {x["id"]: x for x in svc.view(rel, overlays=False)["nodes"]}
        node = dict(view_nodes.get(n.id) or {"id": n.id})
        node["plan"] = rel
        try:
            node["risk"] = risk.score(rel, n.id)
        except Exception:  # noqa: BLE001 - no risk means the policy caps the tier, never lands blind
            node["risk"] = None
        d = policy.decide(node, rep, review, plan.meta, record=False)
        if re_.get("reviews_card") and re_.get("reviews_card") != card and d["action"] in ("land", "digest"):
            # a review card that names a different build than the plan's card was read (that is how a hand-made
            # review gets its fixes sent), but it is not a licence to land this card: the owner decides.
            d = {**d, "action": "you", "would": d["action"],
                 "reasons": list(d["reasons"]) + ["the review names a different build than this task's own ticket"]}
        if mode == "auto" and d.get("escalate") and d["action"] == "you":
            # every reason for this hold is one a stronger machine step can clear: ask it before the owner
            esc = _escalate_review(rel, n, card, rc, rep, d["escalate"], plan.meta)
            if esc.get("card"):
                journal.decision_made(rel, n.id, tier=d["tier"], action="escalate", mode=d["mode"], would=d["would"],
                                      reasons=d["reasons"], card=card, review_card=rc, escalate=d["escalate"],
                                      escalated_to=esc["card"], risk=(node["risk"] or {}).get("score"),
                                      verdict=review["verdict"], actor="factory")
                actions.append({"node": n.id, "did": "escalated", "step": d["escalate"], "card": esc["card"]})
                continue
            d = {**d, "reasons": list(d["reasons"]) + [f"could not ask the {d['escalate'].replace('_', ' ')}: "
                                                         + "; ".join(esc.get("errors") or ["unknown error"])[:160]]}
        journal.decision_made(rel, n.id, tier=d["tier"], action=d["action"], mode=d["mode"], would=d["would"],
                              reasons=d["reasons"], card=card, review_card=rc, risk=(node["risk"] or {}).get("score"),
                              verdict=review["verdict"], actor="factory", **_finding_fields(d))
        actions.append({"node": n.id, "did": "decided", "tier": d["tier"], "action": d["action"], "would": d["would"]})
        if d["action"] in ("land", "digest"):  # 4. auto mode only (decide returns "you" otherwise)
            done = [_land(rel, n.id, card, d, rep, review)]
        elif d["action"] == "rework":
            done = _lead_rework(rel, n.id, review)
        else:
            done = []
        if any(isinstance(a, dict) and a.get("did") == "held" for a in done):
            # the commands changed after this tick read them: the decision did not happen, so it is not
            # consumed; the next tick decides again and lands or reworks after `taking.seen`
            journal.emit("factory.held", rel, "factory", n.id, card=card, review_card=rc,
                         reason=next(str(a.get("reason") or "") for a in done
                                     if isinstance(a, dict) and a.get("did") == "held"))
        actions += done
    if mode == "auto":
        _tell_stopped(rel, plan, actions)
    if mode == "auto" and not actions:
        actions += _send_next(rel, plan, kan)
    actions += _stall_check(rel, plan)   # a running builder that changed nothing is parked (mode is shadow/auto here)
    return _with_owed({"mode": mode, "paused": False, "actions": actions}, owed)


FIX_OUTPUT_LINES = 40


def failure_output(rep: dict, limit: int = FIX_OUTPUT_LINES) -> list[str]:
    """The most useful `limit` lines of a red report: each failing check's name and exit, then the end of its
    output (where the error usually is), with the budget shared between the failing checks."""
    bad = [c for c in rep.get("criteria") or [] if c.get("ok") is False]
    rg = rep.get("regression") or {}
    out: list[str] = []
    per = max(3, (limit - 2 * len(bad)) // max(len(bad), 1))
    for c in bad:
        head = str(c.get("source_line") or c.get("cmd") or c.get("kind"))[:160]
        out.append(f"FAILED: {head}" + (f" (exit {c['exit']})" if c.get("exit") is not None else ""))
        tail = [ln.rstrip()[:200] for ln in str(c.get("out_tail") or "").splitlines() if ln.strip()]
        out += ["    " + ln for ln in tail[-per:]]
    if rg.get("ok") is False:
        b, nw = rg.get("baseline") or {}, rg.get("now") or {}
        out.append(f"FAILED: the test suite (`{rg.get('cmd')}`) is worse than before: baseline {b.get('passed')} pass / "
                   f"{b.get('failed')} fail, now {nw.get('passed')} pass / {nw.get('failed')} fail")
    if not out:
        out.append("FAILED: " + str(rep.get("summary") or "checks failed"))
    return out[:limit]


def _finding_fields(d: dict, extra: str = "") -> dict:
    """What a journaled hold says about its findings: their codes and whether a rerun alone could clear it
    (`recheck`). A stop with an extra reason of its own (retries used up) is not offered a recheck."""
    out: dict = {}
    if d.get("findings"):
        out["findings"] = [{"code": f["code"], "clearable_by": f["clearable_by"]} for f in d["findings"]]
    if d.get("recheck") and not extra:
        out["recheck"] = True
    return out


def _stop_red(rel: str, n, card: str, rep: dict, plan, extra: str = "") -> list[dict]:
    from . import policy
    d = policy.decide({"id": n.id, "plan": rel, "kind": n.kind, "code": n.fl("code"), "accept": n.fl("accept")},
                      rep, None, plan.meta, record=False)
    reasons = d["reasons"] + ([extra] if extra else [])
    journal.decision_made(rel, n.id, tier=d["tier"], action=d["action"], mode=d["mode"], would=d["would"],
                          reasons=reasons, card=card, actor="factory", **_finding_fields(d, extra))
    return [{"node": n.id, "did": "stopped", "reasons": reasons[:2] if not extra else [extra] + reasons[:1]}]


def _red(rel: str, plan, n, card: str, rep: dict, ix: Index, mode: str, board: str, reviewer: str) -> list[dict]:
    """A red build. Failed checks only (auto mode): back to the builder with the failing output, up to `retries:`
    times; the same failing checks twice in a row go to the reviewer once to diagnose. Tamper, scope, regression
    and anything outside auto mode stop here as before."""
    from . import dispatch, policy
    if mode != "auto" or not policy.checks_only_red(rep):
        return _stop_red(rel, n, card, rep, plan)
    retries = policy.meta_int(plan.meta, "retries", 3)
    streak = ix.streak(card)
    before = ix.report(ix.checks_from[card]) if card in ix.checks_from else None
    now = policy.failing_set(rep)
    if retries <= 0:
        return _stop_red(rel, n, card, rep, plan)
    if before and policy.failing_set(before) == now:
        if not board:
            return _stop_red(rel, n, card, rep, plan, "the same checks failed twice and the plan has no board for a diagnose review")
        r = dispatch.dispatch_review(rel, n.id, board, assignee=reviewer, builder_card=card, dry_run=False, hold=False,
                                     verify=rep, by_tick=True, diagnose=["Latest attempt:"] + failure_output(rep)
                                     + ["", "Attempt before it (the same checks failed):"] + failure_output(before))
        return [{"node": n.id, "did": "diagnose requested", "card": (r.get("created") or {}).get("card"),
                 "errors": r.get("errors"), "failing": list(now)}]
    if streak >= retries:
        return _stop_red(rel, n, card, rep, plan, f"checks still fail after {streak} automatic tries")
    out = _rework(rel, n.id, failure_output(rep), reason_by="checks")
    return [{**out, "failing": list(now)}]


def add_checks(rel: str, nid: str, specs: list[str], card: str = "") -> dict | None:
    """Append the lead's `run: <cmd>` / `screen: <check>` lines to the node's accept:: lines. A dry run first, so a
    bad edit never touches the plan; lines already there are skipped. None when nothing was added."""
    plan = svc.load_plan(svc.VAULT, rel)
    have = plan.nodes[nid].fl("accept")
    new = [x for x in specs if x not in have]
    if not new:
        return None
    ops = [{"op": "set", "node": nid, "field": "accept", "value": have + new}]
    try:
        svc.apply(rel, ops, dry_run=True, actor="factory")
        svc.apply(rel, ops, actor="factory")
    except Exception as e:  # noqa: BLE001  a bad edit must not stop the fixes from going out
        return {"node": nid, "did": "checks not added", "errors": [str(e)[:200]]}
    journal.emit("factory.checks_added", rel, "factory", nid, card=card, checks=new)
    return {"node": nid, "did": "checks added", "checks": new}


def _lead_rework(rel: str, nid: str, review: dict) -> list[dict]:
    """The lead said `changes`: its ADD-CHECK lines become accept:: lines, its numbered fixes go to a builder
    (or, when it wrote none, its plain lines)."""
    from . import verify
    why = verify.commands_refusal(svc.load_plan(svc.VAULT, rel), nid, rel)
    if why:                        # refused before the accept:: edit and the brief probe: the fix waits for a look
        return [{"node": nid, "did": "held", "card": review.get("card") or "", "reason": why}]
    out: list[dict] = []
    added = add_checks(rel, nid, review.get("add_checks") or [], card=review.get("card") or "")
    if added:
        out.append(added)
    out.append(_rework(rel, nid, review.get("fixes") or review["lines"], reason_by="reviewer"))
    return out


PARALLEL_MAX = 8   # fallback; the live cap is Settings > Limits > Most tasks at once (limits.parallel_max)


def _plan_default(key: str, fallback):
    try:
        from . import settings
        return settings.get(key)
    except Exception:  # noqa: BLE001
        return fallback


def _parallel_max() -> int:
    try:
        from . import settings
        return int(settings.get("limits.parallel_max"))
    except Exception:  # noqa: BLE001
        return PARALLEL_MAX


def parallel_cap(meta: dict) -> int:
    """The plan's `parallel:` (cards of this plan that may be open at once), 1 when unset or unreadable."""
    try:
        return max(1, min(_parallel_max(), int(str(meta.get("parallel") or _plan_default("plans.parallel", 1)).strip())))
    except ValueError:
        return 1


# ---------------------------------------------------------------- the role gate --
# A role row (Settings > Roles, plangraph/roles.py) says how many of its tasks may run at once
# (`parallel`) and how big a task it takes (`max_size`). Both are read at send time, for a ready task
# that names the role with a `role::` line:
#
#   cap    a ready task is skipped this tick when its role already has `parallel` cards in flight. It
#          is only waiting its turn -- a later tick sends it once one of those cards finishes -- so
#          nothing is raised for the owner and no reason is journaled.
#   size   a task above its role's max size is never sent: it is held with the reason the owner reads,
#          `size M above role designer max S` -- what the plan check's role-too-big warning says before
#          the send, in the same words the send would have used.
#
# The plan's own caps still apply on top: `parallel_cap` for the cards of this plan that may be open at
# once, and `analysis.send_refusals` for the plan's `max_size::`. The gate adds a cap; it replaces
# neither. A task that names no role keeps exactly the sending it had before roles existed (the rule
# the plan check's role warnings follow too); `role:: builder` is how a plan puts builder work under
# the builder row's own cap.
#
# The role of a ready task is read live (`roles.role_for`), so a role edited in Settings > Roles takes
# effect on the next tick. The role of a card already out is the snapshot its send froze (`card_role`):
# counting a running card must never move work that is already in flight.


def role_load(rel: str, plan, kan: dict | None = None) -> dict[str, int]:
    """How many cards each role already has in flight in this plan, by role name.

    A card counts from the send that made it until it is handed back or stopped -- the rule `_send_beside`
    counts a card against the plan's `parallel:` with -- because a card still waiting for its worker has
    already taken its role's slot. Its role is the one its send froze (`card_role`), never the live rows.
    """
    out: dict[str, int] = {}
    for n in plan.nodes.values():
        card = n.f("card")
        if not card or n.status in ("done", "dropped"):
            continue
        if ((kan or {}).get(card) or {}).get("status") in FINISHED_CARD + ("blocked",):
            continue
        name = card_role(rel, card).name
        out[name] = out.get(name, 0) + 1
    return out


def _named_role(plan, nid: str):
    """The role row a ready task names, read live (roles.role_for), or None when it names no role.

    None means "no gate": a task with no `role::` line, and a task naming a role nobody has (the plan
    check reports it as unknown-role and the builder builds it), keep exactly the sending they had
    before roles existed. An unreadable settings store is None too: a broken row must not take a tick
    down, the rule the plan check's role warnings follow.
    """
    from .roles import role_for
    node = plan.nodes.get(nid)
    if node is None or not str(node.f("role") or "").strip():
        return None
    try:
        role, warning = role_for(plan.meta, node)
    except ValueError:
        return None
    return None if warning else role


def _size_above_role(plan, nid: str, role) -> str | None:
    """`size M above role designer max S` when this task is bigger than its role takes, else None."""
    from .analysis import SIZE_ORDER
    node = plan.nodes.get(nid)
    size = (node.size if node is not None else "").strip()
    cap = str(getattr(role, "max_size", "") or "").strip()
    if size in SIZE_ORDER and cap in SIZE_ORDER and SIZE_ORDER.index(size) > SIZE_ORDER.index(cap):
        return f"size {size} above role {role.name} max {cap}"
    return None


def _role_parallel(role) -> int:
    """A role's `parallel`, read defensively: a row without one is one task at a time."""
    try:
        n = int(getattr(role, "parallel", 1))
    except (TypeError, ValueError):
        return 1
    return max(1, n)


def _role_gate(rel: str, plan, todo: list[str], kan: dict | None = None) -> tuple[list[str], dict[str, str]]:
    """This tick's ready tasks after the role gate: (to send, node -> reason for the tasks held).

    A task above its role's max size is held and never sent (`size M above role designer max S`); a task
    whose role already has `parallel` cards in flight is dropped without a reason, so a later tick sends
    it. The load is counted once and grows as tasks are taken, so one tick never sends more than
    `parallel` of one role.
    """
    load = role_load(rel, plan, kan)
    send: list[str] = []
    held: dict[str, str] = {}
    for nid in todo:
        role = _named_role(plan, nid)
        if role is None:
            send.append(nid)                  # names no role: the plan's own caps judge it
            continue
        why = _size_above_role(plan, nid, role)
        if why:
            held[nid] = why
            continue
        if load.get(role.name, 0) >= _role_parallel(role):
            continue                          # its role is full: it waits its turn, nothing is raised
        load[role.name] = load.get(role.name, 0) + 1
        send.append(nid)
    return send, held


def _send_beside(rel: str, plan, open_nodes: list, board: str, assignee: str, kan: dict | None = None) -> list[dict]:
    """Send one more card next to the open ones when `parallel:` allows it and a ready leaf shares no file.

    Only cards a worker still holds count against `parallel:`. A card the worker has handed back (done/review)
    and that waits on the owner's look takes no builder; counting it let two owner-held docs stop all
    building for six hours. Its files stay busy, so nothing clashes with it.

    The role gate (a role's own cap and its max size, `_role_gate`) is applied inside the ready check
    below, on top of the plan's `parallel:` cap: the plan and the live card states go with the call, so a
    ready leaf whose role is full is passed over for the next ready leaf instead of idling the tick."""
    from . import dispatch
    from .analysis import owner_held
    kan = kan or {}
    # a card its builder blocked (stopped and asked for help) has no worker on it either: it waits on a person
    working = [n for n in open_nodes
               if (kan.get(n.f("card")) or {}).get("status") not in FINISHED_CARD + ("blocked",)]
    if len(working) >= parallel_cap(plan.meta):
        return []
    # a card nobody is building (blocked, handed back) does not hold its `generated:` files: they are rebuilt on
    # landing. A blocked card naming src/payload-types.ts kept every schema card waiting 5 h. Cards
    # still being built keep them, so two live builds never regenerate the same file at once.
    from . import findings as fnd
    gen = fnd.globs_of(plan.meta.get("generated"))

    def held(n) -> set:
        files = set(n.fl("code"))
        if n in working:
            return files
        g = gen + fnd.globs_of(n.fl("generated"))
        return {f for f in files if not fnd.match_generated(f, g)}
    busy = set().union(*(held(n) for n in open_nodes))
    exclude = {n.id for n in plan.nodes.values()
               if owner_held(n.f("owner")) or n.f("card") or (busy & set(n.fl("code")))}
    # the role gate goes into the ready check: a leaf whose role is full is passed over, and the next
    # ready leaf (another role's work) is taken instead of idling the tick
    todo = _first_ready_builder_leaf(rel, board, assignee, exclude, plan=plan, kan=kan)
    if not todo:
        return []
    r = dispatch.dispatch(rel, board, assignee, nodes=todo, dry_run=False, hold=False, auto=True)
    journal.emit("factory.sent", rel, "factory", None, nodes=[c["node"] for c in r.get("created") or []],
                 errors=r.get("errors") or [], beside=[n.id for n in open_nodes])
    return [{"node": c["node"], "did": "sent", "card": c["card"]} for c in r.get("created") or []] + \
           [{"node": e.get("node"), "did": "send failed", "errors": [e.get("error")]} for e in r.get("errors") or []]


def _waiting_reason(dec: dict | None, title: str) -> str:
    """Why a reviewer-approved card waits for the owner, or '' when it does not: its newest decision is a
    T2 hold `policy.decide` gave to the owner (`action` you -- a middle risk score, an accept line only a
    person can check, an existing test the build changed), so the factory will not land it until they
    accept. Named by the task's title, with the reasons the decision recorded."""
    if not isinstance(dec, dict) or dec.get("tier") != "T2" or dec.get("action") != "you":
        return ""
    if dec.get("verdict") != "approve":
        return ""       # a red verify (or a rework) also decides `you` in shadow: neither is an approval
    why = "; ".join(str(r).strip() for r in dec.get("reasons") or [] if str(r).strip())[:240]
    return f"“{title}” is approved, waiting for you" + (f": {why}" if why else "")


def _owner_waits(rel: str) -> list[dict]:
    """Every open task waiting on the owner right now, in plan order: {node, title, why, blocked_by}.

    Two kinds wait. A card the factory raised for the owner (`factory.raised`: a landing that failed after
    approval, a card that stopped, a review that was not the plan's) carries the reason it was raised with.
    A card a reviewer approved whose newest decision is a T2 hold (`_waiting_reason`) waits for the owner's
    Accept before it can land: the factory will not land it, and nothing of this plan moves behind it. Both
    are why nothing is being sent, and the idle reason has to say so. Best effort: an unreadable journal or
    view is no waits."""
    raised: dict[str, str] = {}
    for e in journal.read_entries(rel, ["factory.raised"]):
        card, why = e.get("card"), str(e.get("reason") or "")
        if card and why:
            raised[card] = why                  # the latest raise for a card wins (journal order)
    dec: dict[str, dict] = {}
    for e in journal.read_entries(rel, ["decision.made"]):
        if e.get("card"):
            dec[e["card"]] = e                  # the newest decision for a card wins (journal order)
    if not raised and not dec:
        return []
    try:
        nodes = svc.view(rel, overlays=False)["nodes"]
    except Exception:  # noqa: BLE001 - an idle report must never fail a tick
        return []
    out: list[dict] = []
    for x in nodes:
        card, nid = x.get("card"), x.get("id")
        if not card or not nid or x.get("eff") in ("done", "dropped"):
            continue
        title = str(x.get("title") or "")
        why = raised.get(card) or _waiting_reason(dec.get(card), title)
        if why:
            out.append({"node": nid, "title": title, "why": why,
                        "blocked_by": [str(p) for p in x.get("waiting_on") or []]})
    return out


def _held_for_owner(rel: str) -> dict[str, str]:
    """node -> why, for every open task waiting on the owner (`_owner_waits`). The idle report names the task
    and the reason it waits, instead of the dry run's generic `already has card <id>`, so a factory with
    nothing to send says which task is held and why. Best effort, like `_owner_waits`."""
    return {w["node"]: w["why"] for w in _owner_waits(rel)}


def _idle_skip_reasons(cards: list[dict], owned: set | None = None, held: dict | None = None) -> list[dict]:
    """What a dry run says about each card it would not send, in plan order: {node, why, blocked_by}.
    `why` is the card's own skip reason; a card the dry run refused (too big for one builder, nothing a
    machine can check) carries its refusal messages instead; `blocked_by` names the open cards upstream.
    `owned` explains an owner-held card the dry run left without a reason (owner:: you / me leaves are
    the owner's to do and are never sent from here). `held` is `_held_for_owner`: a card the factory raised
    for the owner carries the reason it is held for, whatever the dry run's own verdict was."""
    out: list[dict] = []
    for c in cards or []:
        why = c.get("skip")
        if not why and c.get("node") in (owned or ()):
            why = "is owner-held: the owner does this one, not a worker"
        if not why:
            msgs = [str(p.get("msg")) for p in c.get("accept_problems") or [] if p.get("msg")]
            if msgs:
                why = "; ".join(dict.fromkeys(msgs))
        held_why = (held or {}).get(c.get("node"))
        if held_why:
            why = held_why                      # raised for the owner: name the task and the reason it waits
        if why:
            out.append({"node": c.get("node"), "why": why, "blocked_by": [str(p) for p in c.get("parents") or []]})
    return out


def _idle_reason_text(first: dict) -> str:
    """The status line's sentence for one idle reason: which node and why, times when it repeated."""
    text = f"{first['node']}: {first['why']}" if first.get("node") else first["why"]
    return text + (f" (x{first['count']})" if first.get("count", 1) > 1 else "")


def idle_text(idle: dict | None) -> str:
    """The status line's sentence for an `autopilot()["idle"]` value ('' when there is none), so the CLI
    surfaces that read the status dict render the idle reason the same way `factory status` does."""
    return _idle_reason_text(idle) if idle else ""


def _first_ready_builder_leaf(rel: str, board: str, assignee: str, exclude: set,
                              why: list[dict] | None = None, plan=None, kan: dict | None = None) -> list[str]:
    """The first ready leaf, in plan order, that the dispatch preview would actually send ([] if none).
    When `why` is a list, the dry run's skip reasons for every leaf it looked at and rejected are
    appended to it, so an idle report can say what stopped each one.

    With `plan` (both factory callers pass it) the ready check also applies the role gate (the role's own
    cap and its max size, see `_role_gate`): a leaf above its role's max size is held -- its reason goes
    into `why`, and `_send_next` holds the task for the owner -- and a leaf whose role already has
    `parallel` cards in flight is skipped with no reason, so the search moves on and a full role never
    stops another role's work. Only a leaf the preview would really send is gated: a leaf refused by the
    plan's own limits keeps that refusal, not a role's. Without `plan` (a caller that only wants the
    preview) no leaf is gated, as before roles.
    """
    from . import dispatch
    ready = [x["id"] for x in svc.view(rel, overlays=False)["nodes"]
             if x.get("ready") and not x.get("children") and x.get("eff") not in ("done", "dropped", "active", "review")
             and not x.get("card") and x["id"] not in exclude]
    held = _held_for_owner(rel) if why is not None else {}
    load = role_load(rel, plan, kan) if plan is not None else {}
    for nid in ready:
        try:
            p = dispatch.dispatch(rel, board, assignee, nodes=[nid], dry_run=True, auto=True)
        except (KeyError, ValueError):
            continue
        ok = [c["node"] for c in p.get("cards") or [] if not c.get("skip") and not c.get("refused") and c["node"] not in exclude]
        if why is not None:
            why.extend(_idle_skip_reasons(p.get("cards") or [], held=held))
        if not ok or p.get("errors"):
            continue
        if plan is not None:
            role = _named_role(plan, nid)
            if role is not None:
                size_why = _size_above_role(plan, nid, role)
                if size_why:                    # above its role's max size: held, never sent
                    if why is not None:
                        why.append({"node": nid, "why": size_why})
                    continue
                if load.get(role.name, 0) >= _role_parallel(role):
                    continue                    # its role is full: skipped, nothing raised for the owner
        return ok[:1]
    return []


def _idle_reasons(rel: str, prev: dict, owned: set, too_big: set, extra: list[dict] | None = None,
                  role_held: dict | None = None) -> list[dict]:
    """Why the factory sent nothing: the dry run's own skip verdicts -- one {node, why, blocked_by} per node it
    could not take (the reason dispatch gave, or why the factory held it back), plus what each waits on.
    `extra` carries {node, why} the ready-leaf search's own dry runs recorded (later-wave leaves the wave-1
    preview never listed); identical {node, why} repeats -- the same node both views examined -- collapse
    into the first. A task whose card the factory raised for the owner is named with the reason it is held
    for (`_held_for_owner`), whether or not the dry run listed it: a card waiting on the owner is why
    nothing is moving, and the reason nothing is being sent has to say so. `role_held` carries the tasks the
    role gate held back (node -> `size M above role designer max S`): a held task the dry run listed with no
    reason of its own still gets the role's, so the owner reads why it is not going out."""
    nodes = svc.view(rel, overlays=False)["nodes"]
    waiting = {x["id"]: x.get("waiting_on") or [] for x in nodes}
    held = _held_for_owner(rel)
    out: list[dict] = []
    seen: set[tuple] = set()

    def add(nid: str | None, why: str) -> None:
        if why and (nid, why) not in seen:
            seen.add((nid, why))
            out.append({"node": nid, "why": why, "blocked_by": waiting.get(nid or "", [])})

    for c in prev.get("cards") or []:
        nid = c["node"]
        why = c.get("skip") or ""
        if not why and nid in owned:
            why = f"is owner:: held: the owner does this one, not a worker"
        elif not why and nid in too_big:
            why = "was refused: too big for one builder, the owner is asked to split it"
        add(nid, held.get(nid) or (role_held or {}).get(nid) or why)
    for r in extra or []:
        nid, why = r.get("node"), r.get("why") or ""
        add(nid, held.get(nid) or (role_held or {}).get(nid) or why)
    for nid, why in (role_held or {}).items():     # a task held by its role, in plan order
        add(nid, held.get(nid) or why)
    for nid, why in held.items():          # a held card the dry run never listed, in plan order
        add(nid, why)
    return out


def _emit_idle(rel: str, prev: dict, owned: set, too_big: set, leaf_why: list[dict] | None = None,
               role_held: dict | None = None) -> None:
    """Journal why the factory sent nothing. The journal stays append-only: a `factory.idle` entry is
    appended only when the reasons differ from the last idle emission, and identical repeats collapse
    into it by raising `count` in the factory's own idle state (autopilot.json beside the journal,
    written under the tick's flock) -- a plan idling for hours journals one entry, not thousands (Comet
    Drift logged 8,574 identical repeats in 16 hours), and no concurrent journal append can be lost to
    the collapse (the old read-modify-write rewrite silently deleted them: 61 of 67 in a probe).
    `last_ts` keeps the newest occurrence in that state; `ts` stays the first. With no factory state yet
    the count seeds from the plan's last idle entry, so repeats keep collapsing across an upgrade; a plan
    whose idle state was cleared (work went out, `_clear_idle`) is not legacy -- it starts a fresh entry.
    `leaf_why` carries what the ready-leaf search's dry runs recorded (later-wave leaves the wave-1
    preview never listed); identical {node, why} across the two views collapse into the first. `role_held`
    carries the tasks the role gate held back (node -> `size M above role designer max S`), so a task too big
    for its role is named with the reason its owner has to act on. Every appended entry carries `reason`,
    the first reason for the status line, and `autopilot()["idle"]`
    reports it with the repeat count. Best effort, like every journal write."""
    reasons = _idle_reasons(rel, prev, owned, too_big, leaf_why, role_held)
    try:
        st = _read_state()
        cur = st.get(rel, {}).get("idle")
        cleared = isinstance(cur, dict) and "cleared" in cur and not cur.get("reasons")
        if not (isinstance(cur, dict) and isinstance(cur.get("reasons"), list)):
            cur = None
        if cur is None and not cleared:
            # a cleared plan is not legacy: it sent since the last idle, so it starts a fresh entry
            # instead of reviving the stale journal one (see `_clear_idle`).
            entries = journal.read_entries(rel, ["factory.idle"])
            if entries and (entries[-1].get("reasons") or []) == reasons:
                ts = float(entries[-1].get("ts") or time.time())
                cur = {"reasons": reasons, "count": _idle_count(entries[-1].get("count")), "ts": ts, "last_ts": ts}
        now = time.time()
        st.setdefault(rel, {})
        if cur is not None and cur.get("reasons") == reasons:
            cur["count"] = _idle_count(cur.get("count")) + 1     # collapse: state only, the journal is untouched
            cur["last_ts"] = now
            st[rel]["idle"] = cur
            _write_state(st)
            return
        first = (_idle_reason_text(reasons[0]) if reasons
                 else "nothing a builder can take: wave 1 is owner, decision or review work")
        journal.append(journal.envelope("factory.idle", rel, "factory", count=1, reason=first, reasons=reasons))
        st[rel]["idle"] = {"reasons": reasons, "count": 1, "ts": now, "last_ts": now}
        _write_state(st)
    except Exception:  # noqa: BLE001 - the journal must never fail a tick
        pass


def _send_next(rel: str, plan, kan: dict) -> list[dict]:
    """auto mode: when nothing of this plan is with a worker or a reviewer, send the next round.
    The owner opted the plan into auto; a round is what they'd otherwise click Send for."""
    from . import dispatch
    from .analysis import owner_held
    if plan.meta.get("autosend", "true").strip().lower() in ("false", "no", "0"):
        return []
    board = (plan.meta.get("board") or "").strip()
    assignee = (plan.meta.get("assignee") or "").strip()
    if not (board and assignee):
        return []
    owed = _owed_nodes(rel)
    open_nodes = [n for n in plan.nodes.values()
                  if n.f("card") and n.status not in ("done", "dropped") and n.id not in owed]
    if open_nodes:
        # something is in flight or waiting on the owner. `parallel: N` lets up to N cards run at once, each
        # owning files no open card owns (so two landings never touch the same file); default 1, as before.
        _clear_idle(rel)   # work in flight: the last idle reason no longer describes the plan
        return _send_beside(rel, plan, open_nodes, board, assignee, kan)
    prev = dispatch.dispatch(rel, board, assignee, dry_run=True, auto=True)
    # owner:: you / me leaves are the owner's to do (plan_cards skips them); never send them from here
    owned = {n.id for n in plan.nodes.values() if owner_held(n.f("owner"))}
    # a leaf too big for one builder is left out (the owner is asked to split it, see needs.py); it does not stop the rest
    too_big = {c["node"] for c in prev.get("cards") or [] if c.get("refused")}
    todo = [c["node"] for c in prev.get("cards") or [] if not c.get("skip") and c["node"] not in owned | too_big]
    if [e for e in prev.get("errors") or [] if e.get("node") not in too_big]:
        return []
    # the role gate: a task above its role's max size is held for the owner, and a role never sends more
    # than its own `parallel` at once (the plan's `parallel:` cap still applies on top, in _send_beside)
    role_held: dict[str, str] = {}
    if todo:
        todo, role_held = _role_gate(rel, plan, todo, kan)
    if not todo:
        # wave 1 can be all owner-held, decision or review work while ready builder work waits behind the
        # parallel limit or in later waves: send the first ready leaf a builder can take, one at a time,
        # instead of sitting idle.
        leaf_why: list[dict] = []
        todo = _first_ready_builder_leaf(rel, board, assignee, owned | too_big | set(role_held), leaf_why,
                                         plan=plan, kan=kan)
        if not todo:
            _emit_idle(rel, prev, owned, too_big, leaf_why, role_held)
            return []
    r = dispatch.dispatch(rel, board, assignee, nodes=todo, dry_run=False, hold=False, auto=True)
    journal.emit("factory.sent", rel, "factory", None, nodes=[c["node"] for c in r.get("created") or []],
                 errors=r.get("errors") or [])
    if r.get("created"):
        _clear_idle(rel)   # work went out: the last idle reason no longer describes the plan
    return [{"node": c["node"], "did": "sent", "card": c["card"]} for c in r.get("created") or []] + \
           [{"node": e.get("node"), "did": "send failed", "errors": [e.get("error")]} for e in r.get("errors") or []]


def _refresh_after_landing(rel: str) -> None:
    """Re-map the plan's code right after a landing, so the next card's risk score doesn't see a stale graph
    (a stale graph floors any hub-owning card at T2 and sends correct work to the owner; seen in practice).
    Best effort: the outcome is journaled the way every other map refresh is (graph.refreshed with seconds and
    node count, or graph.refresh_failed with the error, a missing graphify too), and the stale floor stays the
    safety net. The map this rebuilds is fresh by the time the tick's own background check looks, so that check
    starts nothing and this is the one entry for the refresh."""
    try:
        r = svc.refresh_code_graph(rel)
    except Exception as e:  # noqa: BLE001
        r = {"ok": False, "error": f"{type(e).__name__}: {e}"}
    try:
        from . import dispatch
        plan = svc.load_plan(svc.VAULT, rel)
        repo = svc._repo(plan)
        if not repo:
            return          # nothing was refreshed, so nothing to say
        dispatch.journal_map_refresh(rel, repo, r, ref=ov.plan_base_ref(plan.meta),
                                     host=ov.repo_host(plan.meta), once=False)
    except Exception:  # noqa: BLE001  the journal must never fail a landing
        pass


# ------------------------------------------------- landing over the runner's own dirt --
# The landing check rebuilds `generated:` output (e.g. plangraph's web_dist) before a card lands, so that output
# is often dirty in the checkout the branch is merged into: the repo itself when it has the base branch out, or
# the worktree that does. Git refuses such a merge ("uncommitted changes", "would be overwritten by merge") and
# the landing stopped on the runner's own dirt. It is rebuilt output, not anyone's work: commit it where it sits
# and land once more. A dirty file that is not a generated path is somebody's work and is never touched.
_DIRT_REFUSALS = ("uncommitted changes", "would be overwritten by merge")


def _dirt_blocked(err: str) -> bool:
    """True when a landing error is the checkout refusing because it has uncommitted changes of its own."""
    e = (err or "").lower()
    return any(w in e for w in _DIRT_REFUSALS)


def _commit_own_dirt(rel: str, nid: str, card: str) -> str | None:
    """Commit the runner's own dirty generated output in the checkout this landing merges into, so the merge can
    run. Only the plan's `generated:` paths (and the repo's `.plangraph/generated` list) are committed, and only
    the ones git reports dirty there. Returns the short sha of that commit, or None when there is nothing
    generated to clean, the checkout cannot be found, or the commit fails — the caller keeps the original landing
    error when this returns None."""
    from . import analysis, findings as fnd
    plan = svc.load_plan(svc.VAULT, rel)
    repo = svc._repo(plan)
    if not repo:
        return None
    where = svc._worktree_path_of_branch(repo, svc._plan_base(plan) or "") or repo
    gen = analysis.generated_paths(plan, repo)
    if not gen or not os.path.isdir(where):
        return None
    st = svc._git_out(where, "status", "--porcelain", "--untracked-files=all", "--", *gen)
    files: list[str] = []
    for line in st.stdout.splitlines():
        f = line[3:].strip()
        if " -> " in f:                      # a rename: the path on disk is the one after the arrow
            f = f.split(" -> ", 1)[1]
        f = f.strip('"')
        if f and fnd.match_generated(f, gen):
            files.append(f)
    if not files:
        return None
    svc._git_out(where, "add", "--", *files)
    r = svc._git_out(where, "commit", "-m", svc._commit_message("Rebuilt generated files before landing", rel, nid),
                     "--", *files)
    if r.returncode != 0:
        return None
    sha = svc._git_out(where, "rev-parse", "--short", "HEAD").stdout.strip()
    journal.emit("factory.dirt_committed", rel, "factory", nid, card=card, files=files[:20], commit=sha or None)
    return sha or None


# ------------------------------------------- leftovers the base branch has already redone --
# A card's own copy carries built output (the plan's `generated:` paths, e.g. plangraph/web_dist): the landing
# check runs the plan's `rebuild:` there, so a card that changed no web source still holds a build of the older
# source. When the base branch rebuilt the same path after the card was cut, committing the copy's version puts
# the older build on top and the landing undoes the newer one (seen in a pull request that reverted a bundle the
# base had rebuilt half an hour earlier). A leftover in a path the task does not own is not the task's work:
# restore it from the card's own branch, so the commit carries the task's changes and no stale build. A leftover
# in a path the task lists in `code::` is the task's work and is committed as before, and so is one in a path
# the base has not touched since the branch point.
#
# The exception is a task that changed a build input of the generated path (`_GENERATED_INPUTS`): then the copy's
# build is the task's own build of its own source, so it is committed as before and the landing's merge rebuilds
# it against the base. Restoring it instead would ship a build that does not match the source that landed, and
# silently so, because a restored path leaves the merge nothing to conflict on and nothing to rebuild.

# What a generated path is built from: the source roots whose change means the task built that output itself.
# The built web app (`plangraph/web_dist`, built by `scripts/build_web.sh`) is built from anything under `web/`.
# A generated path not named here has no known inputs, so no change a task made counts as one; the bug case was
# a task that touched only Python, and its stale leftover is still restored.
_GENERATED_INPUTS = {"plangraph/web_dist": ("web",)}


def _built_by_task(path: str, touched: set[str]) -> bool:
    """True when the task changed a build input of the generated path `path` (`_GENERATED_INPUTS`). `touched` is
    every path the task changed: what it left in its copy, plus what it committed on its branch since the branch
    point. Builders leave their work uncommitted, so both places have to be looked at."""
    roots: tuple[str, ...] = ()
    for gen, ins in _GENERATED_INPUTS.items():
        if path == gen or path.startswith(gen.rstrip("/") + "/"):
            roots = ins
            break
    return any(t == r.rstrip("/") or t.startswith(r.rstrip("/") + "/") for r in roots for t in touched)


def _restore_stale_leftovers(rel: str, nid: str, card: str) -> list[str]:
    """Put back the leftovers in the card's working copy that the base branch has already redone, and return
    their paths. A leftover counts when it is a `generated:` path the task does not own (`code::`), the base
    branch changed that path between the task's branch point and now, and the task changed none of that path's
    build inputs (`_GENERATED_INPUTS`): the copy's version is an older build of output the base already redid, so
    committing it would undo the newer one. Each is restored from the card's branch (`git checkout HEAD --`), or
    removed when the branch has no such file, and one `factory.stale_leftover_restored` line names them.
    Everything else keeps today's behaviour: a path the task owns, a generated path the base has not changed
    since the branch point, a generated path the task built from its own source (its build is its work), and a
    dirty path that is not generated at all (which `commit_owned` never stages: somebody's work, not ours to
    touch)."""
    from . import analysis, findings as fnd
    from .verify import owned_and_checkout
    plan = svc.load_plan(svc.VAULT, rel)
    n = plan.nodes.get(nid)
    repo = svc._repo(plan)
    wt = n.f("worktree").strip() if n is not None else ""
    if not repo or not wt or not os.path.isdir(wt):
        return []
    gen = analysis.generated_paths(plan, repo)
    if not gen:
        return []
    base = svc._plan_base(plan) or svc._git_out(repo, "symbolic-ref", "--short", "-q", "HEAD").stdout.strip()
    point = svc._git_out(wt, "merge-base", base, "HEAD").stdout.strip() if base else ""
    if not point:
        return []                       # no base branch to compare against: nothing is known to be stale
    owned = [f for f in owned_and_checkout(plan, nid)[0] if f]
    dirty: list[tuple[str, str]] = []
    touched: set[str] = set()
    for line in svc._git_out(wt, "status", "--porcelain", "--untracked-files=all").stdout.splitlines():
        code, f = line[:2], line[3:].strip()
        if " -> " in f:                 # a rename: the path on disk is the one after the arrow
            f = f.split(" -> ", 1)[1]
        f = f.strip('"')
        if not f:
            continue
        touched.add(f)                  # what the task left in its copy, built output or not
        if not fnd.match_generated(f, gen):
            continue                    # not built output: never staged by `commit_owned` either
        if any(f == a or f.startswith(a.rstrip("/") + "/") for a in owned):
            continue                    # the task's own path: committed as before
        dirty.append((code, f))
    if not dirty:
        return []
    # everything the task changed: its uncommitted copy (above) and its own commits on the branch
    touched |= set(svc._git_out(wt, "diff", "--name-only", point, "HEAD").stdout.split())
    changed = set(svc._git_out(wt, "diff", "--name-only", point, base, "--",
                               *[f for _c, f in dirty]).stdout.split())
    restored: list[str] = []
    for code, f in dirty:
        if f not in changed:
            continue                    # the base has not touched it: committed as before
        if _built_by_task(f, touched):
            continue                    # the task changed a build input: its own build is committed as before
        if code == "??":                # the branch has no such file: putting it back removes it
            p = Path(wt, f)
            if p.is_dir():
                continue
            try:
                p.unlink()
            except OSError:
                continue
        elif svc._git_out(wt, "checkout", "HEAD", "--", f).returncode != 0:
            continue
        restored.append(f)
    if restored:
        journal.emit("factory.stale_leftover_restored", rel, "factory", nid, card=card,
                     base=base, files=restored[:20])
    return restored


def _commit_owned_retry(rel: str, nid: str, card: str, ci_gate: bool = True,
                        message: tuple[str, str] | None = None):
    """`svc.commit_owned`, and when the landing failed only because the checkout it merges into has the runner's
    own generated output dirty, commit that output there (`_commit_own_dirt`) and land once more. Exactly one
    retry: a second failure is returned as it comes. `message` is the builder's own (subject, body), when it
    wrote one. Same return as `svc.commit_owned` (a sha, None, or a dict with `error` / `ci`); a held task
    whose commands changed returns `{"commands_changed": <sentence>}` before anything runs."""
    from . import verify
    try:
        plan_now = svc.load_plan(svc.VAULT, rel)
    except Exception:  # noqa: BLE001 - commit_owned reports an unreadable plan as before
        plan_now = None
    if plan_now is not None:
        try:
            verify.refuse_commands_changed(plan_now, nid, rel)
        except verify.CommandsChanged as e:
            return {"commands_changed": str(e)}
    try:
        _restore_stale_leftovers(rel, nid, card)
    except Exception:  # noqa: BLE001; a guard that cannot read the state must not fail the landing
        pass
    try:
        commit = svc.commit_owned(rel, nid, ci_gate=ci_gate, message=message)
    except verify.CommandsChanged as e:
        return {"commands_changed": str(e)}
    except Exception as e:  # noqa: BLE001
        return {"error": f"{type(e).__name__}: {e}"}
    if not isinstance(commit, dict) or commit.get("ci") or not _dirt_blocked(str(commit.get("error") or "")):
        return commit
    if _commit_own_dirt(rel, nid, card) is None:
        return commit
    try:
        return svc.commit_owned(rel, nid, ci_gate=ci_gate, message=message)
    except verify.CommandsChanged as e:
        return {"commands_changed": str(e)}
    except Exception as e:  # noqa: BLE001
        return {"error": f"{type(e).__name__}: {e}"}


def _land(rel: str, nid: str, card: str, d: dict, rep: dict, review: dict) -> dict:
    """Merge the node's work, and only then write `status:: done`. When the merge fails the node stays as it was
    (a task marked done while its branch is unmerged looks finished and is not)."""
    commit = _commit_owned_retry(rel, nid, card)
    if isinstance(commit, dict) and commit.get("commands_changed"):
        return {"node": nid, "did": "held", "card": card, "reason": commit["commands_changed"]}
    if isinstance(commit, dict):
        msg = commit.get("error") or "the merge failed"
        journal.emit("factory.land_failed", rel, "factory", nid, card=card, error=str(msg)[:300])
        return {"node": nid, "did": "land failed", "card": card, "errors": [str(msg)[:300]]}
    sha = commit if isinstance(commit, str) else None
    done = svc.tick_done(rel, nid, actor="factory")
    owed = bool(done.get("owed"))
    # The merge is the last thing this card does, so nothing the card left running may stay in the copy it
    # committed - the landing keeps such a copy and journals `factory.kept_copy` for it. Only once the merge has
    # gone through: a failed merge keeps the copy for the rework. Journaled only when it ended (or could not
    # end) something, the way `_lane_land`'s pre-merge sweep is. The old flow has no hand-off event to key the
    # line on, so it is keyed 0: the lane's `Index.leftover` reads a hand-off event id, and only the lane's
    # `_lane_done` reads it back.
    plan = svc.load_plan(svc.VAULT, rel)
    n = plan.nodes.get(nid)
    out = _end_leftover(rel, nid, card, n.f("worktree").strip() if n else "",
                        (plan.meta.get("board") or "").strip())
    if out["ended"] or out["left"]:
        _journal_leftover(rel, nid, card, 0, out)
    ev = journal.emit("factory.landed", rel, "factory", nid, card=card, commit=sha, tier=d["tier"],
                      summary=rep.get("summary"), verdict=review.get("verdict"),
                      **({"owed": True} if owed else {}))
    _memory().note_landing(ev, card)
    _refresh_after_landing(rel)
    res = {"node": nid, "did": "landed", "commit": sha, "tier": d["tier"]}
    return {**res, "owed": True, "message": svc.OWED_MESSAGE} if owed else res


def _rework(rel: str, nid: str, lines: list[str], reason_by: str, note: str = "", **journal_extra) -> dict:
    """One new builder card for the node: the normal brief plus what the reviewer (or owner) asked for.
    `note` is shown first (the lead's restated problem); `journal_extra` goes on the factory.rework entry."""
    from . import dispatch, registry, verify
    plan = svc.load_plan(svc.VAULT, rel)
    n = plan.nodes[nid]
    old = n.f("card")
    why = verify.commands_refusal(plan, nid, rel)
    if why:
        # a refused rework, not a failed one: the brief probe (`test:`) does not run, no card is created and
        # no round is used while the commands wait for the holder to look (`taking.seen`)
        return {"node": nid, "did": "held", "card": old, "reason": why}
    ix = Index(rel)
    prev = ix.builder_of.get(old) or {}
    frozen = card_role(rel, old)   # the role this task was sent on, as it was then: a rework continues it
    board = (plan.meta.get("board") or prev.get("board") or "").strip()
    # The rework goes back to the ROLE's profile (`card_role`: the snapshot the card's send froze), not to the
    # plan's builder. A task sent on 'designer' is fixed by designer's profile, whatever the plan's `assignee:`
    # says and whatever the owner has done to the designer row since. The profile the card was handed to, and
    # the plan's assignee, are only fallbacks for a card whose role cannot be read.
    assignee = (role_carrier(frozen) or prev.get("profile") or plan.meta.get("assignee")
                or _plan_default("roles.builder", "builder") or "builder").strip()
    rnd = ix.reworks.get(nid, 0) + 2   # round 1 is the first build
    problems = registry.check(assignee, board, skills=svc.skills_for(plan, nid) or None)
    if problems:
        return {"node": nid, "did": "rework refused", "errors": problems}
    wt = n.f("worktree").strip()  # workspace: worktrees:<base>: build on the same card worktree
    brief = svc.brief(rel, nid, probe=True, ws=wt)
    if not wt:   # a `dir:` workspace: the brief must not name the live repo: checkout as the place to edit
        brief = dispatch.confine_brief(brief, plan.meta.get("repo", ""), plan.meta.get("workspace", "").strip())
    ask = {"reviewer": "Reviewer asked for changes", "checks": "The checks failed"}.get(reason_by, "The owner sent this back")
    fix = "\n".join(x if re.match(r"\d+[.)] ", x) else f"- {x}" for x in lines[:40])
    brief += "\n## " + ask + " (round " + str(rnd) + ")\n" + (f"The problem, in one sentence: {note}\n\n" if note else "") + fix + \
             ("\n\nRun the failing checks yourself, fix the cause, and don't weaken a check to pass." if reason_by == "checks"
              else "\n\nFix exactly these. The earlier work is already in the working tree: build on it, don't start over.") + "\n"
    workspace = wt or plan.meta.get("workspace", "").strip()
    skills = svc.skills_for(plan, nid)
    args = ["--board", board, "create", f"{n.title} (rework {rnd - 1})", "--body-file", "-", "--assignee", assignee,
            "--idempotency-key", f"plangraph:{rel}:{nid}:build:{rnd}", "--created-by", "plangraph", "--json"]
    if workspace:
        args += ["--workspace", dispatch.kanban_ws(workspace)]
    pin_model, pin_provider = dispatch.model_for(plan, nid, assignee)   # the same pin the first build carried
    if pin_model:
        args += ["--model", pin_model] + (["--provider", pin_provider] if pin_provider else [])
    for s in skills:
        args += ["--skill", s]
    r = dispatch._hermes(*args, input=brief)
    if r.returncode != 0:
        return {"node": nid, "did": "rework failed", "errors": [(r.stderr or r.stdout).strip()[-300:]]}
    try:
        data = json.loads(r.stdout)
        tid = data.get("id") or data.get("task", {}).get("id") or data.get("task_id")
    except json.JSONDecodeError:
        tid = None
    if not tid:
        return {"node": nid, "did": "rework failed", "errors": [f"no task id in output: {r.stdout[:200]}"]}
    head, grev = dispatch._repo_state(rel)
    journal.card_dispatched(rel, nid, tid, pack_hash=hashlib.sha256(brief.encode()).hexdigest()[:16], graph_rev=grev,
                            head=head, profile=assignee, board=board, baseline=dispatch._baseline(brief), round=rnd,
                            parents=[], held=False, skills=skills, sent_role=frozen)
    svc.apply(rel, [{"op": "set", "node": nid, "field": "card", "value": tid}], actor="factory")
    journal.emit("factory.rework", rel, "factory", nid, old_card=old, card=tid, reason_by=reason_by, round=rnd,
                 fixes=[x[:300] for x in lines[:40]], **journal_extra)
    return {"node": nid, "did": "rework", "reason_by": reason_by, "card": tid, "round": rnd}


# ---------------------------------------------------------- owner actions --
def _checkout_of(plan, nid: str) -> str:
    """The folder a task's work sits in (its card worktree, else the plan's workspace), '' when unknown."""
    from . import verify
    try:
        return verify.owned_and_checkout(plan, nid)[1] or ""
    except (KeyError, ValueError, OSError):
        return ""


def recheck(path: str, nid: str, actor: str = "web") -> dict:
    """Run a finished task's checks again (after a rule fix, or a hand fix) and record the new result,
    so the next tick moves it on from there. Never lands anything itself.

    No model: the accept lines, the plan's `test:` suite (a red file outside the task is rerun up to 3 times on
    the same commit and kept green when it passes, `flaky.py`) and, when the plan names one, `typecheck:`. The
    verify.result it writes is newer than the hold, so the next tick decides the card again (phase 0)."""
    from . import flaky, verify
    rel = svc._safe_rel(path)
    plan = svc.load_plan(svc.VAULT, rel)
    n = plan.nodes.get(nid)
    if not n or not n.f("card"):
        raise ValueError(f"{nid} has no ticket to check")
    ws = _checkout_of(plan, nid)
    fp = _tree_fingerprint(ws)
    rep = verify.run(rel, nid, journal_result=False, typecheck=True)
    repo = str(plan.meta.get("repo") or ws)
    known = sorted({f for f in ((rep.get("regression") or {}).get("flaky") or {}).get("failing") or []
                    if flaky.known(repo, f)})
    if known:
        rep["regression"]["known_flaky"] = known
    journal.verify_result(rel, nid, rep["ok"], criteria=rep.get("criteria") or [],
                          scope_violations=(rep.get("scope") or {}).get("outside") or [],
                          tamper=(rep.get("tamper") or {}).get("ok") is False,
                          regression=(rep.get("regression") or {}).get("ok") is False,
                          summary=rep.get("summary"), report=rep, card=n.f("card"), actor=actor, recheck=True,
                          fingerprint=fp["id"], head=fp["head"])
    return {"ok": rep["ok"], "summary": rep.get("summary"), "findings": rep.get("findings") or []}


def held_for_recheck(rel: str, plan=None, ix: "Index | None" = None) -> list[dict]:
    """The cards of an old-flow plan held only on reasons a rerun can clear: [{node, card, why}].

    A hold qualifies when its newest decision is a stop/you, the newest verify report has open findings that are
    ALL machine-clearable (`findings.machine_clearable`) and nothing else in the hold's reasons needs a person (a
    decision journaled by tool-44 or later says so itself, `recheck: true`; an older one is read from its
    reasons). `flow: lane` plans are not rechecked here (their reconciler decides from its own landing verify).
    Each row carries `dec_ts`, for `recheck_held`'s bound."""
    from . import findings as fnd, policy
    plan = plan or svc.load_plan(svc.VAULT, rel)
    if flow_of(plan.meta) == "lane" or mode_of(plan.meta) != "auto":
        return []
    ix = ix or Index(rel)
    out = []
    for n in plan.nodes.values():
        card = n.f("card")
        if n.children or n.id == plan.root or n.status in ("done", "dropped") or n.kind in HUMAN_KINDS or not card:
            continue
        re_ = ix.review_for(card, n.id)
        dec = (ix.decision.get(re_["card"]) if re_ else None) or ix.decision.get(card)
        v = ix.verify.get(card)
        if not dec or not v or dec.get("action") not in ("you", "stop"):
            continue
        rep = v.get("report") if isinstance(v.get("report"), dict) else None
        fs = (fnd.of(rep, fnd.globs_of(plan.meta.get("generated"), n.fl("generated")),
                     fnd.declared_of(n.fl("changes_tests"))) if rep else [])
        if "recheck" in dec:
            ok = bool(dec["recheck"]) and fnd.machine_clearable(fs)
        else:
            ok = fnd.machine_clearable(fs) and policy.only_finding_reasons(dec.get("reasons") or [])
        if ok:
            out.append({"node": n.id, "card": card, "why": [f["code"] for f in fs], "dec_ts": float(dec.get("ts") or 0)})
    return out


def recheck_held(path: str, nid: str = "", actor: str = "factory", force: bool = False) -> list[dict]:
    """Run `recheck` on every card `held_for_recheck` names (or just `nid`): once per card per new state of its
    worktree (`fingerprint`), so a card whose rerun is still red waits for a new commit instead of looping.
    `force` (an explicit `plangraph recheck <plan> <node>`) skips that bound. Journals what it did."""
    rel = svc._safe_rel(path)
    plan = svc.load_plan(svc.VAULT, rel)
    ix = Index(rel)
    from . import verify
    cards = [c for c in held_for_recheck(rel, plan, ix) if not nid or c["node"] == nid]
    out = []
    for c in cards:
        ws = _checkout_of(plan, c["node"])
        fp = _tree_fingerprint(ws)
        last = ix.verify.get(c["card"]) or {}
        if not force and last.get("recheck") and (last.get("fingerprint") == fp["id"] if fp["id"]
                                                  else float(last.get("ts") or 0) >= c["dec_ts"]):
            continue                                       # already rechecked on exactly this state (no worktree: since the hold)
        try:
            r = recheck(rel, c["node"], actor=actor)
        except verify.CommandsChanged:
            if force:
                raise                                      # an explicit recheck gets the refusal; the runner skips
            continue
        journal.emit("factory.rechecked", rel, actor, c["node"], card=c["card"], ok=r["ok"], was=c["why"],
                     findings=[f["code"] for f in r["findings"]])
        out.append({"node": c["node"], "did": "rechecked", "card": c["card"], "ok": r["ok"], "was": c["why"],
                    "now": [f["code"] for f in r["findings"]]})
    return out


_NOTE_LIMIT = 4000

# The stop kinds that carry a question the owner can answer (`stop_question`): a block, a block loop Kanban
# routed to triage, or a give-up. `crashed` stops the worker too but carries no question to answer.
_STOP_QUESTION_KINDS = ("blocked", "routed_to_triage", "gave_up")


def stop_question(board: str, card: str) -> dict | None:
    """The question a stopped card is waiting on: the NEWEST block / block-loop (routed to triage) / gave-up event
    on `ov.card_events`, as {reason, kind, at}. None when the card has no stop event (a human put it in triage,
    say): there is nothing to answer. The web card shows it on stopped cards."""
    for e in reversed(ov.card_events(board, [card])):
        if e["kind"] in _STOP_QUESTION_KINDS:
            return {"reason": e.get("reason") or "", "kind": e["kind"], "at": e.get("at")}
    return None


def _lane_send_back(rel: str, plan, nid: str, note: str, look: bool = False) -> dict:
    """Owner Send back on a `flow: lane` plan: the note goes onto the task's SAME card as a comment and the card goes
    back to the profile that carries its ROLE (`card_role`: the snapshot its send froze), not to the plan's builder.
    No new card, no lead card, no rework.

    By the card's Kanban status: `review` -> `reopen-review --reason` (the out-of-run verb; `request-changes` only
    works inside a reviewer's run) which comments and returns it to the implementer; `blocked` (the round cap, or a
    stop the reconciler raised) -> `unblock --reason`, then `reopen-review` if Kanban resumed it in review; `triage`
    with a stop question on it (a stop Kanban escalated, say) -> the note as a comment `OWNER ANSWER: ...` (author
    owner); no `hermes kanban` verb moves triage -> todo without a model, so the card stays in triage and the result
    says `needs_promote: true` with the gap named; `triage` without a stop question (a human put it there) and
    `done` are refused; `ready` / `running` / `scheduled` -> the note as a comment only (the builder has the card, or
    will); a card held before it was sent is refused. Journals `factory.sent_back` (+ the usual `owner.action`
    changes) once a verb has worked; the round cap counts from the rounds recorded there.

    `look=True` is the factory's own send-back for a card whose `look:` lines scored under their pass mark
    (`_lane_look`): the `factory.sent_back` entry then carries `look: true`, which is what counts one review
    round on the card's role (`Index`) - a send-back Kanban refuses journals nothing and burns no round.

    The card is then assigned to that role's profile when it is not already there: Kanban's `reopen-review` restores
    the implementer the hand-off named and a card whose hand-off named none keeps whoever holds it (the reviewer),
    so a task sent on 'designer' would come back to the wrong profile. A running card keeps its worker (`assign`
    refuses one, and it has the card already)."""
    card = plan.nodes[nid].f("card")
    board = (plan.meta.get("board") or "").strip()

    def out(did: str, ok: bool, *errs: str, **more) -> dict:
        return {"node": nid, "did": did, "card": card or None, "ok": ok, **more, **({"errors": list(errs)} if errs else {})}
    if not card or not board:
        return out("send back failed", False, "this task has no ticket on a board to send back")
    if plan.nodes[nid].status in ("done", "dropped"):
        return out("send back failed", False, f"this task is {plan.nodes[nid].status}; undo it first")
    k = ov.kanban_lookup([card]).get(card)
    if not isinstance(k, dict) or k.get("missing"):
        return out("send back failed", False, f"{card} is not visible on any board")
    st = k.get("status")
    evs = ov.card_events(board, [card])
    note = (note or "").strip()[:_NOTE_LIMIT] or "(sent back with no note)"
    if st == "blocked" and (_is_held(k, evs) or not any(e["kind"] in _LANE_STOPS for e in evs)):
        return out("send back failed", False, "this task is held, not stopped: send it first", from_status=st)
    if st == "triage":
        q = stop_question(board, card)
        if not q:
            return out("send back failed", False, "it is waiting in triage: promote it in Kanban first",
                       from_status=st)
        ok, err = _kanban(board, "comment", card, f"OWNER ANSWER: {note}", "--author", "owner")
        if not ok:
            return out("send back failed", False, err, from_status=st)
        rounds = sum(1 for e in evs if e["kind"] == "changes_requested")
        journal.owner_action(rel, nid, "changes", actor="web", reason=note[:500], card=card)
        gap = ("no `hermes kanban` verb moves a triage card to todo without a model (`specify` rewrites its title "
               "and body with the auxiliary LLM); promote the card in Kanban, then it takes the answer")
        journal.emit("factory.sent_back", rel, "web", nid, card=card, note=note[:500], from_status=st, rounds=rounds,
                     did="answered", needs_promote=True, question=q, **({"look": True} if look else {}))
        return out("answered", True, gap, from_status=st, needs_promote=True, question=q)
    if st == "done" or st not in ("review", "blocked", "ready", "running", "todo", "scheduled"):
        why = {"done": "it is done (approved); undo it, or add a task"}
        return out("send back failed", False, f"the card is {st}: " + why.get(st or "", "nothing to send back"), from_status=st)
    reason_arg = f"--reason={note}"        # `=` so a note starting with a dash stays one argument
    did, errs = "sent back", []
    if st == "review":
        ok, err = _kanban(board, "reopen-review", card, reason_arg)
        errs = [] if ok else [err]
    elif st == "blocked":
        ok, err = _kanban(board, "unblock", card, reason_arg)
        errs = [] if ok else [err]
        if ok and (ov.kanban_lookup([card]).get(card) or {}).get("status") == "review":
            ok, err = _kanban(board, "reopen-review", card)        # the note is already on the card as the unblock comment
            errs = [] if ok else [err]
    else:
        did = "commented"
        ok, err = _kanban(board, "comment", card, f"OWNER SEND-BACK: {note}", "--author", "owner")
        errs = [] if ok else [err]
    if not ok and (st != "blocked" or (ov.kanban_lookup([card]).get(card) or {}).get("status") == "blocked"):
        return out("send back failed", False, *errs, from_status=st)       # nothing changed on the card: nothing to journal
    # The card goes back to the profile that carries its ROLE (`card_role`), not to the plan's builder: Kanban's
    # `reopen-review` restores the implementer the hand-off named, and a card whose hand-off named none keeps
    # whoever holds it now (the reviewer). A task sent on 'designer' is picked up again by designer's profile.
    to = card_role_profile(rel, card)
    after = ov.kanban_lookup([card]).get(card) or {}
    who = str(after.get("assignee") or "").strip()
    if to and who != to and (after.get("status") or "") != "running":
        a_ok, a_err = _kanban(board, "assign", card, to)
        if a_ok:
            journal.emit("factory.reassigned", rel, "factory", nid, card=card, from_profile=who, to=to,
                         reason="the owner sent it back")
        else:                       # the note is on the card and it moved: say where it really is, not where it should be
            errs = errs + [f"the card is back with {who or 'nobody'}, not {to}: {a_err}"]
    rounds = sum(1 for e in evs if e["kind"] == "changes_requested")
    journal.owner_action(rel, nid, "changes", actor="web", reason=note[:500], card=card)
    journal.emit("factory.sent_back", rel, "web", nid, card=card, note=note[:500], from_status=st, rounds=rounds,
                 did=did, to=to or None, **({"look": True} if look else {}))
    return out(did, ok, *errs, from_status=st, to=to or None)


def send_back(path: str, nid: str, reason: str) -> dict:
    """The owner sends finished work back with a note. With a loop running (autonomy shadow or auto) the note goes
    to a lead card first (restate the problem, add failing checks, number the fixes); `tick` sends the fixes to
    a builder when the lead answers. With autonomy off nobody would read the lead, so a builder gets the note."""
    rel = svc._safe_rel(path)
    plan = svc.load_plan(svc.VAULT, rel)
    if nid not in plan.nodes:
        raise KeyError(nid)
    if flow_of(plan.meta) == "lane":     # same card, same builder: no lead card, no rework card
        return _lane_send_back(rel, plan, nid, reason)
    reason = (reason or "").strip()
    from . import verify
    why = verify.commands_refusal(plan, nid, rel)
    if why:                        # refused before the lead card or the rework brief: nothing sent, nothing run
        return {"node": nid, "did": "held", "ok": False, "reason": why}
    journal.owner_action(rel, nid, "changes", actor="web", reason=reason[:500])
    lines = [x.strip() for x in reason.splitlines() if x.strip()] or ["(no reason given)"]
    board = (plan.meta.get("board") or "").strip()
    if mode_of(plan.meta) == "off" or not board or not plan.nodes[nid].f("card"):
        out = _rework(rel, nid, lines, reason_by="owner", owner_note=reason[:500])
        out["ok"] = not out.get("errors") and out.get("did") != "held"
        return out
    from . import dispatch
    reviewer = (plan.meta.get("reviewer") or _plan_default("roles.reviewer", "reviewer") or "reviewer").strip()
    r = dispatch.dispatch_review(rel, nid, board, assignee=reviewer, builder_card=plan.nodes[nid].f("card") or None,
                                 dry_run=False, hold=False, owner_note=reason)
    made = r.get("created")
    errs = [] if made else [x.get("error") for x in r.get("errors") or []] or ["the lead ticket was not created"]
    return {"node": nid, "did": "lead asked", "card": (made or {}).get("card"), "ok": bool(made), "errors": errs}


def _owner_lead(rel: str, plan, n, card: str, ix: Index) -> list[dict]:
    """The lead card an owner Send back created: when it is done, append its ADD-CHECK lines and send its numbered
    fixes (or its plain lines, or the owner's own note when it wrote nothing usable) to a builder. An `approve`
    verdict sends nothing: it records the answer (`factory.lead_approved`) and leaves the task with the owner."""
    from . import policy, shots
    lead = ix.pending_lead(card, n.id)
    rc = lead["card"]
    rk = ov.kanban_lookup([rc]).get(rc) or {}
    if rk.get("status") not in FINISHED_CARD:
        return []
    from . import verify
    why = verify.commands_refusal(plan, n.id, rel)
    if why:
        # a refused rework, not a failed lead: the lead card stays pending and a later tick sends its fixes
        # once the holder has looked (`taking.seen`)
        return [{"node": n.id, "did": "held", "card": card, "reason": why}]
    note = next((str(e.get("reason") or "") for e in reversed(journal.read_entries(rel, kinds=["owner.action"]))
                 if e.get("node") == n.id and e.get("action") == "changes"), "")
    rtxt = card_text(rc)
    rv = with_session_probes(policy.parse_verdict(rtxt, card=rc), rc)
    if rc not in ix.verdict:
        journal.emit("review.verdict", rel, "reviewer", n.id, verdict=rv["verdict"], card=rc, builds_card=card, from_owner=True,
                     lines=rv["lines"][:20], probes=rv["probes"], ran=rv["ran"], parsed=rv["parsed"],
                     evidence_checked=True,
                     fixes=rv["fixes"][:20], add_checks=rv["add_checks"], problem=rv["problem"],
                     shots=shots.png_paths(rtxt, plan.meta.get("repo", "")), summary="\n".join(rv["lines"][:6])[:500])
        ix.verdict[rc] = {"verdict": rv["verdict"], "shots": shots.png_paths(rtxt, plan.meta.get("repo", ""))}
    out: list[dict] = [{"node": n.id, "did": "lead read", "verdict": rv["verdict"], "problem": rv["problem"]}]
    if rv["verdict"] == "approve":
        # The lead read the owner's note and approved it: there is nothing to fix, so no builder card is made and
        # the work goes back to the owner to accept (or to send back again). Nothing is installed from it either:
        # `parse_verdict` keeps ADD-CHECK lines for a `changes` verdict only, and accepting does not re-verify, so a
        # check this build was never run against would be decoration.
        journal.emit("factory.lead_approved", rel, "factory", n.id, card=card, lead_card=rc, lines=rv["lines"][:20],
                     problem=rv["problem"], add_checks=rv["add_checks"], owner_note=note[:500],
                     summary="\n".join(rv["lines"][:6])[:500])
        out.append({"node": n.id, "did": "lead approved", "lead_card": rc})
        return out
    if card in ix.rework_cards and (ov.kanban_lookup([card]).get(card) or {}).get("status") not in FINISHED_CARD:
        # A rework from an earlier lead is still with a builder. Reading the lead's answer is fine (nothing is
        # dropped), but a second rework card on top of it would be a duplicate of the same work: the lead stays
        # pending and the next tick sends its fixes once this card is finished.
        out.append({"node": n.id, "did": "lead held", "card": rc,
                    "why": "the previous rework is still running"})
        return out
    added = add_checks(rel, n.id, rv["add_checks"], card=rc)
    if added:
        out.append(added)
    fixes = rv["fixes"] or (rv["lines"] if rv["verdict"] == "changes" else []) or [x.strip() for x in note.splitlines() if x.strip()]
    rw = _rework(rel, n.id, fixes, reason_by="owner", note=rv["problem"], owner_note=note[:500],
                 lead_restated=rv["problem"], lead_card=rc)
    return out + [rw]


def digest(path: str, since: float | None = None) -> dict:
    rel = svc._safe_rel(path)
    plan = svc.load_plan(svc.VAULT, rel)
    undone = {}
    items = []
    for e in journal.read_entries(rel):
        k = journal.kind_of(e)
        if k == "factory.undone":
            undone[(e.get("node"), e.get("commit"))] = True
        elif k == "factory.landed" or (k == "owner.action" and e.get("action") == "accept"):
            if since and float(e.get("ts") or 0) < since:
                continue
            nid = e.get("node")
            items.append({"node": nid, "title": plan.nodes[nid].title if nid in plan.nodes else nid,
                          "commit": e.get("commit"), "tier": e.get("tier"), "why": e.get("why"),
                          "summary": e.get("summary") or ("you accepted it" if k == "owner.action" else None),
                          "verdict": e.get("verdict"), "at": e.get("time"), "by": "factory" if k == "factory.landed" else "you",
                          "who": journal.who_label(e.get("actor"))})
    for it in items:
        it["undone"] = bool(undone.get((it["node"], it["commit"])))
        it["can_undo"] = not it["undone"]      # a hand-accept that committed nothing can still be reopened
    items.reverse()
    return {"items": items[:50], "since": _iso(since)}


def _undo_checkout(plan, nid: str) -> str | None:
    """Where a landed commit can be reverted: the checkout the workers' work landed in. A `worktrees:<base>` plan
    lands on its base branch, so that is the worktree (or the repo) with `base` checked out; otherwise the plan's
    `workspace:` worktree, else its `repo:`. The same answer commit_owned and verify use (verify.owned_and_checkout)."""
    from .verify import owned_and_checkout
    repo = svc._repo(plan)
    ws = str(plan.meta.get("workspace") or "").strip()
    if repo and ws.startswith("worktrees:"):
        base = ws[len("worktrees:"):].strip()
        if base:
            return svc._worktree_path_of_branch(repo, base) or repo
    _, where = owned_and_checkout(plan, nid)
    return where or repo


def undo(path: str, nid: str) -> dict:
    """Revert the commit that landed this node (git revert, never reset) in the checkout it landed in, reopen it
    and clear its card. When there is nothing to revert (not on this branch, already gone, no checkout) the task
    is reopened anyway and `note` says why in plain words; the owner never sees a raw git error for those."""
    rel = svc._safe_rel(path)
    plan = svc.load_plan(svc.VAULT, rel)
    if nid not in plan.nodes:
        raise KeyError(nid)
    ix = Index(rel)
    land = ix.landed.get(nid)
    if not land or ix.undone.get(nid, 0) >= float(land.get("ts") or 0):
        # a hand-accept that committed nothing (the task owned no changed files) is in the digest with an Undo too:
        # there is no commit to revert, so undoing it just reopens the task
        acc = [e for e in journal.read_entries(rel) if journal.kind_of(e) == "owner.action" and e.get("action") == "accept" and e.get("node") == nid]
        last = acc[-1] if acc else None
        if not last or ix.undone.get(nid, 0) >= float(last.get("ts") or 0) or plan.nodes[nid].status != "done":
            raise ValueError("nothing landed for this task to undo")
        svc.apply(rel, [{"op": "status", "node": nid, "value": "next"}], actor="web")
        journal.emit("factory.undone", rel, "web", nid, commit=None, revert=None)
        return {"ok": True, "commit": None, "revert": None}
    if land.get("pr"):   # landed by pull request: the base branch takes only pull requests, so no local revert
        raise ValueError(f"this landed through pull request #{land['pr']}; undo it with a revert pull request "
                         f"(the Revert button on {land.get('url') or 'the pull request'}), then reopen the task")
    commit = land.get("commit")
    where = _undo_checkout(plan, nid)
    revert, note = None, None
    if commit and where and os.path.isdir(where):
        git = lambda *a: subprocess.run(["git", "-C", where, *a], capture_output=True, text=True, timeout=30)  # noqa: E731
        files = git("show", "--name-only", "--format=", commit).stdout.split()
        if git("rev-parse", "--git-dir").returncode != 0:
            note = "the checkout is not a git repository; reopened without a revert"
        elif git("merge-base", "--is-ancestor", commit, "HEAD").returncode != 0:
            note = f"commit {commit} is not on this checkout's branch; reopened without a revert"
        elif not files:
            note = "the landed commit changed no files; reopened without a revert"
        else:
            if git("status", "--porcelain", "--", *files).stdout.strip():
                raise ValueError("those files have uncommitted changes; commit or discard them first")
            r = git("revert", "--no-edit", commit)
            if r.returncode == 0:
                revert = git("rev-parse", "--short", "HEAD").stdout.strip()
            else:
                git("revert", "--abort")
                if git("diff", "--quiet", f"{commit}^", "--", *files).returncode == 0:
                    note = "the landed changes are already gone; reopened without a revert"
                else:
                    raise ValueError("git revert failed: " + (r.stderr or r.stdout).strip()[-300:])
    elif commit:
        note = "the plan's checkout is missing; reopened without a revert"
    svc.apply(rel, [{"op": "status", "node": nid, "value": "next"},
                    {"op": "set", "node": nid, "field": "card", "value": None}], actor="web")
    journal.emit("factory.undone", rel, "web", nid, commit=commit, revert=revert)
    out = {"ok": True, "commit": commit, "revert": revert}
    return {**out, "note": note} if note else out
