"""Intake: a goal paragraph becomes a drafted plan (Phase 3b).

`plangraph new <vault-path> --goal "<paragraph>"` creates the plan file with
`service.create_plan` (frontmatter `autosend: false`, plus `repo_host:` and
`spec_writer:` when given), then asks the plan's spec writer for its whole body.
The one-shot call is the same shape as `suggest.draft`'s (`suggest._ask` with an
injectable runner): the prompt carries the `plangraph-planner` skill's method,
the survey pack (the repo's file list for a plan with no repo or no map), the
goal, and the instruction to reply with a JSON list of `add` ops only. The ops
become a proposal (`proposals.create_from_draft`, actor `spec-writer`): intake
never writes plan nodes itself, so the plan keeps only its goal until the owner
accepts the draft. A path that already exists is refused before any model call,
and a reply with no parseable ops leaves the plan with its goal and no proposal.

Before the owner sees the draft it goes through the intake gate (`review_draft`):
the stored proposal's ops are dry-applied in memory and analysed, one repair round
goes back to the spec writer when a watch-set check fires (the result supersedes
the proposal), and one critic pass runs afterwards with its findings' ids recorded
on the proposal. A draft that is still dirty is stored anyway with its remaining
findings listed, never silently dropped; a critic that cannot run leaves the
checked proposal in place.
"""
from __future__ import annotations

import copy
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

from . import analysis
from . import context_sources
from . import critique
from . import journal
from . import registry
from . import service as svc
from . import survey
from . import system
from . import suggest
from .model import load_plan
from .ops import Conflict, Editor, OpError
from . import proposals
from .proposals import (ProposalError, create, create_from_draft, drop, get)

Runner = suggest.Runner
ACTOR = "spec-writer"
NO_HERMES_DRAFT = ("drafting a plan needs Hermes Agent; without it, copy the example plan "
                   "(first-plan.md in your plans folder, or examples/first-plan.md in the source) and edit it")
PACK_BUDGET = 6000
NOTES_BUDGET = 6000          # chars of vault notes folded into one intake prompt
MAX_NOTES = 8                # note files per request
MAX_ANSWERS = 8
KINDS = ("software", "project", "research")
# Intake asks the planner role (Settings > Plan writer); the reviewer role is the other profile the form's picker may name.
INTAKE_PROFILE = "planner"
INTAKE_CRITIC = "reviewer"
INTAKE_PROFILES = ("planner", "reviewer")           # what the form's picker may name
from . import settings as _settings  # noqa: E402


def _exists(name: str) -> bool:
    try:
        return bool(name) and registry.load_profile(name) is not None
    except Exception:  # noqa: BLE001 - an unreadable Hermes home means the profile is not there
        return False


def available_profiles() -> list[str]:
    """The picker's profiles that really exist in Hermes, in the order planner, reviewer."""
    return [n for n in INTAKE_PROFILES if _exists(n)]


def default_profile() -> str:
    """Who writes a plan (and criticises the draft) when nothing was asked for: Settings > Plan writer when that
    profile exists, else the first of planner, reviewer that does. When none exists the old name comes back;
    `suggest._ask` then says plainly what to run (`plangraph hermes setup`)."""
    want = str(_settings.role("spec_writer") or "").strip()
    if want and _exists(want):
        return want
    return next(iter(available_profiles()), INTAKE_PROFILE)
INTAKE_TIMEOUT = int(_settings.get("limits.intake_timeout"))  # Settings > Limits; the env var still wins   # seconds per model call
SKILL_PATH = Path(__file__).resolve().parent / "hermes_assets" / "skills" / "plangraph-planner" / "SKILL.md"

# The checks the gate watches: a draft that reaches the owner is held for one repair round
# when any of these fires on it. `unknown-value` is the code the unknown-meta check actually
# emits (analysis._unknown_meta_checks); `spans-components` fires once the system-map
# checks land.
GATE_CHECKS = ("prose-accept", "too-big", "late-playable", "ui-unseen", "research-unused",
               "unknown-meta", "unknown-value", "repo-elsewhere", "spans-components")


# Work that is done by people, not by code workers: plain-language `you:` accept lines are the right check
# ("deposit refund received"), there is no UI to see and no repo to anchor on, so the code-shaped checks are not
# repair-worthy (they would push the spec writer toward fake runnable checks) and are not shown as findings.
CODE_ONLY_CHECKS = ("prose-accept", "ui-unseen", "repo-elsewhere", "spans-components", "late-playable", "empty-needs")
# `empty-needs` is suggest._screen's rule that every new task names what it builds on: a first step of real-world
# work ("record the router settings") legitimately waits on nothing.


def gate_checks(kind: str = "") -> tuple:
    """The watch-set for a draft of this kind: everything for software (or no kind), minus the code-shaped
    checks for a project or research plan."""
    return GATE_CHECKS if kind not in ("project", "research") else tuple(c for c in GATE_CHECKS if c not in CODE_ONLY_CHECKS)


def _ignored(kind: str) -> tuple:
    """The check codes a draft of this kind is not repaired for (the code-shaped ones for a project or research plan)."""
    # no-test-line is a fact about the repo (intake writes `test:` itself, or no runner was found), not the draft
    return (CODE_ONLY_CHECKS if kind in ("project", "research") else ()) + ("no-test-line",)


def _check_counts(checks: list[dict], kind: str = "") -> dict:
    """The draft's warn/error checks counted by check name: {code: {warnings, errors}}. A project or research
    draft leaves out the code-shaped checks (CODE_ONLY_CHECKS): they do not apply to it."""
    counts: dict = {}
    skip = (CODE_ONLY_CHECKS if kind in ("project", "research") else ()) + ("no-test-line",)
    for c in checks:
        if c.get("severity") not in ("warn", "error") or c.get("code") in skip:
            continue
        e = counts.setdefault(str(c.get("code") or "?"), {"warnings": 0, "errors": 0})
        e["warnings" if c.get("severity") == "warn" else "errors"] += 1
    return counts


def _gate_findings(checks: list[dict], kind: str = "") -> list[dict]:
    """The watch-set checks (for the draft's kind) that fired on the draft (warn or error), in analysis order."""
    watch = gate_checks(kind)
    return [c for c in checks if c.get("code") in watch and c.get("severity") in ("warn", "error")]


def _finding_line(c: dict) -> str:
    """One finding as a person reads it: the check, its severity, where it sits, the message."""
    where = c.get("node") or "the plan"
    if c.get("code") == "repo-missing":    # the form can make the folder; say so in the owner's words
        return (f"repo-missing [{c.get('severity')}] on {where}: the project folder does not exist yet. "
                "Create it from the New plan form (New repo), or run git init in it, then accept")
    return f"{c.get('code')} [{c.get('severity')}] on {where}: {c.get('msg')}"


def _finding_ids(ops: list[dict]) -> list[str]:
    """The node ids the critic's findings name: the node an add/split creates, the node the rest target."""
    ids: list[str] = []
    for op in ops or []:
        if not isinstance(op, dict):
            continue
        f = op.get("fields") or {}
        nid = f.get("id") if isinstance(f, dict) else None
        if not nid:
            nid = op.get("node") or op.get("from")
        if nid and nid not in ids:
            ids.append(str(nid))
    return ids


def draft_summary(rel: str, ops: list[dict]) -> str:
    """One plain line on what a draft would make: sections, tasks, and how many of those are the owner's
    (a decision, a check of theirs, anything owned by them, a task with a `you:` accept line). Empty when
    the draft cannot be read back (the summary is a courtesy, never a reason to fail)."""
    try:
        plan, _ = _checked_plan(rel, ops)
        from .analysis import owner_held
        sections = [n for n in plan.walk() if n.id != plan.root and n.children]
        tasks = [n for n in plan.walk() if n.id != plan.root and not n.children]
        yours = [n for n in tasks
                 if n.kind in ("decision", "gate", "milestone") or owner_held(n.f("owner"))
                 or any(l.strip().lower().startswith("you:") for l in n.fl("accept"))]
    except Exception:  # noqa: BLE001
        return ""
    s = lambda n, w: f"{n} {w}" + ("" if n == 1 else "s")  # noqa: E731
    mine = f"{len(yours)} of them yours" if len(yours) != 1 else "1 of them yours"
    if not yours:
        mine = "none of them yours"
    return f"The draft has {s(len(sections), 'section')} and {s(len(tasks), 'task')}, {mine}."


def _checked_plan(rel: str, ops: list[dict]):
    """The plan the ops would make: applied in memory over the plan's files (ops.Editor's texts,
    the dry apply proposals._dry_run relies on), then analysed. Writes nothing."""
    ed = Editor(svc.VAULT, rel, base=None)
    for op in ops:
        ed.apply(op)
    plan = load_plan(svc.VAULT, rel, reader=lambda r: ed.texts.get(r))
    return plan, analysis.analyse(plan)


def _op_label(op) -> str:
    """A critic op in a few words, for the note on what was dropped."""
    if not isinstance(op, dict):
        return "an op that is not an object"
    kind = str(op.get("op") or "?")
    where = op.get("node") or op.get("from") or op.get("parent") or op.get("id") or ""
    to = f" -> {op['to']}" if op.get("to") else ""
    return f"{kind} {where}{to}".strip()


def _first_failing(rel: str, base_ops: list[dict], keep: list[dict]) -> int:
    """Index of the first op in `keep` whose addition makes `base_ops + keep[:i+1]` stop applying (the last one
    when each prefix applies, which cannot happen after the whole set failed)."""
    for i in range(len(keep)):
        try:
            _checked_plan(rel, base_ops + keep[:i + 1])
        except (OpError, Conflict):
            return i
    return len(keep) - 1


