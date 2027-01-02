"""One service layer used by the HTTP API, the MCP server and the CLI."""
from __future__ import annotations

import os
import random
import re
import shutil
import time
from pathlib import Path
from typing import Callable

from . import journal, localnotes, overlays as ov, paths, people, shared, system
from . import context as cpack
from .analysis import analyse, downstream
from .model import WHOS, Plan, find_plans, load_plan, resolve_link, resolve_need, sha, slugify, superseded_by
from .ops import Conflict, OpError, apply_ops, apply_ops_holding_notes, batch_reason, target_plans

from . import settings as _settings  # noqa: E402
VAULT = _settings.plans_dir()  # the plans folder: PLANGRAPH_VAULT, else Settings > General, else ~/plangraph


MAX_SKILLS = 3
LOOK_SKILL = "plangraph-look"


# `commits.trailer` (Settings > factory): may a commit carry the plan reference? Registered here, at import,
# the way api.py registers `updates.check` and notify.py registers `notify.target`: settings.SCHEMA grows by
# one bool, so the Settings screen, POST /api/settings and settings.get learn the key the same way they learn
# every other one.
def _register_commits_trailer() -> None:
    if "commits.trailer" in _settings.BY_KEY:
        return
    s = _settings.Setting(
        key="commits.trailer", section="factory", label="Add a plan reference to commits",
        help="On: every commit the factory makes ends with `plangraph: <plan> node <id>`, so git history says "
             "which plan task a commit came from. Off: commits read like your own.",
        type="bool", default=False, order=2)
    _settings.SCHEMA = _settings.SCHEMA + (s,)
    _settings.BY_KEY[s.key] = s
    _settings.SECTIONS.setdefault("factory", "Where the factory tells you a task is stuck.")


_register_commits_trailer()

# `writing.*` (Settings > factory): the house style a published commit message is held to. The defaults are plain
# English (no dashes standing in for punctuation, none of the words generated text leans on); a project with another
# style changes or empties them, and an empty list checks nothing.
WRITING_AVOID_DEFAULT = ("delve, robust, seamless, seamlessly, leverage, leverages, comprehensive, ensures, "
                         "utilize, utilizes, streamline, streamlines, enhance, enhances, crucial, pivotal, "
                         "elevate, empower, cutting-edge, game-changer")


def _register_writing() -> None:
    for s in (
        _settings.Setting(
            key="writing.no_dashes", section="factory", label="Refuse dashes used as punctuation in commit messages",
            help="On: a commit message or pull request description that uses a dash as punctuation (an em dash, an en dash outside a number range, a spaced hyphen mid-sentence) is sent back to the "
                 "builder to rewrite with commas, colons or full stops.",
            type="bool", default=True, order=3),
        _settings.Setting(
            key="writing.avoid", section="factory", label="Words a commit message may not use",
            help="Comma-separated words or phrases. A commit message or pull request description using one is sent "
                 "back to the builder with the word named. Empty: no word list.",
            type="str", default=WRITING_AVOID_DEFAULT, order=4),
        _settings.Setting(
            key="writing.examples", section="factory", label="Show the builder recent commits as examples",
            help="How many of the repository's own recent commits (ones with a real body) go into each task as "
                 "examples of the house style. 0: none.",
            type="int", default=2, min=0, max=5, order=5),
    ):
        if s.key not in _settings.BY_KEY:
            _settings.SCHEMA = _settings.SCHEMA + (s,)
            _settings.BY_KEY[s.key] = s


_register_writing()


def _setting(key: str, fallback):
    try:
        return _settings.get(key)
    except KeyError:
        return fallback


def writing_avoid() -> list[str]:
    raw = str(_setting("writing.avoid", WRITING_AVOID_DEFAULT) or "")
    return [w.strip() for w in re.split(r"[,\n]", raw) if w.strip()]


# A dash standing in for a comma: any em dash, an en dash that is not a range between numbers ("3\u20135" is
# fine), or a hyphen with a space either side mid-line. A "- " that starts a line is a list bullet, and hyphens
# inside words or flags are untouched.
_DASH_PUNCT = re.compile(r"\u2014|(?<!\d)\u2013|\u2013(?!\d)|(?<=\S) - (?=\S)")


def _dash_as_punctuation(text: str) -> bool:
    return any(_DASH_PUNCT.search(re.sub(r"`[^`]*`", "", line)) for line in text.splitlines())


def style_problems(text: str) -> list[str]:
    """House-style problems in published text, from the `writing.*` settings."""
    out: list[str] = []
    if _setting("writing.no_dashes", True) and _dash_as_punctuation(text or ""):
        out.append("it uses a dash as punctuation; use a comma, colon or full stop instead")
    hits = [w for w in writing_avoid() if re.search(rf"(?<![\w-]){re.escape(w)}(?![\w-])", text or "", re.I)]
    if hits:
        out.append("it uses " + ", ".join(f"'{w}'" for w in hits) + "; say it plainly")
    return out


def style_examples(repo: str, ref: str, n: int | None = None) -> list[str]:
    """Up to `n` (setting `writing.examples`) recent commits on `ref` with a real body, newest first, as
    `subject\n\nbody`: the repository's own voice, read live so it never goes stale. [] when git cannot say."""
    import subprocess
    n = int(_setting("writing.examples", 2) if n is None else n)
    if n <= 0 or not repo or not ref:
        return []
    try:
        r = subprocess.run(["git", "-C", repo, "log", "-n", "60", "--no-merges", "--format=%s%x00%b%x1e", ref],
                           capture_output=True, text=True, timeout=20)
    except (OSError, subprocess.SubprocessError):
        return []
    out: list[str] = []
    for rec in (r.stdout or "").split("\x1e"):
        if "\x00" not in rec:
            continue
        subject, body = (x.strip() for x in rec.split("\x00", 1))
        msg = {"subject": subject, "body": body, "testing": "Docs only."}
        if 150 <= len(body) <= 900 and not message_problems(msg, testing=False):
            out.append(f"{subject}\n\n{body}")
        if len(out) >= n:
            break
    return out


def _meta_list(value: str) -> list[str]:
    """A frontmatter list: `[a, b]` or a plain comma string -> [a, b]."""
    v = (value or "").strip()
    if v.startswith("[") and v.endswith("]"):
        v = v[1:-1]
    return [x.strip().strip("\"'") for x in v.split(",") if x.strip()]


def skills_for(plan, nid: str = "", extra: list[str] | None = None) -> list[str]:
    """The skills to load on this node's worker card: the caller's explicit list first, then the
    node's `skills::`, then the plan's `skills:` frontmatter. A plan with `preview:` always loads
    plangraph-look first. Deduplicated, capped at MAX_SKILLS (the look skill counts toward the cap)."""
    node = plan.nodes.get(nid)
    wanted = list(extra or []) + (node.fl("skills") if node else []) + _meta_list(plan.meta.get("skills", ""))
    out = [LOOK_SKILL] if str(plan.meta.get("preview") or "").strip() else []
    for s in wanted:
        if s and s not in out:
            out.append(s)
    return out[:MAX_SKILLS]


def _safe_rel(path: str) -> str:
    p = (VAULT / path).resolve()
    if not str(p).startswith(str(VAULT.resolve()) + os.sep) or p.suffix != ".md":
        raise ValueError(f"Plan path must be a .md file inside the vault (vault: {VAULT.resolve()})")
    return str(p.relative_to(VAULT.resolve()))


def _require_plan(path: str) -> str:
    """_safe_rel plus a missing-file check: a missing plan (or a missing vault directory) raises
    the same error, naming the resolved vault so a user pointing PLANGRAPH_VAULT at the wrong
    place sees the exact path that was resolved. Writes that create a plan still use _safe_rel."""
    rel = _safe_rel(path)
    f = VAULT / rel
    if not f.is_file():
        raise ValueError(f"Plan file not found: {f.resolve()} (vault: {VAULT.resolve()})")
    return rel


def list_plans() -> list[dict]:
    out = []
    for p in find_plans(VAULT):
        try:
            v = view(p["path"], overlays=False)
            s = v["summary"]
            out.append({**p, "title": v["title"], "repo": str((v.get("meta") or {}).get("repo") or "").strip(),
                        **{k: s[k] for k in ("leaves", "done", "ready", "errors", "warnings")}})
        except Exception as e:  # a broken plan must not hide the others
            out.append({**p, "error": str(e)})
    return out


def _repo(plan: Plan) -> str | None:
    r = plan.meta.get("repo", "").strip()
    return r or None


def _plan_anchors(plan: Plan) -> list[str]:
    """Every code:: anchor in the plan — the file set the co-change history scan covers."""
    out: set[str] = set()
    for n in plan.nodes.values():
        out.update(a.rstrip("/") for a in n.fl("code") if a and a.rstrip("/"))
    return sorted(out)


NOT_STARTED = ("idea", "next")  # statuses before the work has begun: its files may simply not exist yet


def _new_entries(node) -> set[str]:
    """code:: entries the node marks `new::` — files the task will create, expected to be absent
    until the work lands. Each `new::` line is a comma list (`a, b` or `[a, b]`)."""
    out = set()
    for v in node.fields.get("new", []):
        out.update(x.rstrip("/") for x in _meta_list(v))
    return out


# ---- view cache ------------------------------------------------------------------------------------
# One view costs ~0.6 s warm (a git call per repo question, the journal read whole, the analysis), and the web asks
# for it on every poll, every sheet open and /api/node. The answer only changes when something it reads changes, so
# it is kept under a key of: the plan's files, the plan's journal and autopilot.json (mtime and size), this
# machine's notes for the plan and shared.json, the Kanban databases (and their -wal files, where an open
# card's state lands) and the repo's HEAD/index. A short ceiling
# (_VIEW_TTL) bounds what the key cannot see (an edit in the working tree, a clock-driven line).
_VIEW_TTL = 20.0
# Off for library callers (the CLI, the factory loop, tests that fake Kanban in-process: a fake the key cannot see
# would be served stale); the API server turns it on, where every change goes through a file the key watches.
CACHE_VIEWS = False   # `python -m plangraph.api` sets it for the served process
_VIEW_CACHE: dict[tuple[str, bool], dict] = {}
_VIEW_CACHE_MAX = 160


def _stamp(p: Path) -> tuple[int, int] | None:
    try:
        st = p.stat()
    except OSError:
        return None
    return (st.st_mtime_ns, st.st_size)


def _view_key(rel: str, files: list[str], repo: str | None, overlays: bool = True) -> tuple:
    parts = [str(VAULT), str(journal.journal_dir()), tuple(_stamp(VAULT / f) for f in files),
             _stamp(journal.plan_file(rel)), _stamp(journal.journal_dir() / "autopilot.json"),
             _stamp(localnotes.notes_path(rel)), _stamp(paths.state_dir() / shared.STATE_NAME)]
    if overlays:   # a bare view never reads a board, so a card moving on any board must not drop it
        kan = []
        for _b, db in ov.kanban_dbs():
            kan.append((str(db), _stamp(db), _stamp(Path(str(db) + "-wal"))))
        parts.append(tuple(kan))
    if repo:
        g = Path(repo) / ".git"
        parts.append((_stamp(g / "HEAD"), _stamp(g / "index"), _stamp(g / "refs" / "heads")))
    return tuple(parts)


def view(path: str, overlays: bool = True, shared: bool = False) -> dict:
    """`_view` behind the cache above. The caller gets its own copy (needs.py and dispatch.py annotate nodes in
    place); `shared=True` hands back the cached object itself, for a caller that only reads."""
    import copy
    rel = _require_plan(path)
    if not CACHE_VIEWS:
        return _view(rel, overlays)
    own = (lambda x: x) if shared else copy.deepcopy
    hit = _VIEW_CACHE.get((rel, overlays))
    if hit is not None and time.monotonic() - hit["at"] < _VIEW_TTL:
        if _view_key(rel, hit["files"], hit["repo"], overlays) == hit["key"]:
            return own(hit["view"])
    # the key is taken BEFORE the build: a change landing mid-build leaves a key that no longer matches,
    # so the next read rebuilds instead of serving a view older than its key
    plan_files = sorted(load_plan(VAULT, rel).files)
    repo = _repo(load_plan(VAULT, rel)) if overlays else None
    key = _view_key(rel, plan_files, repo, overlays)
    out = _view(rel, overlays)
    if sorted(out["files"]) != plan_files:
        key = _view_key(rel, out["files"], repo, overlays)
    _VIEW_CACHE[(rel, overlays)] = {"at": time.monotonic(), "view": out, "files": out["files"], "repo": repo,
                                    "key": key}
    # two entries per plan (bare for the list, full for the screen): room for every plan in a big vault,
    # or the floor and the plan list evict each other's entries on every poll
    if len(_VIEW_CACHE) > _VIEW_CACHE_MAX:
        _VIEW_CACHE.pop(min(_VIEW_CACHE, key=lambda k: _VIEW_CACHE[k]["at"]))
    return own(out)


