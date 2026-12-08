"""Plan-versus-graph gap report: the code the plan does not cover.

A manual audit found that nothing
compared a plan with its code map — Demo Plan had 60 of 84 production files owned
by no open task, 7 never anchored; Demo App 4 of 10 never anchored.

`gaps(plan, graph)` is a pure read over a parsed plan and the overlays' CodeGraph,
reusing analysis' ownership semantics (`open_owned_files`, leaf anchor inheritance)
and risk.py's noise rules:

    {"uncovered_files":    [production file no open task owns],
     "never_anchored":     [production file no task — open or done — has ever anchored],
     "untested_files":     [source file with no edge from any test file],
     "unresolved_anchors": [code anchor that resolves to no graph file],
     "uncovered_dirs":     [top-level dirs with no production file an open task owns]}

Production means: graph files minus test files, generated paths (the plan's
`generated:` frontmatter or the repo's .plangraph/generated), `web_dist` bundles,
`__init__.py` and manifest/lock files. A done task's file is *uncovered* (no open
task owns it) but not *never_anchored* (some work settled it).

`unresolved_anchors` skips anchors a leaf marks `new::`: those name files the task
will create, so pointing at nothing in the map is the expected state, not a gap.

When the plan has a system map — a `System.md` beside the plan file, frontmatter
`type: system`, one `kind:: component` node per region with `code::` globs
(design note system-layer.md) — pass it as `system` (load it with
`system_map_for`) and the report gains `components`: per component the claimed
production files, `lines` (summed from the `lines` mapping, else None) and how
many done / open tasks touch it.
"""
from __future__ import annotations

import os
from pathlib import Path, PurePosixPath

from .analysis import _anchors, _covers, _generated, _is_finished, generated_paths, open_owned_files
from .model import Plan, load_plan
from .overlays import CodeGraph
from .risk import is_init_path, is_test_path

_MANIFEST_NAMES = {
    "package.json", "package-lock.json", "yarn.lock", "pnpm-lock.yaml",
    "poetry.lock", "uv.lock", "cargo.lock", "composer.lock", "go.sum",
    "pipfile.lock", "manifest.json", "pom.xml",
}


def _norm(p: str) -> str:
    """Repo-relative form of an anchor or graph file: `./` stripped, no trailing slash."""
    p = (p or "").strip().replace("\\", "/")
    while p.startswith("./"):
        p = p[2:]
    return p.rstrip("/")


def _new_entries(node) -> set[str]:
    """code:: entries the node marks `new::` — files the task creates, expected to be
    absent from the map until the work lands. Each `new::` line is a comma list
    (`a, b` or `[a, b]`), like service._new_entries."""
    out: set[str] = set()
    for v in node.fields.get("new", []):
        val = (v or "").strip()
        if val.startswith("[") and val.endswith("]"):
            val = val[1:-1]
        for x in val.split(","):
            x = x.strip().strip("\"'")
            if x:
                out.add(_norm(x))
    return out


def _is_manifest(p: str) -> bool:
    return PurePosixPath(_norm(p)).name.lower() in _MANIFEST_NAMES


def _is_noise(f: str, gen: list[str]) -> bool:
    """A file that never counts as production: generated, a web_dist bundle (built,
    regenerated and minified — its cross-calls are map noise), a package __init__
    or a manifest/lock file."""
    if _generated(f, gen) or is_init_path(f) or _is_manifest(f):
        return True
    return "web_dist" in PurePosixPath(_norm(f)).parts


def _production(graph: CodeGraph, gen: list[str]) -> list[str]:
    return sorted(f for f in graph.files if not is_test_path(f) and not _is_noise(f, gen))


def _unresolved_anchors(plan: Plan, graph: CodeGraph) -> list[str]:
    """Code anchors (any leaf, open or done) that resolve to no graph file."""
    out: set[str] = set()
    for nid, n in plan.nodes.items():
        if n.children or nid == plan.root:
            continue
        new = _new_entries(n)
        for a in _anchors(plan, nid):
            an = _norm(a)
            if an and an not in new and not graph.expand([an]):
                out.add(an)
    return sorted(out)


def _uncovered_dirs(prod: list[str], owned: list[str]) -> list[str]:
    """Top-level dirs whose production files no open task owns (repo-root files
    have no dir to report)."""
    dirs: dict[str, list[str]] = {}
    for f in prod:
        if "/" not in f:
            continue
        dirs.setdefault(f.split("/", 1)[0], []).append(f)
    return sorted(d for d, fs in dirs.items()
                  if not any(_covers(a, f) for a in owned for f in fs))


