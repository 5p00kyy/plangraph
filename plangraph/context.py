"""Context packs from the code graph.

A pack answers, for every file a card owns: what it calls (the interfaces it builds on),
who calls it (the calls that must keep working), and the tests to keep green. The brief
renders the pack so a worker starts from it instead of touring the repo: no file listing,
no opening callers, no grepping for tests. Data comes from the pinned Graphify graph
(overlays.graph_path/graph_rev), plus the card's accept:: lines for its own tests.
"""
from __future__ import annotations

import json
import re
from collections import defaultdict
from functools import lru_cache
from pathlib import Path

from . import overlays as ov

# Symbol-to-symbol relations that count as "calls" for the pack display.
CALL_RELS = {"calls", "indirect_call", "uses", "references", "inherits"}
# File-level import relations add dependents for the "tests to keep green" computation only
# (an importer may never call a symbol the graph names).
DEP_RELS = CALL_RELS | {"imports", "imports_from"}

MAX_CALLEES = 8      # callee files listed per owned file
MAX_CALLERS = 8      # caller files listed per owned file
MAX_TESTS = 8
SHORT_PER_SIDE = 4   # per side in short mode
SIG_LEN = 70         # a signature longer than this is cut

_TEST_PATH = re.compile(r"(?:tests?/[\w./-]+|(?<![\w/.])test_[\w./-]*\.(?:py|js|ts|mjs|tsx))")
_DEF = re.compile(r"^(?:def |async def |class |export (?:async )?(?:function |class )?)")


def _testy(f: str) -> bool:
    """A repo path that reads as a test file."""
    name = f.rsplit("/", 1)[-1]
    return (f.startswith(("tests/", "test/")) or "/tests/" in f or "/test/" in f
            or name.startswith("test_")
            or name.endswith(("_test.py", ".test.ts", ".test.js", ".test.tsx", ".test.mjs",
                              ".spec.ts", ".spec.js")))


@lru_cache(maxsize=8)
def _graph(path: str, mtime: float) -> dict:
    """The pinned graph.json parsed into what the pack needs: nodes by id and call edges."""
    g = json.loads(Path(path).read_text())
    nodes: dict[str, dict] = {}
    for n in g.get("nodes", []):
        if n.get("source_file"):
            nodes[n["id"]] = {"label": n.get("label") or Path(n["source_file"]).name,
                              "file": n["source_file"], "loc": n.get("source_location") or ""}
    edges = [(e["source"], e["target"], e.get("relation")) for e in g.get("edges", [])
             if e.get("source") and e.get("target") and e.get("relation") in DEP_RELS]
    return {"nodes": nodes, "edges": edges}


@lru_cache(maxsize=512)
def _def_line(root: str, f: str, loc: str) -> str | None:
    """The def/class line a graph symbol points at, for a real signature; None when it cannot
    be read (the file moved since the graph was pinned, so the caller falls back to the label)."""
    m = re.match(r"L(\d+)", loc or "")
    if not m:
        return None
    try:
        lines = (Path(root) / f).read_text(errors="replace").splitlines()
    except OSError:
        return None
    i = int(m.group(1))
    if not 1 <= i <= len(lines):
        return None
    t = lines[i - 1].strip()
    if not _DEF.match(t):
        return None
    return t.rstrip(":;").strip()


def _sig(root: str, f: str, s: dict) -> str:
    d = _def_line(root, f, s.get("loc", "")) if root else None
    sig = d if d else s["label"]
    return sig[: SIG_LEN - 1] + "…" if len(sig) >= SIG_LEN else sig


