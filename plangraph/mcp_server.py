"""MCP server: plan from any chat (Telegram, voice, desktop) without opening the UI.

Token rules:
- Fixed tool budget: the always-loaded surface — every tool's name + description + JSON
  schema — stays under BUDGET chars. Enforced at server start (main) and in CI
  (tests/test_mcp_budget.py). Most actions sit behind the one `plan` tool (an action plus
  an args dict) so the direct tools stay few and one-line.
- Answers are small by default: every tool's *default* answer is a bounded summary carrying item
  ids (counts plus the top items, then a fetch pointer to the rest); `result_violations` flags
  any answer that is a full dump (over the 7000 answer budget, an inlined JSON object, or an
  itemized list with no item ids to fetch by). The only answers exempt from the length cap are
  the detail-on-request ones, named in DETAIL_ON_REQUEST (checked in CI, tests/test_mcp_budget.py).
"""
from __future__ import annotations

# The clean-environment guard must run before the third-party imports below. `plangraph-mcp`
# (this module's main) pulls `mcp.server.mcpserver` -> pydantic -> pydantic_core in at module
# import time, so a leaked PYTHONPATH (a worker shell's, another virtualenv's) would kill the
# entry point on import, before main() could act. cli imports only the standard library at
# module level, so importing it this early is safe; the guard re-execs once onto a clean
# environment (PLANGRAPH_KEEP_PYTHONPATH opts out, the marker stops a second re-exec).
import sys

from . import cli as _cli


def _clean_env_reexec() -> None:
    """cli._clean_env_reexec, replaying this module's own name under `python -m`.

    cli._entry_argv only knows cli's own `-m` case — it tests `__name__ == "__main__"` in cli's
    globals — so under `python -m plangraph.mcp_server` it falls back to replaying sys.argv[0],
    this file's path, as a plain script, and the package's relative imports then fail
    ("attempted relative import with no known parent package", exit 1). Running the module by
    name is what -m means, so that one argv is built here; every other rule — the
    PLANGRAPH_KEEP_PYTHONPATH opt-out, the marker, the site-packages guard — stays cli's, and
    the console-script entry point (argv[0] is the script) is cli's case unchanged.
    """
    if __name__ != "__main__":
        _cli._clean_env_reexec()
        return
    replay = _cli._entry_argv
    module: str = getattr(__spec__, "name", None) or "plangraph.mcp_server"

    def _replay_argv() -> list[str]:
        return [sys.executable, "-m", module, *sys.argv[1:]]

    _cli._entry_argv = _replay_argv  # ty: ignore[invalid-assignment]
    try:
        _cli._clean_env_reexec()
    finally:
        _cli._entry_argv = replay


_clean_env_reexec()

import asyncio
import json
import re

from mcp.server.mcpserver import MCPServer

from . import service as svc
from .ops import Conflict, OpError, target_plans

BUDGET = 2_500        # always-loaded surface: every tool's name + description + JSON schema, in chars
RESULT_BUDGET = 7_000 # answers are small by default; detail comes from a follow-up call on one ID

# The detail-on-request answers: full detail fetched by id or name, exempt from the RESULT_BUDGET
# length cap (result_violations(..., detail=True)). Everything a tool answers by default must come
# in under that cap as a bounded summary with a fetch pointer to the rest.
DETAIL_ON_REQUEST = {"plan_brief", "node", "export:spec"}

# Where the bounded default answers cut (each leaves headroom under RESULT_BUDGET, header included):
SHOW_CAP = 4_500   # plan_show outline part (the summary line stays whole)
NEXT_CAP = 6_000   # plan_next total
CHECK_CAP = 6_500  # plan_check total
RETRO_CAP = 6_500  # plan_retro total


def _fit(lines: list, cap: int, more: str) -> str:
    """Join answer lines under `cap` chars; when the cut hides lines, end with the fetch pointer
    (`more` receives {hidden} = how many lines are still left to fetch)."""
    out: list = []
    used = 0
    hidden = 0
    for i, l in enumerate(lines):
        if out and used + len(l) + 1 > cap:
            hidden = len(lines) - i
            break
        out.append(l)
        used += len(l) + 1
    if hidden:
        out.append(more.format(hidden=hidden))
    return "\n".join(out)


class BudgetError(ValueError):
    """The MCP surface is over budget."""


def tool_footprint(t) -> int:
    """Chars one tool adds to every turn where it's loaded: name + description + JSON schema."""
    return len(t.name) + len(t.description or "") + len(json.dumps(t.input_schema, separators=(",", ":")))


def surface_total(tools=None) -> int:
    """Total footprint of the registered tools. All three parts count: a bloat in the name, the
    description or the schema is budget bloat — a description-only bloat must not slip through."""
    if tools is None:
        tools = asyncio.run(mcp.list_tools())
    return sum(tool_footprint(t) for t in tools)


def check_budget(tools=None) -> int:
    """Raise BudgetError when the total is over BUDGET; return the total otherwise."""
    total = surface_total(tools)
    if total > BUDGET:
        raise BudgetError(f"MCP surface is {total} chars, over the {BUDGET} budget: trim descriptions or schemas")
    return total


# An itemized line: a bullet, or one of the tree/check icons the answers print.
_ITEM_LINE = re.compile(r"^(\s*-\s|[\u2713\u2717\u25b6\u25c6\u25cf\u25cb\u25a0\u00b7]\s)")
# The id forms an item may carry: a [bracketed id], the plan's .md path, or a bare hyphenated slug.
_ITEM_ID = re.compile(r"\[[^\]\n]+\]|\.md\b|\b[a-z0-9]+(?:-[a-z0-9]+)+\b")


def result_violations(out: str, detail: bool = False) -> list[str]:
    """The result contract for a tool's answer. A default answer must be a short summary that
    carries item ids: under the RESULT_BUDGET length, no inlined JSON object, and an itemized
    answer (3+ bullet/icon lines) must carry an id to fetch by — a [node id], the plan's .md
    path or a hyphenated slug. detail=True marks one of the DETAIL_ON_REQUEST answers
    (plan_brief, plan node, plan export spec): the fetched detail itself, exempt from the length
    cap but not from the other two rules. Returns the violations of `out` (empty list = compliant)."""
    s = (out or "").strip()
    if not s or s.startswith(("ERROR", "CONFLICT")):
        return []  # an error line is the whole answer
    v = []
    if not detail and len(s) > RESULT_BUDGET:
        v.append(f"result is {len(s)} chars, over the {RESULT_BUDGET} answer budget")
    try:
        obj = json.loads(s)
    except ValueError:
        obj = None
    if isinstance(obj, (dict, list)):
        v.append("result inlines a full JSON object; return a short summary with item ids and fetch detail on request")
    if not _ITEM_ID.search(s) and sum(1 for l in s.splitlines() if _ITEM_LINE.match(l)) >= 3:
        v.append("itemized answer carries no item ids: item lines should carry [id] (or the plan's .md path)")
    return v