def _view(path: str, overlays: bool = True) -> dict:
    """Everything a client needs to draw and reason about one plan."""
    rel = _require_plan(path)
    plan = load_plan(VAULT, rel)
    repo = _repo(plan)
    base = ov.plan_base_ref(plan.meta)  # worktrees:<base> plans land on base — the map and the
    # anchors must describe that branch, not the checkout this plan happens to live in
    host = ov.repo_host(plan.meta)  # repo_host: plans are mapped on that host — never on a local copy
    cg = ov.code_graph(repo, host=host, ref=base) if overlays and repo else None
    an = analyse(plan, code_neighbours=cg.neighbours if cg else None,
                 co_change=ov.co_change_callable(repo, _plan_anchors(plan)) if overlays and repo else None)

    kan = ov.kanban_lookup([n.f("card") for n in plan.nodes.values() if n.f("card")]) if overlays else {}
    gv = ov.git_overview(repo) if overlays and repo else None
    plan_mtime = max((VAULT / f).stat().st_mtime for f in plan.files)

    held: dict[str, dict] = {}
    for w in an.waves:
        for d in w["deferred"]:
            if d["node"] not in held:
                files = next((c["files"] for c in an.conflicts if {c["a"], c["b"]} == {d["node"], d.get("because")}), [])
                held[d["node"]] = {"wave": w["index"], "because": d.get("because"), "reason": d.get("reason", "clash"),
                                   "files": files}
    wave_of = {x: w["index"] for w in an.waves for x in w["nodes"]}
    nodes_out = []
    has_repo = bool(repo)
    try:
        is_shared = shared.entry(rel) is not None
    except Exception:  # noqa: BLE001 - a damaged list of shared plans must not stop the view from drawing
        is_shared = False
    # who this machine's person is, asked once and only when a task is taken on a shared plan
    me = people.me() if is_shared and any(str(x.f("taken") or "").strip() for x in plan.nodes.values()) else ""
    try:
        owed_here = {o["node"]: o.get("status") or "done" for o in localnotes.owed(rel)}
    except Exception:  # noqa: BLE001 - unreadable notes must not stop the view from drawing
        owed_here = {}
    other_held = 0  # shared plan: ready tasks the other person holds, no longer ready for this one
    for n in plan.walk():
        d = {
            "id": n.id, "title": n.title, "parent": n.parent, "children": n.children,
            "depth": n.level - 1, "file": n.file, "line": n.line + 1,
            "status": n.status, "eff": an.eff_status.get(n.id, n.status), "kind": n.kind,
            "size": n.size, "owner": n.f("owner"),
            "who": n.effective_who(has_repo), "who_explicit": bool(n.who_explicit),
            "needs": n.fl("needs"), "code": n.fl("code"), "accept": n.fl("accept"),
            "card": n.f("card"), "branch": n.f("branch"), "subplan": n.f("plan"),
            "answer": n.answer, "option": n.fl("option"),
            "options": n.options if n.kind == "decision" else [],
            "fields": {k: v for k, v in n.fields.items()
                       if k not in {"needs", "code", "accept", "card", "branch", "status", "kind", "size", "owner", "id", "plan", "answer", "option", "who"}},
            "desc": n.desc, "progress": an.progress.get(n.id),
            "ready": n.id in an.ready, "waiting_on": an.blocked_by.get(n.id, []),
            "critical": n.id in an.critical, "slack": an.slack.get(n.id),
            "wave": wave_of.get(n.id), "held": held.get(n.id) if n.id in an.ready else None,
            "checks": [c for c in an.checks if c.get("node") == n.id],
        }
        holder = str(n.f("taken") or "").strip() if is_shared else ""
        mine = bool(holder) and people.same(holder, me)
        d["taken"], d["taken_at"] = holder, str(n.f("taken_at") or "").strip() if is_shared else ""
        d["suggested"], d["mine"] = (str(n.f("suggested") or "").strip() if is_shared else ""), mine
        if holder and not mine:
            # some other person holds this task: not ready for me, and in progress (someone is on it)
            if n.id in an.ready:
                other_held += 1
            d["ready"] = False
            if d["eff"] not in ("done", "dropped"):
                d["eff"] = "active"
        live: dict = {}
        if d["card"] and d["card"] in kan:
            k = kan[d["card"]]
            live["kanban"] = k
            # While the card is open it owns the state: show the card's state, not the plan's status::.
            # A finished card is "review" (your turn to check and accept); only landing writes status:: done,
            # and only that unlocks downstream work.
            if not n.children and ov.card_open(n.status, k) and ov.card_eff(k["status"]):
                d["eff"] = ov.card_eff(k["status"])
                d["ready"] = False
                d["held"] = None
                d["card_state"] = k["status"]
                if k["status"] in ("done", "archived"):
                    live["worker_done"] = True
            live["drift"] = _card_drift(n.status, k["status"]) or None
            if not live["drift"]:
                del live["drift"]
        elif d["card"] and overlays:
            live["kanban"] = {"missing": True}
        if n.id in owed_here:
            # the work is merged and its plan tick is owed until GitHub answers (factory.retry_owed):
            # not ready, never sent again, and drawn as done
            d["owed"] = owed_here[n.id]
            d["eff"] = "done"
            d["ready"] = False
            d["held"] = None
        if repo and gv and d["branch"]:
            live["git"] = ov.git_branch_state(repo, d["branch"], gv["main"])
            if live["git"].get("merged") and n.status not in ("done", "dropped") and n.id not in owed_here:
                live["drift"] = (live.get("drift", "") + "; " if live.get("drift") else "") + "Branch merged but task not done"
        if repo and d["code"] and overlays:
            # An absent anchor is expected, not a problem, two ways: the node has not started
            # yet (idea/next — its files may simply not exist), or the entry carries the
            # `new::` marker (a file the task creates). Everything else — an active, review,
            # done or dropped node pointing at an absent, unmarked file — is a real missing
            # anchor and must still be reported.
            new = _new_entries(n)
            missing = [a for a in d["code"]
                       if not ov.anchor_exists_at(repo, a, base)
                       and n.status not in NOT_STARTED
                       and a.rstrip("/") not in new]
            if missing:
                live["missing_anchors"] = missing
            if n.status not in ("done", "dropped"):
                moved = ov.git_recent_changes(repo, d["code"], plan_mtime)
                if moved:
                    live["code_moved"] = moved
        if live:
            d["live"] = live
        nodes_out.append(d)

    for d in nodes_out:
        d["plan"] = rel
    if overlays:
        try:
            from . import factory
            for nid, p in factory.pipelines(rel, plan, nodes_out, kan).items():
                next(x for x in nodes_out if x["id"] == nid)["pipeline"] = p
        except Exception as e:  # noqa: BLE001 - the view must never fail because the factory can't read state
            nodes_out[0].setdefault("live", {})["factory_error"] = str(e)[:200]
    try:
        from . import pipeline as _pl
        _pl.annotate(plan, nodes_out, an.conflicts)
    except Exception as e:  # noqa: BLE001 - classes are advice for the screen; the view must never fail on them
        nodes_out[0].setdefault("live", {})["send_error"] = str(e)[:200]
    errors = sum(1 for c in an.checks if c["severity"] == "error")
    warnings = sum(1 for c in an.checks if c["severity"] == "warn")
    leaves = [x for x in nodes_out if not x["children"] and x["id"] != plan.root]
    who_counts = {w: {"ready": 0, "total": 0} for w in WHOS}
    for x in leaves:
        c = who_counts.get(x["who"])
        if c is not None and x["eff"] != "dropped":
            c["total"] += 1
            if x["ready"] and x["eff"] != "done":
                c["ready"] += 1
    out = {
        "path": rel, "title": plan.title, "meta": plan.meta, "root": plan.root,
        "vault": VAULT.name,   # Obsidian calls the plans folder by its own name: the web's "Open in Obsidian" link needs it
        "superseded_by": superseded_by(plan.meta, VAULT, rel),
        "base": plan.file_hashes(), "files": sorted(plan.files),
        "nodes": nodes_out, "edges": an.edges,
        "leaf_deps": {k: sorted(v) for k, v in an.deps.items()},
        "critical": an.critical, "critical_weight": an.critical_weight,
        "waves": an.waves, "conflicts": an.conflicts, "checks": an.checks, "cycles": an.cycles,
        "repo": {"git": gv, "graph": ov.graph_freshness(repo, base) if overlays else None} if repo else None,
        "summary": {
            "leaves": len(leaves),
            "done": sum(1 for x in leaves if x["eff"] in ("done", "dropped")),
            "active": sum(1 for x in leaves if x["eff"] in ("active", "review")),
            # `len(an.ready)` as it always was; on a shared plan the ready tasks someone else holds are not
            # ready for this person and come off the count (an owed tick is not ready either)
            "ready": len(an.ready) - other_held - sum(1 for x in nodes_out
                                                       if x.get("owed") and x["id"] in an.ready),
            "errors": errors, "warnings": warnings,
            "waves": len(an.waves), "conflicts": len([c for c in an.conflicts if c["kind"] == "hard"]),
        },
        "who_counts": who_counts,
        "generated": time.time(),
    }
    syst = system.load(plan)
    if syst:
        # The map's own repo: (resolved by system.load, falling back to the plan's repo:)
        # is what its code:: globs are relative to — not the plan's repo when the two differ.
        cov = None
        if syst.repo:
            files = system.repo_files(syst.repo)
            cov = syst.coverage(files) if files is not None else None
        out["system"] = {"components": [c.as_dict() for c in syst.components], "coverage": cov}
    return out


def _card_drift(plan_status: str, card_status: str) -> str:
    """Only disagreements that mean someone's picture is wrong. While a card is open the plan's status::
    is not written, so the plan lagging behind the card is normal and not reported. What is wrong: a plan
    that says done while the card is not, and a card that was closed outside plangraph with the task unlanded."""
    mapped = ov.KANBAN_TO_PLAN.get(card_status)
    if not mapped:
        return ""
    if plan_status == "done" and mapped != "done":
        return f"Plan says done but the ticket is {card_status}"
    return ""


def node_detail(path: str, nid: str) -> dict:
    v = view(path, shared=True)
    by = {n["id"]: n for n in v["nodes"]}
    if nid not in by:
        raise KeyError(nid)
    n = by[nid]
    out = {"node": n}
    plan = load_plan(VAULT, v["path"])
    repo = _repo(plan)
    cg = ov.code_graph(repo, host=ov.repo_host(plan.meta), ref=ov.plan_base_ref(plan.meta))
    if cg and n["code"]:
        out["impact"] = cg.impact(n["code"])
    leaves = plan.leaves(nid)
    an_down = set()
    for l in leaves:
        an_down |= _trans(v["leaf_deps"], l)
    out["downstream"] = sorted(an_down)
    out["upstream"] = sorted({d for l in leaves for d in v["leaf_deps"].get(l, [])})
    out["conflicts"] = [c for c in v["conflicts"] if c["a"] in leaves or c["b"] in leaves]
    out["path_to_root"] = [{"id": a, "title": by[a]["title"]} for a in reversed(plan.ancestors(nid))]
    return out


def _trans(leaf_deps: dict[str, list[str]], start: str) -> set[str]:
    rev: dict[str, set[str]] = {}
    for k, ds in leaf_deps.items():
        for d in ds:
            rev.setdefault(d, set()).add(k)
    seen, todo = set(), list(rev.get(start, ()))
    while todo:
        x = todo.pop()
        if x not in seen:
            seen.add(x)
            todo.extend(rev.get(x, ()))
    return seen


def _status_writes(ops: list[dict]) -> list[tuple[str, object]]:
    """(node, value) for every op that writes a node's status:: field."""
    out = []
    for op in ops:
        if not isinstance(op, dict) or "node" not in op:
            continue
        if op.get("op") == "status" or (op.get("op") == "set" and op.get("field") == "status"):
            out.append((op["node"], op.get("value")))
    return out


def _guard_status_writes(rel: str, ops: list[dict]) -> None:
    """While a task has an open card the card owns its state: refuse to write status:: in the plan.
    Landing (`done`) and dropping are the only writes allowed; clearing the card in the same batch (undo)
    also releases the task."""
    writes = [(nid, v) for nid, v in _status_writes(ops) if v not in ov.LANDED]
    if not writes:
        return
    plan = load_plan(VAULT, rel)
    released = {op.get("node") for op in ops if isinstance(op, dict) and op.get("op") == "set"
                and op.get("field") == "card" and not op.get("value")}
    for nid, value in writes:
        n = plan.nodes.get(nid) or plan.nodes.get(resolve_need(plan, nid) or "")
        card = n.f("card") if n else ""
        if not n or not card or nid in released or n.id in released or n.status in ov.LANDED:
            continue
        if ov.card_open(n.status, ov.kanban_lookup([card]).get(card)):
            raise OpError(f"'{n.id}' has an open ticket ({card}); its state comes from the ticket, so status:: is not "
                          f"written (tried '{value}'). It becomes done when the work lands.")


SHARED_PUSH_TRIES = 8
PUSH_WAIT = (0.05, 0.2)          # seconds, chosen at random between retries
OFFLINE_MESSAGE = "GitHub can't be reached, so this change wasn't made. The plan is as it was."
REFUSED_MESSAGE = ("The repository refused this change, so it wasn't made. The plan is as it was. "
                   "It said: {reason}")
OWED_MESSAGE = "Merged. Telling the plan as soon as GitHub answers."
SHARED_CROSS_PLAN_MESSAGE = "the other file would skip pull and push."
SHARED_CLONE_MISSING_MESSAGE = "The shared copy of {rel} is missing from this computer, so this change wasn't made."


class _OwedGone(Exception):
    """The task an owed tick names is no longer in the freshly pulled plan."""


def is_offline(err: BaseException) -> bool:
    """True when `err` is the refusal this module gives a shared write because GitHub can't be reached."""
    return isinstance(err, OpError) and bool(getattr(err, "offline", False))


def _offline_error() -> OpError:
    """The plain refusal for a shared write that couldn't reach GitHub, marked so callers can tell it apart."""
    err = OpError(OFFLINE_MESSAGE)
    setattr(err, "offline", True)
    return err


_GIT_FAILED_RE = re.compile(r"^git\s+\S+\s+failed:\s*")
_PUSH_FAILED = "git push failed:"
_REFUSED_REMOTE_RE = re.compile(
    r"remote:\s*(.*?)(?=\s+(?:remote:\s|To\s+\S|!\s*\[remote rejected\]|error:\s*failed to push)|$)")
_REFUSED_REJECTED_RE = re.compile(r"!\s*\[remote rejected\]\s*(.*?)(?=\s+error:\s*failed to push|$)")


def _is_refused_push(err: RuntimeError) -> bool:
    """True when the remote answered and refused the push.

    `shared.pull` and `shared.push` raise `RuntimeError` for local git failures too (a stale index.lock,
    git missing, a missing ref), so only `shared._error("push", ...)`'s message counts as a refusal.
    """
    return str(err).startswith(_PUSH_FAILED)


def _refused_error(err: RuntimeError) -> OpError:
    """The plain refusal for a shared write the repository answered and refused.

    Git's reason is cut to the remote's own line (or the `[remote rejected]` line when there is none), with
    credentials scrubbed from any url and at most 200 characters. The original text stays on `git_error`
    so `retry_owed` can journal what git actually said.
    """
    from .sharing import _scrub
    detail = _GIT_FAILED_RE.sub("", str(err).strip())
    reason = next((m.group(1) for m in _REFUSED_REMOTE_RE.finditer(detail) if m.group(1).strip()), "")
    if not reason:
        m = _REFUSED_REJECTED_RE.search(detail)
        if m and m.group(1).strip():
            reason = m.group(1)
    detail = re.sub(r"^(?:remote:\s*)+", "", reason.strip()) or detail
    reason = _scrub(" ".join(detail.split()))[:200].strip() or str(err).strip()[:200]
    out = OpError(REFUSED_MESSAGE.format(reason=reason))
    setattr(out, "git_error", str(err))
    return out


def tick_done(rel: str, nid: str, actor: str = "factory", status: str = "done") -> dict:
    """Write `status` into the plan for work that has already merged.

    For a shared plan whose GitHub can't be reached this is an owed tick, not a failure: the unfinished tick
    goes into this machine's local notes (`owed: [{node, status}]`) and `retry_owed` tries it again on each
    factory tick. Returns `{"owed": False, "result": <apply result>}` when the plan was written, or
    `{"owed": True, "node": nid, "status": status, "message": OWED_MESSAGE}` when it is owed. Any other
    failure is raised as it came.
    """
    try:
        res = apply(rel, [{"op": "status", "node": nid, "value": status}], actor=actor)
    except OpError as e:
        if not is_offline(e):
            raise
        if localnotes.add_owed(rel, nid, status):
            journal.emit("factory.owed", rel, actor, nid, status=status, reason=OFFLINE_MESSAGE)
        return {"owed": True, "node": nid, "status": status, "message": OWED_MESSAGE}
    return {"owed": False, "result": res}


def _owed_failed_journaled(rel: str, nid: str, error: str) -> bool:
    prev = [e for e in journal.read_entries(rel, kinds=["factory.owed_failed"]) if e.get("node") == nid]
    return bool(prev) and prev[-1].get("error") == error


def retry_owed(rel: str, actor: str = "factory") -> list[dict]:
    """Try every tick owed in the local notes for `rel`; returns one action per owed entry.

    A tick lands when GitHub answers: the status is written through `apply` (pull, edit, push) and the entry
    is dropped with `factory.owed_landed`. When the plan was edited meanwhile and the task is gone, the entry
    is dropped and `factory.owed_dropped` says why; the task is never recreated and not retried again. A
    remote still unreachable stays owed for the next tick. Any other refusal is journaled
    (`factory.owed_failed`, once per distinct error) and the entry kept for the next tick.
    """
    out: list[dict] = []
    for item in localnotes.owed(rel):
        nid, status = item["node"], item.get("status") or "done"

        def guard(p, nid=nid):
            if nid not in p.nodes:
                raise _OwedGone(nid)

        try:
            res = apply(rel, [{"op": "status", "node": nid, "value": status}], actor=actor, guard=guard)
        except _OwedGone:
            localnotes.drop_owed(rel, nid)
            why = "the task is no longer in the plan"
            journal.emit("factory.owed_dropped", rel, actor, nid, status=status, reason=why)
            out.append({"node": nid, "did": "owed dropped", "status": status, "reason": why})
            continue
        except Exception as e:
            # A refusal from shared.push comes back as an OpError carrying git_error. A retry must not block
            # Stop now or spending limits.
            if is_offline(e):
                out.append({"node": nid, "did": "owed", "status": status, "message": OWED_MESSAGE})
                continue
            msg = str(getattr(e, "git_error", e))[:300]
            if not _owed_failed_journaled(rel, nid, msg):
                journal.emit("factory.owed_failed", rel, actor, nid, status=status, error=msg)
            out.append({"node": nid, "did": "owed failed", "status": status, "errors": [msg]})
            continue
        localnotes.drop_owed(rel, nid)
        journal.emit("factory.owed_landed", rel, actor, nid, status=status,
                     revision=res.get("revision"), written=res.get("written") or [])
        out.append({"node": nid, "did": "owed landed", "status": status})
    return out


