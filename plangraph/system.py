"""System maps: the components of a project, and which decisions bind them.

Format (fixed by the `system-spike` finding, design note system-layer.md): a markdown
file — `System.md` beside the plan, or the file the plan's `system:` frontmatter names —
whose `### Title` sections carry the model's node fields:

    ### Engine
    id:: engine
    kind:: component
    code:: plangraph/model.py, plangraph/
    host:: <where the code runs>      (optional)
    service:: <which service it is>   (optional)
    decisions:: [[link]], [[link]]    (optional)

Parsed with the plan model's node rules; the map is read — never written back.
`code::` globs are repo-relative: an exact file, a directory (claims everything under
it) or a fnmatch pattern. A path matching several components is claimed by all of them.

Component edges (`edges`) and file coverage (`coverage`) are derived on each call from a
Graphify graph and the map's `code::` globs; nothing is stored, and a stale or missing
graph is a reason in the result, never an exception.
"""
from __future__ import annotations

import fnmatch
import json
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

from .model import Plan, load_plan, resolve_link


def _vault() -> Path:
    # Late import: service.py imports this module at load time, and tests patch service.VAULT.
    from . import service
    return service.VAULT


def map_path(plan: Plan, vault: Path) -> str | None:
    """Vault-relative path of the plan's system map, or None when it does not exist:
    the file the plan's `system:` frontmatter names (a path or a [[link]]), else
    `System.md` beside the plan's file."""
    raw = str(plan.meta.get("system") or "").strip()
    if raw:
        try:
            return resolve_link(raw, vault, plan.path)
        except (ValueError, OSError):
            return None  # a name that escapes the vault is not a map
    default = str(Path(plan.path).parent / "System.md")
    return default if (vault / default).is_file() else None


def _is_component(n) -> bool:
    """A map component is a `kind:: component` section, or a section with an explicit id
    and code globs. A section that carries a `status::` is a plan task, not a component,
    so pointing `system:` at a plan file parses to zero components, not to noise."""
    if n.f("status"):
        return False
    return n.f("kind").lower() == "component" or (n.explicit_id and bool(n.fl("code")))


def load(plan: Plan) -> System | None:
    """The plan's system map, or None when the plan has no map (no `system:` frontmatter
    and no `System.md` beside it, or the named file is missing). Never writes. A map that
    does not parse (e.g. not valid UTF-8) is treated as no map: a broken sibling file must
    not take the plan's view down."""
    vault = _vault()
    rel = map_path(plan, vault)
    if rel is None or not (vault / rel).is_file():
        return None
    try:
        m = load_plan(vault, rel)
    except (ValueError, OSError):  # UnicodeDecodeError is a ValueError
        return None
    components = [Component(id=n.id, title=n.title, code=n.fl("code"),
                            host=n.f("host"), service=n.f("service"),
                            decisions=n.fl("decisions"))
                  for n in m.nodes.values() if n.id != m.root and _is_component(n)]
    repo = str(m.meta.get("repo") or plan.meta.get("repo") or "").strip()
    return System(path=rel, repo=repo, components=components)


def repo_files(repo: str | None) -> list[str] | None:
    """The repo's tracked files (read-only `git ls-files`), or None when the repo cannot
    be read (no directory, not a git checkout)."""
    if not repo or not Path(repo).is_dir():
        return None
    try:
        r = subprocess.run(["git", "-C", repo, "ls-files"], capture_output=True, text=True, timeout=10)
    except (subprocess.SubprocessError, OSError):
        return None
    return r.stdout.splitlines() if r.returncode == 0 else None


def _matches(path: str, glob: str) -> bool:
    """A repo path against one code:: glob: an exact file, a directory prefix, or a glob."""
    if not glob:
        return False
    if path == glob:
        return True
    d = glob.rstrip("/")
    if d and path.startswith(d + "/"):
        return True
    return fnmatch.fnmatch(path, glob)


@dataclass
class Component:
    id: str
    title: str
    code: list[str] = field(default_factory=list)
    host: str = ""
    service: str = ""
    decisions: list[str] = field(default_factory=list)

    def matches(self, path: str) -> bool:
        return any(_matches(path, g) for g in self.code)

    def as_dict(self) -> dict:
        return {"id": self.id, "title": self.title, "code": list(self.code),
                "host": self.host, "service": self.service, "decisions": list(self.decisions)}


@dataclass
class System:
    path: str                                    # vault-relative path of the map file
    repo: str = ""                               # the repo the code:: globs are relative to
    components: list[Component] = field(default_factory=list)

    def component_of(self, path: str) -> list[str]:
        """The components whose code:: globs claim `path` — every one of them when globs
        overlap, each listed once, in the map's component order."""
        return [c.id for c in self.components if c.matches(path)]

    def coverage(self, files: list[str]) -> dict:
        """Which of the repo's files the map claims: totals, the unclaimed files, and how
        many files each component claims (a file claimed by two components counts once
        toward claimed, once per component per_component)."""
        per = {c.id: 0 for c in self.components}
        unclaimed: list[str] = []
        for f in files:
            hits = self.component_of(f)
            if not hits:
                unclaimed.append(f)
            for cid in hits:
                per[cid] += 1
        return {"files": len(files), "claimed": len(files) - len(unclaimed),
                "unclaimed": unclaimed, "per_component": per}


# ------------------------------------------------- component edges and coverage ----
# The Graphify relations a component edge is built from. `imports_from` and the other
# CODE_RELS kinds stay out on purpose: the plan names imports and calls, and the
# spike's broader set made hub pairs drown everything else (design note system-layer.md).
EDGE_KINDS = ("imports", "calls")


