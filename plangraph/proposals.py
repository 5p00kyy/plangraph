"""Proposals: a set of ops the owner previews, then accepts as ONE revision or drops with a reason.

A proposal is all-or-nothing: {id, ops, diff, impact, reason, problems, gates, base, ...}. It is kept beside the
plan's journal, never in the plan file: `<journal dir>/<plan slug>.proposals.json` (same slug and directory as the
journal's `.jsonl` and the inbox's `.inbox.json`; writes are serialised by a lock file and replace the file atomically).

`status` is `open`, `accepted` or `dropped` (the last two are terminal).

- `create(plan, ops, reason=...)` / `create_from_draft(plan, draft, request=...)` dry-run the ops and store the
  diff, the impact in plain words and the reason. Nothing is written to the plan.
- `accept` applies the ops as one revision through `service.apply` (ops.py: base-hash guarded, atomic). If the plan
  changed since the base the proposal was made against it refuses with `StaleProposal` ("the plan changed since this
  was drafted") and the proposal stays open, so it can be re-drafted (`redraft`). A proposal with `problems` is
  accepted only with `override=True`, which is recorded.
- `drop` needs a reason and is recorded.

Gate: `needs_proposal(plan, ops, source=, actor=)` lists why an edit may not be applied directly: it reopens or
edits finished work, crosses into another plan, comes from a model draft, or moves one of the plan's own switches
(`META_GATED_FIELDS`: autonomy, flow, autosend, reviewer, assignee, workspace — who builds, who reviews, where
the work runs, how much the plan runs by itself) — by a `meta` op on one of them, or by any other op that changes
their value (an `undo` of a revision that set or removed one). An empty list means a direct apply is fine.
`service.apply_or_propose` uses it.

Every change also emits a `proposal.*` event to the journal (best effort, like every journal writer).
"""
from __future__ import annotations

import copy
import fcntl
import json
import os
import re
import time
from contextlib import contextmanager
from pathlib import Path

from . import journal
from . import overlays as ov
from . import service as svc
from .model import load_plan, resolve_need, slugify, split_frontmatter
from .ops import Conflict, Editor, OpError, batch_reason, target_plans

STATUSES = ("open", "accepted", "dropped")
TERMINAL = ("accepted", "dropped")
MAX_REASON = 4000
MAX_RAW = 20000
MODEL_SOURCES = ("draft", "model", "planner")
STALE_MESSAGE = ("Cannot accept: the plan changed since this was drafted. Nothing was written; "
                 "re-draft it against the plan as it stands now.")
# A `meta` op on one of these plan-frontmatter keys changes who builds, who reviews, where the work
# runs or how much the plan runs by itself, so it is held as a proposal like any other gated edit.
META_GATED_FIELDS = ("autonomy", "flow", "autosend", "reviewer", "assignee", "workspace")


class ProposalError(ValueError):
    """The proposal can't be made or can't be decided. The message is plain enough to show a person."""


class StaleProposal(ProposalError):
    """The plan changed since the proposal was made. `can_redraft` says whether a request was kept to ask again."""

    def __init__(self, message: str = STALE_MESSAGE, can_redraft: bool = False):
        super().__init__(message)
        self.can_redraft = can_redraft


# ----------------------------------------------------------------------------------------------- storage --
def proposals_file(plan_path: str) -> Path:
    """Beside the plan's journal: <journal dir>/<slug>.proposals.json."""
    return journal.journal_dir() / f"{slugify(plan_path)}.proposals.json"


@contextmanager
def _locked(plan_path: str):
    f = proposals_file(plan_path)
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


def _clean(value, what: str, limit: int = MAX_REASON, required: bool = False) -> str:
    s = re.sub(r"[ \t]+", " ", str(value or "").strip())
    if required and not s:
        raise ProposalError(f"{what} is required")
    if len(s) > limit:
        raise ProposalError(f"{what} is too long (max {limit} characters)")
    return s


def _find(d: dict, pid: str) -> dict:
    for it in d["items"]:
        if it["id"] == pid:
            return it
    raise KeyError(f"no proposal {pid!r}")