def _fold_critic(rel: str, final: dict, kind: str, out: dict, runner) -> tuple[dict, list[str]]:
    """One critic pass over the DRAFT (applied in memory), by `INTAKE_CRITIC` - never the plan's own `critic:`
   . Its edits are folded into the one draft: the draft's ops plus the critic's, as a
    single proposal that supersedes the checked draft, with the ids the critic touched listed on it
    (`critic_findings`). A critic that fails, or whose edits do not apply on top of the draft, leaves the
    checked draft as it is and says why in `out["critic_error"]`. Returns (the proposal to show, the ids)."""
    try:
        draft_plan_, _ = _checked_plan(rel, final["ops"])
    except (OpError, Conflict) as e:
        out["critic_error"] = f"the critic could not read the draft: {e}"
        return final, []
    c = critique.run(rel, runner=runner, kind=kind, plan=draft_plan_, profile=default_profile(), store=False,
                     timeout=INTAKE_TIMEOUT)
    out["critic"] = c
    if c.get("error"):
        out["critic_error"] = c["error"]
        return final, []
    extra = normalize_op_shape(normalize_ops(c.get("ops") or []))
    if not extra:
        return final, []
    # apply the critic's edits one at a time on top of the draft: the ones that fit are kept, the ones that do not
    # are counted and said (a single bad op must not throw away the rest, and must never read as "clean")
    plan0 = load_plan(svc.VAULT, rel)
    keep: list[dict] = []
    why: list[str] = []

    def _drop(op, reason: str) -> None:
        why.append(f"{_op_label(op)}: {reason}")

    # an op that points a task at itself can never apply: say so and move on, the rest are judged on their own
    candidates: list[dict] = []
    for op in extra:
        if isinstance(op, dict) and op.get("op") == "link" and op.get("from") and op.get("from") == op.get("to"):
            _drop(op, "a task cannot depend on itself")
        else:
            candidates.append(op)
    for op in candidates:
        try:
            problems, res = suggest._check(plan0, rel, final["ops"] + keep + [op], ignore=_ignored(kind))
        except Exception as e:  # noqa: BLE001 - one malformed op must not take the others down with it
            _drop(op, f"{type(e).__name__}: {e}")
            continue
        if res is None:
            _drop(op, problems[0] if problems else "does not apply")
        else:
            keep.append(op)
    # the kept ops were each checked on top of the ones before them; confirm the whole set, and if it still
    # does not read as one plan, drop the op that breaks it rather than the lot
    while keep:
        try:
            _checked_plan(rel, final["ops"] + keep)
            break
        except (OpError, Conflict) as e:
            bad = _first_failing(rel, final["ops"], keep)
            _drop(keep.pop(bad), str(e))
    out["critic_unapplied"] = len(why)
    if why:
        out["critic_error"] = (f"the reviewer's changes did not apply on top of the draft ({len(why)} of {len(extra)}; "
                               f"the other {len(extra) - len(why)} were kept): " + "; ".join(why)[:600])
    if not keep:
        return final, []
    extra = keep
    combined = final["ops"] + extra
    try:
        newp = create(rel, combined, reason=final.get("reason") or final.get("request") or "intake draft",
                      actor=ACTOR, source="draft", base=final["base"], problems=final.get("problems") or [],
                      request=final.get("request") or "", node=final.get("node"), profile=final.get("profile") or "",
                      raw=final.get("raw") or "", supersedes=final["id"])
    except ProposalError as e:
        out["critic_error"] = f"the critic's changes could not be stored, so the draft is unchanged: {e}"
        return final, []
    carry = {k: final[k] for k in ("intake", "refinements") if final.get(k)}
    if carry:
        newp = proposals.annotate(rel, newp["id"], **carry)
    drop(rel, final["id"], reason=f"folded with the critic's changes into proposal {newp['id']}", actor=ACTOR)
    out["superseded"] = out["superseded"] or final["id"]
    ids = _finding_ids(extra)
    # a critic that added a task with a typed problem should not hide it: the counts are recomputed on the whole
    try:
        _, a = _checked_plan(rel, combined)
        out["check_counts"] = _check_counts(a.checks, kind)
        out["findings"] = [_finding_line(x) for x in _gate_findings(a.checks, kind)]
    except (OpError, Conflict):
        pass
    return newp, ids


def _annotate(rel: str, pid: str, **fields) -> dict:
    """Record the gate's fields on a stored proposal (proposals.annotate: the store has no update API)."""
    return proposals.annotate(rel, pid, **fields)


def review_draft(path: str, pid: str, runner: Runner | None = None, *, critic: bool = True) -> dict:
    """The intake gate: check the stored draft, repair it once, then run one critic pass.

    The proposal's ops are dry-applied into an in-memory plan and analysed (analysis.analyse
    over the ops.Editor output); warnings and errors are counted by check name
    (`check_counts`). If any watch-set check (GATE_CHECKS) fired, one repair round goes back
    to the spec writer with those findings and the result supersedes the proposal
    (proposals.create(..., supersedes=pid)). A draft that is still dirty afterwards is stored
    anyway, with its remaining findings listed on the proposal - never silently dropped.
    Then one critic pass (critique.run) runs and its findings' ids are recorded on the
    proposal. A critic that cannot run (missing profile) leaves the checked proposal in
    place and reports the critic's error. The plan file is never written by the gate.

    Returns {ok, plan, proposal, superseded, repaired, check_counts, findings, critic,
    critic_error, repair_error, error, seconds}.
    """
    t0 = time.time()
    rel = svc._safe_rel(path)
    out: dict = {"ok": False, "plan": rel, "proposal": None, "superseded": "", "repaired": False,
                 "check_counts": {}, "findings": [], "critic": None, "critic_error": "",
                 "repair_error": "", "error": "", "seconds": 0.0}

    def _close() -> dict:
        out["seconds"] = round(time.time() - t0, 1)
        return out

    p = get(rel, pid)
    if p["status"] != "open":
        out["error"] = f"proposal {pid} is already {p['status']}; only an open draft can be checked"
        return _close()
    plan = load_plan(svc.VAULT, rel)
    who = spec_writer(plan)
    kind = (p.get("intake") or {}).get("kind") or ""

    try:
        _, a = _checked_plan(rel, p["ops"])
    except (OpError, Conflict) as e:
        out["error"] = f"the draft's ops no longer apply to the plan as it stands: {e}"
        return _close()
    counts = _check_counts(a.checks, kind)
    findings = _gate_findings(a.checks, kind)
    out["check_counts"], out["findings"] = counts, [_finding_line(c) for c in findings]

    final = p
    if findings:
        # one bounded repair round: the spec writer fixes the findings, nothing more. A None
        # runner falls back to suggest._run_hermes inside _ask, the way plangraph new calls it.
        # A call that fails (planner missing or down) leaves the stored draft as it is: a draft
        # kept for warnings alone must still reach the owner.
        try:
            raw2 = suggest._ask(who, suggest._repair_prompt(build_prompt(plan, p.get("request") or "", p.get("intake")),
                                                           p.get("raw") or "", out["findings"]), runner, INTAKE_TIMEOUT)
        except (registry.HermesMissing, suggest.PlannerError) as e:
            out["repair_error"] = str(e)
        else:
            ops2, err2 = suggest.extract_ops(raw2)
            ops2 = normalize_ops(ops2)
            if ops2:
                problems2, res2 = suggest._check(plan, rel, ops2, ignore=_ignored(kind))
            else:
                problems2, res2 = [f"I could not read that as ops: {err2}"], None
            if ops2 and res2 is not None and not problems2:
                _, a2 = _checked_plan(rel, ops2)
                counts2 = _check_counts(a2.checks, kind)
                findings2 = _gate_findings(a2.checks, kind)
                try:
                    newp = create(rel, ops2,
                                  reason=f"intake-gate repair round for {pid}: " + "; ".join(out["findings"])[:800],
                                  actor=ACTOR, source="draft", base=p["base"],
                                  problems=[_finding_line(c) for c in findings2],
                                  request=p.get("request") or "", node=p.get("node"),
                                  profile=who, raw=raw2, inbox_item=p.get("inbox_item") or "",
                                  hint=p.get("hint") or "", supersedes=pid)
                except ProposalError as e:
                    out["error"] = f"the repair round came back usable, but it could not be stored: {e}"
                    return _close()
                carry = {k: p[k] for k in ("intake", "refinements") if p.get(k)}
                if carry:
                    newp = proposals.annotate(rel, newp["id"], **carry)
                drop(rel, pid, reason=f"superseded by the intake-gate repair round: proposal {newp['id']}",
                     actor=ACTOR)
                final = newp
                counts, findings = counts2, findings2
                out["check_counts"], out["findings"] = counts, [_finding_line(c) for c in findings]
                out["superseded"], out["repaired"] = pid, True
    critic_ids: list[str] = []
    if critic:
        final, critic_ids = _fold_critic(rel, final, kind, out, runner)
    # a still-dirty draft is stored anyway with its remaining findings listed, never silently dropped
    counts, findings_txt = out["check_counts"], out["findings"]
    # the gate's findings cover the checks it watches; every other error and warning still true of the final
    # ops is not in them, so it is read again with the gate's codes ignored: a kept draft keeps all of them,
    # once each, next to the gate findings. If that re-read fails, what the stored proposal already says stands.
    extra: list[str] = []
    try:
        extra, _e, _w, _r = suggest._check_parts(plan, rel, final["ops"],
                                                 ignore=_ignored(kind) + gate_checks(kind))
    except Exception:  # noqa: BLE001 - the gate's findings already say what it saw
        extra = list(final["problems"])
    # what the critic pass came to, in a form the review step can say honestly: it never reads as clean when the
    # reviewer's notes were thrown away (`critic_unapplied` counts them; `critic_error` says why)
    _annotate(rel, final["id"], check_counts=counts, critic_findings=critic_ids, critic_by=default_profile() if critic else "",
              critic_unapplied=int(out.get("critic_unapplied") or 0),
              critic_error=(out["critic_error"] or "")[:700],
              problems=list(dict.fromkeys(findings_txt + extra)))
    out["ok"] = True
    out["proposal"] = get(rel, final["id"])
    journal.emit("plan.intake_checked", rel, ACTOR, profile=who, repaired=out["repaired"],
                 superseded=out["superseded"], checks=out["check_counts"],
                 findings=len(out["findings"]), critic=(out["critic"] or {}).get("profile", ""),
                 critic_proposal=((out["critic"] or {}).get("proposal") or {}).get("id", ""),
                 critic_error=out["critic_error"], seconds=out["seconds"])
    return _close()