def _touches(comp_anchors: list[str], comp_files: set[str], task_anchors: list[str],
             graph: CodeGraph) -> bool:
    """A task touches a component when an anchor pair covers either way (file inside
    a directory anchor or vice versa), or a graph file the task's anchors expand to
    is one the component claims."""
    for a in comp_anchors:
        for t in task_anchors:
            if _covers(a, t) or _covers(t, a):
                return True
    files: set[str] = set()
    for t in task_anchors:
        files |= graph.expand([t])
    return bool(files & comp_files)


def _components(plan: Plan, system: Plan, graph: CodeGraph, prod: list[str],
                lines: dict[str, int] | None) -> dict[str, dict]:
    """Per system-map component (design note system-layer.md): files, lines, done, open."""
    leaves = [(nid, n) for nid, n in plan.nodes.items() if not n.children and nid != plan.root]
    comps: dict[str, dict] = {}
    for cid, c in system.nodes.items():
        if c.children or cid == system.root or c.kind != "component":
            continue
        c_anchors = [_norm(a) for a in c.fl("code")]
        files = [f for f in prod if any(_covers(a, f) for a in c_anchors)]
        counts = {"done": 0, "open": 0}
        for nid, n in leaves:
            t_anchors = [_norm(a) for a in _anchors(plan, nid)]
            if t_anchors and _touches(c_anchors, set(files), t_anchors, graph):
                counts["done" if _is_finished(plan, nid) else "open"] += 1
        comps[cid] = {"id": cid, "name": c.title, "files": files,
                      "lines": sum((lines or {}).get(f, 0) for f in files) if lines is not None else None,
                      "done": counts["done"], "open": counts["open"]}
    return comps


def gaps(plan: Plan, graph: CodeGraph, system: Plan | None = None,
         lines: dict[str, int] | None = None) -> dict:
    """What the plan does not cover, against its code map (pure read, module docstring).

    ``system``: the plan's System.md loaded as a Plan (see `system_map_for`); when
    given, adds the ``components`` group. ``lines``: repo file -> line count
    (see `file_lines`); needed only for the component ``lines`` column, which is
    None without it.
    """
    gen = generated_paths(plan)
    prod = _production(graph, gen)
    owned = [_norm(a) for a in open_owned_files(plan)]
    uncovered = [f for f in prod if not any(_covers(a, f) for a in owned)]
    anchored: set[str] = set()
    for nid, n in plan.nodes.items():
        if n.children or nid == plan.root:
            continue
        anchored.update(_norm(a) for a in _anchors(plan, nid))
    never = [f for f in prod if not any(_covers(a, f) for a in anchored)]
    untested = [f for f in prod if not any(is_test_path(d) for d in graph.inn.get(f, ()))]
    out: dict = {
        "uncovered_files": uncovered,
        "never_anchored": never,
        "untested_files": untested,
        "unresolved_anchors": _unresolved_anchors(plan, graph),
        "uncovered_dirs": _uncovered_dirs(prod, owned),
    }
    if system is not None:
        out["components"] = _components(plan, system, graph, prod, lines)
    return out


def system_map_for(vault: Path, plan: Plan) -> Plan | None:
    """The plan's system map: a System.md in the same vault directory as the plan
    file with frontmatter `type: system`, parsed with the plan model's rules
    (design note system-layer.md). None when absent or not a system map."""
    rel = str(Path(plan.path).parent / "System.md")
    if not (Path(vault) / rel).is_file():
        return None
    try:
        s = load_plan(vault, rel)
    except (OSError, ValueError):
        return None
    return s if s.meta.get("type") == "system" else None


def file_lines(repo: str, files: list[str]) -> dict[str, int]:
    """Line counts of repo files (read-only, like every overlays repo read). Missing
    or unreadable files are skipped: a gap report must never fail on the disk."""
    root = (repo or "").strip()
    out: dict[str, int] = {}
    if not root:
        return out
    for f in files:
        p = os.path.join(root, f)
        if not os.path.isfile(p):
            continue
        try:
            with open(p, encoding="utf-8", errors="replace") as fh:
                out[f] = sum(1 for _ in fh)
        except OSError:
            continue
    return out