def _open_for_decision(p: dict) -> None:
    if p["status"] in TERMINAL:
        raise ProposalError(f"{p['id']} is already {p['status']}")


def _emit(kind: str, plan: str, actor: str, p: dict, **fields) -> None:
    journal.emit(kind, plan, actor, proposal=p["id"], **fields)


# ---------------------------------------------------------------------------------------------- the gate --
def _plain(nid: str, plan) -> str:
    n = plan.nodes.get(nid)
    return f"'{nid}'" if not n or n.title.strip().lower() == nid else f"'{n.title}' ({nid})"


def _meta_gate(key: str, value, cur_meta: dict[str, str]) -> str:
    """Why a meta op on a gated frontmatter key needs the owner: the change in plain words, old -> new."""
    cur = cur_meta.get(key)
    now = f"'{cur}'" if cur else "not set"
    if value is None or (isinstance(value, str) and not value.strip()) or value == []:
        return f"it removes the plan's {key} (currently {now})"
    if isinstance(value, str):
        target = value
    elif isinstance(value, (list, tuple)):
        target = ", ".join(str(v) for v in value)
    else:                                    # bool, int, ... : one plain value, not a list of them
        target = str(value)
    return f"it changes the plan's {key} to '{target.strip()}' (currently {now})"


def needs_proposal(path: str, ops: list[dict], source: str = "", actor: str = "", effects: dict | None = None) -> list[str]:
    """Why these ops must go through a proposal instead of being applied directly; [] when a direct apply is fine.

    Gated: edits that reopen finished work (a done/dropped node is set back, edited, gains a child or a need, or
    stops counting as done because of the edit), edits that cross into another plan (`move` with `into`),
    anything that comes from a model draft (`source` of draft/model/planner, or a planner actor), and a `meta` op
    on one of `META_GATED_FIELDS` (the plan's own switches: autonomy, flow, autosend, reviewer, assignee,
    workspace — a worker must not put a plan on autopilot, reassign its builders or point it at another board
    without the owner accepting a proposal), and any edit — such as an `undo` of a revision that set or removed
    one — that leaves a gated key's value different from what it is now (the batch is simulated and the
    plan file's frontmatter compared before and after). `effects` is a dry-run's effects dict; when None the ops
    are dry-run here (an op that doesn't apply adds nothing: the apply itself reports that)."""
    rel = svc._safe_rel(path)
    plan = load_plan(svc.VAULT, rel)
    out: list[str] = []
    src = str(source or "").strip().lower()
    if src in MODEL_SOURCES or str(actor or "").lower().startswith("planner"):
        out.append("it comes from a model draft, so the owner looks at it first")
    cur_meta = split_frontmatter(plan.files[rel])[0]
    cur_ci = {k.lower(): v for k, v in cur_meta.items()}
    # finished work, from what each op names
    added: set[str] = set()
    flagged: set[str] = set()
    keys = {"set": ("node",), "status": ("node",), "desc": ("node",), "rename": ("node",), "remove": ("node",),
            "split": ("node",), "move": ("node", "parent"), "link": ("from",), "unlink": ("from",), "add": ("parent",)}
    for i, op in enumerate(ops, 1):
        if not isinstance(op, dict):
            continue
        kind = op.get("op")
        if kind == "meta":
            mkey = str(op.get("field") or "").strip().lower()
            if mkey in META_GATED_FIELDS:
                out.append(_meta_gate(mkey, op.get("value"), cur_ci))
            continue
        for key in keys.get(kind, ()):
            ref = op.get(key)
            if not isinstance(ref, str) or ref in added:
                continue
            n = plan.nodes.get(ref) or plan.nodes.get(resolve_need(plan, ref) or "")
            if n is None or n.status not in ov.LANDED:
                continue
            reopen = kind == "status" or (kind == "set" and op.get("field") == "status")
            if reopen and op.get("value") in ov.LANDED:
                continue                                         # done -> dropped and the like: still finished
            flagged.add(n.id)
            if reopen:
                out.append(f"it reopens finished work: {_plain(n.id, plan)} is {n.status} and would become "
                           f"'{op.get('value')}'")
            else:
                out.append(f"it edits finished work: {_plain(n.id, plan)} is already {n.status} (op {i}, {kind})")
        if kind in ("add", "split"):
            kids = [op] if kind == "add" else [c for c in op.get("children") or [] if isinstance(c, dict)]
            for c in kids:
                f = c.get("fields") or {}
                if isinstance(f, dict) and isinstance(f.get("id"), str):
                    added.add(f["id"])
    # an `undo` is the other op that moves the plan's own switches: it reverts a revision's recorded text, so
    # undoeing the owner's `autonomy: off` puts the plan back on `auto`. Simulate the batch (meta ops are
    # already gated above, from the op itself) and gate every gated key whose value the edit changes.
    if any(isinstance(o, dict) and o.get("op") == "undo" for o in ops):
        try:
            ed = Editor(svc.VAULT, rel, base=None)
            for op in ops:
                ed.apply(op)
            after_ci = {k.lower(): v for k, v in split_frontmatter(ed.texts[rel])[0].items()}
            for key in META_GATED_FIELDS:
                if cur_ci.get(key, "") != after_ci.get(key, ""):
                    out.append(_meta_gate(key, after_ci.get(key) or None, cur_ci))
        except Exception:  # noqa: BLE001 - an undo that doesn't apply is reported by the apply itself
            pass
    # other plans
    try:
        others = target_plans(svc.VAULT, rel, [o for o in ops if isinstance(o, dict)])
    except OpError as e:
        others = []
        out.append(f"it names another plan that can't be opened ({e})")
    except Exception:  # noqa: BLE001 - malformed ops are reported by the apply itself
        others = []
    if others:
        out.append("it crosses into another plan: " + ", ".join(others))
    # finished work, from what the edit does to the plan (a new child under a done parent un-dones the parent)
    if effects is None:
        try:
            effects = svc.apply(rel, copy.deepcopy(ops), dry_run=True, actor="proposal-gate").get("effects") or {}
        except Exception:  # noqa: BLE001
            effects = {}
    for s in effects.get("status_changed") or []:
        if s.get("from") in ov.LANDED and s.get("to") not in ov.LANDED and s["id"] not in flagged:
            out.append(f"it reopens finished work: {_plain(s['id'], plan)} goes from {s['from']} to {s.get('to')}")
    return list(dict.fromkeys(out))