def edges(sys: System, graph, max_examples: int = 3) -> dict:
    """The system map's cross-component edges, computed on each call from a Graphify graph.

    `graph` is a parsed Graphify graph (``{"nodes": [...], "edges": [...]}``), a path to a
    ``graph.json`` file, or None — the map's repo's cached graph. A reported edge joins two
    different components and counts the graph's `imports`/`calls` edges whose endpoints fall
    in files the two components claim:

        {"from": <component id>, "to": <component id>, "kind": "imports" | "calls",
         "weight": <number of underlying graph edges>,
         "examples": [[<from file>, <to file>], ...]}

    (a file claimed by two overlapping components emits each different-component pair; an
    endpoint no component claims, or a pair inside one component, is never reported).
    Edges are sorted by weight, then kind, then from, then to. Nothing is stored.

    Returns ``{"edges": [...], "reason": None}`` when derived, and
    ``{"edges": [], "reason": <why not>}`` when not — a stale, missing or corrupt
    graph is a reason, never an exception.
    """
    report = {"edges": [], "reason": None}
    if sys.repo:
        reason = _cache_reason(sys.repo)
        if reason:
            report["reason"] = reason
            return report
    if graph is None:
        graph = _cached_graph_path(sys.repo) if sys.repo else None
        if graph is None:
            report["reason"] = "no graph"
            return report
    data, error = _read_graph(graph)
    if data is None:
        report["reason"] = error
        return report
    report["edges"] = _derive_edges(sys, data, max_examples)
    return report


def coverage(sys: System, files) -> dict:
    """Which of the repo's files the map claims: ``{"claimed": [...], "unclaimed": [...]}``,
    in the input's order. Pure over the given list — callers pass `repo_files(sys.repo)`.
    A file claimed by several overlapping components sits in `claimed` once.
    `System.coverage` remains the richer per-component count the view renders."""
    claimed: list[str] = []
    unclaimed: list[str] = []
    for f in files or []:
        (claimed if sys.component_of(f) else unclaimed).append(f)
    return {"claimed": claimed, "unclaimed": unclaimed}


def _cache_reason(repo: str) -> str | None:
    """Why the repo's cached graph cannot be trusted, or None when it is fresh:
    the overlays' freshness view (rev sidecar when present, commits-since-build otherwise).
    A broken cache file (corrupt JSON, unreadable path) is a broken map, not an
    exception: anything the freshness lookup raises becomes a reason here."""
    from . import overlays  # late: service.py imports this module at load time

    try:
        fr = overlays.graph_freshness(repo)
    except Exception:  # overlays' read paths do not guard against a corrupt cache
        return "graph unreadable"
    if fr is None:
        return None
    if not fr.get("available", False):
        return fr.get("reason") or "no graph"
    return "graph stale" if fr.get("stale") else None


def _cached_graph_path(repo: str) -> Path | None:
    from . import overlays

    return overlays.graph_path(repo)


def _read_graph(graph):
    """The parsed graph — a dict as-is, a path read and parsed. ``(None, why)`` when
    the graph is missing or unreadable."""
    if isinstance(graph, (str, Path)):
        p = Path(graph)
        if not p.is_file():
            return None, "no graph"
        try:
            data = json.loads(p.read_text())
        except (OSError, ValueError):
            return None, "graph unreadable"
    elif isinstance(graph, dict):
        data = graph
    else:
        return None, "graph unreadable"
    if not isinstance(data, dict):
        return None, "graph unreadable"
    return data, None


def _derive_edges(sys: System, data: dict, max_examples: int) -> list[dict]:
    # Malformed entries (a non-string id, endpoint or source_file) are skipped, never
    # raised on: Graphify does not produce them, but edges() promises no exception.
    nodes = {n.get("id"): n for n in data.get("nodes") or []
             if isinstance(n, dict) and isinstance(n.get("id"), str)}
    comps: dict[str, list[str]] = {}

    def of(path: str) -> list[str]:
        if path not in comps:
            comps[path] = sys.component_of(path)
        return comps[path]

    agg: dict[tuple[str, str, str], tuple[int, set[tuple[str, str]]]] = {}
    for e in data.get("edges") or []:
        if not isinstance(e, dict):
            continue
        kind = e.get("relation")
        if kind not in EDGE_KINDS:
            continue
        src, tgt = e.get("source"), e.get("target")
        if not isinstance(src, str) or not isinstance(tgt, str):
            continue  # an unhashable endpoint would raise in nodes.get
        s, t = nodes.get(src), nodes.get(tgt)
        if not s or not t:
            continue
        sf, tf = s.get("source_file"), t.get("source_file")
        if not isinstance(sf, str) or not isinstance(tf, str):
            continue  # a non-file source_file claims no component
        cs, ct = of(sf), of(tf)
        if not cs or not ct:
            continue  # an endpoint no component claims cannot fall in a component
        for a in cs:
            for b in ct:
                if a == b:
                    continue  # inside one component: not a component edge
                w, ex = agg.get((a, b, kind), (0, set()))
                agg[(a, b, kind)] = (w + 1, ex | {(sf, tf)})
    out = [{"from": a, "to": b, "kind": k, "weight": w,
            "examples": [list(p) for p in sorted(ex)][:max_examples]}
           for (a, b, k), (w, ex) in agg.items()]
    out.sort(key=lambda x: (-x["weight"], x["kind"], x["from"], x["to"]))
    return out
