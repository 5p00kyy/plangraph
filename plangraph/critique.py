"""Critique: one bounded adversarial pass over a plan, by its critic profile (Phase 4).

`plangraph critique <plan>` runs the plan's `critic:` profile (default: the reviewer role from Settings)
one-shot through the same hermes CLI runner `suggest._run_hermes` uses, with a hard
turn limit (`critic_turns:`, default 8, passed as `--max-turns`). The critic sees the
plan, its survey pack (`survey.pack`) and the `check` output, and replies with a JSON
list of ops that would make the plan stronger. Findings come back as a proposal
(`proposals.create`, source `critic`) - never applied: the plan file is untouched.
Adversarial: a reply with no parseable findings stores nothing and says so; an empty
list is a legitimate "nothing to change"; ops that don't apply are an error; a missing
critic profile is a clear error before any model call. Journals `plan.critiqued` with
the run's cost from the critic's session row.
"""
import re
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Callable

from . import journal, overlays, proposals, registry, service as svc, settings, suggest, survey
from .model import load_plan

DEFAULT_PROFILE = "reviewer"     # the critic when the plan names none and Settings > Roles has no reviewer
DEFAULT_TURNS = 8                # the hard turn bound the plan's frontmatter did not set
PACK_BUDGET = 6_000              # the survey pack's budget inside the prompt (intake's one-shot budget)
RUNNER_TIMEOUT = 900             # a bounded critic still gets time to read
ACTOR = "critic"

Runner = Callable[[str, Path, int], str]     # (profile, query file, timeout seconds) -> the critic's stdout

_SESSION_ID = re.compile(r"session_id:\s*(\S+)")


class CritiqueError(RuntimeError):
    """The critic could not be asked, or did not answer. The message is plain enough to show a person."""


def critic_profile(plan) -> str:
    """The plan's critic: its `critic:` frontmatter, else the reviewer role from Settings (the profile `plangraph hermes
    setup` creates), so a fresh install never asks a profile that does not exist."""
    return str(plan.meta.get("critic") or "").strip() or settings.role("reviewer") or DEFAULT_PROFILE


def critic_turns(plan) -> int:
    """The critic's hard turn bound: its `critic_turns:` frontmatter (a positive whole number), else 8."""
    try:
        n = int(str(plan.meta.get("critic_turns") or "").strip())
    except ValueError:
        return DEFAULT_TURNS
    return n if n >= 1 else DEFAULT_TURNS


def _missing_profile(who: str) -> str:
    return (f"no Hermes profile '{who}' to ask for a critique. Create it with "
            f"`plangraph hermes setup --preset local|cheap-api|subscription --apply`, "
            f"or name another profile with `critic: <profile>` in the plan's frontmatter.")


def _session_id_from(text: str) -> str:
    """The `session_id:` value a one-shot prints, or "" when it printed none."""
    m = _SESSION_ID.search(text or "")
    return m.group(1) if m else ""