def pack(root: str, anchors: list[str], accept: list[str] | None = None) -> dict:
    """The context pack for `anchors` (repo-relative files the card owns), read from the repo's
    pinned code graph. `root` is where the files live (a card worktree or the repo). `accept`
    are the card's accept:: lines; test paths named in them are the card's own tests.
    Returns {} when there is no graph for `root`; `unresolved` lists anchors the graph does not
    know (new files are expected to be there)."""
    p = ov.graph_path(root)
    if not p:
        return {}
    data = _graph(str(p), p.stat().st_mtime)
    nodes, edges = data["nodes"], data["edges"]
    files = {n["file"] for n in nodes.values()}
    owned: set[str] = set()
    unresolved: list[str] = []
    for a in anchors:
        a = a.strip().rstrip("/")
        hit = ({a} if a in files else set()) | {f for f in files if f.startswith(a + "/")}
        if hit:
            owned |= hit
        else:
            unresolved.append(a)
    if not owned and not unresolved:
        return {}

    calls: dict[str, dict[str, dict[str, dict]]] = defaultdict(lambda: defaultdict(dict))
    callers: dict[str, dict[str, dict[str, dict]]] = defaultdict(lambda: defaultdict(dict))
    tests: dict[str, set[str]] = defaultdict(set)
    for a, b, rel in edges:
        na, nb = nodes.get(a), nodes.get(b)
        if not na or not nb:
            continue
        fa, fb = na["file"], nb["file"]
        if fa == fb:
            continue
        # dependents for the tests line, from either endpoint shape (symbol or file node)
        if rel in DEP_RELS:
            if _testy(fa) and fb in owned:
                tests[fb].add(fa)
            if _testy(fb) and fa in owned:
                tests[fa].add(fb)
        if rel not in CALL_RELS:
            continue
        if fa in owned and fb not in owned:
            calls[fa][fb][nb["label"]] = nb
        if fb in owned and fa not in owned and not _testy(fa):
            callers[fb][fa][na["label"]] = na

    out: dict[str, dict] = {}
    for f in sorted(owned):
        out[f] = {"calls": dict(calls.get(f, {})), "callers": dict(callers.get(f, {})),
                  "tests": sorted(tests.get(f, set()))}
    listed = {t for d in out.values() for t in d["tests"]}
    accept_tests = sorted({m.rstrip("/") for line in (accept or []) for m in _TEST_PATH.findall(line)} - listed)
    return {"files": out, "unresolved": unresolved, "accept_tests": accept_tests}


def render_pack(root: str, pk: dict, mode: str = "full") -> list[str]:
    """Render a packed pack (from `pack`) as brief lines. mode: full | short | drop.
    `short` halves the listing and skips reading def lines; `drop` renders nothing (the brief's
    contract keeps the plain caller-file list either way)."""
    if not pk or mode == "drop" or not pk.get("files"):
        return []
    n = SHORT_PER_SIDE if mode == "short" else MAX_CALLEES
    sig = (lambda f, s: s["label"]) if mode == "short" else (lambda f, s: _sig(root, f, s))
    rev = ov.graph_rev(root) or {}
    head = "## Context pack"
    if rev.get("rev"):
        stale = ", stale" if rev.get("stale") else ""
        head += f" (code graph @ {rev['rev'][:12]}{stale})"
    out = ["", head, "No repo tour: what your files call, who calls them, and the tests to keep green."]
    for f, d in sorted(pk["files"].items()):
        out.append(f"### `{f}`")
        if d["calls"]:
            out.append("- calls (interfaces you build on):")
            for tf, by_label in sorted(d["calls"].items())[:n]:
                out.append(f"  - `{tf}`: " + ", ".join(sig(tf, by_label[k]) for k in sorted(by_label)))
        else:
            out.append("- calls: none in the graph")
        if d["callers"]:
            out.append("- called by (keep these working):")
            for tf, by_label in sorted(d["callers"].items())[:n]:
                out.append(f"  - `{tf}`: " + ", ".join(sig(tf, by_label[k]) for k in sorted(by_label)))
        if d["tests"]:
            out.append("- tests to keep green: " + ", ".join(f"`{t}`" for t in d["tests"][:MAX_TESTS]))
    if pk.get("accept_tests"):
        out.append("Card tests (from Done when): " + ", ".join(f"`{t}`" for t in pk["accept_tests"]))
    if pk.get("unresolved"):
        out.append("Note: anchors not in the code graph (new files?): " + ", ".join(f"`{a}`" for a in pk["unresolved"]))
    return out
