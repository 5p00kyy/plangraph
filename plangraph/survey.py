"""Survey: the context pack a spec writer starts from.

`plangraph survey <plan> [--goal TEXT] [--budget CHARS]` prints, within the budget
(default 9,000 characters), the context a spec writer needs before writing a brief:

- the components the goal or the plan touches — the goal's words matched against
  component titles and the names of the files each component claims, plus the
  components that claim the plan's open `code::`/`new::` anchors;
- per touched component: its files, hub files (Graphify degree), cross-component
  edges, Git churn in the last 30 days, its open and recent tasks, and its binding
  `decisions::` links with their answers where the linked note answers them;
- plan level: open anchors no component claims (with churn), the plan's binding
  decisions with their answers, and the repo's proving commands (the plan's
  `test:` frontmatter and the pytest lines in the repo's `AGENTS.md`).

Deterministic: no model call — plan parsing, a read of the cached Graphify graph,
`git log` reads and file reads only. `pack(plan, goal, budget)` is the function the
planner and the critic reuse (survey-wire). A plan with no system map still gets
its anchors, churn and decisions, and says the map is missing. When the graph is
stale or missing, the pack says so — it never silently drops hubs and edges.
"""
from __future__ import annotations

import json
import re
import subprocess
import time
from pathlib import Path

from .model import Plan, load_plan, resolve_link
from . import system

DEFAULT_BUDGET = 9_000
CHURN_SECONDS = 30 * 86_400
_CLOSED = ("done", "dropped")
_WORDS = re.compile(r"[a-z0-9]+")


def _words(text: str) -> list[str]:
    return _WORDS.findall(text.lower())


def _stem_tokens(title: str, paths: list[str]) -> set[str]:
    """The title's words plus every name a claimed file (or code glob) is known by."""
    toks = {w for w in _words(title) if len(w) >= 3}
    for p in paths:
        toks.update(t for t in _WORDS.findall(Path(p).stem.lower()) if len(t) >= 3)
    return toks


def _goal_hits(goal: str, toks: set[str]) -> bool:
    """A goal word matches a token exactly, or by a shared prefix of 4+ letters
    (so "planner" reaches the component whose file is `planning.py`)."""
    for g in (w for w in _words(goal) if len(w) >= 3):
        for t in toks:
            if g == t:
                return True
            n = 0
            for x, y in zip(g, t):
                if x != y:
                    break
                n += 1
            if n >= 4:
                return True
    return False


def _clip(text: str, n: int) -> str:
    return text if len(text) <= n else text[: n - 1] + "…"


def _first_line(text: str) -> str:
    return next((l.strip() for l in text.splitlines() if l.strip()), "")


def _churn(repo: str) -> dict:
    """Commits in the last 30 days: ``{"ok": bool, "total": N, "commits": [(hash, [files])],
    "per_file": {file: count}}``. An unreadable repo (missing, not git) is ok=False, never a raise."""
    out = {"ok": False, "total": 0, "commits": [], "per_file": {}}
    if not repo or not Path(repo).is_dir():
        return out
    try:
        r = subprocess.run(["git", "-C", repo, "log", f"--since={CHURN_SECONDS // 86_400} days ago",
                            "--name-only", "--format=@@%H"],
                           capture_output=True, text=True, timeout=30)
    except (subprocess.SubprocessError, OSError):
        return out
    if r.returncode != 0:
        return out
    commits: list[tuple[str, list[str]]] = []
    cur: str | None = None
    files: list[str] = []
    for line in r.stdout.splitlines():
        if line.startswith("@@"):
            if cur is not None:
                commits.append((cur, files))
            cur, files = line[2:].strip(), []
        elif line.strip() and cur is not None:
            files.append(line.strip())
    if cur is not None:
        commits.append((cur, files))
    per_file: dict[str, int] = {}
    for _h, fs in commits:
        for f in fs:
            per_file[f] = per_file.get(f, 0) + 1
    out.update(ok=True, total=len(commits), commits=commits, per_file=per_file)
    return out


