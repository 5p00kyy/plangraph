"""Risk score per task (design graph-architecture.md §2, noise rules §9).

`score(plan_path, nid)` is a pure read: it loads the plan, the cached code graph and the journal and
returns a journal-friendly dict. It never writes anything (see `journal.risk_scored` to record one).

    {"score": 0..100, "calibrated": False,
     "components": {blast, hub, file_class, test_gap, novelty, size, upstream}   # each 0..1
     "weights": {...}, "notes": {component: why}, "floors": [{"tier": "T2|T3", "why": str}],
     "reasons": [str], "graph": {...}, "owned": [path]}

The weights are guesses, hence `calibrated: false` until enough journaled outcomes exist.

Floors beat the score and are computed independently of the weights:
  - an owned file matches the plan's `protected:` globs                        -> T3
  - kind decision / gate / milestone (human-owned)                             -> T3
  - no machine-checkable accept criterion (`verify.parse_accept`: run / test / file / screen)    -> T2
  - the code graph is stale and an owned file is a hub                         -> T2

Graphify noise handling (§9): package `__init__.py` files are dropped from the graph, test files
never count as dependents, and `references` / INFERRED edges weigh 0.4 instead of 1.0. With no
code graph the graph-derived components are 0 and say "no code map" (silence is not safety, so the
reasons say so too). A corrupt graph.json reads the same — unavailable, with the exception text in a
`graph_error` note — instead of crashing `score`.
"""
from __future__ import annotations

import fnmatch
import json
import re
from collections import defaultdict
from functools import lru_cache
from pathlib import Path, PurePosixPath

from . import journal, overlays
from . import service as svc
from .analysis import _anchors, analyse
from .model import SIZE_WEIGHT, Plan, effective_repo, load_plan
from .verify import MACHINE_KINDS, parse_accept

WEIGHTS = {"blast": 0.25, "hub": 0.10, "file_class": 0.15, "test_gap": 0.15,
           "novelty": 0.10, "size": 0.10, "upstream": 0.15}
SOFT_EDGE = 0.4          # `references` and INFERRED edges: over-approximate, so they count less
HUMAN_KINDS = ("decision", "gate", "milestone")
NO_MAP = "no code map"

_LOCK_NAMES = {"package-lock.json", "yarn.lock", "pnpm-lock.yaml", "poetry.lock", "uv.lock", "cargo.lock",
               "gemfile.lock", "composer.lock", "go.sum", "pipfile.lock"}
_CONFIG_EXT = {".toml", ".ini", ".cfg", ".yaml", ".yml", ".conf", ".env"}
_DOC_EXT = {".md", ".rst", ".txt", ".adoc"}


# ------------------------------------------------------------------ paths --
def _norm(p: str) -> str:
    p = (p or "").strip().replace("\\", "/")
    while p.startswith("./"):
        p = p[2:]
    return p.rstrip("/")


def is_test_path(p: str) -> bool:
    pp = PurePosixPath(_norm(p))
    name = pp.name.lower()
    return (any(x in ("tests", "test", "__tests__", "spec", "specs") for x in pp.parts[:-1])
            or name.startswith("test_") or name.endswith(("_test.py", ".test.js", ".test.ts", ".test.tsx",
                                                          ".spec.js", ".spec.ts", "_test.go")))


def is_init_path(p: str) -> bool:
    return PurePosixPath(_norm(p)).name == "__init__.py"


def file_class(p: str) -> tuple[str, float]:
    """(class, risk 0..1) from the path alone. schema/lock/migration/config/AGENTS.md = 1.0."""
    pp = PurePosixPath(_norm(p))
    name, low = pp.name, pp.name.lower()
    parts = [x.lower() for x in pp.parts]
    if name in ("AGENTS.md", "CLAUDE.md"):
        return "instructions", 1.0
    if low in _LOCK_NAMES or low.endswith(".lock"):
        return "lock", 1.0
    if "migrations" in parts or "migration" in low or low.endswith(".sql") or "schema" in low:
        return "schema", 1.0
    if (low.startswith(("config", ".env", "dockerfile")) or pp.suffix.lower() in _CONFIG_EXT
            or low in ("pyproject.toml", "package.json", "setup.py", "makefile")):
        return "config", 1.0
    if is_test_path(p):
        return "test", 0.1
    if pp.suffix.lower() in _DOC_EXT or "docs" in parts:
        return "doc", 0.1
    return "source", 0.5


def _protected_globs(meta: dict) -> list[str]:
    raw = str((meta or {}).get("protected", "") or "")
    return [g.strip() for g in re.split(r"[,\n]", raw) if g.strip()]


