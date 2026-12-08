"""Suggest links for a new or merged section.

When a section lands in a plan — fresh, or merged in from somewhere else — its open leaves
need ordering against the rest of the plan, and the evidence for that ordering is already in
the plan itself. `suggest` reads it out and proposes `link` ops from the open leaves under the
section to nodes OUTSIDE the section, from evidence only:

- rule 1 (hard) — the target's `new::` creates a file the leaf's `code::` names: the leaf needs
  the file to exist first, so the leaf needs the target.
- rule 2 (soft) — both name the same *existing* file — neither side `new::`s it, and where the
  plan points at a local repo, the file is actually there — and the target is earlier in the
  critical path or already active: ordering the leaf behind it is safe. Never to a done/dropped
  target.
- rule 3 — the leaf's body names the target's id or title.

What stays out, by design:
- links between nodes inside the section are the author's, so only targets outside it are
  considered — two leaves sharing a file get no link between them.
- a suggestion that would close a cycle — the target sits on the leaf's own branch (the plan's
  ancestor check), or the target already waits on the leaf, transitively (the needs check) — is
  dropped and reported, never proposed.
- a suggestion the leaf already has — a `needs::` on the leaf or any of its ancestors resolving
  to the target — is never proposed (exactly what `ops`' link op would no-op on). Transitive
  waiting does not count as already present: the direct edge is what the author sees and edits.

`examine(plan, section) -> (ops, dropped)` returns the ops worth proposing and the dropped
cycle-closers (each drop carries the `why` line the CLI reports); `suggest` returns just the
ops. The CLI's `relink` prints them and, with `--propose`, stores them as ONE proposal (actor
`relink`) through `proposals` for the owner to accept or drop — it never writes the plan.
"""
from __future__ import annotations

import re
from pathlib import Path

from . import overlays as ov
from .analysis import _anchors, _overlap, _transitive, analyse
from .model import Plan, effective_repo, resolve_need

# "Already active", the way the service counts it: work already in flight (or done, awaiting
# the owner) is ahead of the schedule, so ordering the leaf behind it is safe.
_ACTIVE = ("active", "review")


def suggest(plan: Plan, section: str) -> list[dict]:
    """Suggested link ops ``{"op": "link", "from": leaf, "to": target, "reason": ...}`` for the
    open leaves under `section`; see the module docstring for the rules and the filters."""
    ops, _ = examine(plan, section)
    return ops


def examine(plan: Plan, section: str) -> tuple[list[dict], list[dict]]:
    """The same as `suggest`, plus the candidates dropped because they would close a cycle:
    ``{"from": leaf, "to": target, "why": ...}``. Both lists are in stable (plan) order."""
    if section not in plan.nodes:
        raise ValueError(f"unknown task or section '{section}'")
    an = analyse(plan)
    leaves = [l for l in plan.leaves(section) if l not in an.finished]
    targets = [t for t in plan.nodes
               if t != section and t != plan.root and section not in plan.ancestors(t)]
    ops: list[dict] = []
    dropped: list[dict] = []
    for l in sorted(leaves, key=lambda x: plan.nodes[x].order):
        for t in sorted(targets, key=lambda x: plan.nodes[x].order):
            rule, detail, extra = _evidence(plan, an, l, t)
            if rule is None:
                continue
            why = _cycle_reason(plan, an, l, t)
            if why:
                dropped.append({"from": l, "to": t, "why": why})
                continue
            if _already_present(plan, l, t):
                continue
            ops.append({"op": "link", "from": l, "to": t,
                        "reason": _reason(plan, l, t, rule, detail, extra)})
    return ops, dropped


# ---- evidence ---------------------------------------------------------------


def _evidence(plan, an, l, t):
    """The strongest rule that fires for open leaf `l` needing target `t`
    (``(rule, detail, extra)``; ``(None, "", "")`` when nothing does): rule 1 (the target's
    `new::` creates a file the leaf's `code::` names) beats rule 2 (the same existing file, and
    the target ahead of the schedule) beats rule 3 (the body names the target)."""
    n_t = plan.nodes[t]
    # rule 1 (hard)
    created = _overlap(_anchors(plan, l), n_t.fl("new"))
    if created:
        return 1, ", ".join(created), ""
    # rule 2 (soft)
    if t not in an.finished:
        shared = [f for f in _overlap(_anchors(plan, l), _anchors(plan, t))
                  if _existing(plan, l, t, f)]
        if shared:
            order = _order_ahead(plan, an, l, t)
            if order:
                return 2, ", ".join(shared), order
    # rule 3
    named = _body_names(plan, l, t)
    if named:
        return 3, named, ""
    return None, "", ""