mcp = MCPServer("plangraph", instructions=(
    "Plans are markdown files in the vault (frontmatter type: plan). plan_show reads, plan_next plans, "
    "plan_apply edits (dry run first), plan_brief hands a node to a worker; every other action goes "
    "through the plan tool (an action plus an args dict)."))

ICON = {"done": "✓", "dropped": "✗", "active": "▶", "review": "◆", "ready": "●", "waiting": "○",
        "blocked": "■", "idea": "·", "next": "○"}


def _outline_lines(v: dict, focus: str | None = None, depth: int = 3) -> list[str]:
    by = {n["id"]: n for n in v["nodes"]}
    start = focus or v["root"]
    lines = []

    def walk(nid: str, d: int) -> None:
        n = by[nid]
        if d > depth:
            return
        tag = []
        if n["children"]:
            p = n["progress"] or {}
            tag.append(f"{p.get('done', 0)}/{p.get('total', 0)}")
        if n["size"]:
            tag.append(n["size"])
        if n["kind"] != "task":
            tag.append(n["kind"])
        if n["critical"]:
            tag.append("critical")
        if n["card"]:
            k = (n.get("live") or {}).get("kanban") or {}
            tag.append(f"card {n['card']}:{k.get('status', '?')}")
        if n["waiting_on"]:
            tag.append("after " + ", ".join(n["waiting_on"][:3]))
        if (n.get("live") or {}).get("drift"):
            tag.append("DRIFT: " + n["live"]["drift"])
        if n["checks"]:
            tag.append("!" + ",".join(c["code"] for c in n["checks"]))
        lines.append(f"{'  ' * d}{ICON.get(n['eff'], '?')} {n['title']} [{nid}] {n['eff']}"
                     + (f" ({'; '.join(tag)})" if tag else ""))
        for c in n["children"]:
            walk(c, d + 1)

    walk(start, 0)
    return lines


def _outline(v: dict, focus: str | None = None, depth: int = 3) -> str:
    return "\n".join(_outline_lines(v, focus, depth))


def _summary(v: dict) -> str:
    s = v["summary"]
    by = {n["id"]: n for n in v["nodes"]}
    out = [f"{v['title']} ({v['path']})",
           f"{s['done']}/{s['leaves']} tasks done, {s['active']} active, {s['ready']} ready, "
           f"{s['waves']} rounds left, {s['conflicts']} code clashes, {s['errors']} errors, {s['warnings']} warnings."]
    crit = v["critical"]
    shown = crit[:10]  # a long critical path is detail: the ids are fetchable, the line is not a dump
    out.append("Critical path: " + " -> ".join(by[c]["title"] for c in shown)
               + (f" (+{len(crit) - 10} more: plan(node))" if len(crit) > 10 else "")
               + f" (weight {v['critical_weight']})")
    if v.get("repo") and v["repo"].get("git"):
        g = v["repo"]["git"]
        out.append(f"Repo {g['repo']} @ {g['head']} on {g['branch']}" + (f", {g['dirty_files']} dirty" if g["dirty_files"] else ""))
        gr = v["repo"].get("graph") or {}
        if gr.get("available"):
            out.append(f"Code graph {gr['nodes']} nodes, {gr['commits_since']} commits since built")
    return "\n".join(out)


def _waves_lines(v: dict) -> list[str]:
    by = {n["id"]: n for n in v["nodes"]}
    out = []
    for w in v["waves"]:
        out.append(f"Wave {w['index']}: " + ", ".join(f"{by[x]['title']} [{x}]" for x in w["nodes"]))
        for d in w["deferred"]:
            why = f"clashes with {by[d['because']]['title']}" if d["because"] else "parallel limit"
            out.append(f"   held: {by[d['node']]['title']} ({why})")
    return out or ["Nothing left to schedule."]


def _waves(v: dict) -> str:
    return "\n".join(_waves_lines(v))


def _safe(fn):
    def wrap(*a, **kw):
        try:
            return fn(*a, **kw)
        except Conflict as e:
            return f"CONFLICT: {e}"
        except (OpError, ValueError, KeyError, FileNotFoundError, FileExistsError) as e:
            return f"ERROR: {e}"
    import functools
    return functools.wraps(fn)(wrap)


SHARED_GROUP_SHOW = 5   # items shown per group on a shared plan before pointing at the tree


def _shared_groups(v: dict) -> list[str] | None:
    """On a shared plan, the three short groups `plan_next` leads with: tasks this person has taken,
    ready tasks nobody has taken that `take` would accept, and tasks the other person has, plus any
    ready decision. None when the plan is not shared."""
    from . import shared
    try:
        if shared.entry(v["path"]) is None:
            return None
    except Exception:  # noqa: BLE001 - a damaged list of shared plans must not break plan_next
        return None
    leaves = [n for n in v["nodes"] if not n["children"] and n["id"] != v["root"]
              and n["eff"] not in ("done", "dropped")]
    mine = [n for n in leaves if n["mine"]]
    # only what `take` would accept on readiness grounds: ready, not a decision, and nobody's
    free = [n for n in leaves if not n["taken"] and n["ready"] and n["kind"] != "decision"]
    # a ready decision is answered rather than taken, so it stays visible without counting as free work
    decisions = [n for n in leaves if not n["taken"] and n["ready"] and n["kind"] == "decision"]
    others: dict[str, list] = {}
    for n in leaves:
        if n["taken"] and not n["mine"]:
            others.setdefault(n["taken"], []).append(n)

    def group(head: str, rows: list) -> list[str]:
        out = [f"{head} ({len(rows)}):"]
        if not rows:
            return out + ["- nothing"]
        out += [f"- {n['title']} [{n['id']}]" + (f" {n['size']}" if n["size"] else "")
                for n in rows[:SHARED_GROUP_SHOW]]
        if len(rows) > SHARED_GROUP_SHOW:
            out.append(f"- ... {len(rows) - SHARED_GROUP_SHOW} more; plan_show for the tree")
        return out

    lines = group("Yours", mine) + group("Free", free)
    for name, rows in others.items():
        lines += group(f"{name} has", rows)
    if decisions:
        lines += group("Decisions", decisions)
    return lines