def protected_hits(globs: list[str], paths: list[str]) -> list[str]:
    """Paths (files or directory anchors) that a `protected:` glob covers. A glob with no `/` matches
    basenames anywhere; a directory anchor is hit when a literal protected path lies inside it."""
    hits: list[str] = []
    for raw in paths:
        p = _norm(raw)
        if not p:
            continue
        for g in globs:
            g = _norm(g)
            lit = not any(c in g for c in "*?[")
            if (fnmatch.fnmatch(p, g) or (("/" not in g) and fnmatch.fnmatch(PurePosixPath(p).name, g))
                    or (lit and g.startswith(p + "/"))):
                hits.append(p)
                break
    return sorted(set(hits))


# ------------------------------------------------------------------ graph --
class _Weighted:
    """File-level dependents with Graphify noise rules applied. Built from graph.json, cached."""

    def __init__(self, path: Path):
        g = json.loads(path.read_text())
        nodes = {n["id"]: n for n in g.get("nodes", [])}
        self.files: set[str] = {_norm(n["source_file"]) for n in nodes.values() if n.get("source_file")}
        self.inn: dict[str, dict[str, float]] = defaultdict(dict)   # file -> {dependent file: weight}
        for e in g.get("edges", []):
            if e.get("relation") not in overlays.CODE_RELS:
                continue
            s, t = nodes.get(e.get("source")), nodes.get(e.get("target"))
            if not s or not t:
                continue
            sf, tf = _norm(s.get("source_file") or ""), _norm(t.get("source_file") or "")
            if not sf or not tf or sf == tf or is_init_path(sf) or is_init_path(tf):
                continue
            soft = e.get("relation") in ("references", "indirect_call") or str(e.get("confidence", "")).upper() == "INFERRED"
            w = SOFT_EDGE if soft else 1.0
            if w > self.inn[tf].get(sf, 0.0):
                self.inn[tf][sf] = w
        self.prod = sorted(f for f in self.files if not is_test_path(f) and not is_init_path(f))
        self.fanin = {f: sum(w for d, w in self.inn.get(f, {}).items() if not is_test_path(d)) for f in self.prod}
        vals = sorted(self.fanin.values())
        self.p90 = vals[min(len(vals) - 1, int(0.9 * len(vals)))] if vals else 0.0
        self._vals = vals

    def percentile(self, f: str) -> float:
        v = self.fanin.get(f, 0.0)
        if v <= 0 or not self._vals:
            return 0.0
        return sum(1 for x in self._vals if x < v) / len(self._vals)

    def blast(self, owned: set[str]) -> tuple[float, float, float]:
        d1: dict[str, float] = {}
        for f in owned:
            for d, w in self.inn.get(f, {}).items():
                if d not in owned and not is_test_path(d):
                    d1[d] = max(d1.get(d, 0.0), w)
        d2: dict[str, float] = {}
        for f in d1:
            for d, w in self.inn.get(f, {}).items():
                if d not in owned and d not in d1 and not is_test_path(d):
                    d2[d] = max(d2.get(d, 0.0), w * d1[f])
        a, b = sum(d1.values()), sum(d2.values())
        return min(1.0, (a + 0.5 * b) / max(4.0, self.p90)), a, b

    def test_edge(self, f: str) -> str:
        """'direct' (a test depends on f), 'transitive' (a test depends on something that depends on f), 'none'."""
        deps = self.inn.get(f, {})
        if any(is_test_path(d) for d in deps):
            return "direct"
        for d in deps:
            if any(is_test_path(x) for x in self.inn.get(d, {})):
                return "transitive"
        return "none"


@lru_cache(maxsize=8)
def _weighted(path: str, mtime: float) -> _Weighted:
    return _Weighted(Path(path))


def _expand(files: set[str], anchors: list[str]) -> set[str]:
    out: set[str] = set()
    for a in anchors:
        a = _norm(a)
        if a in files:
            out.add(a)
        else:
            out.update(f for f in files if f.startswith(a + "/"))
    return out


# ------------------------------------------------------------------ score --
def _clip(x: float) -> float:
    return max(0.0, min(1.0, x))