def _existing(plan, l, t, f) -> bool:
    """Whether the shared anchor is an existing file: neither side is creating it (a `new::`
    on either side), and — where the plan points at a local repo — the file is actually there
    (at the plan's base ref). With no local repo the `new::` markers are the only evidence."""
    new = {x.rstrip("/") for x in plan.nodes[l].fl("new")}
    new |= {x.rstrip("/") for x in plan.nodes[t].fl("new")}
    if f in new:
        return False
    repos = {r for r in (effective_repo(plan, l), effective_repo(plan, t))
             if r and Path(r).is_dir()}
    ref = ov.plan_base_ref(plan.meta)
    return all(ov.anchor_exists_at(r, f, ref) for r in sorted(repos))


def _order_ahead(plan, an, l, t) -> str:
    """Why the target's work is ahead of the leaf's: "earlier in the critical path" (an open
    leaf of the target sits before the leaf on the plan's critical path), or "already active".
    '' when neither — then rule 2 stays silent: a shared file with no ordering evidence is a
    note, not a link."""
    if l in an.critical:
        idx = an.critical.index(l)
        if any(x in an.critical and an.critical.index(x) < idx for x in plan.leaves(t)):
            return "earlier in the critical path"
    if an.eff_status.get(t) in _ACTIVE:
        return "already active"
    return ""


def _body_names(plan, l, t) -> str:
    """What the leaf's body names on the target: its id (word-boundary, the exact case an id
    carries) or its title (word-boundary, any case — a title inside another word is not a
    naming, 'API' does not name the target inside 'rapidly'). '' when the body names neither."""
    body = plan.nodes[l].desc
    n = plan.nodes[t]
    if n.id and re.search(rf"\b{re.escape(n.id)}\b", body):
        return f"the id '{n.id}'"
    if n.title and re.search(rf"\b{re.escape(n.title)}\b", body, re.IGNORECASE):
        return f"the title '{n.title}'"
    return ""


# ---- filters ----------------------------------------------------------------


def _cycle_reason(plan, an, l, t) -> str:
    """Why proposing `l -> t` would close a cycle ('' when it would not): the plan's own
    ancestor check first (a target on the leaf's own branch — linking to it is a self-loop),
    then the needs graph (the target already waits on the leaf, transitively)."""
    n_l, n_t = plan.nodes[l], plan.nodes[t]
    if t in plan.ancestors(l):
        return f"would close a cycle: {n_t.title} is an ancestor of {n_l.title} (its own branch)"
    if l in plan.ancestors(t):
        return f"would close a cycle: {n_t.title} sits under {n_l.title} (its own branch)"
    for x in plan.leaves(t):
        if l in _transitive(an.deps, x):
            return (f"would close a cycle: {n_t.title} already waits on {n_l.title} "
                    f"(transitively), so the link would loop")
    return ""


def _already_present(plan, l, t) -> bool:
    """Whether the leaf already has the link: a `needs::` on it (or any of its ancestors) that
    resolves to the target — what `ops`' link op would no-op on. Transitive waiting does not
    count: the direct edge is what the author sees and edits."""
    for holder in [l] + plan.ancestors(l):
        if any(resolve_need(plan, tok) == t for tok in plan.nodes[holder].fl("needs")):
            return True
    return False


# ---- wording ----------------------------------------------------------------


def _reason(plan, l, t, rule, detail, extra) -> str:
    n_l, n_t = plan.nodes[l], plan.nodes[t]
    if rule == 1:
        return f"rule 1 (hard): {n_t.title}'s new:: creates {detail}, which {n_l.title}'s code:: names"
    if rule == 2:
        return (f"rule 2 (soft): {n_l.title} and {n_t.title} both name {detail} "
                f"(existing); {n_t.title} is {extra}")
    return f"rule 3: {n_l.title}'s body names {detail}"