def _hubs(smap: "system.System", repo: str) -> dict[str, list[str]]:
    """Per component, the claimed files ranked by Graphify degree (in+out edges of the
    file's nodes), top 3 with their degree. ``{}`` when the graph cannot be read."""
    from . import overlays

    p = overlays.graph_path(repo)
    if p is None or not p.is_file():
        return {}
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    nodes = {n.get("id"): n for n in data.get("nodes") or []
             if isinstance(n, dict) and isinstance(n.get("id"), str)}
    deg: dict[str, int] = {}
    for e in data.get("edges") or []:
        if not isinstance(e, dict):
            continue
        for end in (e.get("source"), e.get("target")):
            nd = nodes.get(end) if isinstance(end, str) else None
            if nd is not None and isinstance(nd.get("source_file"), str):
                deg[nd["source_file"]] = deg.get(nd["source_file"], 0) + 1
    per: dict[str, list[str]] = {}
    for c in smap.components:
        top = sorted((f for f in deg if deg[f] > 0 and c.matches(f)),
                     key=lambda f: (-deg[f], f))[:3]
        if top:
            per[c.id] = [f"{f} (degree {deg[f]})" for f in top]
    return per


def _component_decisions(smap: "system.System", vault: Path, c: "system.Component") -> list[str]:
    """A component's `decisions::` links rendered with their answers: the linked file's
    answered decision nodes, where it has any; an answered link else; `(link not found)`
    when the link does not resolve."""
    out = []
    for link in c.decisions:
        rel = resolve_link(link, vault, smap.path)
        if rel is None:
            out.append(f"{link} (link not found)")
            continue
        answered = []
        try:
            m = load_plan(vault, rel)
        except (ValueError, OSError):
            m = None
        if m is not None:
            for nd in m.nodes.values():
                if nd.kind == "decision" and nd.answer:
                    answered.append(f"{nd.title}: {_clip(_first_line(nd.answer), 160)}")
        out.append(link + (f": {'; '.join(answered[:2])}" if answered else " (binding note, no answer recorded)"))
    return out


def _proving(plan: Plan, repo: str) -> list[str]:
    """The repo's proving commands: the plan's `test:` frontmatter, and the pytest lines
    of the repo's `AGENTS.md` (up to 3)."""
    lines = []
    t = str(plan.meta.get("test") or "").strip()
    if t:
        lines.append(f"plan test: {_clip(t, 200)}")
    if repo and Path(repo).is_dir() and (Path(repo) / "AGENTS.md").is_file():
        got = 0
        for ln in (Path(repo) / "AGENTS.md").read_text(encoding="utf-8", errors="replace").splitlines():
            if "pytest" in ln.lower():
                lines.append(f"AGENTS.md: {_clip(ln.strip(), 140)}")
                got += 1
                if got >= 3:
                    break
    elif repo:
        lines.append("AGENTS.md: (not found in the repo)")
    else:
        lines.append("AGENTS.md: (no repo named)")
    return lines


def _new_entries(value: str) -> list[str]:
    """One `new::` line's value: a comma list (`a, b` or `[a, b]`) split the way
    `gaps._new_entries` and `service._new_entries` do — `new` is not a LIST_FIELD,
    so unlike `code::` the parser keeps each line as one string."""
    v = (value or "").strip()
    if v.startswith("[") and v.endswith("]"):
        v = v[1:-1]
    return [x.strip().strip("\"'") for x in v.split(",") if x.strip()]


def _anchors_of(n) -> list[str]:
    """The node's `code::` and `new::` anchors, one per file — `new::` comma lists
    are split (see `_new_entries`) and the result is deduped, first form wins."""
    seen: list[str] = []
    for a in n.fl("code") + [a for v in n.fl("new") for a in _new_entries(v)]:
        if a not in seen:
            seen.append(a)
    return seen