def _fresh(path: str) -> list[str]:
    """Pull a shared plan before it is read; the line to lead with when GitHub can't be reached, else []."""
    from datetime import datetime

    from . import shared
    s = shared.refresh_for_read(svc._require_plan(path))
    if s is None or not s.offline_since:
        return []
    at = f" from {datetime.fromtimestamp(s.reached_at):%d %b %H:%M}" if s.reached_at else ""
    return [f"GitHub can't be reached, so this is the last copy{at}.", ""]


def _next_lines(v: dict) -> list[str]:
    """Ready-now counts plus the top items with ids, then the waves and code clashes (all fetchable).
    On a shared plan the three groups (yours, free, what the other person has) lead instead of the
    ready list, which would repeat the first two."""
    by = {n["id"]: n for n in v["nodes"]}
    groups = _shared_groups(v)
    if groups is not None:
        lines = groups
    else:
        ready = [n for n in v["nodes"] if n["ready"]]
        lines = [f"Ready now ({len(ready)}):"]
        lines += [f"- {n['title']} [{n['id']}] {n['size'] or ''}" + (" (critical)" if n["critical"] else "")
                  for n in ready] or ["- nothing"]
    held = [c for c in v.get("checks", []) if c.get("code") in ("self-need", "dangling-need")]
    for c in held:
        if c.get("code") == "dangling-need":
            tok = c["msg"].removeprefix("needs:: ").removesuffix(" matches no task")
            lines.append(f"- Held: {by.get(c.get('node'), {}).get('title', c.get('node'))} needs {tok}, which matches no task.")
        else:
            lines.append(f"- Held: {by.get(c.get('node'), {}).get('title', c.get('node'))} [{c.get('node')}]: {c['msg']}")
    lines += ["", f"Waves ({len(v['waves'])}):"]
    lines += _waves_lines(v)
    hard = [c for c in v["conflicts"] if c["kind"] == "hard"]
    # soft clashes: the code-edge ones (two open leaves whose anchored files are joined by a code
    # edge). Co-change clashes carry a 'signal' and stay out of this list (their own surface).
    soft = [c for c in v["conflicts"] if c["kind"] == "soft" and not c.get("signal")]
    if hard or soft:
        if hard and soft:
            head = f"Code clashes ({len(hard)} hard, {len(soft)} soft):"
        elif hard:
            head = f"Code clashes ({len(hard)}, never in the same round):"
        else:
            head = f"Code clashes ({len(soft)} soft, code edges):"
        lines += ["", head]
        lines += [f"- {by[c['a']]['title']} [{c['a']}] x {by[c['b']]['title']} [{c['b']}] (hard): {', '.join(c['files'][:3])}"
                  for c in hard]
        lines += [f"- {by[c['a']]['title']} [{c['a']}] x {by[c['b']]['title']} [{c['b']}] (soft, code edge): {', '.join(c['files'][:3])}"
                  for c in soft]
    return lines


def plan_next(path: str, cap: int | None = None) -> str:
    """What can start now plus safe dispatch waves (no shared code in a wave). cap: bound the answer
    to `cap` chars with a fetch pointer (the MCP tool passes one; the CLI and direct callers stay
    unbounded). (the MCP surface registers the bounded form below)"""
    old = _fresh(path)
    v = svc.view(path)
    lines = old + _next_lines(v)
    if cap is None:
        return "\n".join(lines)
    return _fit(lines, cap, "... {hidden} more lines: plan_show(focus=...) for the tree, plan(node) for one")


@mcp.tool(name="plan_next")
@_safe
def plan_next_tool(path: str) -> str:
    """What can start now plus clash-free waves."""
    return plan_next(path, cap=NEXT_CAP)


@mcp.tool(name="plan_check")
@_safe
def plan_check_tool(path: str) -> str:
    """Cycles, dangling needs, missing acceptance, collisions."""
    return plan_check(path, cap=CHECK_CAP)


def _gap_categories(r: dict) -> list[tuple[str, list[str]]]:
    """The five gap categories in display order (uncovered dirs last: they summarize the file lists)."""
    return [("uncovered", r["uncovered_files"]),
            ("never anchored", r["never_anchored"]),
            ("untested", r["untested_files"]),
            ("unresolved anchors", r["unresolved_anchors"]),
            ("uncovered dirs", r["uncovered_dirs"])]


def _gap_counts(r: dict) -> str:
    parts = [f"{len(r['uncovered_files'])} uncovered",
             f"{len(r['never_anchored'])} never anchored",
             f"{len(r['untested_files'])} untested",
             f"{len(r['unresolved_anchors'])} unresolved anchors"]
    if r["uncovered_dirs"]:
        parts.append(f"{len(r['uncovered_dirs'])} uncovered dirs")
    return ", ".join(parts)


def _gap_report(plan, rel: str, repo: str, cg) -> dict:
    """The gap report for a plan against its code graph, with component detail when the plan has a
    system map."""
    from . import gaps as g
    system = g.system_map_for(svc.VAULT, plan)
    r = g.gaps(plan, cg, system=system)
    if system is not None and r["components"]:
        files = sorted({f for c in r["components"].values() for f in c["files"]})
        if files:
            r = g.gaps(plan, cg, system=system, lines=g.file_lines(repo, files))
    return r


def _gap_block(path: str) -> list[str]:
    """The bounded 'Gaps' block for the top of plan_check: where the plan's code map says the plan
    is not looking. Counts up front, top files per category, a fetch pointer to the full report.
    [] when the plan has no code graph, or when the map is fully covered (nothing to say)."""
    from .model import load_plan
    from .overlays import code_graph, plan_base_ref
    try:
        rel = svc._require_plan(path)
        plan = load_plan(svc.VAULT, rel)
        repo = svc._repo(plan) or ""
        cg = code_graph(repo, ref=plan_base_ref(plan.meta)) if repo else None
        if cg is None:
            return []
        r = _gap_report(plan, rel, repo, cg)
    except Exception as e:  # a broken map must not take the health checks down
        return [f"Gaps: unavailable ({type(e).__name__}: {str(e)[:100]})"]
    cats = [(n, fs) for n, fs in _gap_categories(r) if fs]
    if not cats:
        return []
    out = [f"Gaps: {_gap_counts(r)} (full report: plangraph gaps {rel})"]
    for name, fs in cats:
        out.append(f"- {name}: {', '.join(fs[:3])}" + (f" (+{len(fs) - 3} more)" if len(fs) > 3 else ""))
    return out