def _local_notes_only(ops: list[dict]) -> bool:
    """True when every op in the batch only writes this machine's local notes (or there are none)."""
    for op in ops:
        if not isinstance(op, dict):
            return False
        kind, field = op.get("op"), op.get("field")
        if kind == "set" and field in localnotes.NODE_KEYS:
            continue
        if kind == "meta" and str(field) in localnotes.META_KEYS:
            continue
        return False
    return True


def _plain_op_summary(ops: list[dict]) -> str:
    """A plain one-line summary of a batch that has no reasons, for the shared commit message."""
    parts: list[str] = []
    for op in ops:
        if not isinstance(op, dict):
            continue
        kind = str(op.get("op") or "").strip()
        node = op.get("node")
        if kind == "status":
            parts.append(f"set {node} to {op.get('value')}")
        elif kind == "set":
            parts.append(f"set {node}.{op.get('field')}" if node else f"set {op.get('field')}")
        elif kind == "add":
            parts.append(f"add {op.get('title') or 'a task'}")
        elif kind == "rename":
            parts.append(f"rename {node} to {op.get('id')}" if op.get("id") else f"retitle {node}")
        elif kind == "desc":
            parts.append(f"rewrite {node}")
        elif kind in ("link", "unlink"):
            parts.append(f"{kind} {op.get('from')} {op.get('to')}")
        elif kind == "move":
            parts.append(f"move {node}")
        elif kind == "merge":
            parts.append(f"merge into {op.get('into')}")
        elif kind == "remove":
            parts.append(f"remove {node}")
        elif kind == "split":
            parts.append(f"split {node}")
        elif kind == "undo":
            parts.append(f"undo {op.get('rev')}")
        elif kind:
            parts.append(kind)
    return " ".join("; ".join(p for p in parts if p).split()) or "Edit the plan"


def _shared_commit_message(ops: list[dict]) -> str:
    """The pushed commit's message: the batch's own reasons, else a plain one-line summary."""
    reason = batch_reason(ops).strip()
    return reason or _plain_op_summary(ops)


def _shared_syncable(entry: shared.Shared | None) -> bool:
    """True when `entry` names a shared plan whose clone folder exists on this computer.

    pull and push need that clone; a record whose folder is gone has nothing to fetch from or send to.
    """
    return entry is not None and Path(entry.clone).is_dir()


def _shared_clone_gone(entry: shared.Shared | None) -> bool:
    """True when `entry` is a real shared record whose clone folder, where `register` keeps it, is gone.

    Such a plan must not be written locally as if it were private: the change would skip pull and push.
    Records that point at some other missing folder are left alone (older fixtures and hand-made state).
    """
    if entry is None:
        return False
    clone = Path(entry.clone)
    return not clone.is_dir() and clone == shared._clone_dir(entry.url)


def _shared_named(entry: shared.Shared | None) -> bool:
    """True when `entry` names a shared plan we must sync or refuse: a present clone or a gone one."""
    return _shared_syncable(entry) or _shared_clone_gone(entry)


def _refuse_cross_plan_shared(rel: str, others: list[str], rel_shared: bool, undo: bool = False) -> None:
    """Refuse a move, merge or undo touching another plan when either file is shared: only one goes out."""
    if not others:
        return
    shared_plan = None
    if rel_shared:
        shared_plan = rel
    else:
        shared_plan = next((o for o in others if _shared_named(shared.entry(o))), None)
    if shared_plan is None:
        return
    if undo:
        raise OpError(f"Can't undo a change that writes the shared plan {shared_plan} together with another "
                      f"plan: {SHARED_CROSS_PLAN_MESSAGE}")
    if rel_shared:
        raise OpError(f"Can't move or merge from the shared plan {rel} into {others[0]}: "
                      f"{SHARED_CROSS_PLAN_MESSAGE}")
    raise OpError(f"Can't move or merge into the shared plan {shared_plan}: {SHARED_CROSS_PLAN_MESSAGE}")


def _push_wait() -> None:
    time.sleep(random.uniform(*PUSH_WAIT))


CLASH_VALUE_MAX = 120
CLASH_END = "Nothing was saved. Look at it, then send your change again if you still want it."


def _cut(value: str) -> str:
    """A field value as one line, cut to CLASH_VALUE_MAX characters with an ellipsis."""
    s = " ".join(str(value).split())
    return s if len(s) <= CLASH_VALUE_MAX else s[:CLASH_VALUE_MAX - 1].rstrip() + "…"


def _clash_sentence(task: str, what: str) -> Conflict:
    """One plain sentence for a shared edit whose task or field changed since the person read it."""
    return Conflict(f"{task} changed since you read it: {what}. {CLASH_END}")


def _now_value(value: str) -> str:
    cut = _cut(value)
    return f'is now "{cut}"' if cut else "is now empty"


def _field_label(key: str) -> str:
    if key == "taken":
        return "who has it"
    return f"its {key}"


def _field_value(node, key: str) -> str:
    if key == "status":
        return node.f("status")
    return ", ".join(node.fl(key))


def _batch_touches(ops: list[dict]) -> list[tuple] | None:
    """What a shared batch touches in the plan, or None when it could touch anywhere.

    `status`, `set` and `desc` touch one field or the description of one task (a `set` without a node is a
    plan frontmatter field); `add` touches only its parent's existence. A `desc` op and a `set` of a field
    named `description` are different touches: the op writes the task's note, the field writes a line. Every
    other op, and any op with no node or field to classify, is treated as touching the whole plan.
    """
    out: list[tuple] = []
    for op in ops:
        if not isinstance(op, dict):
            return None
        kind, node = op.get("op"), op.get("node")
        if kind == "desc":
            if not isinstance(node, str) or not node.strip():
                return None
            out.append(("desc", node.strip()))
        elif kind == "status":
            if not isinstance(node, str) or not node.strip():
                return None
            out.append(("field", node.strip(), "status"))
        elif kind == "set":
            field = op.get("field")
            if not isinstance(field, str) or not field.strip():
                return None
            field = field.strip()
            if node is None or (isinstance(node, str) and not node.strip()):
                out.append(("meta", field))
            elif isinstance(node, str):
                out.append(("field", node.strip(), field))
            else:
                return None
        elif kind == "add":
            parent = op.get("parent")
            if not isinstance(parent, str) or not parent.strip():
                return None
            out.append(("add", parent.strip()))
        else:
            return None
    return out


def _title_count(plan: Plan, nid: str) -> int:
    node = plan.nodes[nid]
    if node.parent is None:
        return 1
    return sum(slugify(plan.nodes[c].title) == slugify(node.title) for c in plan.nodes[node.parent].children)


def _same_task_clash(kept: Plan, pulled: Plan, nid: str) -> Conflict | None:
    """Check each title-derived id up to the first id already pinned when the reader saw it."""
    title = kept.nodes[nid].title
    for key in [nid, *kept.ancestors(nid)]:
        if key == kept.root:
            return None
        old, new = kept.nodes[key], pulled.nodes[key]
        if old.explicit_id:
            if new.explicit_id:
                return None
            break
        if key == nid and old.title != new.title:
            return _clash_sentence(title, f'its title is now "{_cut(new.title)}"')
        if old.parent != new.parent:
            break
        count = _title_count(kept, key)
        if old.title != new.title:
            # Rename pins the section's id, but a namesake could have inherited it.
            if new.explicit_id and count == 1:
                continue
            break
        if count != _title_count(pulled, key):
            break
        # Removing one sibling and adding another can preserve the count but shift ids.
        # A link can pin the same id, so ignore just that field when comparing bodies.
        if count > 1:
            fields = {k: v for k, v in new.fields.items() if k != "id"}
            if old.desc != new.desc or old.fields != fields:
                break
    else:
        return None
    return _clash_sentence(title, "it is no longer the task that name points to")


def _task_gone(kept: Plan, pulled: Plan, k_id: str) -> Conflict:
    """The task the reader saw is not the one the batch names in the pulled plan: renamed or removed."""
    kn = kept.nodes[k_id]
    pn = pulled.nodes.get(k_id)
    if pn is None:
        same = next((n for n in pulled.nodes.values() if n.title == kn.title and n.id != k_id), None)
        if same is not None:
            return _clash_sentence(kn.title, f'its id is now "{_cut(same.id)}"')
        return _clash_sentence(kn.title, "it is no longer in the plan")
    if pn.title != kn.title:
        return _clash_sentence(kn.title, f'its title is now "{_cut(pn.title)}"')
    return _clash_sentence(kn.title, "it is no longer the task that name points to")


def _touch_clash(kept: Plan, pulled: Plan, touch: tuple) -> Conflict | None:
    """A Conflict when `touch` changed between the kept text and the pulled text, else None."""
    kind = touch[0]
    if kind == "meta":
        field = touch[1]
        old = str(kept.meta.get(field) or "").strip()
        new = str(pulled.meta.get(field) or "").strip()
        if old == new:
            return None
        return _clash_sentence(kept.title or "The plan", f"its {field} {_now_value(new)}")
    token = touch[1]
    k_id = resolve_need(kept, token)
    p_id = resolve_need(pulled, token)
    if k_id is None:
        if p_id is None:
            # Not in either text yet: the batch itself may create it (an add, then an edit of the new task).
            return None
        return _clash_sentence(pulled.nodes[p_id].title, "it is now in the plan")
    if p_id is None or p_id != k_id:
        return _task_gone(kept, pulled, k_id)
    same = _same_task_clash(kept, pulled, k_id)
    if same is not None:
        return same
    if kind == "add":
        return None               # the parent is still the same task
    if kind == "desc":
        old = kept.nodes[k_id].desc
        new = pulled.nodes[p_id].desc
        what = "its description"
    else:
        key = touch[2]
        old = _field_value(kept.nodes[k_id], key)
        new = _field_value(pulled.nodes[p_id], key)
        what = _field_label(key)
    if old == new:
        return None
    return _clash_sentence(kept.nodes[k_id].title, f"{what} {_now_value(new)}")


def _base_after_pull(rel: str, ops: list[dict], base: dict, kept_text: str | None,
                     pulled_text: str) -> dict:
    """The base for this attempt once the pulled file no longer matches what the reader saw.

    With the text the reader saw kept, only what the batch touches is compared with the pulled text: a
    change anywhere else carries on with the pulled text as the new base; a change to something the batch
    touches raises Conflict naming the task and its new value. Without the kept text, or with an op that
    could touch anywhere, the stale base is passed on so the edit is refused the way it always was.
    """
    if kept_text is None:
        return base
    touches = _batch_touches(ops)
    if touches is None:
        return base
    kept = load_plan(VAULT, rel, reader=lambda p: kept_text if p == rel else None)
    pulled = load_plan(VAULT, rel)
    for touch in touches:
        clash = _touch_clash(kept, pulled, touch)
        if clash is not None:
            raise clash
    return {**base, rel: sha(pulled_text)}


def _plan_text(rel: str) -> str | None:
    try:
        return (Path(VAULT) / rel).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None


def _guard_held(rel: str, ops: list[dict]) -> None:
    """Refuse to delete, drop or split a task the other person has taken, or a section that holds one: they
    are working on it. A finished task can go, and so can one this person holds."""
    from . import taking
    plan = None
    for op in ops:
        kind = op.get("op") if isinstance(op, dict) else None
        if not (kind in ("remove", "split") or (kind == "status" and op.get("value") == "dropped")):
            continue
        plan = plan or load_plan(VAULT, rel)
        nid = str(op.get("node") or "")
        if nid not in plan.nodes:
            continue                                  # the edit itself says so
        for leaf in plan.leaves(nid):
            n = plan.nodes[leaf]
            who = taking.holder(n)
            if who and not people.same(who, people.me()) and not taking._finished_status(plan, n):
                does = {"remove": "removed", "split": "split"}.get(kind, "dropped")
                raise OpError(f"{who} is working on '{n.title}', so it can't be {does}. "
                              "Ask them to hand it back first.")


def _apply_shared(rel: str, ops: list[dict], base: dict | None, actor: str,
                  guard: Callable[[Plan], None] | None = None) -> dict:
    """Pull, edit the newest text, push, and only then journal, draw the canvas and write local notes.

    `guard` is called on the freshly pulled plan on every attempt, before anything is applied: a caller that
    only writes when a task is still free checks the newest text the other person pushed, not a stale read.

    When `base` is given and the plan file matched it before the first pull, that text is kept: after any
    pull that brings a different text, only what this batch touches is compared with it, so an edit the
    other person made elsewhere does not stop this one while a change to the same task and field does."""
    with shared.locked(rel):
        kept_text = None
        if base and rel in base:
            text = _plan_text(rel)
            if text is not None and sha(text) == base[rel]:
                kept_text = text
        for attempt in range(SHARED_PUSH_TRIES):
            try:
                shared.pull(rel)
            except shared.Offline:
                raise _offline_error() from None
            except RuntimeError as e:
                if not _is_refused_push(e):
                    raise
                raise _refused_error(e) from None
            attempt_base = base
            if base and rel in base:
                pulled_text = _plan_text(rel)
                if pulled_text is not None and sha(pulled_text) != base[rel]:
                    attempt_base = _base_after_pull(rel, ops, base, kept_text, pulled_text)
            if guard is not None:
                guard(load_plan(VAULT, rel))
            _guard_status_writes(rel, ops)
            _guard_held(rel, ops)
            before = view(rel, overlays=False)
            try:
                res, ed = apply_ops_holding_notes(VAULT, rel, ops, base=attempt_base)
            except shared.Offline:
                raise _offline_error() from None
            if not res.get("written"):
                # Nothing in the shared file changed; the local notes (if any) are all this batch does.
                ed.commit_notes()
                after = view(rel, overlays=False)
                res["effects"] = effects(before, after)
                res["base"] = after["base"]
                journal.record(rel, actor, ops, before, after, res)
                refresh_canvas(rel)
                return res
            text = (Path(VAULT) / rel).read_text(encoding="utf-8")
            try:
                landed = shared.push(rel, text, _shared_commit_message(ops))
            except shared.Offline:
                ed.restore_files()
                raise _offline_error() from None
            except RuntimeError as e:
                ed.restore_files()
                if not _is_refused_push(e):
                    raise
                raise _refused_error(e) from None
            except BaseException:
                ed.restore_files()
                raise
            if landed:
                ed.commit_notes()
                after = view(rel, overlays=False)
                res["effects"] = effects(before, after)
                res["base"] = after["base"]
                # Durable history outside the vault. Best effort: a journal failure
                # must never block the plan write (journal.record swallows its errors).
                journal.record(rel, actor, ops, before, after, res)
                refresh_canvas(rel)
                return res
            ed.restore_files()
            if attempt < SHARED_PUSH_TRIES - 1:
                _push_wait()
        raise OpError("The shared plan changed while this edit was being saved, so it wasn't made. Try again.")