def gather(plan: Plan) -> dict:
    """Every fact `pack` renders, computed once: the map, the repo, the graph edges,
    churn, per-component files/tasks/decisions and the plan-level sections. Read-only."""
    from . import service

    vault = service.VAULT
    smap = system.load(plan)
    repo = (smap.repo if smap else "") or str(plan.meta.get("repo") or "").strip()
    files = system.repo_files(repo) if repo else None

    per_files: dict[str, list[str]] = {}
    if smap is not None and files:
        for f in files:
            for cid in smap.component_of(f):
                per_files.setdefault(cid, []).append(f)

    # every (node, anchor) of the plan, open first-class citizens
    nodes = [(n.id, n.title, n.status, _anchors_of(n)) for n in plan.walk() if n.id != plan.root]
    open_anchors: list[tuple[str, str, str]] = []          # (node id, status, anchor)
    for nid, _title, st, anchors in nodes:
        if st not in _CLOSED:
            for a in anchors:
                open_anchors.append((nid, st, a))

    comp_tasks: dict[str, dict] = {}
    if smap is not None:
        for nid, _t, st, anchors in nodes:
            for cid in {c for a in anchors for c in smap.component_of(a)}:
                d = comp_tasks.setdefault(cid, {"open": [], "recent": []})
                d["open" if st not in _CLOSED else "recent"].append((nid, st))

    edges, edge_reason = [], None
    hubs: dict[str, list[str]] = {}
    if smap is not None:
        rep = system.edges(smap, None)
        edges, edge_reason = rep["edges"], rep["reason"]
        if edge_reason is None:
            hubs = _hubs(smap, repo)

    churn = _churn(repo) if repo else {"ok": False, "total": 0, "commits": [], "per_file": {}}

    decisions = [n for n in plan.nodes.values()
                 if n.kind == "decision" and n.status == "done" and n.answer]

    return {
        "vault": vault, "smap": smap, "repo": repo, "repo_files": files,
        "per_files": per_files, "open_anchors": open_anchors,
        "comp_tasks": comp_tasks, "edges": edges, "edge_reason": edge_reason,
        "hubs": hubs, "churn": churn, "decisions": decisions,
        "proving": _proving(plan, repo),
    }


def _touched(d: dict, plan: Plan, goal: str) -> list[str]:
    """Component ids the goal or the plan's open anchors touch, in the map's order."""
    smap = d["smap"]
    if smap is None:
        return []
    open_by = {a for _n, _s, a in d["open_anchors"]}
    out = []
    for c in smap.components:
        toks = _stem_tokens(c.title, c.code + d["per_files"].get(c.id, []))
        if (goal and _goal_hits(goal, toks)) or any(c.id in smap.component_of(a) for a in open_by):
            out.append(c.id)
    return out


def _unclaimed_anchors(d: dict) -> list[tuple[str, str, int]]:
    """Open anchors no component claims: (anchor, node id, 30-day commit count)."""
    smap = d["smap"]
    seen: dict[str, tuple[str, int]] = {}
    for nid, _st, a in d["open_anchors"]:
        if smap is None or not smap.component_of(a):
            if a not in seen:
                seen[a] = (nid, d["churn"]["per_file"].get(a, 0))
    return [(a, nid, n) for a, (nid, n) in seen.items()]


def _render_component(d: dict, plan: Plan, cid: str, level: int) -> list[str]:
    smap = d["smap"]
    c = next(x for x in smap.components if x.id == cid)
    lines = [f"## {c.title} ({c.id})"]
    files = d["per_files"].get(cid, list(c.code))
    shown = 5 if level >= 2 else 3 if level >= 1 else 2
    lines.append(f"files: {', '.join(files[:shown])}" + (f" (+{len(files) - shown} more)" if len(files) > shown else ""))
    if level >= 2:
        if d["hubs"].get(cid):
            lines.append(f"hubs: {', '.join(d['hubs'][cid])}")
        mine = [e for e in d["edges"] if cid in (e["from"], e["to"])]
        if mine:
            shown_e = 5 if level == 3 else 3
            parts = [f"→ {e['to']} ({e['kind']}, {e['weight']})" if e["from"] == cid
                     else f"← {e['from']} ({e['kind']}, {e['weight']})" for e in mine[:shown_e]]
            lines.append(f"edges: {', '.join(parts)}" + (f" (+{len(mine) - shown_e} more)" if len(mine) > shown_e else ""))
        if d["component_decisions"].get(cid):
            lines.append("decisions: " + "; ".join(d["component_decisions"][cid][:3]))
    if level >= 1:
        tc = d["churn"]
        if tc["ok"]:
            n = len([h for h, fs in tc["commits"] if fs and any(c.matches(f) for f in fs)])
            lines.append(f"churn: {n} commit{'s' if n != 1 else ''} in the last 30 days")
        else:
            lines.append("churn: -")
        t = d["comp_tasks"].get(cid, {"open": [], "recent": []})
        if t["open"]:
            shown_t = 5 if level >= 2 else 3
            items = [f"{nid} ({st})" for nid, st in t["open"][:shown_t]]
            lines.append(f"open: {', '.join(items)}" + (f" (+{len(t['open']) - shown_t} more)" if len(t["open"]) > shown_t else ""))
        if level == 3 and t["recent"]:
            lines.append("recent: " + ", ".join(f"{nid} ({st})" for nid, st in t["recent"][-3:]))
    return lines


