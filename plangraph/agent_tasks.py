"""Run a task for its owner: "your agent" or "a researcher" does it, one button press, read-only.

`run_task(path, node)` asks a one-shot Hermes profile the task (title, desc, accept lines, the plan's goal), then
WRITES THE FINDINGS NOTE ITSELF from the reply, sets the node's `finding::` to that vault path and status `review`
through `service.apply` (the owner ticks it done). The model is told to change nothing; plangraph is the only writer.

- who `agent`      -> `hermes chat` on the owner's profile: `agent_profile:` frontmatter, else $PLANGRAPH_AGENT_PROFILE,
                      else the Hermes default profile (no `-p`).
- who `researcher` -> `researcher_profile:` frontmatter, else `builder` (the cold local worker).
- `you` and `builder` tasks, and done/dropped ones, are refused before anything runs.
- `profile_for(plan, who, node)` gives a builder task the profile of the role its `role::` names (Settings >
  Roles); the plan's own `builder:` frontmatter wins over it, as it does today.
- A failed run (hermes missing, timeout, empty reply, unwritable note) leaves the node untouched and journals
  `task.run.failed`. Journal: `task.run.started`, `task.run.finished`, `task.run.failed`.
- The note goes where the node's `accept:: file: X exists` line says (under the plan's folder), else
  `<plan folder>/findings/<node>.md`.

Tests pass `runner=` (profile, query file, timeout) -> reply text and never reach Hermes.
"""
from __future__ import annotations

import os
import re
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Callable

from . import journal
from . import registry
from . import roles as _roles
from . import service as svc
from .model import Node, Plan, load_plan, resolve_need

from . import settings as _settings  # noqa: E402
TIMEOUT = int(_settings.get("limits.task_timeout"))  # Settings > Limits; the env var still wins     # 15 minutes
RESEARCHER_DEFAULT = "builder"
MARK = "generated_by: plangraph task run"
READ_ONLY = ("Read-only: inspect and report; do not change any file, service or setting. "
             "Reply with the finding as markdown.")

Runner = Callable[[str, Path, int], str]     # (profile or "" for the Hermes default, query file, timeout s) -> reply


class TaskError(RuntimeError):
    """The task could not be run, or the run did not produce a finding. The message is plain enough to show a person."""


# ------------------------------------------------------------------------------------------------- who --
def effective_who(plan, node) -> str:
    """Who does this task. An explicit `who::` wins; else the contract's inference, in order:
    decision/gate or `owner:: you` -> you; research -> researcher; `code::` and a plan `repo:` -> builder; else you.
    TODO(integration): lane A's model.effective_who is canonical; switch to it and delete this."""
    w = node.f("who").strip().lower()
    if w in ("you", "agent", "researcher", "builder"):
        return w
    if node.kind in ("decision", "gate") or node.f("owner").strip().lower() == "you":
        return "you"
    if node.kind == "research":
        return "researcher"
    if node.fl("code") and plan.meta.get("repo"):
        return "builder"
    return "you"


def profile_for(plan, who: str, node=None) -> str:
    """The Hermes profile to ask. "" means the Hermes default profile (no `-p`).

    A builder task is built by the role its `role::` names: the profile is that role's carrier profile
    (Settings > Roles), and the plan's own `builder:` frontmatter still has the last word over the builder
    row (roles.role_for). Callers that hand no node have no role to read, so the builder keeps the profile
    the other callers use.
    """
    if who == "builder" and node is not None:
        return _roles.carrier_profile(_roles.role_for(plan.meta, node)[0])
    if who == "researcher":
        return str(plan.meta.get("researcher_profile") or "").strip() or RESEARCHER_DEFAULT
    return str(plan.meta.get("agent_profile") or "").strip() or os.environ.get("PLANGRAPH_AGENT_PROFILE", "").strip()


# ---------------------------------------------------------------------------------------------- locating --
def _load(path: str, nid: str):
    rel = svc._require_plan(path)
    plan = load_plan(svc.VAULT, rel)
    node = plan.nodes.get(nid) or plan.nodes.get(resolve_need(plan, nid) or "")
    if node is None:
        raise TaskError(f"There is no task '{nid}' in {rel}.")
    return rel, plan, node


def check_runnable(path: str, nid: str) -> tuple[str, Plan, Node, str]:
    """(rel, plan, node, who) or TaskError: only agent/researcher tasks that are not finished can be run."""
    rel, plan, node = _load(path, nid)
    who = effective_who(plan, node)
    if who not in ("agent", "researcher"):
        label = {"you": "you do", "builder": "a builder does (send it to the workers)"}.get(who, who)
        raise TaskError(f"'{node.title}' is a task {label}; only tasks for your agent or a researcher can be run here.")
    if node.status in ("done", "dropped"):
        raise TaskError(f"'{node.title}' is already {node.status}.")
    return rel, plan, node, who


_FILE_ACCEPT = re.compile(r"^\s*file:\s*(\S+?)(?:\s+exists)?\s*$", re.I)


def finding_rel(rel: str, node) -> str:
    """Vault-relative path of the findings note: the `accept:: file: X exists` path under the plan's folder when a
    node has one (and it is a safe .md path), else `<plan folder>/findings/<node id>.md`."""
    folder = Path(rel).parent
    for line in node.fl("accept"):
        m = _FILE_ACCEPT.match(line)
        if not m:
            continue
        p = Path(m.group(1))
        if p.suffix.lower() == ".md" and not p.is_absolute() and ".." not in p.parts:
            return str(folder / p)
    return str(folder / "findings" / f"{node.id}.md")