def apply(path: str, ops: list[dict], base: dict | None = None, dry_run: bool = False,
          actor: str = "cli", guard: Callable[[Plan], None] | None = None) -> dict:
    """Apply a batch of ops to a plan. On a shared plan `guard(plan)` runs on the freshly pulled text on
    every retry, before the ops are applied, so a check like "this task is still free" sees the newest plan;
    it raises to refuse the write (nothing is written then). Without a guard the write behaves as before."""
    rel = _require_plan(path)
    entry = shared.entry(rel)
    rel_shared = _shared_syncable(entry)
    rel_gone = _shared_clone_gone(entry)
    others = target_plans(VAULT, rel, ops)  # plans a cross-plan move or undo writes to
    undo = any(isinstance(o, dict) and o.get("op") == "undo" for o in ops)
    _refuse_cross_plan_shared(rel, others, rel_shared or rel_gone, undo=undo)
    if rel_gone and not dry_run and not _local_notes_only(ops):
        raise OpError(SHARED_CLONE_MISSING_MESSAGE.format(rel=rel))
    if rel_shared and not dry_run and not _local_notes_only(ops):
        return _apply_shared(rel, ops, base, actor, guard)
    if guard is not None:
        guard(load_plan(VAULT, rel))
    _guard_status_writes(rel, ops)
    if rel_shared:
        _guard_held(rel, ops)                         # the preview refuses what the write would
    before = view(rel, overlays=False)
    others_before = {o: view(o, overlays=False) for o in others} if not dry_run else {}
    res = apply_ops(VAULT, rel, ops, base=base, dry_run=dry_run)
    if not dry_run:
        after = view(rel, overlays=False)
        res["effects"] = effects(before, after)
        res["base"] = after["base"]
        # Durable history outside the vault. Best effort: a journal failure
        # must never block the plan write (journal.record swallows its errors).
        journal.record(rel, actor, ops, before, after, res)
        for o, ob in others_before.items():  # the same apply, journaled in the other plan too
            oa = view(o, overlays=False)
            journal.record(o, actor, ops, ob, oa, {**res, "effects": effects(ob, oa)})
        for r in (rel, *others):
            refresh_canvas(r)
    else:
        # preview effects without writing
        from .model import load_plan as _lp
        from .ops import Editor
        ed = Editor(VAULT, rel, base)
        for op in ops:
            ed.apply(op)
        after_plan = ed.plan
        cg = co = None
        if after_plan.meta.get("repo"):
            try:
                cg = ov.code_graph(after_plan.meta["repo"], host=ov.repo_host(after_plan.meta),
                                   ref=ov.plan_base_ref(after_plan.meta))
                co = ov.co_change_callable(after_plan.meta["repo"], _plan_anchors(after_plan))
            except Exception:  # noqa: BLE001 - previews must not fail on a missing or broken graph
                cg, co = None, None
        an = analyse(after_plan, code_neighbours=cg.neighbours if cg else None,
                     co_change=co)  # same analysis as the live view
        res["effects"] = _effects_from(before, after_plan, an)
    return res


def _effects_from(before: dict, plan: Plan, an) -> dict:
    after = {"nodes": [{"id": n.id, "title": n.title, "eff": an.eff_status.get(n.id)} for n in plan.walk()],
             "critical": an.critical, "critical_weight": an.critical_weight, "ready": an.ready,
             "waves": an.waves, "checks": an.checks}
    return effects(before, after)


def effects(before: dict, after: dict) -> dict:
    """What an edit disturbed: the verification view AMBIPOM found missing."""
    bn = {n["id"]: n for n in before["nodes"]}
    an = {n["id"]: n for n in after["nodes"]}
    added = sorted(set(an) - set(bn))
    removed = sorted(set(bn) - set(an))
    changed = sorted(k for k in set(an) & set(bn) if an[k].get("eff") != bn[k].get("eff"))
    bready = {n["id"] for n in before["nodes"] if n.get("ready")} if before["nodes"] and "ready" in before["nodes"][0] else set()
    aready = set(after.get("ready") or {n["id"] for n in after["nodes"] if n.get("ready")})
    bchecks = {(c["code"], c.get("node")) for c in before["checks"]}
    achecks = {(c["code"], c.get("node")) for c in after["checks"]}
    return {
        "added": added, "removed": removed,
        "status_changed": [{"id": k, "from": bn[k].get("eff"), "to": an[k].get("eff")} for k in changed],
        "newly_ready": sorted(aready - bready), "no_longer_ready": sorted(bready - aready),
        "newly_ready_held": sorted(x for x in aready - bready
                                   if any(d["node"] == x and d.get("because") for d in
                                          ((after.get("waves") or [{}])[0].get("deferred") or []))),
        "critical_before": before["critical"], "critical_after": after["critical"],
        "critical_weight": [before["critical_weight"], after["critical_weight"]],
        "waves": [len(before["waves"]), len(after["waves"])],
        "new_checks": sorted(f"{c}:{n}" for c, n in achecks - bchecks),
        "new_check_details": [c for c in after["checks"] if (c["code"], c.get("node")) in achecks - bchecks],
        "cleared_checks": sorted(f"{c}:{n}" for c, n in bchecks - achecks),
    }


FENCE_MAX = 8  # other tasks named under "Do not touch"; the rest are one line
DEFAULT_BRIEF_BUDGET = 7000  # characters; Hermes cuts a card body at 8 KiB from the END, so keep headroom


def _brief_budget(plan) -> int:
    """Per-brief character budget: `brief_budget:` in the plan frontmatter, else the default."""
    try:
        n = int(str(plan.meta.get("brief_budget", "")).strip().replace(",", "").replace("_", ""))
    except ValueError:
        return DEFAULT_BRIEF_BUDGET
    return n if n > 0 else DEFAULT_BRIEF_BUDGET


# Optional parts shed in this order when a brief is over budget (contract sections are never shed).
# The context pack sheds after the file/interface lists (a worker can start from it) but before
# AGENTS.md text and project context (general, not card-specific).
_TRIM_STEPS = (("files", "short"), ("files", "drop"), ("sigs", "short"), ("sigs", "drop"),
               ("pack", "short"), ("pack", "drop"),
               ("agents", "pointer"), ("context", "short"), ("context", "drop"),
               ("notes", "short"), ("notes", "drop"))
_TRIM_NAMES = {"files": "tracked-file list", "sigs": "upstream interface lists", "pack": "context pack",
               "agents": "AGENTS.md text", "context": "project context",
               "notes": "upstream notes"}
_TRIM_VERBS = {"short": "shortened", "drop": "dropped", "pointer": "replaced by a pointer"}


def _wt_git(ws: str) -> dict:
    """(head, branch) of a card worktree, for the brief line; '?'/'detached' when git cannot say."""
    import subprocess
    g = lambda *a: subprocess.run(["git", "-C", ws, *a], capture_output=True, text=True, timeout=10).stdout.strip()  # noqa: E731
    return {"head": g("log", "-1", "--format=%h %s") or "?", "branch": g("branch", "--show-current") or "detached"}


def brief(path: str, nid: str, probe: bool = False, ws: str = "") -> str:
    """A worker brief for one leaf (or every leaf of a branch), derived from the plan + code graph.

    `ws` (a per-card git worktree, workspace: worktrees:<base>) overrides the editing root: the brief
    names the worktree, not `repo:`, and the starting point is gathered there.

    Order: the contract and safety sections first (Goal ... Report), then the long optional parts
    (starting point, project context, shared-with notes), because a reader that truncates the body
    cuts from the end. Each leaf's brief is held to a character budget (`DEFAULT_BRIEF_BUDGET`, or
    `brief_budget:` in the plan frontmatter) by shedding optional parts only."""
    v = view(path)
    by = {n["id"]: n for n in v["nodes"]}
    if nid not in by:
        raise KeyError(nid)
    plan = load_plan(VAULT, v["path"])
    repo = _repo(plan)
    cg = ov.code_graph(repo, host=ov.repo_host(plan.meta), ref=ov.plan_base_ref(plan.meta))
    leaves = plan.leaves(nid)
    budget = _brief_budget(plan)
    parts = []
    for l in leaves:
        n = by[l]
        anc = " > ".join(by[a]["title"] for a in reversed(plan.ancestors(l)))
        up = [by[d] for d in v["leaf_deps"].get(l, [])]
        siblings_running = [c for c in v["conflicts"] if l in (c["a"], c["b"])]
        where = ws.strip() or repo  # editing root: a per-card worktree when one was handed in
        # ---- contract and safety: never trimmed ----
        lines = [f"# Brief: {n['title']}", "", f"Plan: `{v['path']}` node `{l}` ({anc})"]
        if repo:
            g = (v.get("repo") or {}).get("git") or {}
            agents_md = Path(repo) / "AGENTS.md"
            big_agents = agents_md.is_file() and agents_md.stat().st_size >= 4000  # small ones are inlined below
            if ws.strip():
                wg = _wt_git(where or ".")
                lines.append(f"Worktree: `{where}` (branch `{wg['branch']}`, HEAD `{wg['head']}`) is your own git "
                             "worktree, already at the current tip of the plan repo. All edits and commands run here; "
                             f"do not touch `{repo}` itself."
                             + (" Read the repo's AGENTS.md first." if big_agents else ""))
            else:
                lines.append(f"Repo: `{repo}` at `{g.get('head', '?')}` on `{g.get('branch', '?')}`."
                             + (" Read its AGENTS.md first." if big_agents else ""))
        if n["desc"]:
            lines += ["", "## Goal", n["desc"]]
        lines += ["", "## Done when"]
        lines += [f"- {a}" for a in n["accept"]] or ["- (no accept:: lines in the plan: STOP and ask for acceptance criteria)"]
        owns = n["code"] or []
        lines += ["", "## Owns (edit freely)"]
        lines += [f"- `{a}`" for a in owns] or ["- No code:: anchors. Keep the change minimal and list every file you touch."]
        if cg and owns:
            imp = cg.impact(owns, depth=1)
            if imp["dependents"]:
                lines += ["", "## Callers to keep working (read, don't rewrite)"]
                lines += [f"- `{f}`" for f in imp["dependents"][0][:12]]
            if imp["unresolved"]:
                lines += ["", f"Note: anchors not in the code graph: {', '.join(imp['unresolved'])}"]
        # The context pack: per owned file, what it calls and who calls it (with signatures), plus
        # the tests to keep green. Gathered once here (the graph read is the only cost); render()
        # decides how much of it the budget allows. {} when the repo has no pinned graph.
        packed = cpack.pack(where, owns, accept=n["accept"]) if where and owns else {}
        if up:
            lines += ["", "## Builds on (finished or required first)"]
            lines += [f"- {u['title']} [{u['eff']}]" + (f": card {u['card']}" if u["card"] else "") for u in up]
        # Everything another open, concurrently-runnable leaf owns is off limits.
        mine = set(owns)
        related = set(v["leaf_deps"].get(l, [])) | _trans(v["leaf_deps"], l)
        fence = []
        for o in v["nodes"]:
            if o["id"] == l or o["children"] or o["id"] in related or o["eff"] in ("done", "dropped"):
                continue
            theirs = [c for c in o["code"] if c not in mine]
            if theirs:
                fence.append((o, theirs))
        if fence:
            # listing every open task's files (50+ lines) pushed the repo rules, interfaces
            # and file list out of the brief budget, and a builder cannot act on most of it. Name only the work
            # that could really meet this task: in flight, or in the same directory as a file it owns. The scope
            # check fails anything outside Owns anyway, so the rest is one rule.
            dirs = {str(Path(a).parent) for a in owns}
            def near(o, theirs):
                return o["eff"] in ("active", "review") or any(str(Path(t).parent) in dirs or t in mine for t in theirs)
            close = [(o, t) for o, t in fence if near(o, t)]
            lines += ["", "## Do not touch (owned by other open work)"]
            for o, theirs in close[:FENCE_MAX]:
                lines.append(f"- {', '.join('`' + t + '`' for t in theirs[:5])}: {o['title']}")
            rest = len(fence) - min(len(close), FENCE_MAX)
            if rest > 0:
                lines.append(f"- and {rest} more open task{'s' if rest != 1 else ''}: any file not under Owns is off limits; "
                             "the scope check fails the card if you edit one.")
        decided = [by[a] for a in plan.ancestors(l)] + up
        decisions = [d for d in v["nodes"] if d["kind"] == "decision" and d["eff"] == "done"
                     and (d["id"] in v["leaf_deps"].get(l, []) or d["parent"] in [x["id"] for x in decided])]
        if decisions:
            lines += ["", "## Decisions already made (binding)"]
            for d in decisions:
                lines.append(f"- **{d['title']}**" + (f" (owner {d['owner']})" if d["owner"] else ""))
                # The owner's answer is what binds; the question text only stands in for it on older plans.
                quote = d["answer"] or d["desc"].strip()
                lines += [f"  > {x}" for x in quote.splitlines()]
        lines += ["", "## Rules",
                  "- Do not edit or delete existing tests to make acceptance pass.",
                  "- Only the plan engine changes status:: in the plan; report results, don't edit the plan file."]
        if plan.meta.get("commit_on_accept", "").strip().lower() in ("true", "yes", "1"):
            lines += ["- Do not commit. Leave your changes in the working tree; they are committed when the owner accepts the task.",
                      ("- This worktree is yours alone: anything you change in it is merged when the owner accepts. "
                       "Still keep the change inside Owns.") if ws.strip() else
                      ("- Other workers may be editing other files in this same folder right now. Touch only the files under Owns."),
                      "- When the acceptance lines pass, complete the card with a short summary (what changed, test output). "
                      "Don't request review: the owner checks and accepts it in plangraph."]
        lines += ["", "## Stop and report if", "- the acceptance lines can't be met without editing files outside Owns",
                  "- a required upstream node turns out unfinished", "- the change needs a decision the plan doesn't record",
                  "- a bound decision above looks wrong"]
        lines += ["", "## Report", "Files changed; acceptance commands run and their output; open questions; "
                  "anything that should become a new plan node.",
                  "You may end the report with up to 3 `LESSON: <one line>` lines: durable, repo-specific facts "
                  "this run taught you, nothing obvious."]
        contract = "\n".join(lines)
        # ---- optional, long: trimmed to fit the budget ----
        gathered = _gather_starting_point(where, plan, up, probe) if where else None
        try:   # upstream handoff notes: optional (trimmed under the budget), never a reason to fail a brief
            from . import memory   # lazily: memory imports service
            upnotes = memory.brief_section(v["path"], l, repo or None)
        except Exception:  # noqa: BLE001
            upnotes = None
        root_desc = by[v["root"]]["desc"].strip() if v["root"] in by else ""
        shared = []
        hard = [c for c in siblings_running if c["kind"] == "hard"]
        if hard:
            shared += ["", "## Shared with other planned work",
                       "The scheduler never runs these at the same time as you, so don't check Kanban for them. "
                       "Keep your edits to these files additive so the other task can build on them."]
            for c in hard:
                o = by[c["b"] if c["a"] == l else c["a"]]
                shared.append(f"- `{', '.join(c['files'][:4])}` also owned by **{o['title']}**")
        # A plan with a preview: gets a look step, always the last thing in the brief (never trimmed).
        look = _render_look(v["path"], l) if str(plan.meta.get("preview") or "").strip() else None

        def render(mode: dict) -> str:
            out = [contract]
            pk = cpack.render_pack(where or "", packed, mode.get("pack", "full")) if packed else []
            if pk:
                out.append("\n".join(pk))
            if gathered:
                out.append("\n".join(_render_starting_point(gathered, mode)))
            ctx = _render_context(root_desc, mode.get("context", "full"))
            if ctx:
                out.append("\n".join(ctx))
            if shared:
                out.append("\n".join(shared))
            un = _render_notes(upnotes, mode.get("notes", "full"))
            if un:
                out.append(un)
            if mode:  # the note counts toward the budget
                shed = "; ".join(f"{_TRIM_NAMES[k]} {_TRIM_VERBS[m]}" for k, m in mode.items())
                out.append(f"\n(Trimmed to fit the {budget}-character brief budget: {shed}.)")
            if look:
                out.append("\n".join(look))
            return "\n".join(out)

        def fitted(mode: dict) -> str:
            return render(mode)

        mode: dict = {}
        text = fitted(mode)
        for step in _TRIM_STEPS:
            if len(text) <= budget:
                break
            mode = {**mode, step[0]: step[1]}
            text = fitted(mode)
        if len(text) > budget:  # contract sections alone exceed the budget: say so, never cut them
            text += f"\n(Contract sections alone are {len(contract)} characters; raise `brief_budget:` in the plan.)"
        parts.append(text)
    return "\n\n---\n\n".join(parts)