def _score_leaf(plan: Plan, rel: str, nid: str, an) -> dict:
    node = plan.nodes[nid]
    repo = svc._repo(plan)
    anchors = [_norm(a) for a in _anchors(plan, nid)]
    gpath = overlays.graph_path(repo) if repo else None
    graph_error = None
    if gpath:
        try:
            wg = _weighted(str(gpath), gpath.stat().st_mtime)
        except (OSError, ValueError) as e:
            # A corrupt graph.json says so: unavailable map + the error, instead of crashing the score
            # (a truncated graph.json is a JSONDecodeError, a ValueError; a missing one is an OSError)
            wg = None
            graph_error = f"{type(e).__name__}: {e}"
    else:
        wg = None
    graph_files = wg.files if wg else set()
    in_graph = _expand(graph_files, anchors) if wg else set()
    owned = sorted(in_graph | {a for a in anchors if a in graph_files} or anchors)
    # anchors that are files but absent from the graph are new (or in a language the graph doesn't cover)
    new_files = [a for a in anchors if wg and a not in graph_files and not _expand(graph_files, [a])]
    notes: dict[str, str] = {}
    reasons: list[str] = []
    comp: dict[str, float] = {}
    floors: list[dict] = []

    # blast + hub -----------------------------------------------------------------------------
    if wg is None:
        comp["blast"] = comp["hub"] = comp["test_gap"] = 0.0
        notes["blast"] = notes["hub"] = notes["test_gap"] = NO_MAP
        if graph_error:
            notes["graph_error"] = graph_error      # the map is not missing, it is broken — with the error
            reasons.append(f"corrupt code map: {graph_error}")
        reasons.append(f"{NO_MAP}: blast, hub and test gap are unknown, not zero")
        hub_files: list[str] = []
        stale = None
    else:
        prod_owned = {f for f in in_graph if f in wg.fanin}
        b, d1, d2 = wg.blast(in_graph)
        comp["blast"] = _clip(b)
        notes["blast"] = f"{d1:g} direct + {d2:g} indirect production dependents (P90 fan-in {wg.p90:g})"
        pct = max((wg.percentile(f) for f in prod_owned), default=0.0)
        comp["hub"] = _clip(pct)
        hub_files = sorted(f for f in prod_owned if wg.fanin[f] >= 3 and wg.percentile(f) >= 0.8)
        notes["hub"] = (f"highest file fan-in percentile {pct:.2f}" if prod_owned
                        else "no owned production files in the graph")
        if b >= 0.5:
            reasons.append(f"blast radius: {d1:g} direct and {d2:g} indirect production dependents")
        if hub_files:
            reasons.append("owns hub file(s): " + ", ".join(hub_files))
        gaps = []
        for f in sorted(prod_owned):
            gaps.append({"none": 1.0, "transitive": 0.5, "direct": 0.0}[wg.test_edge(f)])
        gaps += [1.0 for f in new_files if not is_test_path(f) and file_class(f)[0] == "source"]
        comp["test_gap"] = _clip(sum(gaps) / len(gaps)) if gaps else 0.0
        notes["test_gap"] = "graph reachability, not coverage" + ("" if gaps else " (no owned production files)")
        if comp["test_gap"] >= 0.5:
            reasons.append("little or no test reaches the owned files (graph reachability, not coverage)")
        # judged against the branch the plan lands on (worktrees:<base>), not the checkout's HEAD: a
        # plan whose main checkout sits on main read as stale forever, and every hub card went to the owner
        fr = overlays.graph_freshness(repo, overlays.plan_base_ref(plan.meta))
        stale = bool(fr.get("stale")) if fr else None

    # file class ------------------------------------------------------------------------------
    globs = _protected_globs(plan.meta)
    check_paths = sorted(set(owned) | set(anchors))
    prot = protected_hits(globs, check_paths) if globs else []
    classes = [(p, *file_class(p)) for p in check_paths]
    top = max(classes, key=lambda c: c[2], default=None)
    comp["file_class"] = 1.0 if prot else (top[2] if top else 0.0)
    notes["file_class"] = (f"protected: {', '.join(prot)}" if prot
                           else f"{top[1]} file {top[0]}" if top else "no owned files")
    if top and top[2] >= 1.0 and not prot:
        reasons.append(f"owns {top[1]} file {top[0]}")
    if prot:
        floors.append({"tier": "T3", "why": "owns protected file(s): " + ", ".join(prot)})
        reasons.append("owns protected file(s): " + ", ".join(prot))

    # novelty ---------------------------------------------------------------------------------
    nov = 0.0
    if wg is not None and anchors:
        nov += len(new_files) / len(anchors)
    if not anchors:
        nov += 0.5
        reasons.append("no code:: files listed, so ownership is unknown")
    outcomes = _history_outcomes(rel)
    if outcomes < 5:
        nov += 0.3
    comp["novelty"] = _clip(nov)
    notes["novelty"] = (f"{len(new_files)} new file(s) of {len(anchors)}; " if wg is not None else f"{NO_MAP} for new files; ") \
        + ("no anchors; " if not anchors else "") + f"{outcomes} journaled outcome(s) (<5 adds .3)"

    # size ------------------------------------------------------------------------------------
    sz = 0.6 * min(1.0, SIZE_WEIGHT.get(node.size, 2.0) / max(SIZE_WEIGHT.values())) + 0.4 * min(1.0, len(owned) / 5)
    comp["size"] = _clip(sz)
    notes["size"] = f"size {node.size or 'unset (M)'}, {len(owned)} owned path(s)"

    # upstream uncertainty --------------------------------------------------------------------
    up = sorted(an.deps.get(nid, set()))
    unfinished = list(an.blocked_by.get(nid, []))
    up_review = [u for u in unfinished if plan.nodes[u].status == "review"]
    shaky = _shaky_upstream(rel, up)
    u = min(1.0, len(unfinished) / 3) * 0.35 + (0.15 if up_review else 0.0) + (0.2 if shaky else 0.0)
    why = [f"{len(unfinished)} unfinished upstream"] if unfinished else []
    if up_review:
        why.append("upstream only in review")
    if shaky:
        why.append("upstream had failed verify / changes requested: " + ", ".join(sorted(shaky)))
    moved: list[str] = []
    node_repo = effective_repo(plan, nid)   # cross-repo lanes: the other repo's git log, not the plan's
    if node_repo and anchors:
        try:
            since = max((svc.VAULT / f).stat().st_mtime for f in plan.files)
            moved = overlays.git_recent_changes(node_repo, anchors, since)
        except OSError:
            moved = []
    if moved:
        u += 0.15
        why.append("owned code changed since the plan was edited")
    if stale:
        u += 0.15
        why.append("code graph is stale")
    comp["upstream"] = _clip(u)
    notes["upstream"] = "; ".join(why) or "upstream settled"
    if comp["upstream"] >= 0.35:
        reasons.append("upstream uncertainty: " + notes["upstream"])

    # floors ----------------------------------------------------------------------------------
    if node.kind in HUMAN_KINDS:
        floors.append({"tier": "T3", "why": f"kind {node.kind} is human-owned"})
    runnable = [c for c in parse_accept(node.fl("accept")) if c.kind in MACHINE_KINDS]
    if not runnable and node.kind not in HUMAN_KINDS:
        floors.append({"tier": "T2", "why": "no runnable accept criterion (nothing a machine can check)"})
    if stale and hub_files:
        floors.append({"tier": "T2", "why": "code graph is stale and the task owns hub file(s): " + ", ".join(hub_files)})
    for f in floors:
        if f["why"] not in reasons:
            reasons.append(f["why"])

    score = round(100 * sum(WEIGHTS[k] * comp[k] for k in WEIGHTS))
    return {"score": int(score), "calibrated": False,
            "components": {k: round(comp[k], 3) for k in WEIGHTS}, "weights": dict(WEIGHTS), "notes": notes,
            "floors": floors, "reasons": reasons, "owned": owned,
            "graph": {"available": wg is not None, "stale": stale, "hubs": hub_files,
                      "new_files": new_files, "covers": "graph.json" if wg else NO_MAP,
                      "graph_error": graph_error}}