def _frontmatter_repo_double_colon(text: str) -> str | None:
    """The path on a `repo::` line in the frontmatter, or None. `repo::` is a
    per-task field; in the frontmatter the plan key is `repo:`. Returns the
    path as written, with no stray colon."""
    if not text.startswith("---"):
        return None
    found: str | None = None
    for line in text.split("\n")[1:]:
        if line.strip() == "---":
            # Only a closed frontmatter can hold a wrong repo:: line. With
            # no closing --- there is no frontmatter (split_frontmatter
            # returns {}), so a repo:: further down is a body task's.
            return found
        if found is None:
            m = re.match(r"^repo::[ \t]*(.*?)\s*$", line)
            if m:
                # `repo:::` and beyond: the extra colons are part of the wrong
                # form, not of the path. Strip them (and any space they left).
                found = m.group(1).lstrip(": \t")
    return None


def plan_gaps(path: str) -> str:
    """The full gap report for one plan (`plangraph gaps <path>`): the code its code map shows that
    the plan does not cover — every file, uncapped. The Gaps block in plan_check is the bounded
    top of this report."""
    from .model import load_plan
    from .overlays import code_graph, plan_base_ref
    rel = svc._require_plan(path)
    plan = load_plan(svc.VAULT, rel)
    wrong = _frontmatter_repo_double_colon(plan.files.get(rel, ""))
    if wrong is not None:
        set_line = f"Set repo: {wrong} in the plan's frontmatter" if wrong else "Set repo: in the plan's frontmatter"
        return (f"No code graph: '{plan.title}' has repo:: in the plan's frontmatter, which is wrong: "
                f"the plan key is repo: (repo:: is for a task). {set_line}, then: plangraph refresh {rel}")
    repo = svc._repo(plan)
    if not repo:
        return (f"No code graph: '{plan.title}' has no repo: set, so its code map cannot be compared. "
                f"Set repo: in the plan's frontmatter, then: plangraph refresh {rel}")
    cg = code_graph(repo, ref=plan_base_ref(plan.meta))
    if cg is None:
        return f"No code graph built for {repo}: plangraph refresh {rel}"
    r = _gap_report(plan, rel, repo, cg)
    cats = _gap_categories(r)
    if not any(fs for _, fs in cats):
        return f"No gaps: every production file in the code map is covered by the plan ({rel})."
    out = [f"{plan.title} ({rel}): {_gap_counts(r)}"]
    for name, fs in cats:
        if not fs:
            continue
        out.append(f"{name} ({len(fs)}):")
        out += [f"- {f}" for f in fs]
    if r.get("components"):
        out += ["", "Components:"]
        for cid in sorted(r["components"], key=lambda c: r["components"][c]["name"]):
            c = r["components"][cid]
            lines = f", {c['lines']} lines" if c["lines"] is not None else ""
            out.append(f"- {c['name']} [{cid}]: {len(c['files'])} files{lines}, {c['done']} done, {c['open']} open")
            out.append(f"    {', '.join(c['files'])}" if c["files"] else "    (no files)")
    return "\n".join(out)


def plan_check(path: str, cap: int | None = None) -> str:
    """Health checks: cycles, dangling needs, missing acceptance, drift, live collisions. The Gaps
    block (what the code map shows the plan does not cover) leads the answer, ahead of the cap.
    cap: bound the answer to `cap` chars with a fetch pointer (the MCP tool passes one; the CLI
    stays unbounded)."""
    _fresh(path)
    v = svc.view(path)
    out = _gap_block(v["path"])
    by = {n["id"]: n for n in v["nodes"]}
    out += [f"[warning] {c['msg']}" if c.get("code") == "no-tasks"
            else f"[{c['severity']}] {by.get(c.get('node'), {}).get('title', c.get('node'))} [{c.get('node')}]: {c['msg']}"
            for c in v["checks"]]
    for n in v["nodes"]:
        lv = n.get("live") or {}
        if lv.get("drift"):
            out.append(f"[drift] {n['title']} [{n['id']}]: {lv['drift']}")
        # a file an open task will create is expected to be missing; only finished work should have its files
        if lv.get("missing_anchors") and n["eff"] in ("done", "review"):
            out.append(f"[anchor] {n['title']} [{n['id']}]: missing in repo: {', '.join(lv['missing_anchors'])}")
        if lv.get("code_moved"):
            out.append(f"[moved] {n['title']} [{n['id']}]: code changed since plan edit: {lv['code_moved'][0]}")
    if not out:
        return "Clean."
    if cap is None:
        return "\n".join(out)
    return _fit(out, cap, "... {hidden} more checks: plan(node) for one")


def plan_list(for_cli: bool = False) -> str:
    """List every plan in the vault (markdown files with frontmatter `type: plan`) with progress and health.
    (reached through the plan tool, action 'list'; the CLI passes for_cli=True so an empty vault
    names a command a terminal user can type, not the MCP-only plan_create)"""
    rows = svc.list_plans()
    if not rows:
        if for_cli:
            from pathlib import Path

            from . import settings
            example = settings.example_plan_path()
            tail = (f'Make one with plangraph new <path.md> --goal "..." (needs Hermes), '
                    f"or copy the example plan {example} and edit it.")
            if not Path(svc.VAULT).exists():
                return f"The plans folder {svc.VAULT} does not exist. No plans yet. {tail}"
            return f"No plans yet. {tail}"
        return "No plans. Create one with plan_create."
    return "\n".join(f"- {r.get('title') or r['path']} ({r['path']}): "
                     + (f"{r['done']}/{r['leaves']} done, {r['ready']} ready, {r['errors']}E {r['warnings']}W"
                        if 'leaves' in r else f"ERROR {r.get('error')}") for r in rows)