def _render_look(plan_path: str, nid: str) -> list[str]:
    """The closing step for plans with `preview:`: the worker looks at the rendered page itself."""
    return ["", "## Look at it",
            f"- Run `plangraph see {plan_path} --node {nid}` to render the preview.",
            "- Open the phone PNG and the desktop PNG it writes with your vision tool.",
            "- Fix what looks wrong and look again (at most twice).",
            "- End your report with a `Looked:` line: what you checked and the PNG paths."]


def _render_notes(text: str | None, how: str) -> str:
    """The `## Upstream notes` block (memory.brief_section); `how` is full | short | drop."""
    if not text or how == "drop":
        return ""
    if how == "short" and len(text) > 600:
        text = text[:600].rsplit(" ", 1)[0] + " …"
    return "\n" + text


def _render_context(root_desc: str, how: str) -> list[str]:
    """Project context section; `how` is full | short | drop."""
    if not root_desc or how == "drop":
        return []
    if how == "short" and len(root_desc) > 400:
        root_desc = root_desc[:400].rsplit(" ", 1)[0] + " …"
    return ["", "## Project context", root_desc]


def refresh_canvas(path: str) -> bool:
    """Bring an existing Plan.canvas back in step with the plan after a write. Never creates a canvas where
    there was none, and never raises: the canvas is a view, a failure to redraw it must not fail the edit."""
    try:
        if not (VAULT / (path[:-3] + ".canvas")).is_file():
            return False
        export_canvas(path)
        return True
    except Exception:  # noqa: BLE001 - best effort, like the journal
        return False


def export_canvas(path: str, out: str | None = None) -> dict:
    """Write an Obsidian JSON Canvas next to the plan (a view; regenerated, never edited back)."""
    import json
    v = view(path)
    rel = v["path"]
    out_rel = out or rel[:-3] + ".canvas"
    by = {n["id"]: n for n in v["nodes"]}
    colour = {"done": "4", "dropped": "0", "active": "6", "review": "6", "ready": "3", "blocked": "1",
              "waiting": None, "next": "3", "idea": None}
    # lay out top-level nodes left->right in the web's column order: a phase sits in the column of
    # the earliest analysis wave any of its leaves is in (not the hand-rolled dependency depth); a
    # phase with no open leaves (all done/blocked, hence in no wave) sits in column 0 before wave 1,
    # left of the phases that need it. Columns are ranked so gaps in the wave indices leave no
    # empty columns. A top-level phase with no needs-edge to or from any other top-level phase
    # leaves the graph and sits in the 'Not linked to other work' lane under it, on the graph's
    # columns (layout.ts).
    root = by[v["root"]]
    tops = root["children"]
    lvl_needs = {t: set() for t in tops}
    leaf_owner = {}
    for t in tops:
        for l in _leaves(by, t):
            leaf_owner[l] = t
    for l, ds in v["leaf_deps"].items():
        if l in leaf_owner:
            for d in ds:
                if d in leaf_owner and leaf_owner[d] != leaf_owner[l]:
                    lvl_needs[leaf_owner[l]].add(leaf_owner[d])
    linked: set[str] = set()
    for u, ds in lvl_needs.items():
        if ds:
            linked.add(u)
            linked.update(ds)
    # like the web, keep the lane only when at least one top-level card is left in the graph
    lane = [t for t in tops if t not in linked] if linked else []
    wave_of = {x: w["index"] for w in v["waves"] for x in w["nodes"]}
    cols: dict[int, list[str]] = {}
    for t in tops:
        if t in lane:
            continue
        ws = [wave_of[l] for l in _leaves(by, t) if l in wave_of]
        # a phase with no open leaves appears in no wave: seat it in column 0, before wave 1,
        # left of the phases that need it -- never in the last wave column
        cols.setdefault(min(ws) if ws else 0, []).append(t)
    # rank the distinct column keys so gaps in the wave indices (e.g. first leaves in waves
    # 1, 2 and 16) become adjacent columns, the way the web's compact wave columns do
    col_rank = {c: i for i, c in enumerate(sorted(cols))}
    cnodes, cedges = [], []
    W, H, GAP = 300, 110, 30
    COL_W = W + 160
    LANE_GAP, LANE_NOTE_H, LANE_ROW_GAP = 34, 30, 14

    def place(t: str, x: int, y: int) -> tuple[list[dict], int, int]:
        """Draw one top-level phase (a group of children or a single card) at (x, y).
        Returns the nodes drawn, the y of the first free line below it, and its bottom y."""
        node = by[t]
        label = f"**{node['title']}**"
        p = node.get("progress") or {}
        if p.get("total"):
            label += f"\n{p['done']}/{p['total']} done"
        out: list[dict] = []
        kids = node["children"]
        if kids:
            gh = 70 + len(kids) * (H + 20)
            out.append({"id": f"g-{t}", "type": "group", "x": x - 20, "y": y - 50, "width": W + 40,
                        "height": gh + 20, "label": node["title"],
                        **({"color": colour[node['eff']]} if colour.get(node["eff"]) else {})})
            ky = y
            for k in kids:
                kn = by[k]
                txt = f"**{kn['title']}**\n{kn['eff']}" + (f" · {kn['size']}" if kn["size"] else "")
                if kn["children"]:
                    txt += f"\n{len(_leaves(by, k))} sub-tasks"
                out.append({"id": k, "type": "text", "x": x, "y": ky, "width": W, "height": H, "text": txt,
                            **({"color": colour[kn['eff']]} if colour.get(kn["eff"]) else {})})
                ky += H + 20
            return out, y + gh + GAP + 40, y - 50 + gh + 20
        out.append({"id": t, "type": "text", "x": x, "y": y, "width": W, "height": H,
                    "text": label + f"\n{node['eff']}",
                    **({"color": colour[node['eff']]} if colour.get(node["eff"]) else {})})
        return out, y + H + GAP + 40, y + H

    graph_bottom = 0
    for c, ts in sorted(cols.items()):
        y = 0
        for t in ts:
            drawn, y, bottom = place(t, col_rank[c] * COL_W, y)
            cnodes.extend(drawn)
            graph_bottom = max(graph_bottom, bottom)
    if lane:
        # the lane's cards sit on the graph's own columns (layout.ts)
        lane_x = [col_rank[c] * COL_W for c in sorted(cols)] or [0]
        lane_top = graph_bottom + LANE_GAP
        cnodes.append({"id": "pg-lane", "type": "text", "x": lane_x[0], "y": lane_top, "width": W, "height": LANE_NOTE_H,
                       "text": "**Not linked to other work**"})
        row_y = lane_top + LANE_NOTE_H + LANE_ROW_GAP
        row_bottom = 0
        for i, t in enumerate(lane):
            if i and i % len(lane_x) == 0:
                row_y, row_bottom = row_bottom + LANE_ROW_GAP, 0
            drawn, _, bottom = place(t, lane_x[i % len(lane_x)], row_y)
            cnodes.extend(drawn)
            row_bottom = max(row_bottom, bottom)
    drawn = {n["id"] for n in cnodes}
    seen = set()
    for e in v["edges"]:
        s, t = e["source"], e["target"]
        s2 = s if s in drawn else (f"g-{s}" if f"g-{s}" in drawn else None)
        t2 = t if t in drawn else (f"g-{t}" if f"g-{t}" in drawn else None)
        if s2 and t2 and (s2, t2) not in seen:
            seen.add((s2, t2))
            cedges.append({"id": f"e{len(cedges)}", "fromNode": s2, "fromSide": "right", "toNode": t2, "toSide": "left"})
    cnodes.append({"id": "pg-legend", "type": "text", "x": -380, "y": 0, "width": 320, "height": 220,
                   "text": f"**{v['title']}**\nGenerated by plangraph from `{rel}`. Edit the markdown, not this canvas.\n\n"
                           f"{v['summary']['done']}/{v['summary']['leaves']} done · {v['summary']['ready']} ready · "
                           f"{v['summary']['waves']} rounds"})
    cnodes.append({"id": "pg-source", "type": "file", "file": rel, "x": -380, "y": 260, "width": 320, "height": 400})
    target = VAULT / out_rel
    target.write_text(json.dumps({"nodes": cnodes, "edges": cedges}, indent=1))
    return {"written": out_rel, "nodes": len(cnodes), "edges": len(cedges)}


def _leaves(by: dict, nid: str) -> list[str]:
    n = by[nid]
    if not n["children"]:
        return [nid]
    out = []
    for c in n["children"]:
        out += _leaves(by, c)
    return out


def export_spec(path: str) -> str:
    """Flatten the plan into an ordered spec: waves, each leaf with acceptance and anchors."""
    v = view(path)
    by = {n["id"]: n for n in v["nodes"]}
    out = [f"# Spec: {v['title']}", "", f"Source: `{v['path']}`", ""]
    root = by[v["root"]]
    if root["desc"]:
        out += [root["desc"], ""]
    out += [f"{v['summary']['leaves']} leaves, {v['summary']['done']} done, critical path weight {v['critical_weight']}.", ""]
    for w in v["waves"]:
        out.append(f"## Wave {w['index']}")
        for nid in w["nodes"]:
            n = by[nid]
            out.append(f"### {n['title']}  (`{nid}`)")
            for a in n["accept"]:
                out.append(f"- [ ] {a}")
            if n["code"]:
                out.append(f"- code: {', '.join('`' + c + '`' for c in n['code'])}")
            if v["leaf_deps"].get(nid):
                out.append(f"- after: {', '.join(by[d]['title'] for d in v['leaf_deps'][nid])}")
        out.append("")
    if v["checks"]:
        out.append("## Open checks")
        out += [f"- [{c['severity']}] {by.get(c.get('node'), {}).get('title', c.get('node'))}: {c['msg']}" for c in v["checks"]]
    return "\n".join(out)


def create_plan(path: str, title: str, goal: str = "", repo: str = "", project: str = "") -> dict:
    rel = _safe_rel(path)
    p = VAULT / rel
    if p.exists():
        raise FileExistsError(rel)
    p.parent.mkdir(parents=True, exist_ok=True)
    fm = ["---", "type: plan"] + ([f"project: {project}"] if project else []) + ([f"repo: {repo}"] if repo else []) + \
         [f"updated: {time.strftime('%Y-%m-%d')}", "---", f"# {title}"]
    if goal:
        fm += ["", goal]
    p.write_text("\n".join(fm) + "\n")
    # what Settings > Plans and Roles say a new plan gets, written through ops (hash-guarded, journaled) so every route
    # that makes a plan (New plan, `plangraph new`, the API, MCP) starts the same way; the plan's own lines win later
    from . import settings as _settings
    apply(rel, [{"op": "meta", "field": k, "value": str(v)} for k, v in _settings.plan_defaults(repo).items()
                if str(v).strip()], actor="settings")
    return {"created": rel}


def refresh_code_graph(path: str) -> dict:
    plan = load_plan(VAULT, _require_plan(path))
    repo = _repo(plan)
    if not repo:
        return {"ok": False, "error": "Plan has no repo: in frontmatter"}
    # A worktrees:<base> plan lands on base — the map must describe that branch, not the
    # checkout it happens to live in. A repo_host: plan is mapped on that host, never on a
    # stale local copy of the same path.
    return ov.refresh_graph(repo, ref=ov.plan_base_ref(plan.meta), host=ov.repo_host(plan.meta))


def subplan_path(path: str, nid: str) -> str | None:
    plan = load_plan(VAULT, _require_plan(path))
    n = plan.nodes.get(nid)
    if n and n.f("plan"):
        return resolve_link(n.f("plan"), VAULT, n.file)
    return None


_ = downstream  # re-exported for callers


def _owning_plan(rel: str, nid: str) -> str:
    """The plan file that owns `rel`: `rel` itself when it is a plan (`type: plan`), else the live plan that
    includes it with `plan::` and has node `nid`. Accepting through a sub-plan file loaded the sub-plan alone,
    without the parent's `repo:`/`commit_on_accept:`, so the work was marked done and never landed
   ."""
    try:
        head = (VAULT / rel).read_text(encoding="utf-8")[:1200]
    except OSError:
        return rel
    from .model import split_frontmatter
    meta, _ = split_frontmatter(head + "\n---" if head.count("---") < 2 else head)
    if head.startswith("---") and meta.get("type") == "plan":
        return rel
    stem = rel[:-3] if rel.endswith(".md") else rel
    for p in find_plans(VAULT):
        if p.get("superseded_by"):
            continue
        try:
            text = (VAULT / p["path"]).read_text(encoding="utf-8")
        except OSError:
            continue
        if f"[[{stem}]]" not in text and f"[[{stem}|" not in text:
            continue
        if nid in load_plan(VAULT, p["path"]).nodes:
            return p["path"]
    return rel


def _pr_accept_copy(repo: str, wt: str, branch: str, rel: str = "", node: str = "", card: str = "") -> None:
    """After a pull request merged: remove the card worktree and its local branch, the way
    `factory._lane_pr_landed` does. The work is on origin now. A copy a process is still working in is kept
    (`factory.procs_in`) and the removal deferred with a `factory.kept_copy` line, like the factory's landing."""
    import subprocess
    if wt and Path(wt).is_dir():
        from . import factory   # lazily: factory imports this module
        busy = factory.procs_in(wt)
        if busy:
            factory.journal_kept_copy(rel, node or None, wt, busy, "landing", card=card or None)
            return
        subprocess.run(["git", "-C", repo, "worktree", "remove", "--force", wt], capture_output=True, text=True, timeout=60)
        subprocess.run(["git", "-C", repo, "worktree", "prune"], capture_output=True, text=True, timeout=60)
    if branch:
        subprocess.run(["git", "-C", repo, "branch", "-D", branch], capture_output=True, text=True, timeout=20)