_INSTRUCTION_HEAD = (
    "INSTRUCTION\n"
    "Reply with ONLY a JSON list of `add` ops - no prose, no markdown fences, no other ops.\n"
    "The plan file already has its goal as the root node: use `parent: \"root\"` for the top level.\n"
    "Every op looks like {\"op\": \"add\", \"parent\": ..., \"title\": \"short plain title\", \"fields\": {...}, "
    "\"desc\": \"the body text\"}: `title` and `desc` sit at the top of the op, never inside `fields`.\n"
    "1. Decisions first - one node per choice only the owner can make (at most 5; none if the goal "
    "hinges on nothing): `fields` with a unique kebab-case `id`, `kind: \"decision\"`, `size: \"S\"`, "
    "`owner: \"you\"`, and `option` as a list of 2-3 lines, each naming one choice and its tradeoff; "
    "the node's body states the question. A question the owner already answered above is not a decision: "
    "build the answer into the tasks.\n"
    "2. Then the sections - one `##` per phase of the goal, each with a unique kebab-case `id` in `fields`.\n")

_INSTRUCTION_TAIL = {
    "software": (
        "3. Then the tasks under their sections - `kind: \"task\"`, `size` \"S\" or \"M\", `code` naming real "
        "files from the context above (at most 3; a file the task creates goes in `new` too; a task that adds tests "
        "to an existing test file lists that test file in `code` too), at least one "
        "typed `accept` line (run:/file:/screen:/you:), and `needs` naming every node whose output the task "
        "builds on, so it cannot start early. Give a task `role` in fields when another role fits it better "
        "than the builder; leave it out for builder work; use only the role names listed.\n"
        "Put the exact function names, signatures and behaviour in each task's `desc`: the body is the "
        "worker's only spec. Never make an environment check (is Python installed, which version, is a tool "
        "available) a task, and never the root of the build chain: a chat assistant cannot look at the owner's "
        "machine. Fold it into the first builder task's accept line, or make it a `you` task when only the owner "
        "can know. The first builder task is the one with no `needs`: when the repo is new or empty it scaffolds "
        "the project (the package folder, one config file, one passing smoke test: at most 3 files, and none "
        "that a later task also edits) and every other builder task needs it. "
        "The draft may also include `kind: \"research\"` tasks for open questions that "
        "must be answered before code is written (`size` \"S\", a `finding` line is added when done); keep "
        "them few, and still prefer real `code` anchors for everything that builds. "
        "A task with `screen:` accept lines is judged against the preview page, so it `needs` every task that "
        "creates a file that page loads (its stylesheet, its scripts, the page itself): never run it in parallel "
        "with them, or the page 404s on files that do not exist yet. To run Node tests write `node --test` or a "
        "glob like `node --test tests/*.test.js`, never a directory (`node --test tests/` fails on Node 24). "
        "Use only `root` or node ids your own earlier ops create. "
        "Shape (the plangraph-planner method): a choice only the owner can make is a `decision` node, an open "
        "technical unknown is a `research` task a build task `needs`; cut the work into vertical slices so something "
        "runnable exists within the first three buildable tasks; one task is one behaviour a test can prove, with at "
        "most 3 files; every `code` file is real or also listed in `new`; every `accept` line is typed and checks "
        "that task only."),
    "project": (
        "3. Then the tasks under their sections - `kind: \"task\"`, `size` \"S\" or \"M\", at least one typed "
        "`accept` line, and `needs` naming every node that must be finished first, so the order is real. "
        "This is real-world work, not code: no `code` line is needed. Make each task one concrete step a "
        "person or a script can do in one sitting, say in its `desc` who does it (`owner` in `fields` when it "
        "is the owner), when it must happen if the goal gives a date, and exactly how to tell it worked. "
        "Accept lines are checks someone can really do: `you: <what to look at or try, and what result "
        "means done>` for anything physical or by eye, or `run: <shell command>` for anything a machine "
        "can test. Include one rollback or fallback task for any change that could lock the owner out of "
        "something, and a final verification section. The draft may also include `kind: \"research\"` tasks "
        "for open questions (`size` \"S\", a `finding` line is added when done) - what to find out before "
        "a step can be chosen or done.\n"
        "Use only `root` or node ids your own earlier ops create."),
    "research": (
        "3. Then the tasks under their sections - `kind: \"research\"` for each question to answer "
        "(`size` \"S\", a `finding` line is added when done) and `kind: \"task\"` for synthesis steps. "
        "Each research node's `desc` names the question, the sources to try (named files, sites, people), "
        "and what answer would settle it; its `accept` is `file: <note path> exists` for the findings note. "
        "Tasks that act on a finding `needs` it. End with a decision node (owner: you) that weighs the "
        "findings and picks a direction, and a task that writes the summary note. No `code` line is needed "
        "unless the research reads a repo.\n"
        "Use only `root` or node ids your own earlier ops create."),
}

WHO_GUIDANCE = (
    "WHO: every task and decision gets `who` in `fields`, one of `you`, `agent`, `researcher`, `builder`. "
    "`you` = only a person can do it (something physical, a login, a phone call, a choice; every decision is `you`). "
    "`agent` = the owner's own assistant can do it from their notes, files and machines (look something up in their "
    "notes, check a setting on their computer, summarise, draft): prefer `agent` for any task that needs the owner's "
    "machines or notes. `researcher` = a lookup on public information that needs none of the owner's private context "
    "(prices, opening hours, how-tos, comparing products). `builder` = changes code in the plan's repo; use it only "
    "when the plan has a repo, and give those tasks real `code`. Do not use `builder` for anything else.")

# the old name kept: software is the default shape
INSTRUCTION = _INSTRUCTION_HEAD + _INSTRUCTION_TAIL["software"] + "\n" + WHO_GUIDANCE

NO_REPO_NOTE = {
    "software": ("There is no repo yet: this is new code. Do not ask about an existing codebase, repo layout or "
                 "tests; ask what it should do, for whom, and where it will run."),
    "project": ("This is not a code plan. Do not ask about repos, code, tests or software; ask about people, "
                "dates, money, places and what 'done' looks like."),
}

KIND_GUIDANCE = {
    "software": ("KIND: software. This plan builds or changes code. Anchor every task on real files, give "
                 "runnable `run:` accept lines, and make something visible or runnable early."),
    "project": ("KIND: project. This plan is real-world work - steps a person (and sometimes a script) does. "
                "There may be no repo at all. Think in owners, order, dates and checks you can do by hand."),
    "research": ("KIND: research. This plan finds something out. Think in questions, where to look, what "
                 "counts as an answer, a findings note, and a decision at the end."),
}


def _norm_kind(kind: str) -> str:
    k = (kind or "").strip().lower()
    if k and k not in KINDS:
        raise ValueError(f"kind must be one of {', '.join(KINDS)}")
    return k


def instruction(kind: str = "") -> str:
    return (_INSTRUCTION_HEAD + _INSTRUCTION_TAIL.get(_norm_kind(kind) or "software", _INSTRUCTION_TAIL["software"])
            + "\n" + WHO_GUIDANCE)


def infer_kind(kind: str = "", repo: str = "") -> str:
    """The plan's shape when the owner is not asked: an explicit (old) kind still counts, else a repo means
    software and no repo means project."""
    return _norm_kind(kind) or ("software" if (repo or "").strip() else "project")