def plan_show(path: str, focus: str = "", depth: int = 3, cap: int | None = None) -> str:
    """Plan outline: status, progress, critical path, cards, drift. focus: node id; depth: levels;
    cap: bound the outline part to `cap` chars with a fetch pointer (the MCP tool passes one;
    the CLI and direct callers stay unbounded). (the MCP surface registers the bounded form below)"""
    old = _fresh(path)
    v = svc.view(path)
    sum_txt = "\n".join(old + [_summary(v)])
    ol = _outline_lines(v, focus or None, depth)
    if cap is None:
        return sum_txt + "\n\n" + "\n".join(ol)
    return (sum_txt + "\n\n"
            + _fit(ol, cap, "... {hidden} more outline lines: plan_show(focus=...) for a subtree, plan(node) for one"))


@mcp.tool(name="plan_show")
@_safe
def plan_show_tool(path: str, focus: str = "") -> str:
    """Outline; focus: node id."""
    return plan_show(path, focus, cap=SHOW_CAP)


def _clash_files(c: dict) -> list[str]:
    """A clash's files as text. Co-change clashes carry [file_a, file_b] pairs (the files that changed
    together), the others plain paths; a pair reads `a + b`."""
    return [" + ".join(f) if isinstance(f, (list, tuple)) else str(f) for f in c.get("files") or []]


def plan_node(path: str, id: str) -> str:
    """Everything about one node: fields, live card/branch state, upstream/downstream, code impact, clashes.
    (detail on request — reached through the plan tool, action 'node')"""
    old = _fresh(path)
    d = svc.node_detail(path, id)
    n = d["node"]
    out = old + [f"{n['title']} [{n['id']}] {n['eff']} kind={n['kind']} size={n['size'] or '-'} owner={n['owner'] or '-'}",
           "Path: " + " > ".join(a["title"] for a in d["path_to_root"]),
           f"File: {n['file']}:{n['line']}"]
    if n["desc"]:
        out.append("Desc: " + n["desc"][:600])
    for a in n["accept"]:
        out.append(f"Accept: {a}")
    if n["code"]:
        out.append("Code: " + ", ".join(n["code"]))
    if n.get("live"):
        out.append("Live: " + json.dumps(n["live"])[:600])
    out.append(f"Upstream: {', '.join(d['upstream']) or '-'}")
    out.append(f"Downstream: {', '.join(d['downstream']) or '-'}")
    for c in d["conflicts"]:
        out.append(f"Clash ({c['kind']}): {c['a']} x {c['b']} on {', '.join(_clash_files(c)[:3])}")
    imp = d.get("impact")
    if imp:
        out.append(f"Code impact: {len(imp['files'])} files; dependents by depth: "
                   + " | ".join(str(len(x)) for x in imp["dependents"]))
        if imp["unresolved"]:
            out.append("Unresolved anchors: " + ", ".join(imp["unresolved"]))
    for c in n["checks"]:
        out.append(f"Check [{c['severity']}]: {c['msg']}")
    return "\n".join(out)


@mcp.tool()
@_safe
def plan_apply(path: str, ops: list[dict], dry_run: bool = True) -> str:
    """Ops: add, split, status, set, link, unlink, rename, desc, move, remove. Dry run first, then dry_run=False."""
    return _apply_text(path, ops, dry_run, actor="mcp")


def _held_text(path: str, held: dict) -> str:
    """The one plain answer when the proposal gate held an edit: nothing was written, a proposal was stored."""
    pid = held["proposal"]["id"]
    return (f"held as proposal {pid}: " + "; ".join(held["gates"])
            + f"\nNothing was written. The owner reviews it with: plangraph proposal {path} {pid}")


def _gate_line(path: str, ops: list[dict], actor: str) -> str | None:
    """On a dry run: say if a real apply would be held as a proposal (None when it would be written)."""
    gates = svc.needs_proposal(path, ops, "", actor)
    return ("Gate: a real apply would be held as a proposal, not written, because " + "; ".join(gates)) if gates else None


def _apply_text(path: str, ops: list[dict], dry_run: bool = True, actor: str = "cli") -> str:
    """Shared body behind plan_apply; the CLI calls it directly with actor='cli'. A real write goes through the
    proposal gate (service.apply_or_propose): when it fires the plan is untouched and the answer starts
    `held as proposal <id>: <why>`."""
    v = svc.view(path, overlays=False)
    base = dict(v["base"])
    for o in target_plans(svc.VAULT, v["path"], ops):  # guard the other plan(s) too
        base.update(svc.view(o, overlays=False)["base"])
    if dry_run:
        r = svc.apply(path, ops, base=base, dry_run=True, actor=actor)
    else:
        out = svc.apply_or_propose(path, ops, base=base, actor=actor)
        if not out["applied"]:
            return _held_text(path, out)
        r = out["result"]
    e = r["effects"]
    by = {n["id"]: n for n in v["nodes"]}
    wrote = ", ".join(r.get("written", []))
    lines = ["DRY RUN (nothing written)" if dry_run
             else f"WRITTEN: {wrote}" if wrote else "Saved on this computer only; the shared plan is as it was."]
    if e["added"]:
        lines.append("Added: " + ", ".join(e["added"]))
    if e["removed"]:
        lines.append("Removed: " + ", ".join(e["removed"]))
    for s in e["status_changed"]:
        lines.append(f"Status: {s['id']} {s['from']} -> {s['to']}")
    if e["newly_ready"]:
        lines.append("Newly ready: " + ", ".join(e["newly_ready"]))
    if e["no_longer_ready"]:
        lines.append("No longer ready: " + ", ".join(e["no_longer_ready"]))
    if e["critical_before"] != e["critical_after"]:
        lines.append("Critical path changed: " + " -> ".join(by.get(x, {}).get("title", x) for x in e["critical_after"]))
    cw = e["critical_weight"]
    if cw[0] != cw[1]:
        lines.append(f"Critical weight {cw[0]} -> {cw[1]}")
    if e["waves"][0] != e["waves"][1]:
        lines.append(f"Waves {e['waves'][0]} -> {e['waves'][1]}")
    for c in e.get("new_check_details") or []:
        lines.append(f"New check [{c['severity']}] {c.get('node')}: {c['msg']}")
    if e["cleared_checks"]:
        lines.append("Cleared checks: " + ", ".join(e["cleared_checks"]))
    for w in r.get("warnings") or []:
        lines.append("Warning: " + w)
    if dry_run and (g := _gate_line(path, ops, actor)):
        lines.append(g)
    lines.append("\nDiff:\n" + r["diff"][:4000])
    return "\n".join(lines)