def _accept_by_pr(rel: str, plan, n, wt: str) -> dict:
    """`land: pr`: commit the task in its own working copy (`commit_owned(land=False)`), find its pull request
    (open, else merged into the plan's base at the branch's current commit, else closed without merging at it,
    else opened now with the commit's subject and body), merge it when the checks pass and GitHub says it can
    merge, then sync the local base branch.

    A pull request counts only when its head is the branch's current commit or a descendant of it (it carries
    the latest work, though it may hold more). One whose head is an ancestor or has diverged over a task
    commit does not carry the local commits, so the accept refuses and says to push rather than merging stale
    code; when ancestry cannot be checked it refuses too. A pull request left over from an earlier send of the
    same task (its head shares only commits already on `base` with the branch) is skipped for merged and
    closed ones, so a redo opens a new pull request, and when open it asks to close the old one first. When
    the plan does not commit on accept (`commit_on_accept`), the task's files still uncommitted in the copy
    refuse the accept before anything is merged or pushed, since removing the copy would delete them. Once
    merged, a process still working in the copy defers the tick and keeps the copy and branch.

    -> {"commit": the merge commit's short hash or None, "branch": branch}. Any other outcome raises ValueError
    saying what to do; nothing is ticked and the working copy is kept until the pull request has merged."""
    import subprocess
    from . import prland
    nid = n.id
    repo = _repo(plan)
    if not repo:
        raise ValueError(f"Not accepted: land: pr needs repo: in the plan, so {nid} stays as it was.")
    base = _plan_base(plan) or _git_out(repo, "symbolic-ref", "--short", "-q", "HEAD").stdout.strip()
    if not base:
        raise ValueError(f"Not accepted: land: pr needs workspace: worktrees:<base> in the plan, so {nid} stays as it was.")
    commit = commit_owned(rel, nid, land=False)
    if isinstance(commit, dict):
        raise ValueError(f"Not accepted: the work could not be landed, so {nid} stays as it was. "
                         f"{commit.get('error') or 'the merge failed'}")
    # a plan without commit_on_accept commits nothing here: uncommitted task files would never reach the branch
    # and the copy is removed once the pull request merged, so refuse before merging anything
    from .verify import owned_and_checkout
    owned, _ = owned_and_checkout(plan, nid)
    paths = [f for f in owned if f]
    if paths:
        from .analysis import generated_paths
        paths += [g for g in generated_paths(plan, repo) if g not in paths and (Path(wt) / g).exists()]
    dirty = _git_out(wt, "status", "--porcelain", "--untracked-files=all", "--", *paths).stdout if paths else ""
    names = [ln[3:].strip() for ln in dirty.splitlines() if ln.strip()]
    if names:
        raise ValueError(
            f"Not accepted: the working copy for {nid} has uncommitted changes to {', '.join(names[:6])}, so "
            f"{nid} stays as it was. Commit them, or set commit_on_accept: true on the plan, then accept again.")
    branch = _git_out(wt, "rev-parse", "--abbrev-ref", "HEAD").stdout.strip()
    if not branch or branch == "HEAD":
        raise ValueError(f"Not accepted: the working copy for {nid} is not on a branch, so there is no pull request "
                         f"to land. {nid} stays as it was.")
    head = _git_out(wt, "rev-parse", "HEAD").stdout.strip()
    if not head:
        raise ValueError(f"Not accepted: the working copy for {nid} has no commit to land. {nid} stays as it was.")
    try:
        pr = prland.find_open(repo, branch, base)
        from_open = pr is not None
        if pr is None:
            pr = (prland.find_merged(repo, branch, head, base)
                  or prland.find_closed(repo, branch, head, base))
    except prland.HeadMismatch as e:
        if e.relation == "unknown":
            raise ValueError(f"Not accepted: could not check whether pull request #{e.number} includes the latest "
                             f"work on {branch}, so {nid} stays as it was. Accept again when GitHub answers: "
                             f"{e.url}") from None
        raise ValueError(
            f"Not accepted: pull request #{e.number} on {branch} has diverged from the branch, so {nid} stays "
            f"as it was. Pull or merge the pull request's branch into {branch}, then push {branch}, then accept "
            f"again: {e.url}") from None
    except (RuntimeError, OSError, subprocess.SubprocessError) as e:
        raise ValueError(f"Not accepted: GitHub could not be asked for the pull request on {branch}: {e}. "
                         f"Accept again when GitHub answers.") from None
    if pr is not None and from_open:
        pr_head = str(pr.get("head") or "")
        relation = prland.head_relation(repo, int(pr.get("pr") or 0), pr_head, head)
        if relation not in ("equal", "ahead"):
            num, url = int(pr.get("pr") or 0), pr.get("url") or ""
            if relation == "unknown":
                raise ValueError(
                    f"Not accepted: could not check whether pull request #{num} on {branch} includes the latest "
                    f"work, so {nid} stays as it was. Accept again when GitHub answers: {url}")
            if relation == "diverged" and prland.earlier_send(repo, pr_head, head, base):
                raise ValueError(
                    f"Not accepted: pull request #{num} on {branch} is left over from an earlier send and does "
                    f"not include the latest work, so {nid} stays as it was. Close that pull request, then "
                    f"accept again: {url}")
            raise ValueError(
                f"Not accepted: pull request #{num} on {branch} does not include the latest work, so {nid} stays "
                f"as it was. Push {branch} to update the pull request, or pull or merge the pull request's branch "
                f"into {branch} first if they have diverged, then accept again: {url}")
    opened = pr is None
    if opened:
        subject = _git_out(wt, "log", "-1", "--format=%s").stdout.strip() or n.title
        body = _git_out(wt, "log", "-1", "--format=%b").stdout.strip()
        try:
            r = prland.open_pr(repo, wt, base, subject, body)
        except (OSError, subprocess.SubprocessError) as e:
            r = {"error": f"{type(e).__name__}: {e}"}
        if r.get("error"):
            raise ValueError(f"Not accepted: the pull request could not be opened: {r['error']}. "
                             f"Accept again when GitHub answers.")
        pr = r
    num, url = int(pr.get("pr") or 0), pr.get("url") or ""

    def read() -> dict:
        try:
            return prland.status(repo, num)
        except (RuntimeError, OSError, subprocess.SubprocessError) as e:
            raise ValueError(f"Not accepted: could not read pull request #{num}: {e}. "
                             f"Accept again when GitHub answers.") from None

    st = prland.settled(read, opened)
    if st["state"] == "OPEN":
        if st["failed"] and st["pending"]:
            raise ValueError(f"Pull request #{num} has failed checks: {', '.join(st['failed'][:4])}, and its other "
                             f"checks are still running: {url}. Fix them on the pull request, then accept again.")
        if st["failed"]:
            raise ValueError(f"Pull request #{num} has failed checks: {', '.join(st['failed'][:4])}. "
                             f"Fix them on the pull request, then accept again: {url}")
        if st["pending"]:
            raise ValueError(f"Pull request #{num} is open and its checks are running: {url}. "
                             f"Accept again when they pass.")
        if st["merge_state"] not in prland.MERGEABLE:
            if st["merge_state"] == "DIRTY":
                raise ValueError(f"Pull request #{num} conflicts with {base}: {url}. "
                                 f"Fix the conflict on the pull request, then accept again.")
            raise ValueError(f"Pull request #{num} is open but GitHub says it cannot be merged yet "
                             f"({st['merge_state'] or 'unknown'}): {url}. Accept again when it can be merged.")
        try:
            err = prland.merge(repo, num)
        except (OSError, subprocess.SubprocessError) as e:
            err = f"{type(e).__name__}: {e}"
        if err:
            raise ValueError(f"Not accepted: merging pull request #{num} failed: {err}. {url} "
                             f"Accept again when GitHub answers.")
        st = read()
    if st["state"] != "MERGED":
        if st["state"] == "CLOSED":
            raise ValueError(f"Pull request #{num} was closed without merging: {url}. "
                             f"Reopen it, then accept again.")
        raise ValueError(f"Pull request #{num} is {st['state'] or 'in an unknown state'}: {url}. "
                         f"Accept again when it is merged.")
    from . import factory   # lazily: factory imports this module
    busy = factory.procs_in(wt)
    if busy:
        factory.journal_kept_copy(rel, nid, wt, busy, "landing", card=n.f("card") or None)
        raise ValueError(
            f"Pull request #{num} is merged, but a process is still running in the working copy of {nid} "
            f"({', '.join(str(p) for p in busy[:4])}), so the copy and branch were kept and {nid} is not ticked "
            f"yet. Accept again when nothing is running in it: {url}")
    try:
        prland.sync_base(repo, base)
    except (OSError, subprocess.SubprocessError):
        pass
    return {"commit": (st.get("merge_commit") or "").strip()[:7] or None, "branch": branch}


def accept(path: str, nid: str, actor: str = "web") -> dict:
    """Owner accepts finished work: mark the leaf done and, when the plan opts in with
    `commit_on_accept: true`, commit just the files the node owns in the plan's repo. A `land: pr` plan
    lands the task through its pull request instead: merged on GitHub first, ticked done after."""
    rel = _owning_plan(_require_plan(path), nid)
    plan = load_plan(VAULT, rel)
    n = plan.nodes.get(nid)
    if not n:
        raise KeyError(nid)
    if n.children:
        raise ValueError("Accept works on a single task, not a group")
    card = n.f("card")
    run_end = None
    if card:  # journal the worker's finished run first, so review wait can be told from work time
        journal.record_finished_runs(rel, {nid: card})
        run_end = journal.last_run_end(rel, nid)
    # Land the work FIRST and mark it done only once it is on the base branch: a task that is
    # done while its branch is still unmerged looks finished and is not (the failure that
    # `plangraph accept` twice left the work only on the card branch).
    from . import prland
    wt = n.f("worktree").strip()
    per_card = bool(wt) and (plan.meta.get("workspace") or "").strip().startswith("worktrees:")
    if prland.land_mode(plan.meta) == "pr" and per_card and Path(wt).is_dir():
        landed = _accept_by_pr(rel, plan, n, wt)
        commit = landed["commit"]
        done = tick_done(rel, nid, actor=actor)
        res = {} if done.get("owed") else (done.get("result") or {})
        _pr_accept_copy(_repo(plan) or "", wt, landed["branch"], rel=rel, node=nid, card=card or "")
    else:
        commit = commit_owned(rel, nid)
        if isinstance(commit, dict):
            raise ValueError(f"Not accepted: the work could not be landed, so {nid} stays as it was. "
                             f"{commit.get('error') or 'the merge failed'}")
        left = unmerged_branch(rel, nid)
        if left:
            raise ValueError(
                f"Not accepted: the work for {nid} is on branch {left['branch']} ({left['ahead']} commit(s) not yet on "
                f"{left['base']}) and this plan does not land it for you. Merge that branch into {left['base']} first, "
                f"or set commit_on_accept: true on the plan, then accept again.")
        done = tick_done(rel, nid, actor=actor)
        res = {} if done.get("owed") else (done.get("result") or {})
    ev = journal.owner_action(rel, nid, "accept", actor=actor,
                              latency_s=(time.time() - run_end) if run_end else None,
                              commit=commit if isinstance(commit, str) else None, card=card or None)
    if card:   # the handoff note: what this work left behind, from the worker's report
        from . import memory   # lazily: memory imports service
        memory.note_landing(ev, card)
    # close the worker's card if it is parked waiting for review, so Kanban and the plan agree
    if card and shutil.which("hermes"):  # without Hermes there is no card to close: accepting still works
        k = ov.kanban_lookup([card]).get(card)
        if k and k.get("status") in ("review", "blocked", "ready", "todo"):
            import subprocess
            subprocess.run(["hermes", "kanban", "--board", k["board"], "complete", card, "--result", "accepted in plangraph"],
                           capture_output=True, text=True, timeout=60)
    out = {**res, "commit": commit}
    if done.get("owed"):
        # the work is landed; the plan tick is owed until GitHub answers (factory.retry_owed)
        out.update({"owed": True, "message": OWED_MESSAGE, "node": nid})
    return out


def _remove_card_worktree(repo: str, wt: str, base: str | None = None,
                          rel: str = "", node: str = "", card: str = "") -> None:
    """Best-effort cleanup after landing: the worktree is pruned and its branch deleted, but ONLY when the branch's
    work is already on `base` (default: the repo's HEAD). An unmerged branch is the only copy of the work, so it
    is kept; the worktree directory goes either way.

    A copy a process is still working in is never removed: `factory.procs_in` reads /proc for every process whose
    working directory is the copy or a directory inside it (the same check the factory's landing and send paths
    use, imported lazily because factory imports this module), the copy is left alone and `factory.kept_copy`
    records why - the same journal line the factory's own landing writes. Deleting the directory under a live
    writer (a builder, or a shell it left behind) takes its ground away. `rel`, `node` and `card` name the task in
    that line; a caller that passes none still keeps the copy, and nothing else about the cleanup changes."""
    import subprocess
    if str(wt or "").strip() and Path(wt).is_dir():
        from . import factory   # lazily: factory imports this module
        busy = factory.procs_in(wt)
        if busy:
            factory.journal_kept_copy(rel, node or None, wt, busy, "landing", card=card or None)
            return
    b = subprocess.run(["git", "-C", wt, "rev-parse", "--abbrev-ref", "HEAD"], capture_output=True, text=True,
                       timeout=20).stdout.strip() if Path(wt).is_dir() else ""
    subprocess.run(["git", "-C", repo, "worktree", "remove", "--force", wt], capture_output=True, text=True, timeout=60)
    subprocess.run(["git", "-C", repo, "worktree", "prune"], capture_output=True, text=True, timeout=60)
    if b and b != "HEAD" and _commits_ahead(repo, b, base) == 0:
        subprocess.run(["git", "-C", repo, "branch", "-D", b], capture_output=True, text=True, timeout=20)


def _worktree_path_of_branch(repo: str, branch: str) -> str | None:
    """The path of the worktree where `branch` is checked out (None if it isn't checked out
    anywhere, including the repo's own checkout)."""
    return ov.worktree_path_of_branch(repo, branch)


def _git_out(repo: str, *a: str):
    import subprocess
    return subprocess.run(["git", "-C", repo, *a], capture_output=True, text=True, timeout=120)


def _plan_base(plan) -> str | None:
    """The branch landed work belongs on: the base of `workspace: worktrees:<base>`, else None (the repo's own HEAD)."""
    ws = (plan.meta.get("workspace") or "").strip()
    return ws[len("worktrees:"):].strip() or None if ws.startswith("worktrees:") else None


def _node_branch(repo: str, n, wt: str = "", plan_rel: str = "") -> str | None:
    """The branch that holds this node's work, if one exists in `repo`: the card worktree's own branch, else
    the name dispatch recorded for the card (`dispatch.branch_of`, `<type>/<task id>`), else the node's
    `branch::`, else the branch the `worktree::` path names (plangraph/<plan-hash>/<node>, the naming before
    branches were named that way).

    `plan_rel` is the plan the card belongs to, whose journal holds the recorded name; without it (a caller
    that has only the node) the recorded name is skipped and the older namings answer alone. A recorded name
    whose branch is gone falls through to them, so a deleted branch is not an exception."""
    if wt and Path(wt).is_dir():
        b = _git_out(wt, "rev-parse", "--abbrev-ref", "HEAD").stdout.strip()
        if b and b != "HEAD":
            return b
    cands: list[str] = []
    if plan_rel:
        from . import dispatch   # lazily: dispatch imports this module
        rec = dispatch.branch_of(plan_rel, getattr(n, "id", "") or "")
        if rec:
            cands.append(rec)
    cands.append(n.f("branch").strip())
    m = re.search(r"plangraph-worktrees/([^/]+)/([^/]+)/?$", wt or "")
    if m:
        cands.append(f"plangraph/{m.group(1)}/{m.group(2)}")
    for c in cands:
        if c and _git_out(repo, "rev-parse", "--verify", "-q", f"refs/heads/{c}").returncode == 0:
            return c
    return None


def _commits_ahead(repo: str, branch: str, base: str | None) -> int | None:
    """How many commits `branch` has that `base` (default: the repo's HEAD) does not; None when it cannot be told."""
    r = _git_out(repo, "rev-list", "--count", f"{base or 'HEAD'}..{branch}")
    return int(r.stdout.strip()) if r.returncode == 0 and r.stdout.strip().isdigit() else None   # None: unknown


def unmerged_branch(rel: str, nid: str) -> dict | None:
    """{'branch', 'base', 'ahead'} when this node's branch has commits that are not on the branch it lands on
    (so the node must not be marked done yet); None when there is no such branch or it is fully merged."""
    plan = load_plan(VAULT, rel)
    n = plan.nodes[nid]
    repo = _repo(plan)
    if not repo or not Path(repo).is_dir():
        return None
    b = _node_branch(repo, n, n.f("worktree").strip(), rel)
    if not b:
        return None
    base = _plan_base(plan) or _git_out(repo, "symbolic-ref", "--short", "-q", "HEAD").stdout.strip() or None
    if not base or b == base:
        return None
    ahead = _commits_ahead(repo, b, base)
    return {"branch": b, "base": base, "ahead": ahead} if ahead else None


def _merge_card_worktree(repo: str, wt: str, base: str | None = None, regen: dict | None = None,
                         rel: str = "", node: str = "", card: str = "") -> dict | None:
    """Land the card worktree's branch onto `base` (see `_merge_branch`); the worktree and its branch are
    removed on success, the worktree is kept for a rework on failure ({'error': ...})."""
    b = _git_out(wt, "rev-parse", "--abbrev-ref", "HEAD").stdout.strip()
    if not b or b == "HEAD":
        return {"error": "the task's working copy is not on a branch; cannot land it"}
    return _merge_branch(repo, b, base, wt, regen, rel, node, card)