# ------------------------------------------------------------------------------------------ notes, answers --
def read_notes(paths: list[str] | None, budget: int = NOTES_BUDGET) -> tuple[str, list[str]]:
    """The vault notes the owner pointed at, as one prompt block: (text, the vault-relative paths used).

    Each path is vault-relative and a `.md` file; one that resolves outside the vault, is not markdown
    or does not exist raises ValueError (the API answers 400 before any model call). The block is capped
    at `budget` characters in total: later notes shrink or drop, a note that was cut says so."""
    root = svc.VAULT.resolve()
    chosen: list[tuple[str, Path]] = []
    for raw in (paths or [])[:MAX_NOTES]:
        raw = str(raw or "").strip()
        if not raw:
            continue
        f = (root / raw.lstrip("/")).resolve() if not Path(raw).is_absolute() else Path(raw).resolve()
        if root not in f.parents or f.suffix.lower() != ".md":
            raise ValueError(f"note {raw!r} must be a .md file inside the vault")
        if not f.is_file():
            raise ValueError(f"note {raw!r} does not exist in the vault")
        chosen.append((str(f.relative_to(root)), f))
    parts: list[str] = []
    used: list[str] = []
    left = budget
    for rel, f in chosen:
        if left <= 200:
            break
        try:
            text = f.read_text(encoding="utf-8", errors="replace").strip()
        except OSError:
            continue
        share = max(200, left // max(1, len(chosen) - len(used)))
        cut = len(text) > share
        body = text[:share] + ("\n[... note cut here]" if cut else "")
        parts.append(f"--- {rel}\n{body}")
        used.append(rel)
        left -= len(body)
    return "\n\n".join(parts), used


def clean_answers(answers) -> list[dict]:
    """The owner's answers as [{q, a}], blanks dropped, long text trimmed; anything else is ignored."""
    out: list[dict] = []
    for a in answers or []:
        if not isinstance(a, dict):
            continue
        q, ans = str(a.get("q") or "").strip()[:300], str(a.get("a") or "").strip()[:800]
        if q and ans:
            out.append({"q": q, "a": ans})
    return out[:MAX_ANSWERS]


def _intake_block(intake: dict | None) -> str:
    """The kind guidance, the owner's answers and their notes, as the prompt carries them."""
    intake = intake or {}
    parts: list[str] = []
    if intake.get("kind"):
        parts.append(KIND_GUIDANCE[intake["kind"]])
        if intake["kind"] == "software" and (not (intake.get("repo") or "").strip() or intake.get("new_repo")):
            parts.append("There is no code yet (a new repo, empty but for a README): the first builder task scaffolds the "
                         "project with at most 3 small files (no file a later task edits), the rest need it, and every file the code "
                         "will create goes in `new` and `code`. "
                         "Do not start with a task that checks the owner's machine.")
    if intake.get("answers"):
        parts.append("THE OWNER ALREADY ANSWERED THESE (treat as decided; do not turn them into decisions):\n"
                     + "\n".join(f"- {a['q']} -> {a['a']}" for a in intake["answers"]))
    if intake.get("notes_text"):
        parts.append("NOTES THE OWNER POINTED AT (background; use what is relevant):\n" + intake["notes_text"])
    if intake.get("context_text"):
        parts.append("WHAT THE OWNER'S OWN NOTES SAY RIGHT NOW (background about their situation, people and dates; "
                     "use what is relevant, do not copy it, and do not ask the owner about what it already settles):\n"
                     + intake["context_text"])
    return "\n\n".join(parts)


def skill_text() -> str:
    """The `plangraph-planner` skill text the spec writer follows, read from this repo's
    `hermes/skills/plangraph-planner/SKILL.md`. Empty string when it cannot be read."""
    try:
        return SKILL_PATH.read_text(encoding="utf-8")
    except OSError:
        return ""


def spec_writer(plan) -> str:
    """The profile that drafts the plan's body: the plan's `spec_writer:` frontmatter wins, then its
    `planner:` frontmatter, else `default_profile()` (Settings > Plan writer, else the first of planner, reviewer that exists)."""
    who = (str(plan.meta.get("spec_writer") or "").strip() or str(plan.meta.get("planner") or "").strip()
           or default_profile())
    return who


def _bad_profile(name: str) -> str:
    """'' when `name` may be asked for a draft (empty = the default), else why not."""
    if not name:
        return ""
    if name not in INTAKE_PROFILES:
        return f"planner must be one of {', '.join(INTAKE_PROFILES)}"
    return ""


def _list(v) -> list[str]:
    if isinstance(v, list):
        return [str(x).strip() for x in v if str(x).strip()]
    return [x.strip() for x in str(v or "").split(",") if x.strip()]


def order_shared_files(ops):
    """A brand-new plan has no work in flight, so two tasks that edit the same file just need an order. Give the
    later task (document order) a needs:: on the earlier one when neither already reaches the other. Without this
    the draft is refused for a clash the writer could only fix by guessing; with it the plan reads top to bottom.
    Returns (ops, added) where added lists the needs:: it wrote as (later, earlier)."""
    from .model import slugify
    tasks = []      # (id, files, op)
    for o in ops or []:
        if isinstance(o, dict) and o.get("op") == "add" and isinstance(o.get("fields"), dict):
            f = o["fields"]
            files = set(_list(f.get("code")))
            if files:
                tasks.append((slugify(str(f.get("id") or o.get("title") or "")), files, o))
    needs = {tid: set(_list(op["fields"].get("needs"))) for tid, _f, op in tasks}

    def reaches(a, b, seen=None):          # does a (transitively) need b?
        seen = seen or set()
        for n in needs.get(a, ()):
            if n == b or (n not in seen and (seen.add(n) or reaches(n, b, seen))):
                return True
        return False

    # a needs:: on the task's own section is meaningless (and refused as self-need): drop it
    parent = {}
    for o in ops or []:
        if isinstance(o, dict) and o.get("op") == "add" and isinstance(o.get("fields"), dict) and o["fields"].get("id"):
            parent[slugify(str(o["fields"]["id"]))] = str(o.get("parent") or "")

    def ancestors(x):
        out, seen = set(), set()
        while x in parent and x not in seen:
            seen.add(x)
            x = parent[x]
            out.add(x)
        return out
    for tid, _f, op in tasks:
        cur = _list(op["fields"].get("needs"))
        keep = [n for n in cur if n not in ancestors(tid)]
        if keep != cur:
            op["fields"]["needs"] = ", ".join(keep)
            needs[tid] = set(keep)

    added = []
    for i, (later, lf, op) in enumerate(tasks):
        for earlier, ef, _o in tasks[:i]:
            if lf & ef and not reaches(later, earlier) and not reaches(earlier, later):
                needs[later].add(earlier)
                cur = _list(op["fields"].get("needs"))
                op["fields"]["needs"] = ", ".join(cur + [earlier])
                added.append((later, earlier))
    return ops, added


def normalize_ops(ops):
    """Lift what a model puts in the wrong place: `title` or `body` inside `fields` of an add op belong at the
    top of the op (`title`, `desc`). Everything else is left for the checks to judge. Returns a new list."""
    out = []
    for o in ops or []:
        if isinstance(o, dict) and o.get("op") == "add" and isinstance(o.get("fields"), dict):
            f = dict(o["fields"])
            o = dict(o)
            if not o.get("title") and f.get("title"):
                o["title"] = str(f.pop("title"))
            else:
                f.pop("title", None)
            body = f.pop("body", None) or f.pop("desc", None)
            if body and not o.get("desc"):
                o["desc"] = str(body)
            o["fields"] = f
        out.append(o)
    return out


_REF_KEYS = ("node", "id", "task", "target", "node_id", "name")
_FROM_KEYS = ("from", "node", "id", "task", "source", "src", "dependent")
_TO_KEYS = ("to", "needs", "need", "depends_on", "dependency", "after", "on", "target", "requires")
_TEXT_KEYS = ("text", "desc", "description", "value", "body")
_OP_ALIASES = {"describe": "desc", "set_desc": "desc", "update": "set", "edit": "set", "add_task": "add",
               "add_dependency": "link", "depend": "link", "needs": "link", "remove_link": "unlink"}


def _first(op: dict, keys: tuple) -> object:
    for k in keys:
        v = op.get(k)
        if v not in (None, "", [], {}):
            return v
    return None


def normalize_op_shape(ops):
    """Repair the op shapes a model gets slightly wrong, so a critic's edits are not thrown away for a key name.

    Reviewer replies have said `{"op": "link", "node": "a", "needs": "b"}` or `{"op": "set", "id": "a", ...}`: the
    right idea with other key names (the apply then died on a missing 'node' or 'from'). Each op is mapped to the
    shape ops.Editor reads: `node` for set/desc/split/move, `from` and `to` for link/unlink (a list of targets
    becomes one op each), `text` for desc, `field` and `value` for set (a `fields` dict becomes one set per
    field), `parent` for add. Anything that is not a dict, or has nothing to map, is left for the checks to
    judge. Returns a new list; never raises."""
    out: list = []
    for o in ops or []:
        if not isinstance(o, dict):
            out.append(o)
            continue
        o = dict(o)
        name = str(o.get("op") or "").strip().lower()
        name = _OP_ALIASES.get(name, name)
        if name:
            o["op"] = name
        if name in ("set", "desc", "split", "move", "remove", "status") and not o.get("node"):
            ref = _first(o, _REF_KEYS)
            if isinstance(ref, str):
                o["node"] = ref
        if name == "desc" and "text" not in o:
            t = _first(o, _TEXT_KEYS[1:])
            if t is not None:
                o["text"] = str(t)
        if name == "set" and not o.get("field"):
            if isinstance(o.get("fields"), dict) and o["fields"] and o.get("node"):
                for k, v in o["fields"].items():
                    out.append({"op": "set", "node": o["node"], "field": str(k), "value": v})
                continue
            k = o.get("key") or o.get("name")
            if isinstance(k, str):
                o["field"] = k
        if name in ("link", "unlink"):
            src = o.get("from") if o.get("from") else _first(o, _FROM_KEYS)
            dst = o.get("to") if o.get("to") else _first({k: v for k, v in o.items() if k != "node" or o.get("from")}, _TO_KEYS)
            if isinstance(src, list) and src:
                src = src[0]
            if isinstance(src, str) and dst not in (None, "", []):
                for d in (dst if isinstance(dst, list) else [dst]):
                    if isinstance(d, str) and d:
                        out.append({"op": name, "from": src, "to": d})
                continue
        if name == "add" and not o.get("parent"):
            par = o.get("under") or o.get("section") or o.get("in")
            if isinstance(par, str) and par:
                o["parent"] = par
        out.append(o)
    return out


_RUNNER_LINE = re.compile(r"\b(pytest|unittest|npm (?:run )?test|pnpm test|yarn test|cargo test|go test|make test|node --test)\b", re.I)


def proving_commands(plan, repo: str | None) -> list[str]:
    """How this repo proves its code, so `run:` accept lines use the repo's own runner (a pulse plan once got
    pytest lines in a unittest repo). The plan's `test:` line, the runner lines of AGENTS.md / CLAUDE.md /
    README.md, then what the files say: package.json's test script, pytest config, or tests that subclass
    unittest.TestCase and never import pytest."""
    out: list[str] = []
    t = str(plan.meta.get("test") or "").strip()
    if t:
        out.append(f"the plan's test command: {t[:200]}")
    if not repo or not Path(repo).is_dir():
        return out
    root = Path(repo)
    for name in ("AGENTS.md", "CLAUDE.md", "README.md"):
        f = root / name
        if not f.is_file():
            continue
        got = 0
        for ln in f.read_text(encoding="utf-8", errors="replace").splitlines():
            if _RUNNER_LINE.search(ln):
                out.append(f"{name}: {ln.strip()[:160]}")
                got += 1
                if got >= 2:
                    break
        if got:
            break
    try:
        pkg = root / "package.json"
        if pkg.is_file():
            test = (json.loads(pkg.read_text(encoding="utf-8")).get("scripts") or {}).get("test")
            if test:
                out.append(f"package.json test script: npm test ({test[:100]})")
    except (OSError, ValueError, AttributeError):
        pass
    py = [f for d in ("tests", "test") if (root / d).is_dir() for f in sorted((root / d).glob("*.py"))[:40]]
    if py:
        text = "\n".join(f.read_text(encoding="utf-8", errors="replace")[:4000] for f in py)
        pyproject = (root / "pyproject.toml").read_text(encoding="utf-8", errors="replace") if (root / "pyproject.toml").is_file() else ""
        if re.search(r"^\s*(import pytest|from pytest)", text, re.M) or "pytest" in pyproject:
            out.append("detected: tests use pytest (python -m pytest -q <test file>)")
        elif "unittest" in text:
            out.append("detected: tests use unittest, NOT pytest (python -m unittest <module> or python -m unittest discover)")
    return list(dict.fromkeys(out))


def test_command(repo: str | None) -> str:
    """The command that runs this repo's whole test suite, for the plan's `test:` line, or "" when no runner is
    detected. Without `test:`, verify cannot measure a suite, so a builder that adds a test to an existing test
    file is stopped as tampering (see docs/plan-format.md). Same detection as `proving_commands`."""
    if not repo or not Path(repo).expanduser().is_dir():
        return ""
    root = Path(repo).expanduser()
    try:
        pkg = root / "package.json"
        if pkg.is_file() and (json.loads(pkg.read_text(encoding="utf-8")).get("scripts") or {}).get("test"):
            return "npm test"
    except (OSError, ValueError, AttributeError):
        pass
    if (root / "go.mod").is_file():
        return "go test ./..."
    if (root / "Cargo.toml").is_file():
        return "cargo test"
    py = [f for d in ("tests", "test") if (root / d).is_dir() for f in sorted((root / d).glob("*.py"))[:40]]
    pyproject = (root / "pyproject.toml").read_text(encoding="utf-8", errors="replace") if (root / "pyproject.toml").is_file() else ""
    if py or "pytest" in pyproject:
        text = "\n".join(f.read_text(encoding="utf-8", errors="replace")[:4000] for f in py)
        if re.search(r"^\s*(import pytest|from pytest)", text, re.M) or "pytest" in pyproject:
            return "python3 -m pytest -q"
        if "unittest" in text:
            d = "tests" if (root / "tests").is_dir() else "test"
            return f"python3 -m unittest discover -s {d}"
    return ""


def _proving_block(plan, repo: str | None) -> str:
    cmds = proving_commands(plan, repo)
    if not cmds:
        return ""
    return ("HOW THIS REPO PROVES CODE (write `run:` accept lines with THIS runner, never another one):\n"
            + "\n".join(f"- {c}" for c in cmds))


def _context(plan, goal: str) -> str:
    """What the spec writer starts from: the survey pack for a plan with a repo and a system map;
    the repo's file list instead for a plan with no repo or no map (a fresh plan has neither yet).
    A repo's own proving command always comes with it."""
    repo = svc._repo(plan)
    proving = _proving_block(plan, repo)
    tail = ("\n\n" + proving) if proving else ""
    if repo and system.load(plan) is not None:
        return ("SURVEY PACK (what the goal touches: files, churn, open tasks, decisions, proving "
                "commands; do not rebuild this):\n" + survey.pack(plan, goal, PACK_BUDGET)) + tail
    files = suggest._repo_files(repo)
    if files:
        return ("FILES IN THE REPO (real paths; prefer these for `code`):\n"
                + "\n".join(files[:suggest.MAX_FILES])
                + (f"\n... and {len(files) - suggest.MAX_FILES} more" if len(files) > suggest.MAX_FILES else "")) + tail
    return "FILES IN THE REPO: none known (the plan names no readable repo); use the paths the goal names." + tail


def build_prompt(plan, goal: str, intake: dict | None = None) -> str:
    """The whole intake prompt: the planner's method, the context, the goal, what the owner added
    (kind, answers, notes) and the reply instruction."""
    intake = intake or {}
    parts = [
        "You are the spec writer for plangraph, a tool that keeps a project plan as a markdown file. "
        "A goal is given - it may be rough, rambling notes: find what the owner really wants, then draft the "
        "plan's whole body for it - the decisions, the sections and the tasks. Your output is a proposal: it "
        "is checked and shown to the owner before anything is written. " + suggest.NO_TOOLS_LINE,
        "METHOD (the plangraph-planner skill - its steps for shaping a plan; the survey below is already done "
        "for you, so do not explore):\n"
        + (skill_text() or "(the skill text could not be read; follow the instruction below)"),
        _context(plan, goal),
        "GOAL:\n" + goal.strip(),
    ]
    block = _intake_block(intake)
    if block:
        parts.append(block)
    if intake.get("survey_notes"):
        parts.append("SURVEY NOTES (a read-only look at the real repo, done for you; trust them over guessing, and treat each "
                     "UNKNOWN line as a question for a `decision` node or a `research` task):\n" + intake["survey_notes"])
    parts.append(suggest.roles_block())
    parts.append(instruction(intake.get("kind", "")))
    parts.append(suggest.NO_TOOLS_LINE)
    return "\n\n".join(parts)


def refine_prompt(plan, old: dict, feedback: list[str]) -> str:
    """The refine prompt: the intake prompt again, the previous draft's ops and every piece of feedback
    so far (oldest first, the last one is what to apply now). The reply is the whole revised op list."""
    base = build_prompt(plan, old.get("request") or "", old.get("intake") or {})
    prev = json.dumps(old.get("ops") or [], indent=1)[:30000]
    fb = "\n".join(f"{i}. {t}" for i, t in enumerate(feedback, 1))
    return (base + "\n\nYOUR PREVIOUS DRAFT (the ops the owner is looking at):\n" + prev
            + "\n\nTHE OWNER'S FEEDBACK ON IT (oldest first; apply all of it, the last is newest):\n" + fb
            + "\n\nReply with the whole revised draft as a JSON list of `add` ops only (the same rules as above), "
            "not a patch: keep what the owner did not ask to change, and keep every id stable unless "
            "the feedback removes or merges that node. Nodes that need a removed node must need what replaces it.")


def _title(goal: str) -> str:
    line = next((l.strip() for l in goal.splitlines() if l.strip()), "")
    return line[:80]


def draft_plan(path: str, goal: str, runner: Runner | None = None, *,
               repo: str = "", repo_host: str = "", project: str = "", profile: str = "",
               critic: bool = True, kind: str = "", notes: list[str] | None = None,
               answers: list[dict] | None = None, title: str = "",
               context_exclude: list[str] | None = None, include_projects: bool = False, new_repo: bool = False,
               survey_runner: Runner | None = None) -> dict:
    """Create the plan for `goal` and draft its whole body as a proposal.

    The plan file is created first (`service.create_plan`, frontmatter `autosend: false`, plus
    `repo_host:` and `spec_writer:` when given) - a path that already exists is refused before any
    model call. Then the plan's spec writer is asked for its whole body (plus one repair round
    with the apply errors, mirroring `suggest.draft`) and the ops are stored as a proposal
    (`proposals.create_from_draft`, actor `spec-writer`); intake never writes plan nodes itself.
    The stored draft then goes through the intake gate (`review_draft`): checked and, when a
    watch-set check fires, repaired once, and then one critic pass unless `critic=False`.
    `kind` (software | project | research; optional: a repo means software, none means project) shapes the instruction,
    the owner's configured context (`.plangraph/context.json`, minus `context_exclude`) is folded into the prompt, `notes` are vault note paths read as
    background (capped, refused when outside the vault) and `answers` are the owner's [{q, a}] replies to
    `questions()`; all three are folded into the prompt and kept on the proposal as `intake`.
    Returns {ok, proposal, ops, problems, profile, attempts, raw, gate, error, seconds}.
    """
    t0 = time.time()
    goal = (goal or "").strip()
    if not goal:
        raise ValueError("a goal paragraph is required")
    rel = svc._safe_rel(path)
    if (svc.VAULT / rel).exists():
        raise FileExistsError(f"the plan already exists: {rel}")
    if new_repo:
        new_repo_path(repo)                          # a bad or clashing name refuses before anything is made
        if repo_state(repo)["exists"] and not repo_state(repo)["empty_scaffold"]:
            raise RepoError(f"{repo} already exists. Pick another name, or choose it as an existing repo")
        kind = kind or "software"
    kind = infer_kind(kind, repo)
    context_exclude = [str(x) for x in (context_exclude or []) if str(x).strip()]
    notes = context_sources.drop_excluded(list(notes or []), context_exclude)
    notes_text, notes_used = read_notes(notes)       # before any file is created: a bad path refuses cleanly
    ctx = context_sources.gather(goal, context_exclude, include_projects=include_projects)
    intake_ctx = {"kind": kind, "new_repo": bool(new_repo), "answers": clean_answers(answers), "notes": notes_used, "notes_text": notes_text,
                  "repo": (repo or "").strip(), "context_text": ctx["text"], "context": ctx["items"],
                  "context_exclude": context_exclude}
    made_dir = not (svc.VAULT / rel).parent.exists()
    plan_title = (title or "").strip()[:80] or fallback_title(goal) or _title(goal)
    made_repo = ""
    if new_repo:
        got = create_repo(repo, plan_title)          # a real git repo with a README and one commit, so the plan has somewhere to land
        repo = got["path"]
        intake_ctx["repo"] = repo
        made_repo = repo if got["created"] or got["reused"] else ""
    svc.create_plan(path, plan_title, goal=goal, repo=repo, project=project)
    try:
        out = _draft_body(rel, goal, runner, t0, repo_host, profile, critic, kind, intake_ctx, made_dir, survey_runner)
    except BaseException:
        remove_stub(rel, made_dir)       # a crash must not leave a stub that makes Retry say "already exists"
        if made_repo:
            drop_new_repo(made_repo)
        raise
    if made_repo and not out.get("proposal"):
        remove_stub(rel, made_dir)       # nothing was drafted: the empty repo goes too
        drop_new_repo(made_repo)
    return out


def remove_stub(rel: str, made_dir: bool = False) -> bool:
    """Delete the plan file a failed intake left behind, when it still has no nodes beyond its root and no
    proposal holds a draft for it, so Retry with the same name works. Returns True when it was removed."""
    f = svc.VAULT / rel
    try:
        if not f.is_file() or len(load_plan(svc.VAULT, rel).nodes) > 1 or proposals.list_proposals(rel, "all"):
            return False
        f.unlink()
        if made_dir:
            try:
                f.parent.rmdir()
            except OSError:
                pass
    except Exception:  # noqa: BLE001 - cleanup must never hide the real error
        return False
    return True


# ---------------------------------------------------------------------------------------- stage 1: survey --
SURVEY_ENABLED: bool | None = None     # None = auto: on in production, off under pytest (tests pin True and stub _run_survey)
SURVEY_NOTES_MAX = 3500


def _survey_enabled() -> bool:
    return SURVEY_ENABLED if SURVEY_ENABLED is not None else not os.environ.get("PYTEST_CURRENT_TEST")


def survey_prompt(goal: str, repo: str, kind: str) -> str:
    where = (f"The target repo is {repo} (it is your working directory). Stay inside it." if repo
             else "There is no repo yet. You have no files to read; use only web lookups, and only if the goal needs facts you do not know.")
    return "\n\n".join([
        "You are surveying before you write a plan (the first step of the plangraph-planner method). A second call, with "
        "no tools, will write the plan from the goal plus your notes, so your notes are all it will know about the real system.",
        "GOAL:\n" + goal.strip()[:4000],
        "RULES:\n- " + where + "\n- Read only: never write, edit or delete anything, never run commands.\n"
        "- Do NOT read plangraph's own source code or its plan folders; they are not the project.\n"
        f"- At most {suggest.SURVEY_TURNS} tool turns. Look for: how the project is laid out, the real file names the goal will touch, "
        "how its tests run (the exact command), existing functions and tests the work builds on, and anything the goal depends on "
        "that you cannot tell from the goal (a library's real API, a format).",
        "REPLY: a notes block of at most 25 short lines, plain text, no JSON, no plan. Each line a fact you saw "
        "(a path, a function signature, the test command) or `UNKNOWN: <question only the owner can answer>`.",
    ])


def run_survey(who: str, goal: str, repo: str, kind: str, runner=None) -> dict:
    """Stage 1: a bounded, research-only look at the repo (and the web). {ok, notes, error, seconds}. Never raises:
    a survey that times out or fails leaves the draft to be written from the goal alone, and the result says so."""
    t0 = time.time()
    root = Path(repo).expanduser() if repo else None
    cwd = str(root) if root is not None and root.is_dir() else None
    timeout = int(_settings.get("limits.intake_survey_timeout"))
    before = _git_state(cwd)
    with tempfile.TemporaryDirectory(prefix="pg-survey-") as d:
        f = Path(d) / "query.md"
        f.write_text(survey_prompt(goal, cwd or "", kind), encoding="utf-8")
        try:
            if runner is not None:
                raw = runner(who, f, timeout)
            else:
                registry.require_hermes()
                raw = suggest._run_survey(who, f, timeout, cwd or d)
        except (registry.HermesMissing, suggest.PlannerError) as e:
            return {"ok": False, "notes": "", "error": str(e), "seconds": round(time.time() - t0, 1)}
        except Exception as e:  # noqa: BLE001 - a survey must never sink the draft
            return {"ok": False, "notes": "", "error": f"{type(e).__name__}: {e}", "seconds": round(time.time() - t0, 1)}
    notes = suggest._strip_think(suggest._ANSI.sub("", raw or "")).strip()
    after = _git_state(cwd)
    if before != after:      # the survey is read-only by instruction; say so when the repo changed anyway
        return {"ok": False, "notes": "", "seconds": round(time.time() - t0, 1),
                "error": "the survey changed files in the repo, so its notes were not used (check `git status`)"}
    if not notes:
        return {"ok": False, "notes": "", "error": "the survey came back empty", "seconds": round(time.time() - t0, 1)}
    return {"ok": True, "notes": notes[:SURVEY_NOTES_MAX], "error": "", "seconds": round(time.time() - t0, 1)}


def _git_state(cwd: str | None) -> str:
    if not cwd:
        return ""
    try:
        r = subprocess.run(["git", "-C", cwd, "status", "--porcelain"], capture_output=True, text=True, timeout=20)
        return r.stdout if r.returncode == 0 else ""
    except (OSError, subprocess.SubprocessError):
        return ""


def _draft_body(rel: str, goal: str, runner, t0: float, repo_host: str, profile: str, critic: bool, kind: str,
                intake_ctx: dict, made_dir: bool = False, survey_runner=None) -> dict:
    meta_ops = [{"op": "meta", "field": "autosend", "value": "false"}]
    if repo_host:
        meta_ops.append({"op": "meta", "field": "repo_host", "value": repo_host})
    if profile:
        meta_ops.append({"op": "meta", "field": "spec_writer", "value": profile})
    tcmd = test_command(intake_ctx.get("repo")) if kind == "software" else ""
    if tcmd:   # the plan's own suite: without it a builder that extends an existing test file is vetoed as tamper
        meta_ops.append({"op": "meta", "field": "test", "value": tcmd})
    svc.apply(rel, meta_ops, actor="cli")

    plan = load_plan(svc.VAULT, rel)
    who = spec_writer(plan)
    sv = {"ok": False, "notes": "", "error": "survey is off", "seconds": 0.0, "ran": False}
    if _survey_enabled() or survey_runner is not None:
        sv = {**run_survey(who, goal, intake_ctx.get("repo") or "", kind, survey_runner), "ran": True}
        if sv["ok"]:
            intake_ctx["survey_notes"] = sv["notes"]
    prompt = build_prompt(plan, goal, intake_ctx)
    base = plan.file_hashes()

    best: dict | None = None
    q, attempts, error = prompt, 0, ""
    hermes_missing = False

    def rank(c: dict) -> tuple:
        """An attempt with no errors wins; among those the one with fewer warnings wins. Between attempts
        that both have errors the one with fewer problems wins, as it always did."""
        return (c["applies"], -len(c["warnings"]) if c["applies"] else -len(c["problems"]))

    for attempt in (1, 2):
        attempts = attempt
        try:
            raw = suggest._ask(who, q, runner, INTAKE_TIMEOUT)
        except registry.HermesMissing as e:
            attempts = attempt - 1
            error = str(e)
            hermes_missing = True
            break
        except suggest.PlannerError as e:
            attempts = attempt - 1
            error = str(e)
            break
        ops, err = suggest.extract_ops(raw)
        ops = normalize_ops(ops) if ops else ops
        if ops:
            ops, _ordered = order_shared_files(ops)
        if ops is None:
            p = f"I could not read that as ops: {err}"
            problems, errors, warnings, res = [p], [p], [], None
        elif not ops:
            p = "the spec writer added nothing: a new plan needs at least its sections and tasks"
            problems, errors, warnings, res = [p], [p], [], None
        else:
            problems, errors, warnings, res = suggest._check_parts(plan, rel, ops, ignore=_ignored(kind))
        cur: dict = {"ops": ops, "raw": raw, "problems": problems, "warnings": warnings, "res": res,
                     "applies": err == "" and bool(ops) and res is not None and not errors}
        if best is None or rank(cur) >= rank(best):
            best = cur
        if not problems:
            break
        q = suggest._repair_prompt(prompt, raw, problems)
    best = best or {"ops": [], "raw": "", "problems": [], "warnings": [], "res": None, "applies": False}

    out: dict = {"ops": best["ops"] or [], "problems": best["problems"], "profile": who, "attempts": attempts,
                 "proposal": None, "raw": best["raw"], "ok": False, "error": "", "gate": None,
                 "hermes_missing": hermes_missing,
                 "survey": {k: sv[k] for k in ("ok", "error", "seconds", "ran")} | {"notes_chars": len(sv["notes"])}}
    # A failed repair call leaves the best attempt standing when it has no errors: a warning-only
    # draft is kept as a proposal, the way the gate keeps one when its own repair call fails.
    if error and not best["applies"]:
        out["error"] = error
    elif best["applies"]:
        draft = {"ok": True, "ops": best["ops"], "problems": best["problems"], "raw": best["raw"],
                 "profile": who, "attempts": attempts, "base": base,
                 "diff": (best["res"] or {}).get("diff", "")}
        try:
            out["proposal"] = create_from_draft(rel, draft, request=goal, actor=ACTOR)
            out["proposal"] = proposals.annotate(rel, out["proposal"]["id"], intake=intake_ctx)
        except ProposalError as e:
            out["error"] = str(e)
        else:
            out["ok"] = True
            # the intake gate: the draft is checked and critiqued before it reaches the owner
            gate = review_draft(rel, out["proposal"]["id"], runner, critic=critic)
            out["gate"] = gate
            if gate["ok"] and gate["proposal"]:
                # the gate may have superseded the draft: the final proposal is the one to review
                out["proposal"] = gate["proposal"]
                out["ops"] = gate["proposal"]["ops"]
                out["problems"] = gate["proposal"]["problems"]
    else:
        out["error"] = "the spec writer did not give ops that apply: " + "; ".join(best["problems"])[:600]
    if out["error"] and not out["proposal"]:
        out["stub_removed"] = remove_stub(rel, made_dir)
    out["seconds"] = round(time.time() - t0, 1)
    journal.emit("plan.drafted", rel, ACTOR, profile=who, attempts=out["attempts"],
                 ops=len(out["ops"]), seconds=out["seconds"])
    return out



# ---------------------------------------------------------------------------------------------- questions --
QUESTIONS_PROMPT = (
    "You help someone turn rough ideas into a plan. Read the ideas and ask the 3 to 5 questions that would most "
    "change the plan. Dig into what the person actually means, not a generic checklist: who it is for and who "
    "else is affected, what 'done' looks like in a way they could check, what is deliberately out of scope, what "
    "could go wrong and what they would do then, and any hard limit (a date, money, hardware, people). Use the "
    "person's own words and details from the ideas in each question. Skip anything the ideas already answer. "
    "Each question is one plain sentence a non-expert can answer. Give each 2 to 4 short suggested answers (a "
    "few words each, specific to this goal) they can tap, most likely first.\n"
    "Also give the plan a `title`: 2 to 6 plain words naming the project (\"Plant watering CLI\", \"Weekend camping trip\"), "
    "not a sentence, no verbs like plan or make, no trailing 'for' or 'my'.\n"
    "Reply with ONLY JSON, no prose, no fences: "
    '{"title": "...", "questions": [{"q": "...", "suggestions": ["...", "..."]}]}')

FOLLOWUP_PROMPT = (
    "You are following up with someone who has just answered your questions about their plan. Read the ideas "
    "and their answers. Ask 0 to 3 follow-up questions, and ONLY where an answer opened a real ambiguity or "
    "contradiction, left a gap that would change the plan (a vague 'soon', 'maybe', 'it depends', an answer that "
    "clashes with the ideas, a risk they named but not how they would handle it). Do not repeat a question already "
    "asked, do not ask for confirmation, and do not ask anything the answers settle. If nothing is unclear, reply "
    'with an empty list. Each question has 2 to 4 short tappable suggested answers.\n'
    "Reply with ONLY JSON, no prose, no fences: "
    '{"questions": [{"q": "...", "suggestions": ["...", "..."]}]}')

PREFILL_PROMPT = (
    "The block WHAT THE OWNER'S OWN NOTES SAY RIGHT NOW holds notes the owner keeps, each headed `--- [vault/path.md]`. "
    "Use them: ask about what is still open in them, in their terms (names, dates, places). Where those notes already "
    "state the answer to a question worth asking, still ask it but add "
    '`"prefill": {"answer": "<what the notes say, one short sentence in the person\'s own terms>", "source": "<the '
    'exact vault/path.md it comes from>"}` so the person only confirms or edits it. Only prefill when a note states it '
    "plainly; never guess, never prefill from the ideas alone, and leave `prefill` out of every question the notes do "
    "not answer.")


def _source_path(src: str, allowed: dict[str, str]) -> str:
    """The context path a prefill's `source` names ('' when it names none of them): exact, bracketed, or without `.md`."""
    t = str(src or "").strip().strip("[]`'\" ").replace("\\", "/").lstrip("/")
    if not t:
        return ""
    return allowed.get(t) or allowed.get(t.lower()) or allowed.get(t[:-3] if t.endswith(".md") else t + ".md") or ""


_DANGLING = {"for", "my", "the", "of", "a", "an", "to", "and", "or", "with", "in", "on", "that", "this", "our", "your",
             "by", "at", "from", "is", "are", "i", "we", "so", "it", "its", "as", "into", "about"}
_LEAD = re.compile(r"^(?:(?:i (?:want|need|would like|'d like) to|i'm going to|let's|please|we (?:want|need) to)\s+)?"
                   r"(?:(?:plan|build|make|create|write|design|set up|start)(?:\s+(?:me|us))?\s+)?(?:(?:a|an|the|my|our)\s+)?", re.I)


def fallback_title(goal: str, max_words: int = 6) -> str:
    """A short plan name from the goal's first line when nothing better is offered: cut at the first clause boundary
    (a comma, dash, colon, semicolon, full stop or ' that/which/so '), at most `max_words` words, with dangling words
    (for, my, the, of, a, to...) dropped from the end. Capitalised. '' when nothing is left."""
    line = next((l.strip() for l in (goal or "").splitlines() if l.strip()), "")
    line = re.sub(r"^[\s>*•\-–—\d.)]+", "", re.sub(r"https?://\S+", "", line)).strip()
    line = _LEAD.sub("", line)
    clause = re.split(r"[,;:.!?]| - | – | — |\s(?:that|which|so|because|using|with|where|and then)\s", line, maxsplit=1)[0]
    words = clause.split()[:max_words]
    while words and re.sub(r"\W+", "", words[-1]).lower() in _DANGLING:
        words.pop()
    t = " ".join(words).strip(" -–—'\"")
    t = re.sub(r"[\\/:*?\"<>|#^\[\]]+", " ", t)
    t = re.sub(r"\s+", " ", t).strip()[:60].strip()
    return (t[0].upper() + t[1:]) if t else ""


def clean_title(t: str) -> str:
    """A model's proposed title made safe: one line, 2-60 chars, no path characters, no trailing dangling word."""
    t = re.sub(r"[\\/:*?\"<>|#^\[\]\n\r]+", " ", str(t or "")).strip().strip("'\" .")
    t = re.sub(r"\s+", " ", t)
    words = t.split()
    while words and re.sub(r"\W+", "", words[-1]).lower() in _DANGLING:
        words.pop()
    t = " ".join(words)[:60].strip()
    return (t[0].upper() + t[1:]) if len(t) >= 2 else ""


def _parse_title(text: str) -> str:
    """The `title` a questions reply carries ('' when it has none)."""
    t = suggest._strip_think(suggest._ANSI.sub("", text or ""))
    dec, i = json.JSONDecoder(), 0
    while i < len(t):
        if t[i] != "{":
            i += 1
            continue
        try:
            val, end = dec.raw_decode(t, i)
        except ValueError:
            i += 1
            continue
        if isinstance(val, dict) and isinstance(val.get("title"), str):
            return clean_title(val["title"])
        i = end if end > i else i + 1
    return ""


def set_plan_title(path: str, title: str) -> dict:
    """Change the plan's title (its first H1 line) and nothing else. The owner edits the name on the review step, after
    the plan file and its draft exist: the file is only touched once the draft is accepted, so the draft stays valid."""
    rel = svc._require_plan(path)
    t = slug_for(title)[:80]
    if len(t) < 2:
        raise ValueError("Give the plan a name")
    f = svc.VAULT / rel
    lines = f.read_text(encoding="utf-8").split("\n")
    for i, ln in enumerate(lines):
        if ln.startswith("# "):
            lines[i] = f"# {t}"
            break
    else:
        raise ValueError("The plan has no title line to change")
    f.write_text("\n".join(lines), encoding="utf-8")
    return {"path": rel, "title": t}


def slug_for(title: str) -> str:
    """The folder name a plan title becomes: the title as it is, with the characters a vault dislikes taken out."""
    return re.sub(r"\s+", " ", re.sub(r"[\\/:*?\"<>|#^\[\]]+", " ", title or "")).strip()[:60].strip()


def _parse_questions(text: str, idp: str = "q", limit: int = 5, sources: list[str] | None = None) -> list[dict]:
    """The questions in a planner reply, [] when there are none to read. Tolerates <think> blocks, fences,
    prose around the JSON, and a bare list of questions. A question's `prefill` ({answer, source}) is kept only
    when `sources` (the context paths the model was shown) holds its source; the source is then normalised."""
    allowed: dict[str, str] = {}
    for sp in sources or []:
        allowed[sp] = sp
        allowed[sp.lower()] = sp
        allowed[sp[:-3] if sp.endswith(".md") else sp + ".md"] = sp
    t = suggest._strip_think(suggest._ANSI.sub("", text or ""))
    dec, i, found = json.JSONDecoder(), 0, None
    while i < len(t):
        if t[i] not in "[{":
            i += 1
            continue
        try:
            val, end = dec.raw_decode(t, i)
        except ValueError:
            i += 1
            continue
        if isinstance(val, dict) and isinstance(val.get("questions"), list):
            val = val["questions"]
        if isinstance(val, list) and val and all(isinstance(x, dict) and (x.get("q") or x.get("question")) for x in val):
            found = val
            break
        i = end if end > i else i + 1
    out: list[dict] = []
    for x in found or []:
        q = str(x.get("q") or x.get("question") or "").strip()
        if not q:
            continue
        sug = x.get("suggestions") or x.get("options") or []
        sug = [str(a).strip()[:120] for a in sug if isinstance(a, (str, int, float)) and str(a).strip()] if isinstance(sug, list) else []
        item = {"id": f"{idp}{len(out) + 1}", "q": q[:300], "suggestions": list(dict.fromkeys(sug))[:4]}
        pf = x.get("prefill")
        if isinstance(pf, dict) and allowed:
            ans, src = str(pf.get("answer") or "").strip(), _source_path(pf.get("source"), allowed)
            if ans and src:
                item["prefill"] = {"answer": ans[:300], "source": src}
        out.append(item)
        if len(out) == limit:
            break
    return out


def questions(goal: str, kind: str = "", repo: str = "", notes: list[str] | None = None,
              runner: Runner | None = None, profile: str = "", answers: list[dict] | None = None,
              context_exclude: list[str] | None = None, include_projects: bool = False) -> list[dict]:
    """`questions_with_context(...)["questions"]`: the list alone."""
    return questions_with_context(goal, kind, repo, notes, runner, profile, answers, context_exclude,
                                  include_projects)["questions"]


def questions_with_context(goal: str, kind: str = "", repo: str = "", notes: list[str] | None = None,
                           runner: Runner | None = None, profile: str = "", answers: list[dict] | None = None,
                           context_exclude: list[str] | None = None, include_projects: bool = False) -> dict:
    """3-5 sharp questions (each with suggested answers) about a rough goal, from ONE planner call.

    With `answers` (the replies to a first round) it is the one optional follow-up round instead: 0-3 questions,
    only where the answers opened a real ambiguity, ids `f1..`; an empty list means go and draft.

    The owner's configured context (`.plangraph/context.json`; `context_exclude` paths are never read) goes into the
    prompt, and a first-round question the notes clearly answer comes back with `prefill: {answer, source}` (a prefill
    whose source is not one of the context paths is dropped). Returns {questions: [{id, q, suggestions, prefill?}],
    context: [{path, name, chars, why}], title}: `title` is the plan name the same call proposed (a clause-cut
    fallback from the ideas when the reply has none); the questions are an empty list when the reply cannot be read, when a first round has fewer
    than two questions, or when the planner cannot be asked at all - the form then goes straight to drafting.
    Writes nothing. A bad note path raises ValueError before the call, like `draft_plan`."""
    goal = (goal or "").strip()
    if not goal:
        raise ValueError("a goal is required")
    kind = infer_kind(kind, repo)
    context_exclude = [str(x) for x in (context_exclude or []) if str(x).strip()]
    notes = context_sources.drop_excluded(list(notes or []), context_exclude)
    notes_text, _ = read_notes(notes, budget=3000)
    ctx = context_sources.gather(goal, context_exclude, include_projects=include_projects)
    given = clean_answers(answers)
    parts = [FOLLOWUP_PROMPT if given else QUESTIONS_PROMPT]
    if kind:
        parts.append(KIND_GUIDANCE[kind])
        if not (repo or "").strip() and kind in NO_REPO_NOTE:
            parts.append(NO_REPO_NOTE[kind])
    if repo and Path(repo).is_dir():
        files = suggest._repo_files(repo)
        if files:
            parts.append("The repo has these files (some): " + ", ".join(files[:60]))
    if notes_text:
        parts.append("NOTES THE OWNER POINTED AT:\n" + notes_text)
    if ctx["text"]:
        parts.append(("" if given else PREFILL_PROMPT + "\n\n")
                     + "WHAT THE OWNER'S OWN NOTES SAY RIGHT NOW:\n" + ctx["text"])
    parts.append("IDEAS:\n" + goal[:6000])
    if given:
        parts.append("QUESTIONS ALREADY ASKED AND THE ANSWERS:\n" + "\n".join(f"- {a['q']} -> {a['a']}" for a in given))
    who = profile or default_profile()
    try:
        raw = suggest._ask(who, "\n\n".join(parts), runner, INTAKE_TIMEOUT)
    except (registry.HermesMissing, suggest.PlannerError):
        return {"questions": [], "context": ctx["items"], "title": fallback_title(goal)}
    if given:
        return {"questions": _parse_questions(raw, "f", 3), "context": ctx["items"], "title": ""}
    qs = _parse_questions(raw, sources=[i["path"] for i in ctx["items"]])
    return {"questions": qs if len(qs) >= 2 else [], "context": ctx["items"],
            "title": _parse_title(raw) or fallback_title(goal)}


# ------------------------------------------------------------------------------------------------- repos --
def repos_root() -> Path:
    from . import settings
    return Path(str(settings.get("repos_root") or "~/projects")).expanduser()  # Settings > General; PLANGRAPH_REPOS_ROOT wins


# ------------------------------------------------------------------------------------------------ new repo --
_REPO_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,59}$")
SCAFFOLD_COMMIT = "plangraph: new project"