def plan_add(path: str, parent: str, title: str, accept: list[str] | None = None,
             code: list[str] | None = None, needs: list[str] | None = None,
             size: str = "", dry_run: bool = True) -> str:
    """Quick add: one new node under `parent` with acceptance, code anchors, needs and size set
    in one call — no ops JSON needed. Dry run by default; re-call with dry_run=False to write.
    (the MCP surface exposes this through the compact plan_add tool below)"""
    return _add_text(path, parent, title, accept, code, needs, size, dry_run, actor="mcp")


def _add_text(path: str, parent: str, title: str, accept: list[str] | None = None,
              code: list[str] | None = None, needs: list[str] | None = None, size: str = "",
              dry_run: bool = True, actor: str = "cli") -> str:
    """Shared body behind plan_add; the CLI calls it directly with actor='cli'."""
    fields: dict = {}
    if accept:
        fields["accept"] = [str(x) for x in accept if str(x).strip()]
    if code:
        fields["code"] = [str(x) for x in code if str(x).strip()]
    if needs:
        fields["needs"] = [str(x) for x in needs if str(x).strip()]
    if size:
        fields["size"] = str(size).strip().upper()
    v = svc.view(path, overlays=False)
    ops = [{"op": "add", "parent": parent, "title": title, "fields": fields}]
    if dry_run:
        r = svc.apply(path, ops, base=v["base"], dry_run=True, actor=actor)
    else:
        out = svc.apply_or_propose(path, ops, base=v["base"], actor=actor)
        if not out["applied"]:
            return _held_text(path, out)
        r = out["result"]
    e = r["effects"]
    new_id = ", ".join(e["added"]) or "?"
    lines = [("DRY RUN (nothing written): would add" if dry_run else "WRITTEN: added")
             + f" {title} [{new_id}] under {parent}"
             + (f" size={fields['size']}" if fields.get("size") else "")]
    for a in fields.get("accept") or []:
        lines.append(f"Accept: {a}")
    if fields.get("code"):
        lines.append("Code: " + ", ".join(fields["code"]))
    if fields.get("needs"):
        lines.append("Needs: " + ", ".join(fields["needs"]))
    if e["newly_ready"]:
        lines.append("Newly ready: " + ", ".join(e["newly_ready"]))
    for c in e.get("new_check_details") or []:
        lines.append(f"New check [{c['severity']}] {c.get('node')}: {c['msg']}")
    for w in r.get("warnings") or []:
        lines.append("Warning: " + w)
    if dry_run and (g := _gate_line(path, ops, actor)):
        lines.append(g)
    lines.append("\nDiff:\n" + r["diff"][:4000])
    return "\n".join(lines)


@mcp.tool(name="plan_add")
@_safe
def plan_add_tool(path: str, parent: str, title: str, fields: dict = {}, dry_run: bool = True) -> str:
    """Add under `parent`. Fields: accept, code, needs, size. Dry run first."""
    f = fields or {}
    return plan_add(path, parent, title, f.get("accept"), f.get("code"), f.get("needs"),
                    str(f.get("size") or ""), dry_run)


@mcp.tool()
@_safe
def plan_brief(path: str, id: str) -> str:
    """Brief for a node: goal, acceptance, files, decisions, stop rules."""
    _fresh(path)
    return svc.brief(path, id)


@mcp.tool(name="plan_survey")
@_safe
def plan_survey(path: str, goal: str = "") -> str:
    """The survey pack: goal touches, files, churn, decisions, proving commands."""
    from . import survey
    from .model import load_plan
    from .suggest import SURVEY_BUDGET
    return survey.pack(load_plan(svc.VAULT, svc._require_plan(path)), goal, SURVEY_BUDGET)


def _store_draft(path: str, nid: str, hint: str, r: dict) -> str:
    """Keep a split draft as a proposal (request, node and hint kept so a stale one can be re-drafted) and say
    where the owner decides on it. Nothing is written to the plan."""
    from . import suggest
    from .model import load_plan
    from .proposals import ProposalError
    if not r.get("ops"):
        return "\nNo proposal stored: the node is already small enough."
    try:
        req = suggest.breakdown_request(load_plan(svc.VAULT, svc._safe_rel(path)), nid)
        p = svc.propose_draft(path, r, request=req, node=nid, hint=hint)
    except ProposalError as e:
        return f"\nNo proposal stored: {e}"
    return (f"\nStored as proposal {p['id']}: nothing is written until the owner accepts it "
            f"(plangraph proposal {path} {p['id']} --accept).")


def plan_suggest_split(path: str, id: str, hint: str = "") -> str:
    """Ask the plan's Hermes planner profile (one-shot, plangraph ops, validated and repaired once) to propose
    child tasks for a node. Returns the draft and stores it as a proposal for the owner to accept (the plan is not
    written, and a model can't accept its own proposal here)."""
    from .suggest import suggest_split
    r = suggest_split(path, id, hint)
    if not r.get("ok"):
        return f"ERROR: {r.get('error')}\n{r.get('raw', '')}"
    out = [f"Verdict: {r.get('verdict')}", f"Reason: {r['reason']}"]
    if r.get("open_questions"):
        out += [f"Question: {q}" for q in r["open_questions"]]
    if r.get("coverage_note") and r["coverage_note"].lower() != "none":
        out.append(f"Not covered by any child: {r['coverage_note']}")
    if r.get("problems"):
        out.append("Validator problems left after one retry: " + "; ".join(r["problems"]))
    for c in r["children"]:
        f = c["fields"]
        out.append(f"- {c['title']} [{f.get('id')}] {f.get('size') or ''} needs={f.get('needs')} code={f.get('code')}")
        for a in f.get("accept") or []:
            out.append(f"    accept: {a}")
    out.append("\nOps:\n" + json.dumps(r["ops"]))
    out.append(_store_draft(path, id, hint, r))
    return "\n".join(out)


def plan_create(path: str, title: str, goal: str = "", repo: str = "", project: str = "") -> str:
    """Create a new plan file (vault-relative path ending .md, e.g. Projects/X/Plan.md). `repo` enables
    git and code-graph overlays. Add nodes afterwards with plan_apply."""
    r = svc.create_plan(path, title, goal, repo, project)
    return f"Created {r['created']} ({title}); add nodes with plan_apply"