def _merge_branch(repo: str, b: str, base: str | None, wt: str = "", regen: dict | None = None,
                  rel: str = "", node: str = "", card: str = "") -> dict | None:
    """Land branch `b` onto `base` (the plan's `workspace: worktrees:<base>` branch), wherever `base` lives: in the
    worktree that has it checked out (refused when that worktree has uncommitted changes), or, when it is not
    checked out anywhere, in place with a fast-forward (`git fetch . <card>:<base>`), else with a merge made in
    a throwaway worktree (`_merge_in_throwaway`). When `base` is the branch
    the repo: checkout itself has out — or `base` is None — the merge happens in the repo, as before. On
    conflict nothing is half-merged (merge aborted) and the card worktree (`wt`, when there is one) is kept for
    a rework; returns {'error': ...} then. On success the worktree and the branch are removed. The branch the
    repo: checkout has out is never touched when it differs from `base`."""
    g = lambda *a: _git_out(*a)  # noqa: E731
    where_ = wt or "the branch"
    target = repo
    if base and base != b:
        where = _worktree_path_of_branch(repo, base)
        if where is None:
            r = g(repo, "fetch", ".", f"{b}:{base}")  # no '+': only a fast-forward moves the base
            if r.returncode != 0:   # another task landed since this one started
                err = _merge_in_throwaway(repo, b, base, where_, regen, rel)
                if err:
                    return err
            _finish_card_branch(repo, wt, b, base, rel, node, card)
            return None
        if where != repo:
            dirty = g(where, "status", "--porcelain", "--untracked-files=no").stdout.strip()
            if dirty:
                # the reason and the files before the path: callers keep only the start of a long message
                return {"error": f"landing {b} onto {base}: uncommitted changes where {base} is checked out: "
                                 f"{dirty[:120]}; commit or stash them, then land again, in {where}"}
            target = where
    err = _merge_at(target, b, "the plan repo" if target == repo else f"{base} at {target}", where_, regen)
    if err:
        return err
    _finish_card_branch(repo, wt, b, base, rel, node, card)
    return None


def _merge_at(target: str, b: str, into: str, where_: str, regen: dict | None, message: str = "") -> dict | None:
    """Merge branch `b` into whatever the worktree `target` has out. On conflict the merge is aborted, nothing is
    left half-merged and {'error': ...} comes back; `into` and `where_` only word that error."""
    r = _git_out(target, "merge", *(["-m", message] if message else ["--no-edit"]), b)
    if r.returncode != 0 and _resolve_generated(target, regen):
        r = _git_out(target, "commit", "--no-edit")
    if r.returncode == 0:
        return None
    _git_out(target, "merge", "--abort")
    return {"error": f"landing {b}: merging into {into} conflicted; the work is kept at {where_}: "
                     + (r.stderr or r.stdout).strip()[-200:]}


def _merge_in_throwaway(repo: str, b: str, base: str, where_: str, regen: dict | None, rel: str) -> dict | None:
    """Merge `b` onto `base` when no worktree has `base` checked out and it has moved on since `b` started: in a
    detached worktree of its tip, made for this merge and removed after it. `base` only moves when the merge is
    whole, and only from the tip it was made on, so a landing that got there first is never overwritten."""
    from . import cigate, dispatch   # lazily: both import this module
    tip = _git_out(repo, "rev-parse", "--verify", "-q", f"refs/heads/{base}^{{commit}}").stdout.strip()
    if not tip:
        return {"error": f"landing {b}: there is no branch {base} to land on; the work is kept at {where_}"}
    path = str(Path(repo).resolve().parent / dispatch.WORKTREE_DIR / "_land" / re.sub(r"[^A-Za-z0-9._-]+", "-", base))
    if Path(path).exists():   # left by a landing that was cut short
        cigate._drop_copy(repo, path, rel)
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    r = _git_out(repo, "worktree", "add", "--quiet", "--detach", path, tip)
    if r.returncode != 0:
        return {"error": f"landing {b} onto {base}: could not make a working copy to merge in; the work is kept at "
                         f"{where_}: " + (r.stderr or r.stdout).strip()[-200:]}
    try:
        dispatch._link_toolchain(repo, path)   # the plan's `rebuild:` may need it
        err = _merge_at(path, b, base, where_, regen, f"Merge branch '{b}' into {base}")
        if err:
            return err
        head = _git_out(path, "rev-parse", "HEAD").stdout.strip()
        r = _git_out(repo, "update-ref", "-m", f"merge {b}", f"refs/heads/{base}", head, tip)
        if r.returncode != 0:
            return {"error": f"landing {b}: {base} moved while the merge was made; the work is kept at {where_}: "
                             + (r.stderr or r.stdout).strip()[-200:]}
        return None
    finally:
        cigate._drop_copy(repo, path, rel)


def _resolve_generated(target: str, regen: dict | None) -> bool:
    """A merge that conflicted ONLY in generated paths (built bundles both sides rebuilt, e.g. web_dist): take our
    side, rerun the plan's `rebuild:` command, stage the generated paths and report True so the merge can be
    committed. Anything else (a conflict in a real source file, no rebuild command, the rebuild failing, a
    conflict left after it) is False and the caller aborts the merge as before."""
    import subprocess
    if not regen or not regen.get("cmd") or not regen.get("paths"):
        return False
    gen = regen["paths"]
    files = [x.strip() for x in _git_out(target, "diff", "--name-only", "--diff-filter=U").stdout.splitlines() if x.strip()]
    if not files or not all(any(f == p or f.startswith(p.rstrip("/") + "/") for p in gen) for f in files):
        return False
    _git_out(target, "checkout", "--ours", "--", *files)
    try:
        r = subprocess.run(regen["cmd"], shell=True, cwd=target, capture_output=True, text=True, timeout=600)
    except subprocess.TimeoutExpired:
        return False
    if r.returncode != 0:
        return False
    _git_out(target, "add", "-A", "--", *gen)
    return not _git_out(target, "diff", "--name-only", "--diff-filter=U").stdout.strip()


def _regen_for(plan, repo: str) -> dict | None:
    """The plan's `rebuild:` command and its generated paths, for `_resolve_generated`."""
    cmd = str(plan.meta.get("rebuild") or "").strip()
    if not cmd:
        return None
    from .analysis import generated_paths
    paths = generated_paths(plan, repo)
    return {"cmd": cmd, "paths": paths} if paths else None


def _finish_card_branch(repo: str, wt: str, b: str, base: str | None = None,
                        rel: str = "", node: str = "", card: str = "") -> None:
    """After a landing: remove the card worktree (when there is one), then the branch (only once it is on `base`).
    `rel`, `node` and `card` are handed to `_remove_card_worktree` for the journal line when a process in the copy
    keeps it."""
    if wt and Path(wt).is_dir():
        _remove_card_worktree(repo, wt, base, rel, node, card)
    elif _commits_ahead(repo, b, base) == 0:
        _git_out(repo, "branch", "-D", b)


# ---- the commit message --------------------------------------------------------------------------------------
# A factory commit and pull request read like the owner's own: the builder writes them at the end of its hand-off
# summary - a `COMMIT:` block (subject, blank line, what changed and why) and a `TESTING:` block (which tests prove
# it). plangraph never rewrites that text: `message_problems` refuses a missing, thin or tool-flavoured one with the
# reason, so the builder fixes it in its own session (the hand-off gate) and nothing thin is ever published. The
# plan reference is a setting (`commits.trailer`), off by default.
COMMIT_SUBJECT_MAX = 72
_COMMIT_MARK = re.compile(r"^COMMIT[*_`]*\s*:\s*[*_`]*\s*(?P<subject>.*)$")
_TESTING_MARK = re.compile(r"^TESTING[*_`]*\s*:\s*[*_`]*\s*(?P<subject>.*)$")
_COMMIT_LEAD = re.compile(r"^[\s>*#_`-]+")
_SENTENCE_END = re.compile(r"[.!?](?=\s|$)")
MESSAGE_BODY_MIN = 100            # characters of what-and-why: two real sentences, not a restated title
# what a tool writes about itself, never what a change does: refused, never stripped (stripping is what turned
# honest sentences into empty pull requests)
_MESSAGE_BANNED = (
    (re.compile(r"\bT[0-3]\b"), "a risk tier code (T0-T3)"),
    (re.compile(r"\bt_[0-9a-f]{6,}\b"), "a task card id"),
    (re.compile(r"opened by|reviewer approved|plan node|spot check|\bwatched\b", re.I), "the landing process's own words"),
    (re.compile(r"^\s*(co-authored-by|generated (by|with))\b", re.I | re.M), "a generated-by or co-author line"),
    (re.compile(r"\b(deepseek|qwen|claude|opus|sonnet|gpt-\d|chatgpt)\b", re.I), "a model name"),
    (re.compile(r"(/" r"root/|/home/[a-z]|~/|\bProjects/)"), "a local or vault path"),
)


def _marker(rx: re.Pattern, line: str) -> str | None:
    m = rx.match(_COMMIT_LEAD.sub("", line).strip())
    return m.group("subject").strip() if m else None


def _commit_mark(line: str) -> str | None:
    """The subject written on this `COMMIT:` line, or None when the line is not a marker at all. A bare
    `COMMIT:` line (the subject is on the next line) gives "". Dressing is tolerated, so a quoted
    (`> COMMIT:`) or bolded (`**COMMIT:**`) line is a marker too. The marker is upper-case, so a later
    prose line like `Commit: none, per the rules` is not a block and cannot win as the last one."""
    return _marker(_COMMIT_MARK, line)


# lines a builder writes for the factory, not for readers: they end the published message wherever they appear
_PRIVATE_LINE = re.compile(r"^(LESSON|KEEP|Looked)[*_`]*\s*:", re.I)


def _public(lines: list[str]) -> list[str]:
    cut = next((i for i, l in enumerate(lines) if _PRIVATE_LINE.match(_COMMIT_LEAD.sub("", l).strip())), len(lines))
    return lines[:cut]


def _tidy(lines: list[str]) -> str:
    out: list[str] = []
    for line in lines:
        line = line.rstrip()
        if not line.strip():
            if out and out[-1].strip():
                out.append("")             # keep the paragraph break the builder wrote
            continue
        out.append(line)
    while out and not out[-1].strip():
        out.pop()
    return "\n".join(out)


def handoff_message(summary: str) -> dict | None:
    """{subject, body, testing} from the LAST `COMMIT:` block of a builder's hand-off summary, or None when there is
    no block or its subject is empty. The body runs to a `TESTING:` line (or the end); the testing paragraph runs from
    that line to the end. The subject is one line, cut to `COMMIT_SUBJECT_MAX` characters at a word, without a
    trailing full stop. Nothing else is changed: the words are the builder's."""
    lines = (summary or "").splitlines()
    marks = [(i, s) for i, l in enumerate(lines) if (s := _commit_mark(l)) is not None]
    if not marks:
        return None
    i, inline = marks[-1]
    rest = lines[i + 1:]
    if inline:                         # the subject was written on the `COMMIT:` line itself
        subject, body_lines = inline, rest
    else:                              # a bare `COMMIT:` line: the subject is the next line that has text
        j = next((k for k, l in enumerate(rest) if l.strip()), len(rest))
        subject, body_lines = (rest[j] if j < len(rest) else ""), rest[j + 1:]
    subject = " ".join(subject.split()).rstrip(".").strip()
    if not subject:
        return None
    if len(subject) > COMMIT_SUBJECT_MAX:
        cut = subject[:COMMIT_SUBJECT_MAX]
        sp = cut.rfind(" ")
        subject = (cut[:sp] if sp > 0 else cut).rstrip(" .")
    testing: list[str] = []
    t = next((k for k, l in enumerate(body_lines) if _marker(_TESTING_MARK, l) is not None), None)
    if t is not None:
        first = _marker(_TESTING_MARK, body_lines[t]) or ""
        testing = ([first] if first else []) + body_lines[t + 1:]
        body_lines = body_lines[:t]
    return {"subject": subject, "body": _tidy(_public(body_lines)), "testing": _tidy(_public(testing))}


def commit_message_from(summary: str) -> tuple[str, str] | None:
    """(subject, body) of `handoff_message`, or None: the commit carries what changed and why, not the testing
    paragraph (that is the pull request's)."""
    m = handoff_message(summary)
    return (m["subject"], m["body"]) if m else None


def _sentences(text: str) -> int:
    return len(_SENTENCE_END.findall(text or ""))


def message_problems(msg: dict | None, title: str = "", nid: str = "", testing: bool = True) -> list[str]:
    """Why this hand-off's commit message (and pull request description) may not be published, or [] when it may.

    Deterministic only - whether the words are TRUE of the diff is the reviewer's call. `testing=False` skips the
    testing paragraph (a plan that lands by local merge publishes no pull request)."""
    if not msg:
        return ["no COMMIT: block at the end of the hand-off summary"]
    out: list[str] = []
    subject, body, test = msg.get("subject") or "", msg.get("body") or "", msg.get("testing") or ""
    if title and subject.strip().lower() == title.strip().lower():
        out.append("the subject repeats the task title; say what the change does")
    if nid and subject.strip().lower() == nid.strip().lower():
        out.append("the subject is the task id")
    if len(body.strip()) < MESSAGE_BODY_MIN or _sentences(body) < 2:
        out.append(f"the body needs at least two sentences ({MESSAGE_BODY_MIN}+ characters) on what changed and why")
    if testing:
        bare = re.sub(r"[\d\s,.;:()/-]|\b(tests?|pass(ed)?|fail(ed)?|skipped|ok|green|all)\b", "", test, flags=re.I)
        if not test.strip():
            out.append("no TESTING: paragraph (which tests were added or changed and what they prove; "
                       "\"Docs only.\" for a docs change)")
        elif len(bare) < 8:
            out.append("the TESTING: paragraph is only a count; say which tests prove what")
    text = "\n".join((subject, body, test))
    out += style_problems(text)
    for rx, what in _MESSAGE_BANNED:
        if rx.search(text):
            out.append(f"it contains {what}")
    if nid and "-" in nid and re.search(rf"(?<![\w-]){re.escape(nid)}(?![\w-])", text):
        out.append("it names the task id")
    return out


def _trailer_wanted() -> bool:
    """Does the owner want the plan reference on commits (`commits.trailer`, Settings > factory)? Off by
    default: a commit the factory makes reads like one the owner made."""
    try:
        return bool(_settings.get("commits.trailer"))
    except KeyError:                       # a process that registered no schema entry still commits
        return False


def _commit_message(title: str, rel: str, nid: str, message: tuple[str, str] | None = None) -> str:
    """A card's commit message: the builder's own subject and body when it wrote one (`message`, see
    `commit_message_from`), else the task title alone. The plan reference
    `plangraph: <plan file name without folder or extension> node <id>` is appended only when the owner asks
    for it (Settings > factory, `commits.trailer`) - never the plan's path: it lives in the owner's vault and
    commits may be published."""
    subject, body = message if message else (title, "")
    msg = f"{subject}\n\n{body}" if body else subject
    if _trailer_wanted():
        stem = re.sub(r"[^A-Za-z0-9._-]+", "-", Path(rel).stem).strip("-.") or "plan"
        msg += f"\n\nplangraph: {stem} node {nid}"
    return msg