def _history_outcomes(rel: str) -> int:
    try:
        return len(journal.read_entries(rel, kinds=["owner.action", "review.verdict"]))
    except (OSError, ValueError):  # journal unreadable (I/O or parse): history unknown, not a crash
        return 0


def _shaky_upstream(rel: str, upstream: list[str]) -> set[str]:
    """Upstream nodes with a failed verify or a 'changes' round in the journal."""
    if not upstream:
        return set()
    bad: set[str] = set()
    try:
        for e in journal.read_entries(rel, kinds=["verify.result", "review.verdict", "owner.action"]):
            n = e.get("node")
            if n not in upstream:
                continue
            k = journal.kind_of(e)
            if (k == "verify.result" and e.get("ok") is False) or \
               (k == "review.verdict" and e.get("verdict") in ("changes", "block", "reject")) or \
               (k == "owner.action" and e.get("action") in ("changes", "reject")):
                bad.add(n)
    except (OSError, ValueError):  # journal unreadable (I/O or parse): upstream unknown, not a crash
        pass
    return bad


def score(plan_path: str, nid: str) -> dict:
    """Risk of one node. For a group node, the riskiest of its leaves (named in `leaf`). Raises KeyError
    for an unknown node. Pure read."""
    rel = svc._safe_rel(plan_path)
    plan = load_plan(svc.VAULT, rel)
    if nid not in plan.nodes:
        raise KeyError(nid)
    an = analyse(plan)
    leaves = plan.leaves(nid)
    results = [(l, _score_leaf(plan, rel, l, an)) for l in leaves]
    leaf, best = max(results, key=lambda r: (r[1]["score"], len(r[1]["floors"])))
    if len(results) > 1:
        best = dict(best)
        best["leaf"] = leaf
        seen = {(f["tier"], f["why"]) for f in best["floors"]}
        best["floors"] = best["floors"] + [f for _, r in results for f in r["floors"] if (f["tier"], f["why"]) not in seen]
    return best


def floor_tier(result: dict | None) -> str | None:
    """Highest tier named by the floors of a risk result (T3 > T2), or None."""
    tiers = {f.get("tier") for f in (result or {}).get("floors", [])}
    return "T3" if "T3" in tiers else "T2" if "T2" in tiers else None