# ---------------------------------------------------------------------------------------------- impact --
def _count(n: int, word: str) -> str:
    return f"{n} {word}" + ("" if n == 1 else "s")


def impact_words(rel: str, ops: list[dict], effects: dict | None, gates: list[str] | None = None) -> list[str]:
    """What accepting does, one plain sentence per line, from a dry run's effects."""
    e = effects or {}
    try:
        plan = load_plan(svc.VAULT, rel)
    except Exception:  # noqa: BLE001
        plan = None
    lab = (lambda x: _plain(x, plan)) if plan else (lambda x: f"'{x}'")
    out: list[str] = []
    if e.get("added"):
        out.append(f"Adds {_count(len(e['added']), 'node')}: " + ", ".join(lab(x) for x in e["added"]))
    if e.get("removed"):
        out.append(f"Removes {_count(len(e['removed']), 'node')}: " + ", ".join(lab(x) for x in e["removed"]))
    for s in e.get("status_changed") or []:
        out.append(f"{lab(s['id'])} goes from {s.get('from')} to {s.get('to')}")
    if e.get("newly_ready"):
        out.append("Becomes ready to build: " + ", ".join(lab(x) for x in e["newly_ready"]))
    if e.get("no_longer_ready"):
        out.append("No longer ready to build: " + ", ".join(lab(x) for x in e["no_longer_ready"]))
    cw = e.get("critical_weight")
    if cw and cw[0] != cw[1]:
        out.append(f"The longest chain of work goes from {cw[0]} to {cw[1]}")
    w = e.get("waves")
    if w and w[0] != w[1]:
        out.append(f"The build takes {_count(w[1], 'wave')} instead of {w[0]}")
    for c in e.get("new_check_details") or []:
        out.append(f"New {c.get('severity')} on {c.get('node') or 'the plan'}: {c.get('msg')}")
    if e.get("cleared_checks"):
        out.append(f"Clears {_count(len(e['cleared_checks']), 'check problem')}")
    if not out:
        touched = sorted({str(op.get(k)) for op in ops if isinstance(op, dict) for k in ("node", "from", "parent")
                          if op.get(k)})
        out.append("Edits " + (", ".join(lab(x) for x in touched) if touched else "the plan")
                   + "; no task is added, removed or changes state")
    for g in gates or []:
        out.append("Needs your say because " + g)
    return out