def commit_owned(rel: str, nid: str, ci_gate: bool = False, land: bool = True, message: tuple[str, str] | None = None):
    """When the plan opts in (`commit_on_accept: true`), commit just the files this node owns.
    With `workspace: worktrees:<base>` the commit happens in the card's own worktree and its
    branch is then landed onto the base branch, wherever that branch lives: in the worktree
    that has it checked out (refused while that worktree has uncommitted changes), without any
    checkout when no worktree has it (`_merge_branch`), or in the repo itself when it is the
    branch the repo: checkout has out. On conflict the worktree is kept and {'error': ...} is
    returned. In every mode the worktree is cleaned up once its work is landed. Returns the
    short sha, None (nothing to commit / not opted in) or {"error": ...}.

    `message` is the (subject, body) the builder wrote for this task (see `commit_message_from`); without
    one the commit subject is the task title alone. The plan reference trailer is a setting (`commits.trailer`).

    `ci_gate=True` (the factory's landing, not an owner's hand accept) refuses the merge while the plan's
    `ci_check:` is red on the card merged onto the current integration branch (see `_land_card_branch`).
    Raises `verify.CommandsChanged` before anything runs when this machine holds the task and a command it
    runs changed since it was seen.

    `land=False` (a `land: pr` plan, see prland.py): commit in the card worktree and stop there; nothing is merged
    and the worktree is kept, the pull request carries the work. Returns the worktree's short HEAD then."""
    import subprocess
    plan = load_plan(VAULT, rel)
    from . import verify
    from .verify import owned_and_checkout
    n = plan.nodes[nid]
    repo = _repo(plan)
    if not (repo and plan.meta.get("commit_on_accept", "").strip().lower() in ("true", "yes", "1")):
        return None
    # before anything runs (the landing's ci_check and merge): a held task whose commands changed is refused
    verify.refuse_commands_changed(plan, nid, rel)
    wt = n.f("worktree").strip()
    per_card = bool(wt) and (plan.meta.get("workspace") or "").strip().startswith("worktrees:")
    # commit where the workers built it: the card's own worktree, the plan's `workspace:` (a worktree),
    # else the repo itself. Committing in `repo:` while workers use a worktree found no files and
    # "landed" nothing.
    # The files are the ones verify checked: `code::` a leaf inherits from its parent is owned too.
    host = ov.repo_host(plan.meta)
    if host:   # the checkout lives on another machine: commit there, over ssh
        return _commit_owned_remote(host, repo, plan, n, rel, nid, message)
    owned, where = owned_and_checkout(plan, nid)
    where = where or repo
    files = [f for f in owned if f and (Path(where) / f).exists()]
    if per_card and files:   # the card's own worktree: its rebuilt output (`generated:`) lands with its source
        from .analysis import generated_paths
        files += [g for g in generated_paths(plan, repo) if g not in files and (Path(where) / g).exists()]
    if per_card and not land:
        landing = lambda: _git_out(wt, "rev-parse", "--short", "HEAD").stdout.strip() or None  # noqa: E731
    else:
        landing = lambda: _land_card_branch(repo, wt, plan, ci_gate, nid) if per_card else None  # noqa: E731
    if not files:
        return landing()
    run = lambda *a: subprocess.run(["git", "-C", where, *a], capture_output=True, text=True, timeout=20)  # noqa: E731
    run("add", "--", *files)
    if run("diff", "--cached", "--quiet", "--", *files).returncode == 0:
        # nothing NEW to commit: the builder may already have committed the work on the card branch,
        # so it is still merged (it used to be thrown away with the worktree, or left unmerged)
        return landing()
    r = run("commit", "-m", _commit_message(n.title, rel, nid, message), "--", *files)
    if r.returncode != 0:
        return {"error": (r.stderr or r.stdout).strip()[-300:]}  # worktree kept: the work is still there
    sha = run("rev-parse", "--short", "HEAD").stdout.strip()
    if per_card and land:
        err = _land_card_branch(repo, wt, plan, ci_gate, nid)
        if isinstance(err, dict):
            return err
    return sha


def _commit_owned_remote(host: str, repo: str, plan, n, rel: str, nid: str, message: tuple[str, str] | None = None):
    """commit_owned for a `repo_host:` plan: the files this node owns are committed in the checkout on that host
   . Only owned files are staged, so other tasks' work in the shared checkout is
    left alone. Returns the short sha, None (nothing to commit) or {"error": ...}."""
    import shlex
    from .analysis import _anchors
    from .verify import _norm_anchor
    files = [f for f in (_norm_anchor(a) for a in _anchors(plan, nid)) if f]
    if not files:
        return None
    q = " ".join(shlex.quote(f) for f in files)
    msg = shlex.quote(_commit_message(n.title, rel, nid, message))
    script = (f"cd {shlex.quote(repo)} && "
              f"for f in {q}; do if [ -e \"$f\" ] || git ls-files --error-unmatch -- \"$f\" >/dev/null 2>&1; then git add -A -- \"$f\"; fi; done && "
              f"if git diff --cached --quiet -- {q}; then echo NOTHING; "
              f"else if git config user.email >/dev/null; then git commit -q -m {msg} -- {q}; else git -c user.name=plangraph -c user.email=plangraph@localhost commit -q -m {msg} -- {q}; fi && git rev-parse --short HEAD; fi")
    try:
        r = ov._remote(host, ["sh", "-c", shlex.quote(script)], timeout=60)
    except Exception as e:  # noqa: BLE001
        return {"error": f"{type(e).__name__}: {e}"}
    if r.returncode != 0:
        return {"error": ov._remote_failure(host, r)[-300:]}
    out = (r.stdout or "").strip().splitlines()
    last = out[-1].strip() if out else ""
    return None if (not last or last == "NOTHING") else last


def _land_card_branch(repo: str, wt: str, plan, ci_gate: bool = False, node: str = "") -> dict | None:
    """Merge the card worktree's branch onto the plan's base branch and clean up. {'error': ...} when it cannot
    land (conflict, dirty base, no branch): the worktree and branch are kept and the caller must not call the work done.

    `ci_gate` (the factory's landing): when the plan declares `ci_check:`, the project's own lint, typecheck and
    tests first run on the card's branch merged onto the CURRENT integration tip (`cigate.check_merged`), and a red
    run refuses the merge: {'error': <failing step and excerpt>, 'ci': <the run>, 'ci_base': <integration sha tested>}.
    Nothing is merged, the worktree and branch stay for the rework."""
    if not Path(wt).is_dir():   # the worktree is gone: whatever branch is left is judged by unmerged_branch
        return None
    from . import cigate, verify
    nid = str(node or "").strip() or verify.node_at_worktree(plan, wt)
    if nid:                     # before ci_check and the merge: the same refusal as dispatch and verify
        verify.refuse_commands_changed(plan, nid, str(getattr(plan, "path", "") or ""))
    if ci_gate and cigate.declared(plan.meta):
        b = _git_out(wt, "rev-parse", "--abbrev-ref", "HEAD").stdout.strip()
        base = _plan_base(plan)
        if b and b != "HEAD" and base and b != base:
            res = cigate.check_merged(plan, repo, base, b, Path(wt).parent.name + "-" + Path(wt).name)
            if res and not res.get("skipped") and res.get("ok") is not True:
                return {"error": cigate.format_failure(res), "ci": res, "ci_base": res.get("base") or cigate.base_head(repo, base)}
    n = plan.nodes.get(node) if node else None
    card = (n.f("card").strip() if n is not None else "")
    return _merge_card_worktree(repo, wt, _plan_base(plan), _regen_for(plan, repo), plan.path, node, card)


def changes(path: str, nid: str, limit: int = 60000) -> dict:
    """Uncommitted changes to the files a task owns (what a worker left for the owner to check),
    plus `verify`: the newest journaled verify report for the node, when there is one."""
    res = _changes(path, nid, limit)
    last = latest_verify(_safe_rel(path), nid)
    if last:
        res["verify"] = last
    return res


def _changes(path: str, nid: str, limit: int) -> dict:
    import subprocess
    rel = _require_plan(path)
    plan = load_plan(VAULT, rel)
    n = plan.nodes.get(nid)
    if not n:
        raise KeyError(nid)
    repo = _repo(plan)
    if not repo:
        return {"files": [], "diff": "", "note": "Plan has no repo: in frontmatter"}
    owned = n.fl("code")
    git = lambda *a: subprocess.run(["git", "-C", repo, *a], capture_output=True, text=True, timeout=20)  # noqa: E731
    status = git("status", "--porcelain", "--untracked-files=all", "--", *owned).stdout if owned else ""
    files, out = [], []
    for line in status.splitlines():
        code, f = line[:2], line[3:]
        files.append({"file": f, "state": "new" if code == "??" else "changed"})
        if code == "??":
            out.append(git("diff", "--no-index", "--", "/dev/null", f).stdout)
    if owned:
        out.insert(0, git("diff", "HEAD", "--", *owned).stdout)
    diff = "".join(out)
    return {"files": files, "diff": diff[:limit], "truncated": len(diff) > limit}


def latest_verify(rel: str, nid: str) -> dict | None:
    """The report of the newest journaled `verify.result` for a node (None if never verified)."""
    ev = [e for e in journal.read_entries(rel, kinds=["verify.result"]) if e.get("node") == nid]
    if not ev:
        return None
    r = ev[-1].get("report")
    return r if isinstance(r, dict) else {"ok": ev[-1].get("ok"), "at": ev[-1].get("time"),
                                          "summary": ev[-1].get("summary"), "criteria": ev[-1].get("criteria") or []}


def verify(path: str, nid: str, workspace: str | None = None, handoff: bool = False) -> dict:
    """Run a node's acceptance criteria, scope/tamper/regression checks; journals verify.result.
    `handoff=True` runs only the tests that touch the changed files (what the lane gate runs)."""
    from . import verify as _verify
    return _verify.run(path, nid, workspace, handoff=handoff)


def _starting_point(repo: str, plan, v: dict, leaf: str, up: list[dict], probe: bool = False) -> list[str]:
    """What a worker would otherwise spend its first minutes rediscovering: repo state, rules,
    test command and baseline, file list, and the interfaces of finished upstream work.
    Gathered when the brief is generated (at hand-off), so it is fresh for the worker."""
    return _render_starting_point(_gather_starting_point(repo, plan, up, probe), {})


def _gather_starting_point(repo: str, plan, up: list[dict], probe: bool = False) -> dict:
    """Collect the starting-point facts once (the test baseline is slow); rendering decides how much to show."""
    import re
    import subprocess
    git = lambda *a: subprocess.run(["git", "-C", repo, *a], capture_output=True, text=True, timeout=15).stdout.strip()  # noqa: E731
    g = {"repo": repo, "head": git("log", "-1", "--format=%h %s"), "branch": git("branch", "--show-current"),
         "dirty": [x for x in git("status", "--porcelain").splitlines() if x]}
    test = plan.meta.get("test", "").strip()
    g["test"] = None
    if test and not probe:
        g["test"] = f"- Test command: `{test}` (baseline is measured when the card is created)"
    elif test:
        try:
            r = subprocess.run(test, shell=True, cwd=repo, capture_output=True, text=True, timeout=120)
            # the same count-first, colour-stripped summary a first send records (dispatch._summary_keys): the
            # old "last test-looking lines" pick read vitest's stderr log lines, so a rework card's baseline parsed
            # as None pass and any later test edit looked like the passing count dropped
            from .dispatch import _summary_keys
            keys = _summary_keys(r.stdout, r.stderr)
            g["test"] = f"- Test command: `{test}`. Baseline at hand-off: exit {r.returncode}; " + " / ".join(keys)
        except subprocess.TimeoutExpired:
            g["test"] = f"- Test command: `{test}` (the full suite is slow: don't run it; `plangraph verify` runs the tests near your change and the whole suite runs at landing)"
    g["files"] = git("ls-files").splitlines()
    agents = Path(repo) / "AGENTS.md"
    g["agents"] = agents.read_text().strip() if agents.is_file() and agents.stat().st_size < 4000 else None
    # interfaces the worker builds on: exported names from finished upstream code, so it needn't open them
    sigs = []
    for u in up:
        if u["eff"] not in ("done", "review"):
            continue
        for f in u["code"]:
            p = Path(repo) / f
            if p.is_file() and "test" not in p.name and p.suffix in (".js", ".ts", ".mjs", ".py"):
                ex = [x.strip() for x in p.read_text(errors="replace").splitlines()
                      if x.startswith(("export ", "def ", "class ")) or x.startswith("async def ")]
                if ex:
                    sigs.append((f, u["title"], ex[:12]))
    g["sigs"] = sigs
    return g


def _render_starting_point(g: dict, mode: dict) -> list[str]:
    """Render gathered facts. mode: files = short|drop, sigs = short|drop, agents = pointer."""
    out = ["", "## Starting point (checked at hand-off; trust it, don't re-discover)"]
    out.append(f"- Repo `{g['repo']}`, branch `{g['branch']}`, HEAD {g['head']}.")
    if g["dirty"]:
        out.append("- Uncommitted right now (other tasks' work in progress, leave alone): "
                   + ", ".join(f"`{x[3:]}`" for x in g["dirty"][:12]))
    if g["test"]:
        out.append(g["test"])
    files = g["files"]
    if files:
        how = mode.get("files")
        if how == "drop":
            out.append(f"- Tracked files ({len(files)}): list left out to fit the brief budget; run `git ls-files`.")
        else:
            k = 10 if how == "short" else 40
            out.append(f"- Tracked files ({len(files)}): " + ", ".join(f"`{f}`" for f in files[:k]) + (" …" if len(files) > k else ""))
    if g["agents"]:
        if mode.get("agents") == "pointer":
            out += ["", "Read AGENTS.md in the repo first (its text was left out to fit the brief budget)."]
        else:
            out += ["", "### Repo rules (AGENTS.md, in full)", g["agents"]]
    if g["sigs"] and mode.get("sigs") != "drop":
        k = 4 if mode.get("sigs") == "short" else 12
        out += ["", "### Interfaces you build on (from finished tasks)"]
        for f, t, ex in g["sigs"]:
            out.append(f"- `{f}` ({t}):")
            out += [f"  - `{x.rstrip('{').strip()}`" for x in ex[:k]]
    out.append("")
    out.append("Open a file only if you will edit it or call something not listed above.")
    return out


# ---------------------------------------------------------------------------------------------- proposals --
# A proposal is a previewed, all-or-nothing set of ops (plangraph/proposals.py), kept beside the journal.
# These wrappers import lazily: proposals.py itself uses this module.
def needs_proposal(path: str, ops: list[dict], source: str = "", actor: str = "") -> list[str]:
    """Why `ops` must be proposed rather than applied directly (reopens finished work, crosses plans, or comes
    from a model draft); [] means a direct `apply` is fine."""
    from . import proposals
    return proposals.needs_proposal(path, ops, source=source, actor=actor)


def apply_or_propose(path: str, ops: list[dict], base: dict | None = None, actor: str = "cli", source: str = "",
                     reason: str = "") -> dict:
    """The one entry point for callers that may not know whether an edit is safe to write straight away.
    Returns {\"applied\": True, \"result\": apply(...)} when no gate fires, else stores a proposal and returns
    {\"applied\": False, \"proposal\": {...}, \"gates\": [...]} without touching the plan."""
    from . import proposals
    gates = proposals.needs_proposal(path, ops, source=source, actor=actor)
    if not gates:
        return {"applied": True, "result": apply(path, ops, base=base, actor=actor)}
    p = proposals.create(path, ops, reason=reason, actor=actor, source=source or "manual", base=base)
    return {"applied": False, "proposal": p, "gates": gates}


def propose(path: str, ops: list[dict], reason: str = "", actor: str = "cli", source: str = "manual",
            base: dict | None = None) -> dict:
    from . import proposals
    return proposals.create(path, ops, reason=reason, actor=actor, source=source, base=base)


def propose_draft(path: str, draft: dict, request: str = "", node: str | None = None, hint: str = "",
                  actor: str = "planner-draft") -> dict:
    from . import proposals
    return proposals.create_from_draft(path, draft, request=request, node=node, hint=hint, actor=actor)


def proposals_list(path: str, status: str | None = None) -> dict:
    from . import proposals
    return {"items": proposals.list_proposals(path, status), "counts": proposals.counts(path)}


def proposal_get(path: str, pid: str) -> dict:
    from . import proposals
    return proposals.get(path, pid)


def proposal_preview(path: str, pid: str) -> dict:
    from . import proposals
    return proposals.preview(path, pid)


def proposal_accept(path: str, pid: str, actor: str = "web", override: bool = False, note: str = "") -> dict:
    from . import proposals
    return proposals.accept(path, pid, actor=actor, override=override, note=note)


def proposal_drop(path: str, pid: str, reason: str, actor: str = "web") -> dict:
    from . import proposals
    return proposals.drop(path, pid, reason, actor=actor)