class RepoError(ValueError):
    """A new-repo request that cannot be honoured; the message is for the owner."""


def new_repo_path(name_or_path: str, root: Path | None = None) -> Path:
    """The folder a new repo named `name_or_path` would live in: a bare name sits under the repos root, a path must be
    directly under it. Raises RepoError for a name that is not a plain folder name or a path outside the root."""
    root = (root or repos_root()).resolve()
    raw = (name_or_path or "").strip()
    if not raw:
        raise RepoError("Give the new project a folder name")
    if "/" in raw or raw.startswith("~"):
        d = Path(os.path.expanduser(raw)).resolve()
        if d.parent != root:
            raise RepoError(f"A new project folder has to sit directly under {root}")
        raw = d.name
    if not _REPO_NAME.match(raw) or raw.endswith((".", ".lock")) or ".." in raw:
        raise RepoError("Use letters, numbers, dots, dashes and underscores for the folder name (no spaces or slashes)")
    return root / raw


def repo_state(name_or_path: str, root: Path | None = None) -> dict:
    """What the form needs to know about a typed repo path: {path, exists, is_git, empty_scaffold, creatable, why}.
    `creatable` means it does not exist and sits directly under the repos root; `empty_scaffold` is a repo this tool
    made a moment ago (only its starter commit), safe to reuse on a retry."""
    raw = (name_or_path or "").strip()
    out = {"path": raw, "exists": False, "is_git": False, "empty_scaffold": False, "creatable": False, "why": ""}
    if not raw:
        return out
    bare = "/" not in raw and not raw.startswith("~")
    p = ((root or repos_root()) / raw) if bare else Path(os.path.expanduser(raw))   # a bare name lives under the repos root
    if p.exists():
        out.update(path=str(p), exists=True, is_git=(p / ".git").exists())
        out["empty_scaffold"] = _is_scaffold(p)
        return out
    try:
        d = new_repo_path(raw, root)
    except RepoError as e:
        out["why"] = str(e)
        return out
    out.update(path=str(d), creatable=True)
    return out