# ------------------------------------------------------------------------------------------------ create --
def _dry_run(rel: str, ops: list[dict]) -> dict:
    try:
        return svc.apply(rel, copy.deepcopy(ops), dry_run=True, actor="proposal")
    except KeyError as e:
        raise ProposalError(f"These ops don't apply: an op is missing the field or task {e}") from None
    except (OpError, Conflict) as e:
        raise ProposalError(f"These ops don't apply to the plan as it stands: {e}") from None


def _hashes(rel: str, ops: list[dict]) -> dict:
    """The file hashes the ops were drafted against: the plan's files and those of any plan a move writes to."""
    base = dict(load_plan(svc.VAULT, rel).file_hashes())
    for other in target_plans(svc.VAULT, rel, ops):
        base.update(load_plan(svc.VAULT, other).file_hashes())
    return base


def create(plan: str, ops: list[dict], reason: str = "", actor: str = "cli", source: str = "manual",
           base: dict | None = None, problems: list[str] | None = None, request: str = "", node: str | None = None,
           hint: str = "", profile: str = "", raw: str = "", inbox_item: str = "", supersedes: str = "",
           now: float | None = None) -> dict:
    """Store a proposal for `ops` and write nothing to the plan. `base` is the file hashes the ops were made
    against (a draft's `base`); None means the plan as it is now. Raises ProposalError when the ops are empty or
    don't apply."""
    now = time.time() if now is None else float(now)
    rel = svc._safe_rel(plan)
    if not isinstance(ops, list) or not ops or not all(isinstance(o, dict) and o.get("op") for o in ops):
        raise ProposalError("A proposal needs a list of ops (each with an \"op\" field); there is nothing to propose")
    ops = copy.deepcopy(ops)
    res = _dry_run(rel, ops)
    reason = _clean(reason, "reason") or batch_reason(ops)
    gates = needs_proposal(rel, ops, source=source, actor=actor, effects=res.get("effects") or {})
    try:
        base = dict(base) if base else _hashes(rel, ops)
    except OpError as e:
        raise ProposalError(f"These ops don't apply to the plan as it stands: {e}") from None
    with _locked(rel) as f:
        d = _read(f)
        p = {"id": f"p{d['next']}", "status": "open", "plan": rel, "ops": ops, "reason": reason,
             "diff": res.get("diff", ""), "impact": impact_words(rel, ops, res.get("effects"), gates),
             "problems": [str(x) for x in problems or []], "gates": gates, "source": source or "manual",
             "actor": actor or "cli", "base": base, "targets": res.get("targets") or [],
             "warnings": res.get("warnings") or [], "request": request, "node": node, "hint": hint,
             "profile": profile, "raw": (raw or "")[:MAX_RAW], "inbox_item": inbox_item or "",
             "supersedes": supersedes or "", "created": now, "updated": now}
        d["next"] = int(d["next"]) + 1
        d["items"].append(p)
        _write(f, d)
    _emit("proposal.created", rel, actor, p, reason=reason[:300], source=p["source"], ops=len(ops),
          problems=len(p["problems"]), gates=gates)
    return _view(p)