def plan_export(path: str, what: str = "canvas") -> str:
    """Export a view: what='canvas' writes an Obsidian .canvas next to the plan (returns the path);
    what='spec' returns the ordered spec (waves, acceptance checkboxes, anchors)."""
    if what == "spec":
        return svc.export_spec(path)
    r = svc.export_canvas(path)
    return f"Wrote {r['written']} ({r['nodes']} nodes, {r['edges']} edges); edit the markdown, not the canvas"


def plan_refresh_code_graph(path: str) -> str:
    """Re-extract the plan repo's code graph with Graphify (AST only, no LLM, written to the cache, not the repo)."""
    r = svc.refresh_code_graph(path)
    if not r.get("ok"):
        return f"ERROR: {r.get('error') or ' ; '.join(r.get('log') or [])}"
    return f"Code graph refreshed in {r['seconds']}s: " + "; ".join(r.get("log") or [])[:300]


def plan_verify(path: str, id: str) -> str:
    """Run a task's accept:: checks in the plan's workspace plus scope, test-tamper and regression
    checks. Returns PASS/FAIL, a summary and each criterion. Journals the result.
    On a lane-flow task it runs what the hand-off gate runs (scoped tests, the full suite waits for landing):
    builders ran the full suite plus a HEAD baseline by hand, about 10 minutes a run."""
    from .verify import format_report, gate_info
    return format_report(svc.verify(path, id, handoff=bool(gate_info(path, id).get("lane"))))


def plan_retro(path: str) -> str:
    """Retro from the journal: elapsed per size, splits, checks, clashes predicted vs actual.
    Unbounded full report (CLI and test_retro); the MCP surface registers the bounded form below."""
    from .retro import report
    return report(path)


@mcp.tool(name="plan_retro")
@_safe
def plan_retro_tool(path: str) -> str:
    """Retro: elapsed by size, splits, checks, clashes."""
    from .retro import report
    return _fit(report(path).split("\n"), RETRO_CAP,
                f"... {{hidden}} more lines: plangraph retro {path} for the full report")


def plan_dispatch(path: str, board: str, assignee: str, wave: int = 1, nodes: list[str] | None = None,
                  dry_run: bool = True, hold: bool = True, workspace: str = "", model: str = "",
                  provider: str = "", max_runtime: str = "", skills: list[str] | None = None,
                  force: bool = False) -> str:
    """Turn a dispatch wave (default wave 1) or chosen nodes into Kanban cards. Each card body is the
    node's worker brief; card parents mirror plan dependencies; card ids are written back as card::.
    Skips decisions/gates/milestones, done nodes, nodes with cards, and nodes without accept:: lines.
    `skills` (max 3) are loaded on every card, merged with each node's `skills::` and the plan's
    `skills:` frontmatter. Defaults: dry_run=True (shows what would be created), hold=True (cards start
    blocked so nothing runs until a human unblocks). Only call with dry_run=False when the owner has
    said to dispatch. In an `autonomy: auto` plan a leaf of size L or bigger, owning more than 3 files, or with no
    run:/test:/file:/screen: accept line is refused ("Too big for one builder sitting: split it first"); limits
    are `max_size`/`max_files` in the frontmatter. `force` sends it anyway: the lead agent only.
    (reached through the plan tool, action 'dispatch', with these keys in args)"""
    from .dispatch import dispatch
    from .registry import HermesMissing
    try:
        r = dispatch(path, board, assignee, wave if not nodes else None, nodes, dry_run, hold, workspace,
                     model, provider, max_runtime, skills, force=force)
    except HermesMissing as e:  # one plain line instead of a tool error with a traceback
        return f"ERROR: {e}"
    if r.get("refused"):  # preflight said no: lead with ERROR so the CLI exits non-zero, then every reason
        out = [f"ERROR: dispatch refused{' (dry run)' if r['dry_run'] else ''}: nothing created, "
               f"{len(r['errors'])} preflight problem(s)"]
        out += [f"- ERROR {e['node']}: {e['error']}" for e in r["errors"]]
        return "\n".join(out)
    if r["dry_run"]:
        out = [f"DRY RUN: would create on board '{board}' for {assignee}" + (" (held as blocked)" if hold else "")]
        for c in r["cards"]:
            if c["skip"]:
                out.append(f"- skip {c['title']} [{c['node']}]: {c['skip']}")
            else:
                out.append(f"- {c['title']} [{c['node']}]" + (f" after cards {', '.join(c['parents'])}" if c["parents"] else "")
                           + (f" (skills: {', '.join(c['skills'])})" if c.get("skills") else ""))
        out += [f"- ERROR {e['node']}: {e['error']}" for e in r.get("errors", [])]
        return "\n".join(out)
    out = [f"Board {r['board']}" + (" (cards held as blocked: unblock to start)" if r["held"] else "")]
    out += [f"- created {c['card']} for {c['node']}" for c in r["created"]]
    out += [f"- skipped {s['node']}: {s['why']}" for s in r["skipped"]]
    out += [f"- ERROR {e['node']}: {e['error']}" for e in r["errors"]]
    out.append("card:: written back into the plan" if r["plan_written"] else "plan unchanged")
    return "\n".join(out)


def resolve_task(plan, token: str) -> str:
    """The one node `token` names: an id (the one it has now, or the id a rename pinned from the old
    title), a slug of a title, or the title. The whole token is matched as an id, a slug or a title,
    `#` and all, so a title such as 'Fix crash #12' is found as written and 'Port the C# client' does
    not fall back to 'Client'. Only reference forms (`#id`, `[[#id]]`, `[[file#id]]`) cut at `#` and
    look up the part after it. Every node whose title is the token, and every id form that lands on
    one, counts too. A bare `[id]` names that id and nothing else, so an id that is also another
    task's title stays reachable. Raises ValueError naming every candidate, with its `[id]` token,
    when two nodes match, so neither is taken, and ValueError when nothing matches."""
    from . import model
    raw = str(token or "").strip()

    def lookup(t: str, *, literal: str = "") -> list[str]:
        hits: list[str] = []

        def add(nid: str | None) -> None:
            if nid and nid in plan.nodes and nid not in hits:
                hits.append(nid)

        if t:
            # resolve_need treats embedded hashes as anchors, even in plain titles.
            add(t if "#" in t else model.resolve_need(plan, t))
            add(model.slugify(t))
        titles = {s.lower() for s in (t, literal) if s}
        for nid, n in plan.nodes.items():
            if n.title.strip().lower() in titles:
                add(nid)
        return hits

    m = model.WIKILINK_RE.match(raw)
    if m:
        inner = m.group(1).strip()
        if inner.startswith("#"):                # [[#id]]: an anchor in this note
            hits = lookup(inner.rsplit("#", 1)[-1].strip())
        else:
            hits = lookup(inner)
            if not hits and "#" in inner:        # [[file#id]]: the link points at an anchor
                hits = lookup(inner.rsplit("#", 1)[-1].strip())
    elif raw.startswith("[") and raw.endswith("]"):
        nid = raw[1:-1].strip()
        if nid in plan.nodes:
            return nid
        raise ValueError(f"no task '{token}' in this plan; give the id in [brackets] or the task's title.")
    elif raw.startswith("#"):
        # A leading hash can be part of an issue title as well as a reference.
        hits = lookup(raw[1:].strip(), literal=raw)
    else:
        hits = lookup(raw)
    if not hits:
        raise ValueError(f"no task '{token}' in this plan; give the id in [brackets] or the task's title.")
    if len(hits) > 1:
        names = ", ".join(f"'{plan.nodes[h].title}' [{h}]" for h in hits)
        ids = " or ".join(f"[{h}]" for h in hits)
        raise ValueError(f"'{token}' matches more than one task: {names}. Use the id in brackets: {ids}.")
    return hits[0]