def _render(d: dict, plan: Plan, goal: str, level: int, nkeep: int | None) -> str:
    smap, repo = d["smap"], d["repo"]
    lines = [f"Survey: {plan.path}: {plan.title}", f"repo: {repo or '-'}"]
    if goal:
        lines.append(f"Goal: {_clip(goal, 400)}")
    if smap is None:
        lines.append("System map: missing, no System.md beside the plan and no system: frontmatter")
    else:
        cov = f", {d['coverage']['claimed']}/{d['coverage']['files']} files claimed" if d["coverage"] else ""
        lines.append(f"System map: {smap.path}: {len(smap.components)} components{cov}")
        if d["edge_reason"]:
            lines.append(f"graph: {d['edge_reason']}; hubs and edges unavailable")
        touched = _touched(d, plan, goal)
        lines.append("Touched: " + (", ".join(c.title for c in smap.components if c.id in touched[:nkeep])
                     if touched else f"none ({len(smap.components)} in the map)"))
        for cid in touched[:nkeep] if nkeep else touched:
            lines += [""] + _render_component(d, plan, cid, level)

    if smap is None or _unclaimed_anchors(d):
        un = _unclaimed_anchors(d)
        lines += ["", "## Anchors no component claims" if smap else "## Open anchors"]
        limit = {3: None, 2: 10, 1: 5, 0: 3}[level]
        for a, nid, n in (un[:limit] if limit else un):
            ch = f", {n} commit{'s' if n != 1 else ''} in 30 days" if d["churn"]["ok"] else ""
            lines.append(f"- {a} ({nid}{ch})")

    if d["decisions"]:
        lines += ["", "## Decisions (binding)"]
        for nd in d["decisions"]:
            lines.append(f"- {nd.title}: {_clip(_first_line(nd.answer), 160)}")

    if d["proving"]:
        lines += ["", "## Proving commands"]
        lines += [f"- {p}" for p in d["proving"]]
    return "\n".join(lines)


def pack(plan: Plan, goal: str = "", budget: int = DEFAULT_BUDGET) -> str:
    """The survey pack: `plan` (a loaded `model.Plan`), an optional goal text and a
    character budget. Fits the budget by rendering coarser (fewer hubs/edges/recent
    lines), then by dropping touched components from the tail, and last by a hard
    cut — so the result is always at most `budget` characters and always starts with
    the plan header. Deterministic: same inputs, same output, no model call."""
    d = gather(plan)
    if d["smap"] is not None:
        files = d["repo_files"] or []
        d["coverage"] = d["smap"].coverage(files)
        d["component_decisions"] = {c.id: _component_decisions(d["smap"], d["vault"], c)
                                    for c in d["smap"].components if c.decisions}
    else:
        d["coverage"], d["component_decisions"] = None, {}
    touched = _touched(d, plan, goal)
    nkeeps = list(range(len(touched), 0, -1)) or [None]
    for level in (3, 2, 1, 0):
        for nkeep in nkeeps:
            text = _render(d, plan, goal, level, nkeep)
            if len(text) <= budget:
                return text
    return _render(d, plan, goal, 0, 1)[:budget]


def command(path: str, goal: str = "", budget: int = DEFAULT_BUDGET) -> str:
    """The CLI entry: resolve `path` inside the vault, load the plan and pack it."""
    from . import service

    rel = service._require_plan(path)
    return pack(load_plan(service.VAULT, rel), goal, budget)