def create_from_draft(plan: str, draft: dict, request: str = "", node: str | None = None, hint: str = "",
                      actor: str = "planner-draft", reason: str = "", inbox_item: str = "",
                      supersedes: str = "") -> dict:
    """A proposal from a `suggest.draft` result (its ops, `problems` and `base` come along). Refuses a draft that
    didn't come back ok or has no ops: there is nothing to accept."""
    if not draft.get("ok"):
        raise ProposalError(draft.get("error") or "The draft did not come back with ops that apply")
    if not draft.get("ops"):
        raise ProposalError("The draft is empty: the plan already covers the request")
    return create(plan, draft["ops"], reason=reason or request, actor=actor, source="draft", base=draft.get("base"),
                  problems=draft.get("problems") or [], request=request, node=node, hint=hint,
                  profile=draft.get("profile") or "", raw=draft.get("raw") or "", inbox_item=inbox_item,
                  supersedes=supersedes)


# -------------------------------------------------------------------------------------------------- reads --
def is_stale(p: dict) -> bool:
    """True when a file the proposal was made against changed (or is gone) since."""
    try:
        cur = _hashes(p["plan"], p["ops"]) if p.get("targets") else load_plan(svc.VAULT, p["plan"]).file_hashes()
    except Exception:  # noqa: BLE001 - a plan that no longer loads is certainly not what it was
        return True
    base = p.get("base") or {}
    return any(cur.get(f) != h for f, h in base.items()) or bool(set(cur) - set(base))


def _view(p: dict) -> dict:
    out = copy.deepcopy(p)
    out["who"] = journal.who_label(p.get("actor"))
    out["stale"] = p["status"] == "open" and is_stale(p)
    out["can_accept"] = p["status"] == "open" and not out["stale"] and not p["problems"]
    out["needs_override"] = bool(p["problems"]) and p["status"] == "open"
    return out


def get(plan: str, pid: str) -> dict:
    rel = svc._safe_rel(plan)
    return _view(_find(_read(proposals_file(rel)), pid))


def list_proposals(plan: str, status: str | None = None) -> list[dict]:
    """Oldest first. Default: the open ones; `status="all"` shows everything, else one status."""
    rel = svc._safe_rel(plan)
    if status not in (None, "all") and status not in STATUSES:
        raise ValueError(f"unknown status {status!r}; use one of {', '.join(STATUSES)} or all")
    items = [_view(p) for p in _read(proposals_file(rel))["items"]]
    if status is None:
        status = "open"
    return items if status == "all" else [p for p in items if p["status"] == status]


def counts(plan: str) -> dict:
    rel = svc._safe_rel(plan)
    c = {s: 0 for s in STATUSES}
    for p in _read(proposals_file(rel))["items"]:
        c[p["status"]] += 1
    return c


def preview(plan: str, pid: str) -> dict:
    """The proposal as it would land on the plan as it stands NOW: a fresh dry run (diff, impact, checks) next to
    the stored ones, whether it went stale, and whether it can be accepted (and what that needs)."""
    rel = svc._safe_rel(plan)
    p = get(rel, pid)
    out = {"proposal": p, "stale": p["stale"], "diff": p["diff"], "impact": p["impact"], "problems": p["problems"],
           "gates": p["gates"], "can_accept": p["can_accept"], "needs_override": p["needs_override"], "now": None}
    if p["status"] == "open":
        try:
            res = _dry_run(rel, p["ops"])
            out["now"] = {"diff": res.get("diff", ""), "impact": impact_words(rel, p["ops"], res.get("effects"), p["gates"])}
            out["diff"], out["impact"] = out["now"]["diff"], out["now"]["impact"]
        except ProposalError as e:
            out["stale"], out["can_accept"], out["error"] = True, False, str(e)
    return out


def annotate(plan: str, pid: str, **fields) -> dict:
    """Patch fields onto a stored proposal in place, under the store's lock (the store has no other update API:
    the intake gate records its findings with it, refine records its feedback history)."""
    rel = svc._safe_rel(plan)
    with _locked(rel) as f:
        d = _read(f)
        p = _find(d, pid)
        p.update(fields)
        p["updated"] = time.time()
        _write(f, d)
        return _view(p)