def _resolved(path: str, task: str) -> tuple[str, str]:
    """The vault-relative plan `path` and the one node id `task` names on it (see resolve_task)."""
    from .model import load_plan
    rel = svc._require_plan(path)
    return rel, resolve_task(load_plan(svc.VAULT, rel), task)


def plan_take(path: str, id: str) -> str:
    """Take a task on a shared plan as this machine's person: writes `taken::` and `taken_at::` and
    clears `suggested::`, then shows the commands the task runs. `id` is a task id or title; a token
    that matches two tasks is refused and neither is taken. On a shared plan the answer ends with
    the branch name to use when building the task by hand, so its pull request counts for the task.
    (reached through the plan tool, action 'take')"""
    from . import dispatch, shared, taking
    from .model import load_plan
    rel, nid = _resolved(path, id)
    try:
        r = taking.take(rel, nid)
    except KeyError:
        raise taking.NotFree(f"'{id}' is no longer in the plan.") from None
    when = taking._when(r.get("taken_at", ""))
    lines = [f"Took {r['title']} [{r['node']}] as {r['taken']}" + (f", {when}" if when else "") + "."]
    if r["commands"]:
        lines.append("It runs:")
        lines += [f"- {c}" for c in r["commands"]]
    else:
        lines.append("It runs no commands.")
    if shared.entry(rel) is not None:
        node = load_plan(svc.VAULT, rel).nodes.get(r["node"])
        if node is not None and node.kind != "decision":
            branch = f"{dispatch.branch_type(node)}/{dispatch._branch_id(node.id)}"
            lines.append(f"Building it yourself? Name the branch {branch}, "
                         "so the plan knows the pull request is for this task.")
    return "\n".join(lines)


def plan_hand_back(path: str, id: str) -> str:
    """Hand a task this machine's person holds back: clears `taken::` and `taken_at::`. Refused while
    someone else holds it, while it is finished, or while a builder here is on it.
    (reached through the plan tool, action 'hand_back')"""
    from . import taking
    rel, nid = _resolved(path, id)
    try:
        r = taking.hand_back(rel, nid)
    except KeyError:
        raise taking.NotFree(f"'{id}' is no longer in the plan.") from None
    return f"Handed back {r['title']} [{r['node']}]."


def plan_suggest(path: str, id: str, person: str) -> str:
    """Suggest `person` for a free task: writes `suggested:: <person>`, which holds nothing and is
    cleared when anyone takes the task. (reached through the plan tool, action 'suggest')"""
    from . import taking
    rel, nid = _resolved(path, id)
    try:
        r = taking.suggest(rel, nid, person)
    except KeyError:
        raise taking.NotFree(f"'{id}' is no longer in the plan.") from None
    return f"Suggested {r['suggested']} for {r['title']} [{r['node']}]."


_ACTIONS = ("list", "node", "create", "export", "refresh_code_graph", "verify", "suggest_split", "dispatch",
            "take", "hand_back", "suggest")


@mcp.tool()
def plan(action: str, args: dict = {}) -> str:
    """Actions: list, node, create, export, refresh_code_graph, verify, suggest_split, dispatch, take, hand_back, suggest. Keys: path, id, person, board, assignee, dry_run."""
    try:
        a = dict(args or {})
    except (TypeError, ValueError):
        return f"ERROR: plan({action}) args must be an object, got {type(args).__name__}"
    try:
        if action == "list":
            return plan_list()
        if action == "node":
            return plan_node(a["path"], a["id"])
        if action == "create":
            return plan_create(a["path"], a["title"], a.get("goal", ""), a.get("repo", ""), a.get("project", ""))
        if action == "export":
            return plan_export(a["path"], a.get("what", "canvas"))
        if action == "refresh_code_graph":
            return plan_refresh_code_graph(a["path"])
        if action == "verify":
            return plan_verify(a["path"], a["id"])
        if action == "suggest_split":
            return plan_suggest_split(a["path"], a["id"], a.get("hint", ""))
        if action == "dispatch":
            return plan_dispatch(a["path"], a["board"], a["assignee"],
                                 wave=a.get("wave", 1), nodes=a.get("nodes"), dry_run=a.get("dry_run", True),
                                 hold=a.get("hold", True), workspace=a.get("workspace", ""),
                                 model=a.get("model", ""), provider=a.get("provider", ""),
                                 max_runtime=a.get("max_runtime", ""), skills=a.get("skills"),
                                 force=a.get("force", False))
        if action == "take":
            return plan_take(a["path"], a["id"])
        if action == "hand_back":
            return plan_hand_back(a["path"], a["id"])
        if action == "suggest":
            return plan_suggest(a["path"], a["id"], a["person"])
    except KeyError as e:
        return f"ERROR: plan({action}) needs args: {e.args[0] if e.args else '?'}"
    except (ValueError, Conflict, OpError, FileNotFoundError, FileExistsError) as e:
        return f"ERROR: {e}"
    return f"ERROR: unknown action '{action}' (actions: {', '.join(_ACTIONS)}; args need path and the per-action keys)"


def main() -> None:
    check_budget()  # refuse to serve an over-budget surface
    from . import settings
    settings.ensure_plans_dir()
    mcp.run()


if __name__ == "__main__":
    main()