def _run_hermes(profile: str, query_file: Path, timeout: int, max_turns: int) -> tuple[str, str]:
    """The real call, one-shot with the hard turn bound: (the critic's stdout, the session id). The one-shot
    CLI writes its `session_id:` line to stderr (not the reply), so the id comes from there - with stdout as a
    fallback. Tests never reach this in production: they pass runner= to run(), or monkeypatch subprocess.run."""
    registry.require_hermes()
    try:
        r = subprocess.run(["hermes", "-p", profile, "chat", "--oneshot", "-Q",
                            "--max-turns", str(max_turns), "--query-file", str(query_file)],
                           stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        raise CritiqueError(f"the critic '{profile}' did not answer within {timeout} s.") from None
    except OSError as e:
        raise CritiqueError(f"could not start hermes: {e}") from None
    if r.returncode != 0 and not r.stdout.strip():
        raise CritiqueError(f"the critic '{profile}' failed (exit {r.returncode}): " + (r.stderr or "").strip()[-400:])
    return r.stdout or "", _session_id_from(r.stderr or "") or _session_id_from(r.stdout or "")


def _ask(profile: str, prompt: str, turns: int, runner: Runner | None, timeout: int | None = None) -> tuple[str, str]:
    """The critic's one-shot: (the reply text, the session id). An injected runner's string reply is the whole
    answer (a session id it carries stays in the reply, where _session_usage still finds it); the production
    hermes CLI carries the session id alongside the reply, so it never ends up inside the reply text."""
    def call(pf: str, qf: Path, to: int) -> str | tuple[str, str]:
        # the injected Runner returns the reply alone; the production one-shot returns (reply, session id)
        return runner(pf, qf, to) if runner is not None else _run_hermes(pf, qf, to, turns)
    with tempfile.TemporaryDirectory(prefix="pg-critic-") as d:
        qf = Path(d) / "query.md"
        qf.write_text(prompt, encoding="utf-8")
        result = call(profile, qf, timeout or RUNNER_TIMEOUT)
        if isinstance(result, tuple):
            reply, sid = result
        else:
            reply, sid = (result or ""), ""
        return reply, sid


INSTRUCTION = (
    "INSTRUCTION\n"
    "You are the critic of this plan: a careful second pair of eyes looking for what a first pass would miss.\n"
    "Findings are edits, not opinions. Reply with ONLY a JSON list of ops (no prose, no fences) that make the "
    "plan stronger - or an empty list, [], if the plan is as strong as it gets.\n"
    "Use only these ops: add, split, set, desc, link, unlink, move (inside this plan). "
    "Never status, remove, rename, undo or merge, never a move into another plan, and never write "
    "status::, card:: or branch:: - not on existing nodes, not on new ones.\n"
    "Look for: a decision the plan assumes but never names; a task that names no files (code::) it will touch; "
    "an accept line that cannot run unattended (it needs a person, a screen or approval); "
    "needs:: missing, or pointing at a node that does not produce what the task builds on; "
    "a node too big to verify in one pass (split it); a new task that edits files an open task already edits "
    "without needing it;\n"
    "and the problems in the CHECK OUTPUT above - those are proven, fix them first.\n"
    "Each op has exactly these keys, nothing else: "
    "add {\"op\":\"add\",\"parent\":<node id>,\"title\":..,\"fields\":{..},\"desc\":..}; "
    "set {\"op\":\"set\",\"node\":<node id>,\"field\":<name>,\"value\":..}; "
    "desc {\"op\":\"desc\",\"node\":<node id>,\"text\":..}; "
    "link and unlink {\"op\":\"link\",\"from\":<the node that needs>,\"to\":<the node it needs>}; "
    "move {\"op\":\"move\",\"node\":<node id>,\"parent\":<node id>}; "
    "split {\"op\":\"split\",\"node\":<node id>,\"children\":[{\"title\":..,\"fields\":{..},\"desc\":..}]}. "
    "Node ids are the `id` values in the plan above.\n"
    "Every task you add: a unique kebab-case id, kind: \"task\", size \"S\" or \"M\", "
    "code:: naming real files from the survey pack (at most 3), at least one typed accept line, "
    "and needs:: naming every node whose output it builds on. "
    "Give a task `role` in fields when another role fits it better than the builder; leave it out "
    "for builder work; use only the role names listed.\n"
)


HUMAN_NOTE = ("NOTE: this plan is real-world work done by people (kind: {kind}), not code. A plain-language `you:` "
              "accept line (\"deposit refund received\") is a correct check, not a defect: do not ask for runnable "
              "commands, screens or code files. Look instead for missing steps, wrong order, missing owners or dates, "
              "no fallback for a step that can fail, and unclear done-means.\n")


def _check_lines(plan) -> str:
    """The check output for an in-memory plan (a draft not yet written): one line per warning or error."""
    from . import analysis
    rows = [f"- {c.get('code')} [{c.get('severity')}] on {c.get('node') or 'the plan'}: {c.get('msg')}"
            for c in analysis.analyse(plan).checks if c.get("severity") in ("warn", "error")]
    return "\n".join(rows[:40]) or "(clean: no warnings or errors)"


def build_prompt(plan, path: str, kind: str = "", in_memory: bool = False) -> str:
    """The whole critique prompt: the plan's text, its survey pack, the check output, the roles a task can
    be built by, and the instruction. `in_memory` means `plan` is a draft the vault does not hold yet: its
    check output is computed from it."""
    text = "\n\n".join(t for _, t in sorted(plan.files.items()))
    return "\n\n".join(
        [
            "You are the critic of a plangraph plan: a markdown file a team of model workers will build from, unattended.",
            f"PLAN ({path}):\n{text}",
            f"SURVEY PACK (what the plan touches: files, churn, open tasks, decisions, proving commands):\n"
            + survey.pack(plan, budget=PACK_BUDGET),
            f"CHECK OUTPUT (what `plangraph check` says about the plan right now):\n"
            + (_check_lines(plan) if in_memory else _check_output(path)),
            # the live roles, read through settings.all_roles(): the instruction tells the critic to draw a
            # task's `role` only from the names listed, so the list has to be in the prompt (the same block
            # the drafting prompt and the spec writer carry).
            suggest.roles_block(),
            INSTRUCTION + (HUMAN_NOTE.format(kind=kind) if kind in ("project", "research") else ""),
        ],
    )


def _check_output(path: str) -> str:
    """The check output as the CLI's `check` command prints it, bounded for the prompt."""
    try:
        from . import mcp_server as m  # lazy: importing it pulls in mcp, which the critique does not otherwise need
        return m.plan_check(path, cap=m.CHECK_CAP)
    except Exception as e:  # noqa: BLE001 - the critique still runs when the check output is unavailable
        return f"(unavailable: {type(e).__name__}: {e})"


def _session_usage(profile: str, raw: str, session_id: str = "") -> dict:
    """The run's cost from the critic's session row: the session id the hermes CLI carried out of its stderr
    (or, for an injected runner, the `session_id:` line of its own reply), then overlays.session_usage reads
    that row read-only (None on a missing or locked db). Empty when there is no session id at all or the row
    is unreadable."""
    sid = session_id or _session_id_from(raw or "")
    if not sid:
        return {}
    return overlays.session_usage(profile, sid) or {}


def _finish(out: dict, started: float) -> None:
    """Close out the pass: its duration, then journal plan.critiqued with the run's cost from the session row."""
    out["seconds"] = round(time.time() - started, 1)
    journal.emit("plan.critiqued", out["plan"], ACTOR,
                 profile=out["profile"], turns=out["turns"], findings=out["findings"],
                 proposal=out["proposal"]["id"] if out["proposal"] else "",
                 problems=out["problems"], note=out["note"], error=out["error"],
                 seconds=out["seconds"], model=out["model"], cost_usd=out["cost_usd"],
                 tokens_in=out["tokens_in"], tokens_out=out["tokens_out"], cache_reads=out["cache_reads"])


def run(path: str, runner: Runner | None = None, kind: str = "", *, plan=None, profile: str = "",
        store: bool = True, timeout: int | None = None) -> dict:
    """One bounded critic pass over a plan. Never writes the plan: findings come back as a proposal.

    Intake uses the other shape: `plan` is the draft applied in memory (the critic reads the draft, not the
    empty plan file), `profile` names the critic (never the plan's own `critic:`), and `store=False` keeps the
    findings out of the proposal store: they come back as `out["ops"]` for the caller to fold into its draft."""
    started = time.time()
    rel = svc._safe_rel(path)
    in_memory = plan is not None
    if plan is None:
        plan = load_plan(svc.VAULT, rel)
    who = profile or critic_profile(plan)
    out: dict = {"ok": False, "plan": rel, "profile": who, "turns": critic_turns(plan),
                 "findings": 0, "proposal": None, "ops": [], "problems": [], "raw": "", "note": "", "error": "",
                 "seconds": 0.0, "model": "", "cost_usd": 0.0, "tokens_in": 0, "tokens_out": 0, "cache_reads": 0}
    if registry.load_profile(who) is None:
        # a missing critic profile is a clear error, not a hang: fail before any model call
        out["error"] = _missing_profile(who)
        return out
    try:
        raw, sid = _ask(who, build_prompt(plan, rel, kind, in_memory), out["turns"], runner, timeout)
    except (registry.HermesMissing, CritiqueError) as e:
        out["error"] = str(e)
        return out
    out["raw"] = raw
    usage = _session_usage(who, raw, sid)
    out.update(model=usage.get("model", ""), cost_usd=usage.get("cost_usd", 0.0),
               tokens_in=usage.get("tokens_in", 0), tokens_out=usage.get("tokens_out", 0),
               cache_reads=usage.get("cache_reads", 0))
    ops, parse_err = suggest.extract_ops(raw)
    if ops:
        from . import intake     # lazily: intake imports this module
        ops = intake.normalize_op_shape(ops)
    if ops is None:
        # a reply with no parseable findings stores nothing, and says so
        out["note"] = f"no parseable findings in the critic's reply: {parse_err}"
        _finish(out, started)
        return out
    out["findings"] = len(ops)
    if not ops:
        out["note"] = "the critic found nothing to change"
        _finish(out, started)
        return out
    if not store:
        out["ops"], out["ok"] = ops, True
        _finish(out, started)
        return out
    problems, res = suggest._check(plan, rel, ops)
    out["problems"] = problems
    if res is None:
        out["error"] = "the critic's ops do not apply: " + "; ".join(problems)
        _finish(out, started)
        return out
    out["proposal"] = proposals.create(rel, ops, reason=f"a critique pass by {who}", actor=ACTOR, source="critic",
                                       base=plan.file_hashes(), problems=problems, request="critique pass",
                                       profile=who, raw=raw)
    out["ok"] = True
    _finish(out, started)
    return out


def critique_cli(path: str) -> str:
    """The CLI's `critique` output: one line per outcome, the review line when a proposal came back."""
    d = run(path)
    if d["error"]:
        return f"ERROR: {d['error']} (critic: {d['profile']})"
    if d["proposal"]:
        cost = f", ${d['cost_usd']:.4f}" if d["cost_usd"] else ""
        return (f"critiqued {d['plan']}: proposal {d['proposal']['id']} - {d['findings']} finding(s) "
                f"by critic '{d['profile']}' ({d['turns']} turns, {d['seconds']}s{cost})\n"
                f"Review it: plangraph proposal {d['plan']} {d['proposal']['id']}")
    return f"critiqued {d['plan']}: {d['note']}"