# ------------------------------------------------------------------------------------------------ decide --
def _with_reason(ops: list[dict], reason: str) -> list[dict]:
    """The ops to write: the revision's reason is the proposal's when the ops carry none of their own."""
    ops = copy.deepcopy(ops)
    if reason and not batch_reason(ops):
        ops[0]["reason"] = reason
    return ops


def accept(plan: str, pid: str, actor: str = "web", override: bool = False, note: str = "",
           now: float | None = None) -> dict:
    """Apply the proposal as ONE revision. Returns {proposal, result} (result is `service.apply`'s: `revision`,
    `diff`, `written`, `effects`...). Refuses (and the proposal stays open) when the plan changed since the base it
    was made against (StaleProposal), when it has problems and `override` isn't set, or when it's already decided.
    Nothing is written unless every op applies."""
    now = time.time() if now is None else float(now)
    rel = svc._safe_rel(plan)
    note = _clean(note, "note")
    with _locked(rel) as f:
        d = _read(f)
        p = _find(d, pid)
        _open_for_decision(p)
        if p["problems"] and not override:
            raise ProposalError(f"{pid} has {_count(len(p['problems']), 'unresolved problem')}: "
                                + "; ".join(p["problems"])[:500]
                                + ". Fix it (re-draft), or accept it anyway with an explicit override.")
        if is_stale(p):
            raise StaleProposal(can_redraft=bool(p.get("request")))
        try:
            res = svc.apply(rel, _with_reason(p["ops"], p["reason"]), base=p["base"], actor=actor)
        except Conflict:
            raise StaleProposal(can_redraft=bool(p.get("request"))) from None
        except (OpError, KeyError) as e:
            raise ProposalError(f"{pid} no longer applies to the plan, so nothing was written: {e}") from None
        p.update(status="accepted", updated=now, decided=now, decided_by=actor or "cli", rev=res.get("revision"),
                 overridden=bool(p["problems"]) and bool(override))
        if note:
            p["decision_note"] = note
        _write(f, d)
    _emit("proposal.accepted", rel, actor, p, rev=p["rev"], overridden=p["overridden"], note=note[:300])
    if p.get("inbox_item"):
        try:
            from . import inbox
            inbox.accept(rel, p["inbox_item"], note=f"proposal {pid}, revision {p['rev']}", actor=actor)
        except Exception:  # noqa: BLE001 - the plan is written; the inbox item may already be decided
            pass
    return {"proposal": copy.deepcopy(p), "result": res}


def drop(plan: str, pid: str, reason: str, actor: str = "web", now: float | None = None) -> dict:
    """Drop an open proposal. The reason is required and kept."""
    now = time.time() if now is None else float(now)
    rel = svc._safe_rel(plan)
    reason = _clean(reason, "reason", required=True)
    with _locked(rel) as f:
        d = _read(f)
        p = _find(d, pid)
        _open_for_decision(p)
        p.update(status="dropped", drop_reason=reason, updated=now, decided=now, decided_by=actor or "cli")
        _write(f, d)
    _emit("proposal.dropped", rel, actor, p, reason=reason[:300])
    return copy.deepcopy(p)


def redraft(plan: str, pid: str, actor: str = "planner-draft", runner=None) -> dict:
    """Ask the planner again for a proposal whose request was kept, against the plan as it stands now. The new
    proposal replaces the old one (which is dropped with that as its reason). Returns the new proposal."""
    from . import suggest
    rel = svc._safe_rel(plan)
    old = get(rel, pid)
    if old["status"] != "open":
        raise ProposalError(f"{pid} is already {old['status']}")
    if not old.get("request"):
        raise ProposalError(f"{pid} has no request kept to draft again from; drop it and ask for a new one")
    d = suggest.draft(rel, old["request"], old.get("node"), old.get("hint") or "", runner)
    new = create_from_draft(rel, d, request=old["request"], node=old.get("node"), hint=old.get("hint") or "",
                            actor=actor, reason=old["reason"], inbox_item=old.get("inbox_item") or "",
                            supersedes=pid)
    drop(rel, pid, f"re-drafted as {new['id']} against the changed plan", actor=actor)
    return new