# ---------------------------------------------------------------------------------------------- prompting --
def _goal(plan) -> str:
    root = plan.nodes.get(plan.root)
    text = (root.desc if root else "") or ""
    paras = [p.strip() for p in re.split(r"\n\s*\n", text) if p.strip()]
    return paras[0] if paras else plan.title


def build_prompt(plan, node) -> str:
    accept = "\n".join(f"- {a}" for a in node.fl("accept")) or "- (none written)"
    return "\n".join([
        f"Task: {node.title}", "",
        "What is wanted:", (node.desc or "").strip() or "(no description)", "",
        "Done looks like:", accept, "",
        f"The plan this belongs to ({plan.title}):", _goal(plan), "",
        READ_ONLY, ""])


# ---------------------------------------------------------------------------------------------- the runner --
def _run_hermes(profile: str, query_file: Path, timeout: int) -> str:
    """The real call, mirroring suggest._run_hermes. Tests never reach this: they pass `runner=`."""
    registry.require_hermes()
    cmd = ["hermes"] + (["-p", profile] if profile else []) + ["chat", "--oneshot", "-Q", "--query-file", str(query_file)]
    who = f"profile '{profile}'" if profile else "the default Hermes profile"
    try:
        r = subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        raise TaskError(f"{who} did not answer within {timeout // 60} minutes.") from None
    except OSError as e:
        raise TaskError(f"Could not start hermes: {e}") from None
    if r.returncode != 0 and not r.stdout.strip():
        raise TaskError(f"{who} failed (exit {r.returncode}): " + (r.stderr or "").strip()[-400:])
    return r.stdout or ""


_ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")
_THINK = re.compile(r"<think(?:ing)?>.*?</think(?:ing)?>", re.S | re.I)
_SESSION = re.compile(r"^\s*session_id:.*$", re.M | re.I)


def clean_reply(text: str) -> str:
    t = _THINK.sub("", _ANSI.sub("", text or ""))
    if re.search(r"</think(?:ing)?>", t, re.I):
        t = re.split(r"</think(?:ing)?>", t, flags=re.I)[-1]
    return _SESSION.sub("", t).strip()


def _note_text(plan, node, who: str, profile: str, reply: str) -> str:
    stamp = time.strftime("%Y-%m-%d %H:%M")
    return (f"---\ntype: finding\n{MARK}\nplan: {plan.path}\nnode: {node.id}\nwho: {who}\n"
            f"profile: {profile or 'default'}\ndate: {stamp}\n---\n"
            f"# Finding: {node.title}\n\n"
            f"_Done by {'your agent' if who == 'agent' else 'a researcher'} ({profile or 'default profile'}) on {stamp}, "
            f"read-only. Check it before you tick the task done._\n\n{reply}\n")


def run_task(path: str, nid: str, runner: Runner | None = None, actor: str = "task-run",
             timeout: int | None = None) -> dict:
    """Do one task now (blocking). Returns {finding_path, who, profile, seconds}; raises TaskError and leaves the node
    and the vault untouched when the task is refused or the run produced nothing."""
    rel, plan, node, who = check_runnable(path, nid)
    nid, profile, started = node.id, profile_for(plan, who), time.time()
    note_rel = finding_rel(rel, node)
    journal.emit("task.run.started", rel, actor, nid, who=who, profile=profile or "default", finding=note_rel)
    wrote: Path | None = None
    try:
        target = (svc.VAULT / note_rel).resolve()
        if svc.VAULT.resolve() not in target.parents:
            raise TaskError(f"The findings path '{note_rel}' is outside the vault.")
        if target.exists() and MARK not in target.read_text(encoding="utf-8", errors="replace"):
            raise TaskError(f"'{note_rel}' already exists and was not written by a task run; not overwriting it.")
        with tempfile.TemporaryDirectory(prefix="pg-task-") as d:
            qf = Path(d) / "query.md"
            qf.write_text(build_prompt(plan, node), encoding="utf-8")
            reply = clean_reply((runner or _run_hermes)(profile, qf, timeout or TIMEOUT))
        if not reply:
            raise TaskError("The run finished but gave no answer.")
        target.parent.mkdir(parents=True, exist_ok=True)
        existed = target.exists()
        old = target.read_text(encoding="utf-8") if existed else None
        target.write_text(_note_text(plan, node, who, profile, reply), encoding="utf-8")
        wrote = None if existed else target
        try:
            svc.apply(rel, [{"op": "set", "node": nid, "field": "finding", "value": note_rel},
                            {"op": "set", "node": nid, "field": "status", "value": "review"}], actor=actor)
        except Exception:
            if existed and old is not None:
                target.write_text(old, encoding="utf-8")
            raise
        wrote = None
    except Exception as e:  # noqa: BLE001 - every failure is journaled, then shown plainly
        if wrote is not None:
            wrote.unlink(missing_ok=True)
        msg = str(e) if isinstance(e, (TaskError, ValueError)) else f"{type(e).__name__}: {e}"
        journal.emit("task.run.failed", rel, actor, nid, who=who, profile=profile or "default", error=msg,
                     seconds=round(time.time() - started, 1))
        if isinstance(e, TaskError):
            raise
        raise TaskError(msg) from e
    secs = round(time.time() - started, 1)
    journal.emit("task.run.finished", rel, actor, nid, who=who, profile=profile or "default", finding=note_rel,
                 chars=len(reply), seconds=secs)
    return {"finding_path": note_rel, "who": who, "profile": profile or "default", "seconds": secs}