def git_identity_args(repo) -> list:
    """`-c user.*` only when the repo has no identity of its own, so commits carry the owner's name."""
    import subprocess as _sp
    r = _sp.run(["git", "-C", str(repo), "config", "user.email"], capture_output=True, text=True)
    return [] if r.returncode == 0 and r.stdout.strip() else ["-c", "user.name=plangraph", "-c", "user.email=plangraph@localhost"]


def _git(d: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", str(d), *git_identity_args(d), *args], capture_output=True, text=True, timeout=30)


def _is_scaffold(d: Path) -> bool:
    try:
        if not (d / ".git").exists():
            return False
        n = _git(d, "rev-list", "--count", "HEAD")
        msg = _git(d, "log", "-1", "--format=%s")
        return n.stdout.strip() == "1" and msg.stdout.strip() == SCAFFOLD_COMMIT
    except (OSError, subprocess.SubprocessError):
        return False


def create_repo(name_or_path: str, title: str = "", root: Path | None = None) -> dict:
    """`git init` a new folder with a README and one commit, so a plan has a real repo to point at. Refuses a name that
    clashes with an existing folder (a fresh scaffold from an earlier try is reused). Returns {path, created, reused}."""
    d = new_repo_path(name_or_path, root)
    if d.exists():
        if _is_scaffold(d):
            return {"path": str(d), "created": False, "reused": True}
        raise RepoError(f"{d} already exists. Pick another name, or choose it as an existing repo")
    d.mkdir(parents=True)
    try:
        (d / "README.md").write_text(f"# {title.strip() or d.name}\n\nStarted with plangraph.\n", encoding="utf-8")
        for args in (("init", "-q", "-b", "main"), ("add", "README.md"), ("commit", "-q", "-m", SCAFFOLD_COMMIT)):
            r = _git(d, *args)
            if r.returncode != 0:
                raise RepoError(f"git {args[0]} failed: {(r.stderr or r.stdout).strip()[:200]}")
    except BaseException:
        shutil.rmtree(d, ignore_errors=True)      # we just made it: leave nothing half-built behind
        raise
    return {"path": str(d), "created": True, "reused": False}


def drop_new_repo(path: str) -> bool:
    """Remove a repo this tool just scaffolded (only its starter commit) after a failed draft; never anything else."""
    d = Path(path)
    try:
        if d.is_dir() and _is_scaffold(d) and d.parent == repos_root().resolve():
            shutil.rmtree(d)
            return True
    except OSError:
        pass
    return False


def _age_word(secs: float) -> str:
    secs = max(0, int(secs))
    for n, w in ((86400 * 365, "year"), (86400 * 30, "month"), (86400 * 7, "week"), (86400, "day"), (3600, "hour"), (60, "minute")):
        if secs >= n:
            k = secs // n
            return f"{k} {w}{'' if k == 1 else 's'} ago"
    return "just now"


def list_repos(limit: int = 40, root: Path | None = None, now: float | None = None) -> list[dict]:
    """Git repos directly under the repos root: [{name, path, last_commit_age, last_commit}], newest commit
    first, at most `limit`. Worktree folders and anything without a readable commit are skipped."""
    root = root or repos_root()
    now = time.time() if now is None else now
    out: list[dict] = []
    try:
        kids = sorted(root.iterdir())
    except OSError:
        return []
    for d in kids:
        if d.name.startswith(".") or not (d / ".git").exists() or not d.is_dir():
            continue
        try:
            r = subprocess.run(["git", "-C", str(d), "log", "-1", "--format=%ct"], capture_output=True, text=True, timeout=5)
            ts = float(r.stdout.strip()) if r.returncode == 0 and r.stdout.strip() else None
        except (OSError, ValueError, subprocess.SubprocessError):
            ts = None
        if ts is None:
            continue
        out.append({"name": d.name, "path": str(d), "last_commit_age": _age_word(now - ts), "last_commit": ts})
    out.sort(key=lambda r: -r["last_commit"])
    return out[:limit]