MAX_FEEDBACK = 3000
INTAKE_ACTOR = "spec-writer"


def refine(plan: str, pid: str, feedback: str, actor: str = INTAKE_ACTOR, runner=None, on_state=None,
           gate: bool = True) -> dict:
    """Redraft an open intake proposal with the owner's feedback ("merge the two DNS tasks and add a rollback
    step") against the previous draft. The planner sees the same intake prompt as the first draft, the previous
    draft's ops and every piece of feedback so far, and answers with the whole revised list of ops. The new
    proposal supersedes the old one (dropped with the feedback as its reason) and carries `refinements`: the
    feedback history, oldest first. One repair round runs when the first reply does not apply; the intake gate
    (`intake.review_draft`, no critic pass) then checks the result unless `gate=False`.

    Refused, with the old draft left open and untouched: a proposal that is already decided, one that did not come
    from intake, empty feedback, and a reply that still does not apply after the repair round (the error says why).
    `on_state` is called with "refining" and then "checking" so a job can show progress. Returns the new proposal."""
    from . import intake, suggest
    from .model import load_plan as _load

    rel = svc._safe_rel(plan)
    old = get(rel, pid)
    if old["status"] != "open":
        raise ProposalError(f"{pid} is already {old['status']}; only an open draft can be refined")
    if old.get("actor") != INTAKE_ACTOR or old.get("source") != "draft" or not old.get("request"):
        raise ProposalError(f"{pid} is not an intake draft, so there is nothing to refine it against")
    fb = _clean(feedback, "feedback", limit=MAX_FEEDBACK, required=True)
    history = list(old.get("refinements") or [])
    history.append({"feedback": fb, "from": pid, "at": time.time()})
    if on_state:
        on_state("refining")

    pl = _load(svc.VAULT, rel)
    who = intake.spec_writer(pl)
    prompt = intake.refine_prompt(pl, old, [h["feedback"] for h in history])
    best: dict | None = None
    q = prompt
    for attempt in (1, 2):
        try:
            raw = suggest._ask(who, q, runner, intake.INTAKE_TIMEOUT)
        except (suggest.PlannerError, intake.registry.HermesMissing) as e:
            if best is None:
                raise ProposalError(f"the planner could not be asked, so {pid} is unchanged: {e}") from None
            break
        ops, err = suggest.extract_ops(raw)
        ops = intake.normalize_ops(ops) if ops else ops
        if ops is None:
            problems, res = [f"I could not read that as ops: {err}"], None
        elif not ops:
            problems, res = ["the reply was empty: send the whole revised plan as add ops"], None
        else:
            problems, res = suggest._check(pl, rel, ops, ignore=intake._ignored((old.get("intake") or {}).get("kind") or ""))
        cur = {"ops": ops, "raw": raw, "problems": problems, "res": res, "applies": bool(ops) and res is not None}
        if best is None or (cur["applies"], -len(cur["problems"])) >= (best["applies"], -len(best["problems"])):
            best = cur
        if not problems:
            break
        q = suggest._repair_prompt(prompt, raw, problems)
    if best is None or not best["applies"]:
        why = "; ".join(best["problems"])[:500] if best else "no reply"
        raise ProposalError(f"the refined draft did not apply, so {pid} is still open and unchanged: {why}")
    new = create(rel, best["ops"], reason=old["reason"] or old["request"], actor=actor, source="draft",
                 base=pl.file_hashes(), problems=best["problems"], request=old["request"], node=old.get("node"),
                 hint=old.get("hint") or "", profile=who, raw=best["raw"], supersedes=pid)
    new = annotate(rel, new["id"], refinements=history, **({"intake": old["intake"]} if old.get("intake") else {}))
    drop(rel, pid, f"refined as {new['id']}: {fb[:300]}", actor=actor)
    if gate:
        if on_state:
            on_state("checking")
        g = intake.review_draft(rel, new["id"], runner, critic=False)
        if g.get("ok") and g.get("proposal"):
            new = g["proposal"]
    return new
