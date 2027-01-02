"""Graph analysis over a parsed plan: dependency lifting, readiness, critical path,
conflict-aware dispatch waves, rollups and health checks.

Semantics
- Work happens at leaves. A node's `needs` apply to all its descendants.
- `needs:: X` where X has children means "all of X's leaves".
- A leaf is finished when status is done or dropped (or an ancestor says so).
- Code overlap between two leaves (same file, or one anchor is a directory containing
  the other) is a *hard* conflict: they must not run in the same wave. Overlap through
  the code graph (one leaf's files import the other's) is a *soft* conflict: allowed
  in parallel but reported, and the brief names the files to coordinate on.
- A path listed in the plan's `generated:` frontmatter (or the repo's `.plangraph/generated`
  file) is a build artifact, not source: it is rebuilt once at landing, so overlap on it
  never counts as a conflict of any kind (every UI task rebuilding the same dist used to
  hard-clash all UI work into one queue).
- Files that repeatedly change together in git history (co-change, Zimmermann TSE 2005:
  co-changed files predict related files) are the third clash signal, alongside file
  overlap and code-graph neighbours. Like those, it is *soft*: it informs clash ranking
  and never blocks dispatch. It is computed from real shared non-merge commits — weighted
  toward recent history, never from a time window — and only open leaves the wave
  simulation actually lands in the same wave are compared against each other.
"""
from __future__ import annotations

import fnmatch
import json
import os
import re
import subprocess
from collections import defaultdict
from dataclasses import dataclass, field

from .checks import validate_accept
from .model import WHOS, Plan, effective_repo, resolve_need
from .verify import legacy_manual, parse_accept

FINISHED = {"done", "dropped"}
# A node a worker actually builds. The others are questions, checkpoints or spikes.
NON_BUILDABLE = {"decision", "gate", "milestone", "research"}
# `owner::` values that mean the owner does the work themself (README: "me" and "owner" read as "you").
OWNER_SELF_RE = re.compile(r"^(you|me|owner)$", re.IGNORECASE)
# a `you:` line with nothing after the prefix: already an owner check, so it isn't also "prose no machine runs"
_BARE_YOU_RE = re.compile(r"^you:[ \t]*$", re.IGNORECASE)
# Words that say the OWNER acts ("you call", "by you", "Contact Acme Telecom"). Conservative on purpose: a bare
# "you" in a brief ("so you can decide") does not count, and neither does "call" in "function call" or
# "call the API" (the imperative verb only counts at a sentence start, before a capitalised name or a digit).
_OWNER_ACTS = [
    re.compile(r"\bby you\b", re.I),
    re.compile(r"\byou (?:call|contact|ring|phone|need to|must|have to)\b", re.I),
    re.compile(r"\bdone by you\b|\byou on (?:mon|tue|wed|thu|fri|sat|sun)[a-z]*\b", re.I),
    re.compile(r"(?:^|[.!?]\s+)(?:Call|Contact|Ring|Phone)\s+(?:[A-Z0-9])"),
]
_TYPED_ACCEPT_RE = re.compile(r"\s*(?:run|test|file|screen|look|you)\s*:", re.I)


def owner_acts_in_text(n) -> str:
    """The first phrase in the task's description or untyped done-when lines that says the owner does it
    ('' when none). Typed lines (`run:`, `screen:`, `you:` ...) are checks, not instructions, so they are skipped."""
    for t in [n.desc or ""] + [a for a in n.fl("accept") if not _TYPED_ACCEPT_RE.match(a)]:
        for rx in _OWNER_ACTS:
            m = rx.search(t)
            if m:
                return m.group(0).strip(" .!?")
    return ""


# A weighted co-change score of 1.0 is one shared commit at full recency (just made).
# Below that, the evidence (only old commits) is too thin to name a clash.
CO_CHANGE_MIN = 1.0


# ---- accept lines that name files no open task owns ------------------------------
# An accept:: line that names a repo file no open task's code:: covers is a scope-violation
# trap: the builder runs or checks a file it does not own, and any change to it stops the
# card as "outside owned files" (stops of this shape were found on
# a builder's card instead of at plan-writing time). analyse() flags it: warn at plan-
# writing, error when the card is in flight (active/review). A dispatch preflight refusal
# is a separate later task; this check only reports.
_FILE_EXT_RE = re.compile(
    r"\.(?:" + "|".join("py js mjs cjs ts tsx jsx vue svelte html htm css scss json md markdown "
                        "yml yaml toml ini cfg txt csv sh bash zsh sql rb go rs java c h cpp "
                        "hpp swift kt xml wasm".split()) + ")$",
    re.IGNORECASE)
_FILE_CHARS_RE = re.compile(r"^[A-Za-z0-9_@./-]+$")


def _looks_like_repo_file(tok: str) -> bool:
    """True when a token from an accept line names a repo file: plain characters,
    repo-relative (or ./), a known file extension. Commands (pytest, -q), dotted
    modules (tests.test_x), URLs, absolute/home paths and bare directories never match."""
    if not tok or "://" in tok or "$" in tok:
        return False
    if tok.startswith(("/", "~", "-")) or (tok.startswith(".") and not tok.startswith("./")):
        return False
    return bool(_FILE_CHARS_RE.match(tok) and _FILE_EXT_RE.search(tok))


def _accept_file_refs(lines: list[str], kinds: tuple[str, ...] = ("run", "test", "file")) -> set[str]:
    """The repo files a node's accept:: lines name: run: command paths, test:/file: targets."""
    refs: set[str] = set()
    for c in parse_accept(lines):
        if c.kind not in kinds:
            continue
        if c.kind == "run":
            refs.update(t for t in (c.cmd or "").split() if _looks_like_repo_file(t))
        else:
            t = (c.target or "").split("::")[0].strip()
            if _looks_like_repo_file(t):
                refs.add(t)
    return refs


# ---- files a task's description names that its code:: does not own ---------------
# A description often names a file only to be read (a spec, a fixture, the module next
# door). But it is also how a task's shape goes stale: the file was taken out of `code::`
# and the prose still says the task changes it. Flag it as a question at plan-write time
# (`desc-file-unowned`, warn) so the owner can add the file to `code::` or drop the
# mention. It never stops a task from being sent: dispatch sends it either way.
_DESC_SPLIT_RE = re.compile(r"[\s,;:()\[\]{}<>\"'`|]+")
_DESC_TRIM = ".,;:!?*"


def _desc_file_refs(desc: str, repo: str, cache: dict[tuple[str, str], bool] | None = None) -> list[str]:
    """Repo files a task's description names, first mention first.

    A token counts when it looks like a repo file (plain characters, a known extension; see
    `_looks_like_repo_file`) and exists as a file under ``repo``. Globs, absolute paths,
    commands and bare words never match, and a token that is not a file on disk is not a
    reference at all — a task may name the file it is going to create. ``cache`` maps a
    ``(repo, repo-relative token)`` pair to its isfile answer, so one plan's check stats each
    token once *per repo*: leaves in different ``repo::`` lanes must not share an answer.
    """
    if not desc or not repo:
        return []
    cache = {} if cache is None else cache
    out: list[str] = []
    for raw in _DESC_SPLIT_RE.split(desc):
        tok = raw.strip(_DESC_TRIM)
        if tok.startswith("./"):
            tok = tok[2:]
        if not tok or tok in out or not _looks_like_repo_file(tok):
            continue
        key = (repo, tok)
        if key not in cache:
            cache[key] = os.path.isfile(os.path.join(repo, tok))
        if cache[key]:
            out.append(tok)
    return out


def _is_finished(plan: Plan, nid: str) -> bool:
    """Finished exactly as analyse() computes it: own explicit status wins, else the nearest
    ancestor's explicit status (none anywhere = open)."""
    n = plan.nodes[nid]
    if n.f("status"):
        return n.status in FINISHED and not n.children
    for anc in plan.ancestors(nid):
        if plan.nodes[anc].f("status"):
            return plan.nodes[anc].status in FINISHED
    return False


def open_owned_files(plan: Plan) -> list[str]:
    """code:: anchors (own, or inherited from ancestors) of every open leaf: the files open
    tasks own. Finished work (done/dropped, own or inherited) is excluded — its files are
    settled in the repo, and a new card naming one must anchor it again to own it."""
    owned: set[str] = set()
    for nid, n in plan.nodes.items():
        if n.children or nid == plan.root or _is_finished(plan, nid):
            continue
        owned.update(a.rstrip("/") for a in _anchors(plan, nid))
    return sorted(owned)


def _covers(anchor: str, f: str) -> bool:
    """A file is covered by an anchor when it equals it or sits inside its directory."""
    return f == anchor or f.startswith(anchor + "/")


def _run_file_counts(plan: Plan, nid: str, f: str) -> bool:
    """Whether a file named on a `run:` line counts as a file a task works: only a test file,
    or a file that does not exist in the plan's repository (running a script is not changing
    it). When the repository cannot be read, every run file counts as it did before."""
    repo = effective_repo(plan, nid)
    if not repo or not _is_local_path(repo) or not os.path.isdir(repo):
        return True
    from .risk import is_test_path

    if is_test_path(f):
        return True
    return not os.path.isfile(os.path.join(repo, f))


def accept_foreign_files(plan: Plan, nid: str, owned: list[str] | None = None,
                         kinds: tuple[str, ...] = ("run", "test", "file")) -> list[str]:
    """The files a node's accept:: lines name that no open task owns (empty: nothing
    foreign). ``owned`` may be precomputed once per plan (see open_owned_files).

    A file named on a `run:` line counts only when it is a test file or does not exist in
    the plan's repository; a script a task merely runs is not changed by it. `test:` and
    `file:` lines keep counting as they are. When the repository cannot be read, every run
    file counts as before.
    """
    n = plan.nodes.get(nid)
    if n is None:
        return []
    if owned is None:
        owned = open_owned_files(plan)
    lines = n.fl("accept")
    refs = _accept_file_refs(lines, tuple(k for k in kinds if k != "run"))
    if "run" in kinds:
        refs.update(f for f in _accept_file_refs(lines, ("run",)) if _run_file_counts(plan, nid, f))
    return sorted(f for f in refs if not any(_covers(a, f) for a in owned))


# ---- refuse what a builder cannot finish (auto mode; see send_refusals) ----
SIZE_ORDER = ("XS", "S", "M", "L", "XL")
DEFAULT_MAX_SIZE = "M"
DEFAULT_MAX_FILES = 3
TOO_BIG = "Too big for one builder sitting: split it first"
_MACHINE_KINDS = ("run", "test", "file", "screen", "look")


def _limit(plan: Plan, node, key: str) -> str:
    """A limit from the node's own `key::` line, else the plan frontmatter `key:`, else ''."""
    return (node.f(key) or str(plan.meta.get(key) or "")).strip()


def max_files_limit(plan: Plan, node) -> int:
    """The most owned `code::` files one task may have: the node's `max_files::`, else the plan
    frontmatter `max_files:`, else DEFAULT_MAX_FILES. A value that is not a positive whole number
    falls back to the default."""
    raw = _limit(plan, node, "max_files")
    return int(raw) if raw.isdigit() and int(raw) > 0 else DEFAULT_MAX_FILES


def send_refusals(plan: Plan, nid: str) -> list[dict]:
    """Why a builder cannot finish this leaf in one sitting, as [{code, msg}] (empty: fine to send).

    Size above `max_size` (default M), more owned `code::` files than `max_files` (default 3), or no accept line
    a machine can check (`run:`, `test:`, `file:`, `screen:`, `look:`; `you:` and prose only count for the owner).
    Limits come from the node's `max_size::`/`max_files::` or the plan frontmatter; a value that does not parse
    falls back to the default. Decisions, gates, milestones and research are not builder work: never refused."""
    n = plan.nodes.get(nid)
    if n is None or n.kind in NON_BUILDABLE:
        return []
    out: list[dict] = []
    cap = _limit(plan, n, "max_size").upper()
    cap = cap if cap in SIZE_ORDER else DEFAULT_MAX_SIZE
    if n.size in SIZE_ORDER and SIZE_ORDER.index(n.size) > SIZE_ORDER.index(cap):
        out.append({"code": "too-big", "msg": f"{TOO_BIG} (size {n.size}; the limit is {cap})"})
    max_files = max_files_limit(plan, n)
    owned = len(n.fl("code"))
    if owned > max_files:
        out.append({"code": "too-many-files", "msg": f"{TOO_BIG} (owns {owned} files; the limit is {max_files})"})
    if not any(c.kind in _MACHINE_KINDS for c in parse_accept(n.fl("accept"))):
        out.append({"code": "no-machine-check", "msg": "No accept line a machine can check: add a run:, test:, file:, "
                    "screen: or look: line (you: and plain prose lines are only notes for a person)"})
    return out


def send_problems(plan: Plan, nid: str) -> list[str]:
    return [r["msg"] for r in send_refusals(plan, nid)]


def owner_held(owner: str | None) -> str | None:
    """"you" or "me" when the node's owner:: is the owner (a person, a device, a live account): no worker
    builds it and it takes no worker slot. None for no owner or an agent/other name."""
    o = (owner or "").strip()
    if not OWNER_SELF_RE.match(o):
        return None
    return "me" if o.lower() == "me" else "you"


# ---- names on a task that mean nothing here -------------------------------------
# A task's `who::` names who does it (model.WHOS); its `owner::` is the owner (you/me/owner), a
# Hermes profile or a role this install knows. Any other name parses fine and changes nothing:
# `who:: bo` falls back to inference (usually the builder), `owner:: bo` does not hold the task
# from the builder. Warn once per field and name, with a count when several open tasks carry it.
# A warning, not a refusal: existing plans carry agent names.
def _known_owner_names() -> set[str]:
    """Lower-cased names `owner::` may carry besides you/me/owner: Hermes profiles and build roles here."""
    names: set[str] = set()
    try:
        from . import registry
        names.update(str(n).strip().lower() for n in registry.profile_names() if str(n).strip())
    except Exception:  # noqa: BLE001 - an unreadable Hermes home leaves only the roles
        pass
    try:
        from . import settings
        names.update(str(getattr(r, "name", "")).strip().lower() for r in settings.all_roles())
    except Exception:  # noqa: BLE001 - a broken settings store must not take the plan check down
        pass
    return names - {""}


def _unknown_name_checks(plan: Plan, open_leaves: list[str]) -> list[dict]:
    """unknown-name (warn): one warning per (field, name) for an open task whose `who::` is not a who
    word, or whose `owner::` is neither the owner nor a Hermes profile or role this install knows."""
    candidates: list[tuple[str, str, str]] = []   # (field, name as written, node id)
    for l in open_leaves:
        n = plan.nodes[l]
        w = n.f("who").strip()
        if w and w.lower() not in WHOS:
            candidates.append(("who", w, l))
        o = n.f("owner").strip()
        if o and not OWNER_SELF_RE.match(o):
            candidates.append(("owner", o, l))
    if not candidates:
        return []
    known = _known_owner_names()
    groups: dict[tuple[str, str], list[str]] = {}
    shown: dict[tuple[str, str], str] = {}
    for field, raw, node in candidates:
        key = (field, raw.lower())
        if field == "owner" and key[1] in known:
            continue
        if key not in groups:
            groups[key] = []
            shown[key] = raw
        groups[key].append(node)
    out: list[dict] = []
    for key, node_ids in groups.items():
        field, _low = key
        name, count = shown[key], len(node_ids)
        if count > 1:
            if field == "who":
                msg = (f"On {count} tasks, `who:: {name}` isn't one of you, agent, researcher or builder: "
                       f"plangraph ignores it and infers who does them. Use `who:: you` to hold them, or "
                       f"share the plan and let {name} take them.")
            else:
                msg = (f"On {count} tasks, `owner:: {name}` doesn't keep plangraph from sending them. "
                       f"Use `who:: you` to hold them, or share the plan and let {name} take them.")
        elif field == "who":
            msg = (f"`who:: {name}` isn't one of you, agent, researcher or builder: plangraph ignores it "
                   f"and infers who does this. Use `who:: you` to hold it, or share the plan and let "
                   f"{name} take it.")
        else:
            msg = (f"`owner:: {name}` doesn't keep plangraph from sending this. Use `who:: you` to hold "
                   f"it, or share the plan and let {name} take it.")
        out.append({"code": "unknown-name", "severity": "warn", "node": node_ids[0], "msg": msg})
    return out


# accept:: lines a machine already runs (verify.py kinds) or an owner checks (you:).
TYPED_ACCEPT_RE = re.compile(r"^(run|test|file|screen|look|you):[ \t]+\S", re.IGNORECASE)
_SCREEN_RE_LINE = re.compile(r"^screen:[ \t]+\S", re.IGNORECASE)
_SCREEN_OR_YOU_RE = re.compile(r"^(screen|you):[ \t]+\S", re.IGNORECASE)
# Files whose output is only ever known by looking at the page.
UI_FILE_RE = re.compile(r"(?:\.(?:html|css|tsx|jsx|vue|svelte)$)"
                        r"|(?:^|/)src/main\.js$"
                        r"|(?:^|/)src/render[^/]*\.js$"
                        r"|(?:^|/)[^/]*\.canvas\.js$", re.IGNORECASE)


_ASSET_REF_RE = re.compile(r"""(?:href|src)\s*=\s*["']([^"'#?]+\.(?:css|m?js))["']""", re.IGNORECASE)
_ASSET_NAME_RE = re.compile(r"[\w./-]+\.(?:css|m?js)\b")


def _page_assets(plan: Plan, entry: str, owners_text: str) -> list[str]:
    """Repo-relative CSS/JS files the plan's preview page links: read from the page when it exists in the
    repo, else the file names the entry-owning tasks' specs mention. Remote URLs are skipped."""
    repo = os.path.expanduser(str(plan.meta.get("repo") or "").strip())
    refs: list[str] = []
    try:
        if repo and os.path.isfile(os.path.join(repo, entry)):
            with open(os.path.join(repo, entry), encoding="utf-8", errors="replace") as fh:
                refs = _ASSET_REF_RE.findall(fh.read())
        else:
            refs = _ASSET_NAME_RE.findall(owners_text)
    except OSError:
        return []
    out: list[str] = []
    base = os.path.dirname(entry)
    for r in refs:
        if re.match(r"^(?:[a-z]+:)?//", r, re.IGNORECASE):
            continue
        f = os.path.normpath(os.path.join(base, r.lstrip("/")) if not r.startswith("/") else r.lstrip("/"))
        if f not in out and not f.startswith(".."):
            out.append(f)
    return out


def _screen_asset_gaps(plan: Plan, open_leaves, deps) -> dict[str, list[tuple[str, list[str]]]]:
    """node -> [(css/js file the preview page links, [open tasks owning it])] for each open task with screen: lines that
    does not own the file or need (directly or through others) a task that does. A warning: that task is judged
    against a page whose styles or script may not exist yet."""
    from .checks import shared_entry_context
    entry, _ = shared_entry_context(plan)
    if not entry or not plan.meta.get("repo"):
        return {}
    open_set = [l for l in open_leaves if not _is_finished(plan, l)]
    anchors = {l: [a.rstrip("/") for a in _anchors(plan, l)] for l in open_set}
    entry_text = "\n".join(plan.nodes[l].desc for l in open_set if any(_covers(a, entry) for a in anchors[l]))
    assets = _page_assets(plan, entry, entry_text)
    if not assets:
        return {}
    out: dict[str, list[tuple[str, list[str]]]] = {}
    for l in open_set:
        n = plan.nodes[l]
        if not any(_SCREEN_RE_LINE.match(a.strip()) for a in n.fl("accept")):
            continue
        reach, todo = set(), list(deps.get(l, ()))
        while todo:
            x = todo.pop()
            if x not in reach:
                reach.add(x)
                todo.extend(deps.get(x, ()))
        for f in assets:
            owners = [o for o in open_set if any(_covers(a, f) for a in anchors[o])]
            if owners and l not in owners and not (set(owners) & reach):
                out.setdefault(l, []).append((f, owners))
    return out


_MARKUP_FILE_RE = re.compile(r"\.(?:html?|css|scss|md)$", re.IGNORECASE)


def _no_stretch_without_canvas(n) -> bool:
    """A task with a `screen: no-stretch` line whose code:: is only markup and styles (no script that could draw a canvas)."""
    if not any(re.match(r"^screen:[ \t]*no-stretch\b", a.strip(), re.IGNORECASE) for a in n.fl("accept")):
        return False
    code = [a.strip().rstrip("/") for a in n.fl("code") if a.strip()]
    return bool(code) and all(_MARKUP_FILE_RE.search(a) for a in code)


@dataclass
class Analysis:
    deps: dict[str, set[str]]                 # leaf -> leaves it waits on (effective)
    dependents: dict[str, set[str]]           # leaf -> leaves waiting on it
    edges: list[dict]                         # declared edges node->node (for drawing)
    finished: set[str]
    eff_status: dict[str, str]
    progress: dict[str, dict]                 # node -> {done,total,weight_done,weight_total}
    ready: list[str]
    blocked_by: dict[str, list[str]]          # leaf -> unfinished deps
    critical: list[str]
    critical_weight: float
    slack: dict[str, float]
    waves: list[dict]
    conflicts: list[dict]
    checks: list[dict]
    cycles: list[list[str]] = field(default_factory=list)


def _anchors(plan: Plan, nid: str) -> list[str]:
    """Code anchors for a leaf: its own plus inherited from ancestors when it has none."""
    n = plan.nodes[nid]
    a = n.fl("code")
    if a:
        return a
    for anc in plan.ancestors(nid):
        a = plan.nodes[anc].fl("code")
        if a:
            return a
    return []


def _overlap(a: list[str], b: list[str]) -> list[str]:
    hits = []
    for x in a:
        for y in b:
            xs, ys = x.rstrip("/"), y.rstrip("/")
            if xs == ys or ys.startswith(xs + "/") or xs.startswith(ys + "/"):
                hits.append(xs if len(xs) >= len(ys) else ys)
    return sorted(set(hits))


def generated_paths(plan: Plan, repo: str | None = None) -> list[str]:
    """Paths that never clash because they are regenerated, not edited: the plan's
    frontmatter `generated:` (comma- and/or space-separated) plus, when the plan points
    at a repo, that repo's `.plangraph/generated` file (one path per line; blank lines and
    `#` comments skipped). A listed path covers itself and everything under it. Missing
    file or unreadable repo yields only the frontmatter list — analysis must not fail."""
    out: set[str] = set()
    for tok in str(plan.meta.get("generated") or "").replace(",", " ").split():
        t = tok[2:] if tok.startswith("./") else tok
        if t.rstrip("/"):
            out.add(t.rstrip("/"))
    root = (repo or str(plan.meta.get("repo") or "")).strip()
    if root:
        f = os.path.join(root, ".plangraph", "generated")
        if os.path.isfile(f):
            try:
                with open(f, encoding="utf-8") as fh:
                    for line in fh:
                        t = line.strip()
                        if not t or t.startswith("#"):
                            continue
                        if t.startswith("./"):
                            t = t[2:]
                        if t.rstrip("/"):
                            out.add(t.rstrip("/"))
            except OSError:
                pass
    return sorted(out)


def _generated(f: str, gen: list[str]) -> bool:
    """True when a file/anchor is a generated path or sits inside one."""
    return any(f == g or f.startswith(g + "/") for g in gen)


def _co_change_result(co_change, fa: list[str], fb: list[str]) -> tuple[float, list]:
    """Call the co_change overlay safely: (score, files); any failure means no signal."""
    fa = [a for a in (fa or []) if a and a.rstrip("/")]
    fb = [a for a in (fb or []) if a and a.rstrip("/")]
    if not fa or not fb:
        return 0.0, []
    try:
        r = co_change(fa, fb)
    except Exception:  # the overlay is an external callable (a git scan): ANY failure means
                       # no co-change signal, and analysis must not break (pinned by
                       # test_co_change_clash::test_failed_overlay_is_a_missing_signal)
        return 0.0, []
    if isinstance(r, dict):
        try:
            s = float(r.get("score") or 0.0)
        except (TypeError, ValueError):
            s = 0.0
        files = [fg for fg in (r.get("files") or []) if fg][:8]
        return max(s, 0.0), files
    try:
        s = float(r)
    except (TypeError, ValueError):
        return 0.0, []
    return max(s, 0.0), []


def _unknown_meta_checks(meta: dict) -> list[dict]:
    """Frontmatter switches that carry a value nobody reads: `unknown-value` errors, so `check`
    can't say Clean while the engine silently misreads the plan's own switches. A
    frontmatter check sits above any node, so its node is null (the UI titles it 'Plan')."""
    from .policy import unknown_meta_values  # deferred: policy -> risk -> analysis (import cycle)
    kind = {"autonomy": "a mode", "flow": "a flow", "autosend": "a switch", "commit_on_accept": "a switch", "land": "a landing mode"}
    out: list[dict] = []
    for bad in unknown_meta_values(meta):
        allowed = ", ".join(bad["allowed"]) + (" (or omit the line)" if bad["field"] == "flow" else "")
        out.append({"code": "unknown-value", "severity": "error", "node": None,
                    "msg": f"frontmatter {bad['field']} '{bad['value']}' is not {kind[bad['field']]} "
                           f"(allowed: {allowed})"})
    return out


def _shared_landing_checks(plan: Plan) -> list[dict]:
    """A shared plan that merges finished work on one computer: `local-landing`. The plan would tell both people
    a task is done while only one of them has its code."""
    from . import shared  # deferred: shared reads the state folder, and only this check needs it
    meta = plan.meta or {}
    if (str(meta.get("land") or "").strip().lower() == "pr"
            or not str(meta.get("workspace") or "").strip().startswith("worktrees:")):
        return []
    try:
        if shared.entry(plan.path) is None:
            return []
    except Exception:  # noqa: BLE001 - a damaged record is reported where the plan is read and written
        return []
    return [{"code": "local-landing", "severity": "warn", "node": None,
             "msg": "finished work is merged on one computer only, so the other person sees a task done without "
                    "its code; set land: pr to send it through a pull request"}]


_SSH_RE = re.compile(r"^\s*ssh\s+(\S+)")
_SCP_REMOTE_RE = re.compile(r"^[^\s/]+@[\w.-]+:")


def _ssh_host(cmd: str) -> str | None:
    """The host when a command runs on a remote over ssh (`ssh <host> ...` or
    `ssh user@host ...`), else None (local).

    When the first argument is an ssh option (`ssh -o ... host`), the host cannot be
    identified from the line — fail safe to local (no false warning)."""
    m = _SSH_RE.match((cmd or "").strip())
    if not m or m.group(1).startswith("-"):
        return None
    return m.group(1).rsplit("@", 1)[-1]


def _is_local_path(p: str) -> bool:
    """A local filesystem path (not a `user@host:` scp remote or a `scheme://` URL)."""
    p = (p or "").strip()
    if not p or "://" in p:
        return False
    return not _SCP_REMOTE_RE.match(p)


NO_TEST_LINE_MSG = ("This plan has code tasks and no `test:` line, so verify cannot run a suite. A builder that adds a "
                    "test to an existing test file will be stopped as tampering (tamper_undeclared_edit). Add "
                    "`test: <your suite command>` to the plan's frontmatter, and list a test file the task extends "
                    "in that task's code::.")


def has_code_tasks(plan, open_leaves=None) -> bool:
    """True when the plan has a repo and at least one open task that names `code::` files."""
    if not str(plan.meta.get("repo") or "").strip():
        return False
    leaves = open_leaves if open_leaves is not None else [n.id for n in plan.walk() if not n.children]
    return any(plan.nodes[l].kind in ("task", "research") and plan.nodes[l].fl("code")
               and plan.nodes[l].status not in ("done", "dropped") for l in leaves)


def _test_line_checks(plan, open_leaves) -> list[dict]:
    """Warn once when a plan with code tasks has no `test:` frontmatter (docs/plan-format.md)."""
    if str(plan.meta.get("example") or "").strip().lower() == "true" or str(plan.meta.get("test") or "").strip():
        return []
    if not has_code_tasks(plan, open_leaves):
        return []
    return [{"code": "no-test-line", "severity": "warn", "node": None, "msg": NO_TEST_LINE_MSG}]


def _empty_plan_checks(plan: Plan) -> list[dict]:
    """Warn once when the plan has no tasks at all (only the root title).

    A file saved over by mistake looks exactly like this and `check` said
    Clean. A warning, not an error: an empty plan is not a broken one, but it
    must not be trusted as a finished plan."""
    if len(plan.nodes) > 1:
        return []
    return [{"code": "no-tasks", "severity": "warn", "node": None,
             "msg": "no tasks in this file"}]


def _repo_checks(plan: Plan, open_leaves: list[str]) -> list[dict]:
    """Truth checks for `repo:`: the path the plan names should be where the work happens.

    A plan's `repo:` named a a local checkout while every `run:` line did
    `ssh buildbox '...'`, so preview, anchors and landing pointed at the wrong machine and
    `check` said Clean. Two warnings, both plan-level (node None, like the frontmatter checks):

    - `repo-missing`: `repo:` is a local path that does not exist on this machine.
    - `repo-elsewhere`: at least 3 open tasks carry `run:` accept lines and every one of them
      runs on a remote host (`ssh [user@]<host> ...`) while `repo:` is a local path — the work is
      elsewhere. The message names the host and points at the remote-repo handling (see the
      `remote-map` research node). A plan mixing one ssh check with local ones is not flagged.
      A `repo_host:` naming the host the run: lines ssh into is the plan declaring the work
      happens there — that host gets no warning; run lines to any other host still do.
    """
    out: list[dict] = []
    repo = str(plan.meta.get("repo") or "").strip()
    local = bool(repo) and _is_local_path(repo)
    if local and not os.path.exists(repo):
        out.append({"code": "repo-missing", "severity": "warn", "node": None,
                    "msg": f"repo: {repo} is a local path that does not exist on this machine"})
    run_leaves: set[str] = set()
    hosts: set[str] = set()
    all_ssh = True
    for l in open_leaves:
        for c in parse_accept(plan.nodes[l].fl("accept")):
            if c.kind != "run":
                continue
            run_leaves.add(l)
            host = _ssh_host(c.cmd or "")
            if host:
                hosts.add(host)
            else:
                all_ssh = False
    from . import overlays as ov
    repo_host = ov.repo_host(plan.meta)
    if (local and all_ssh and hosts and len(run_leaves) >= 3
            and not (repo_host and hosts == {repo_host})):
        out.append({
            "code": "repo-elsewhere", "severity": "warn", "node": None,
            "msg": f"{len(run_leaves)} open tasks run on {', '.join(sorted(hosts))} over ssh, but "
                   f"repo: {repo} is a local path, so previews, file lists and landing point at the wrong "
                   f"machine. Handle the remote repo (see the remote-map research)."})
    return out


# A cached map that carries this many commits BEHIND the repo's HEAD no longer describes the
# code the cards will build against: clash and risk would judge an old tree.
STALE_MAP_COMMITS = 20


def _commits_behind(repo: str, rev: str) -> int | None:
    """How many commits HEAD carries that the map's recorded rev does not
    (`git rev-list --count rev..HEAD`). None where it cannot be judged: the rev is not in this
    checkout, the path is not a git repo, or git is gone. A rev AHEAD of HEAD counts as 0 —
    the map describes (at least) what is checked out."""
    try:
        r = subprocess.run(["git", "-C", repo, "rev-list", "--count", f"{rev}..HEAD"],
                           capture_output=True, text=True, timeout=15)
    except (OSError, subprocess.SubprocessError):
        return None
    if r.returncode != 0:
        return None
    try:
        return int(r.stdout.strip())
    except ValueError:
        return None


# A local checkout "has code" when its working tree holds at least one source-code file — the
# tree a refresh would map (what is on disk, not git HEAD). An empty dir or a docs-only dir has
# nothing for a map to describe, so it gets no warning (the gaps check says what is missing).
_SOURCE_CODE_EXT = frozenset({".py", ".pyi", ".js", ".mjs", ".cjs", ".ts", ".tsx", ".jsx",
                              ".go", ".rs", ".rb", ".java", ".c", ".h", ".cc", ".cpp",
                              ".hpp", ".cs", ".php", ".sh", ".pl", ".lua", ".kt", ".swift",
                              ".ex", ".exs", ".scala", ".vue", ".svelte", ".r"})
# VCS state, dependencies and build noise — not the repo's own code
_WALK_SKIP_DIRS = frozenset({".git", "node_modules", "__pycache__", ".venv",
                             "web_dist", ".tox", "dist", "build"})


def _repo_has_code(repo: str) -> bool:
    """True if the checkout's working tree holds at least one source-code file. Never raises."""
    try:
        for root, dirs, files in os.walk(repo):
            dirs[:] = [d for d in dirs if d not in _WALK_SKIP_DIRS]
            for f in files:
                if os.path.splitext(f)[1].lower() in _SOURCE_CODE_EXT:
                    return True
    except OSError:
        return False
    return False


def _code_map_checks(plan: Plan) -> list[dict]:
    """Code-map honesty for a plan with a repo: the map the clash and risk analysis runs on
    should exist, and should describe the code that is checked out. Two plan-level
    warnings (node None, like the repo checks):

    - `no-code-map`: `repo:` is a local path with code in it but nothing is in the Graphify
      cache — clash and risk run blind on the plan. ("Has code" = at least one source-code file
      in the working tree, `_repo_has_code`; an empty or docs-only checkout gets no warning.)
    - `stale-code-map`: the cached map's recorded rev is more than STALE_MAP_COMMITS commits
      behind the repo's HEAD — the map describes an old tree.

    `no-code-map` is always a warning. When graphify (which plangraph needs to build the map) cannot be
    found, the warning says plangraph's install is missing it and points at `plangraph hermes doctor`,
    since refreshing cannot help.

    A `repo_host:` plan is judged against the host's map: `no-code-map` when nothing is
    under the host's cache key, `stale-code-map` when the remote checkout's HEAD has moved
    past the map's recorded rev. A stale local copy of the same path never anchors the
    verdict, and a dead host reads as unknown, not missing.

    Read-only toward the repo (the overlays graph paths never write). A map that cannot be
    judged (no git history, no recorded rev) is left quiet: an honest warning names a number,
    it does not guess."""
    out: list[dict] = []
    repo = str(plan.meta.get("repo") or "").strip()
    if not repo or not _is_local_path(repo):
        return out
    from . import overlays as ov
    host = ov.repo_host(plan.meta)
    if host:
        # A repo_host: plan: `repo:` names the checkout on that host. The map sits under the
        # host's cache key and is judged against the REMOTE checkout — the local path, if a
        # copy exists at all, is the wrong tree for this verdict. The host may be dark: then the verdict is unknown and quiet.
        try:
            gr = ov.graph_rev(repo, host=host)
        except (OSError, ValueError):  # probe fails: analysis must not fail on a map probe
            return out
        if gr is None:
            out.append({"code": "no-code-map", "severity": "warn", "node": None,
                        "msg": f"repo: {repo} on {host} has no code map yet, so the plan cannot tell which tasks "
                               "clash or how risky they are. Refresh the map (sending work refreshes it "
                               "in the background)."})
            return out
        if not gr.get("known") or not gr.get("rev"):
            return out  # a map with no recorded rev: staleness cannot be judged
        if gr.get("stale") is True:
            out.append({"code": "stale-code-map", "severity": "warn", "node": None,
                        "msg": f"the code map (rev {str(gr['rev'])[:12]}) no longer matches the "
                               f"checkout's HEAD on {host}, so clash and risk checks use an old picture of the code. "
                               "Refresh the map."})
        return out
    repo = os.path.expanduser(repo)
    if not os.path.isdir(repo):
        return out  # repo-missing already says that
    try:
        gr = ov.graph_rev(repo)
    except (OSError, ValueError):  # probe fails (I/O or parse): the stale-map check is skipped,
                                   # analysis must not fail on a map probe
        return out
    if gr is None:
        # No map at all. Warn only when the checkout actually has code to map — an empty or
        # docs-only dir has nothing for the map to describe, so a warning there would be noise
        # (the gaps check already says what is missing; a warning names code, not folders).
        if _repo_has_code(repo):
            if ov.graphify_installed():
                out.append({"code": "no-code-map", "severity": "warn", "node": None,
                            "msg": f"repo: {repo} has code but no code map yet, so the plan cannot tell which tasks "
                                   "clash or how risky they are. Refresh the map (the web button, or sending "
                                   "work does it in the background)."})
            else:
                # a refresh cannot fix a missing tool: say what is wrong with the install and where the fix is
                out.append({"code": "no-code-map", "severity": "warn", "node": None,
                            "msg": f"repo: {repo} has code but no code map, because plangraph's install is missing "
                                   "graphify, which it needs for clash and risk checks. Run `plangraph hermes "
                                   "doctor` for the fix."})
        return out
    if not gr.get("known") or not gr.get("rev"):
        return out  # a map with no recorded rev: staleness cannot be judged from commits
    behind = _commits_behind(repo, gr["rev"])
    if behind is not None and behind > STALE_MAP_COMMITS:
        out.append({"code": "stale-code-map", "severity": "warn", "node": None,
                    "msg": f"the code map is {behind} commits behind repo HEAD (the limit is "
                           f"{STALE_MAP_COMMITS}), so clash and risk checks use an old picture of the code. Refresh the map."})
    return out


def _branch_exists(repo: str, base: str) -> bool | None:
    """True when `repo` has a local branch `base`, False when git ran and it does not,
    None when it cannot be judged (git gone, not a repo, timeout) — a missing workspace is
    only reported on a git answer, never a guess."""
    try:
        r = subprocess.run(["git", "-C", repo, "rev-parse", "--verify", "--quiet",
                            f"refs/heads/{base}"],
                           capture_output=True, text=True, timeout=15)
    except (OSError, subprocess.SubprocessError):
        return None
    return r.returncode == 0


def _screen_tool_checks(plan: Plan) -> list[dict]:
    """One warning when the plan has a `screen:` accept line and the browser tooling is missing here."""
    if not any(_SCREEN_RE_LINE.match(a.strip()) for n in plan.walk() for a in n.fl("accept")):
        return []
    from . import see
    why = see.unavailable()
    if why is None:
        return []
    return [{"code": "screen-tool-missing", "severity": "warn", "node": None,
             "msg": f"this plan has screen: checks, but they cannot run on this machine: {why}. Run `plangraph hermes "
                    "doctor` for the fix."}]


def _workspace_checks(plan: Plan) -> list[dict]:
    """Truth checks for `workspace:`: the workspace the plan names should be where the work
    happens. Example: `workspace: dir:/home/user/projects/demo-wt/w3` named a folder that did not exist
    and `check` said Clean. Two plan-level errors (node None, like the repo checks):

    - `workspace-missing` (dir): `workspace: dir:<path>` is a local path that does not exist on
      this machine — the builder would have no workspace to work in.
    - `workspace-missing` (worktrees): `workspace: worktrees:<base>` names a base branch that is
      not in `repo:` — the per-card worktrees would be created off a branch that is gone. A base
      that exists is not flagged (the brief's adversarial case); a `repo:` that is not a local
      path or does not exist cannot be judged here and stays quiet (`repo-missing` says the repo
      is gone; a remote repo is not a local branch set).
    """
    out: list[dict] = []
    ws = str(plan.meta.get("workspace") or "").strip()
    if not ws:
        return out
    if ws.startswith("dir:"):
        path = ws[len("dir:"):].strip()
        if path and not os.path.exists(os.path.expanduser(path)):
            out.append({"code": "workspace-missing", "severity": "error", "node": None,
                        "msg": f"workspace: dir:{path} does not exist on this machine, so the builder "
                               "has nowhere to work. Recreate the folder or fix workspace:."})
    elif ws.startswith("worktrees:"):
        base = ws[len("worktrees:"):].strip()
        if not base:
            return out
        repo = str(plan.meta.get("repo") or "").strip()
        if not repo or not _is_local_path(repo):
            return out  # no local repo to look the branch up in: not a workspace-missing question
        repo = os.path.expanduser(repo)
        if not os.path.isdir(repo):
            return out  # the repo path is gone: repo-missing already says that
        if _branch_exists(repo, base) is False:
            out.append({"code": "workspace-missing", "severity": "error", "node": None,
                        "msg": f"workspace: worktrees:{base} names branch '{base}', which does not "
                               f"exist in repo: {repo}, so each task's working copy would start from a "
                               "branch that is gone. Recreate the branch or fix workspace:."})
    return out


# ---- system-map checks (the plan's component map: plangraph/system.py) ----------------
# A plan whose vault holds a `System.md` beside it (or a `system:` frontmatter file)
# describes the system the plan plans: components (id + code:: globs), optional
# decisions:: links, and the repo whose code graph the map describes. From that map,
# analyse adds (the system-spike finding):
#
#   spans-components     warn  an open leaf whose code:: touches more than two components
#                          (the tests component never counts: its files follow the code
#                          under test, they are not a second area)
#   missing-anchor-open  warn  an open leaf naming a code:: file that exists neither in
#                          its repo nor in its new:: — today's missing-anchor rule only
#                          reports started work, so it hides these cases in a real plan
#   component-clash      info  two tasks the dispatch would land in the same round on files
#                          joined by call/import edges in the code graph: a ranked list
#                          (strongest first), hub-damped, shown only above a weight
#                          threshold — soft by construction, it informs, never reorders
#   decision-uncited     info  a task touching a component bound to a decision the task
#                          neither needs:: nor links to: work scheduled on an undecided
#                          question
#   unclaimed-code       info  an open task's file that no component in the map claims
#
# A plan without a map gets only missing-anchor-open (it needs the repo, not the map).
# Done tasks never trigger these; a new:: file is never reported missing. A map or code
# graph that cannot be read contributes nothing — the no-code-map / stale-code-map /
# graph-error checks above already say the map's state.

_TESTS_COMPONENTS = {"test", "tests", "testing"}
_CLASH_RELATIONS = ("imports", "calls")
_CLASH_THRESHOLD = 5


def _load_system_map(plan: Plan):
    """The plan's system map (plangraph.system.load) or None: no map beside the plan, or a
    map that cannot be parsed or read. Never raises — the map is advisory context, like the
    code graph: a broken sibling file must not take the plan's analysis down."""
    try:
        from . import system
        return system.load(plan)
    except Exception:
        return None


def _norm_path(p: str) -> str:
    """The repo-relative form of an anchor: a leading `./` stripped, no trailing slash —
    gaps._norm's form (a hidden file keeps its dot)."""
    p = (p or "").strip()
    while p.startswith("./"):
        p = p[2:]
    return p.rstrip("/")


def _new_entries(n) -> set[str]:
    """A node's new:: entries, normalized: files the task is going to create, so they are
    never reported missing (same normalization the live missing-anchor rule applies)."""
    out: set[str] = set()
    for val in n.fl("new"):
        v = (val or "").strip()
        if v.startswith("[") and v.endswith("]"):
            v = v[1:-1]
        for tok in v.split(","):
            tok = tok.strip().strip('"\'')
            if tok:
                out.add(_norm_path(tok))
    return out


# The statuses missing-anchor-open fires on: open work that will be built (todo/next/active).
# An idea task may name files that are only meant to exist — flagging them would turn every
# fresh plan into noise. review/blocked/waiting work is not open work either.
_OPEN_STATUSES = ("todo", "next", "active")


def _open_status(plan: Plan, nid: str) -> str | None:
    """The status an open leaf reads under: its own explicit status, else the nearest
    ancestor's explicit one. None when nobody says anything: the raw default is idea,
    which never fires missing-anchor-open."""
    n = plan.nodes[nid]
    if n.f("status"):
        return n.status
    for anc in plan.ancestors(nid):
        if plan.nodes[anc].f("status"):
            return plan.nodes[anc].status
    return None


def _glob_files(repo: str, ref: str | None) -> list[str] | None:
    """The repo's file list (repo-relative) at `ref` — git ls-tree of the ref's tree — else
    its working tree. None only when the working tree cannot be read at all."""
    if ref:
        try:
            r = subprocess.run(["git", "-C", repo, "ls-tree", "-r", "--name-only", ref],
                               capture_output=True, text=True, timeout=8)
            if r.returncode == 0:
                return r.stdout.splitlines()
        except (subprocess.SubprocessError, OSError):
            pass
    files: list[str] = []
    for root, _dirs, names in os.walk(repo):
        for n in names:
            files.append(os.path.relpath(os.path.join(root, n), repo))
    return files


def _missing_anchor_open(plan: Plan, open_leaves: list[str]) -> list[dict]:
    """missing-anchor-open (warn): an OPEN task — status todo, next or active, own or
    inherited (an idea task, whatever it names, never fires) — naming a code:: file that
    exists neither in its repo nor in its new::. The live missing-anchor rule only reports
    started work, so an open task pointing at a typo'd or renamed file says nothing until
    someone starts it. A glob anchor (plangraph/*.py) is matched against the repo's file
    list instead of the literal path. Works for any plan with a local repo, map or not; a
    remote repo is out of reach (no checkout to check)."""
    from . import overlays as ov

    out: list[dict] = []
    for l in open_leaves:
        if _open_status(plan, l) not in _OPEN_STATUSES:
            continue
        own = [a.strip() for a in plan.nodes[l].fl("code") if a.strip()]
        if not own:
            continue
        repo = effective_repo(plan, l)
        if not repo or not _is_local_path(repo):
            continue
        repo = os.path.expanduser(repo)
        if not os.path.isdir(repo):
            continue
        news = _new_entries(plan.nodes[l])
        base = ov.plan_base_ref(plan.meta)
        files: list[str] | None = None
        missing: list[str] = []
        for a in own:
            if _norm_path(a) in news:
                continue
            if any(c in a for c in "*?["):
                # a glob anchor: it exists when at least one repo file matches it
                if files is None:
                    files = _glob_files(repo, base)
                if files is not None and any(fnmatch.fnmatch(f, _norm_path(a)) for f in files):
                    continue
                missing.append(a)
            elif not ov.anchor_exists_at(repo, a, base):
                missing.append(a)
        if missing:
            out.append({
                "code": "missing-anchor-open", "severity": "warn", "node": l,
                "msg": f"names {', '.join(missing)}, which is neither in {repo} nor listed under new::. "
                       "Point the task at files that exist, or list them under new::."})
    return out


def _touched_components(smap, anchors: list[str]) -> set[str]:
    """The components a task's code anchors fall in (an exact file, a dir it sits in, a glob)."""
    out: set[str] = set()
    for a in anchors:
        a = _norm_path(a)
        if a:
            out.update(smap.component_of(a))
    return out


def _spans_components(plan: Plan, smap, open_leaves: list[str], anchors: dict) -> list[dict]:
    """spans-components (warn): an open leaf whose code:: touches more than two components.
    One builder sitting spans at most one area; the tests component never counts."""
    out: list[dict] = []
    for l in open_leaves:
        comps = {c for c in _touched_components(smap, anchors[l])
                 if c.lower() not in _TESTS_COMPONENTS}
        if len(comps) > 2:
            out.append({
                "code": "spans-components", "severity": "warn", "node": l,
                "msg": f"touches {len(comps)} components ({', '.join(sorted(comps))}): "
                       "one builder handles at most two in one go. Split the task or narrow its code::."})
    return out


def _unclaimed_code(plan: Plan, smap, open_leaves: list[str], anchors: dict) -> list[dict]:
    """unclaimed-code (info): an open task's file that no component in the map claims — the
    map does not say who owns the area the task edits."""
    out: list[dict] = []
    for l in open_leaves:
        unclaimed = sorted({_norm_path(a) for a in anchors[l]
                            if _norm_path(a) and not smap.component_of(_norm_path(a))})
        if unclaimed:
            out.append({
                "code": "unclaimed-code", "severity": "info", "node": l,
                "msg": f"works on {', '.join(unclaimed)}, which no component in the map "
                       "claims: add it to a component's code::"})
    return out


def _decision_uncited(plan: Plan, smap, open_leaves: list[str], anchors: dict) -> list[dict]:
    """decision-uncited (info): a task touching a component the map binds to a decision,
    when the task neither needs:: that decision (itself or via an ancestor section) nor
    links to it in its own words — the plan schedules work on top of an undecided
    question. Done tasks never fire this (open_leaves)."""
    nodes = plan.nodes
    # component id -> decision plan nodes the map binds to it (unresolvable or non-decision
    # links are skipped: there is nothing to cite)
    bound: dict[str, set[str]] = {}
    for c in smap.components:
        ds = set()
        for tok in c.decisions:
            tgt = resolve_need(plan, tok)
            if tgt is not None and nodes[tgt].kind == "decision":
                ds.add(tgt)
        if ds:
            bound[c.id] = ds
    if not bound:
        return []
    out: list[dict] = []
    for l in open_leaves:
        n = nodes[l]
        if n.kind in NON_BUILDABLE:
            continue
        comps = _touched_components(smap, anchors[l]) & set(bound)
        if not comps:
            continue
        # what the task (or any ancestor section of it) already needs, by plan node id
        needed: set[str] = set()
        for h in [l, *plan.ancestors(l)]:
            for tok in nodes[h].fl("needs"):
                t = resolve_need(plan, tok)
                if t is not None:
                    needed.add(t)
        uncited = []
        for cid in sorted(comps):
            for d in sorted(bound[cid]):
                dn = nodes[d]
                if d in needed:
                    continue
                text = n.title + "\n" + n.desc
                if dn.id in text or (dn.title and dn.title in text):
                    continue  # the task links the decision somewhere in its own words
                uncited.append(f"'{dn.title}' (bound to {cid})")
        if uncited:
            out.append({
                "code": "decision-uncited", "severity": "info", "node": l,
                "msg": f"touches {', '.join(sorted(comps))}, bound to {', '.join(dict.fromkeys(uncited))}. "
                       "Add needs:: for the decision, or link it, before scheduling this work."})
    return out


def _clash_graph(smap):
    """The map's repo code graph under the same freshness rule as system.edges: the cached
    graph, fresh. A missing, stale, unreadable or non-dict graph is None, never an
    exception (the graph-error / stale-code-map checks say the state)."""
    from . import overlays as ov
    from . import system

    if not smap.repo:
        return None
    if system._cache_reason(smap.repo):
        return None
    p = ov.graph_path(smap.repo)
    if not p:
        return None
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _clash_threshold(plan: Plan) -> int:
    """The component-clash weight bar: the plan's clash_threshold: frontmatter, default 5
    (shown only ABOVE the bar: a score equal to it stays quiet)."""
    v = str(plan.meta.get("clash_threshold", "")).strip()
    if v:
        try:
            return max(1, int(v))
        except ValueError:
            return _CLASH_THRESHOLD
    return _CLASH_THRESHOLD


def _component_clash(plan: Plan, smap, open_leaves: list[str], anchors: dict,
                     waves: list[dict], nodes: dict) -> list[dict]:
    """component-clash (info, ranked): two tasks the dispatch would land in the same wave
    on different files joined by call/import edges in the code graph. A pair's weight sums
    the edges over all its file pairs; edges into hub components (called by more than half
    the map's other components) are ignored — everyone touches a hub, so a hub edge says
    nothing about the pair. Shown only above the weight threshold, strongest first, each
    entry carrying its strongest file pair as the example. Soft: it never reorders waves."""
    data = _clash_graph(smap)
    if not data:
        return []
    gnodes = data.get("nodes") or []
    gedges = data.get("edges") or []
    files: set[str] = set()
    for nd in gnodes:
        if isinstance(nd, dict):
            sf = nd.get("source_file")
            if isinstance(sf, str):
                files.add(sf)
    if not files:
        return []
    comp_cache: dict[str, set[str]] = {}

    def comps_of(f: str) -> set[str]:
        if f not in comp_cache:
            comp_cache[f] = set(smap.component_of(f))
        return comp_cache[f]

    # directed file edge weights: (from_file, to_file) -> count, imports/calls only
    by_id: dict[str, str] = {}
    for nd in gnodes:
        if isinstance(nd, dict) and isinstance(nd.get("id"), str):
            sf = nd.get("source_file")
            if isinstance(sf, str):
                by_id[nd["id"]] = sf
    dir_w: dict[tuple[str, str], int] = defaultdict(int)
    for e in gedges:
        if not isinstance(e, dict) or e.get("relation") not in _CLASH_RELATIONS:
            continue
        src, tgt = e.get("source"), e.get("target")
        if not isinstance(src, str) or not isinstance(tgt, str):
            continue
        sf = by_id.get(src)
        tf = by_id.get(tgt)
        if not sf or not tf or sf == tf:
            continue
        dir_w[(sf, tf)] += 1
    if not dir_w:
        return []

    # hubs: called by more than half the map's OTHER components
    calls_in: dict[str, set[str]] = defaultdict(set)
    for (sf, tf) in dir_w:
        for c1 in comps_of(sf):
            for c2 in comps_of(tf):
                if c1 != c2:
                    calls_in[c2].add(c1)
    n_comps = len(smap.components)
    hubs = {c for c in calls_in if len(calls_in[c]) > (n_comps - 1) / 2}

    # the files each open leaf's anchors cover, among the graph's files
    leaf_files: dict[str, set[str]] = {}
    for l in open_leaves:
        fs: set[str] = set()
        for a in anchors.get(l, ()):
            a = _norm_path(a)
            if not a:
                continue
            globby = any(ch in a for ch in "*?[")
            for f in files:
                # an anchor covers a graph file: the file itself, a directory the file
                # sits in, or a glob the file matches
                if f == a or f.startswith(a + "/") or (globby and fnmatch.fnmatch(f, a)):
                    fs.add(f)
        leaf_files[l] = fs

    thr = _clash_threshold(plan)
    entries: list[tuple[int, str, str, tuple[str, str, int]]] = []
    for wave in waves:
        chosen = [l for l in wave["nodes"] if l in leaf_files and nodes[l].kind not in NON_BUILDABLE]
        for i in range(len(chosen)):
            for j in range(i + 1, len(chosen)):
                a, b = chosen[i], chosen[j]
                score = 0
                example: tuple[str, str, int] | None = None
                for f1 in leaf_files[a]:
                    for f2 in leaf_files[b]:
                        if f1 == f2:
                            continue
                        w12 = dir_w.get((f1, f2), 0)
                        if w12 and any(c in hubs for c in comps_of(f2)):
                            w12 = 0  # edge into a hub: everyone calls it, says nothing
                        w21 = dir_w.get((f2, f1), 0)
                        if w21 and any(c in hubs for c in comps_of(f1)):
                            w21 = 0
                        w = w12 + w21
                        if not w:
                            continue
                        score += w
                        if example is None or w > example[2]:
                            example = (f1, f2, w)
                if score > thr and example:
                    entries.append((score, a, b, example))
    entries.sort(key=lambda e: (-e[0], nodes[e[1]].order, nodes[e[2]].order))
    out: list[dict] = []
    for score, a, b, (f1, f2, w) in entries:
        out.append({
            "code": "component-clash", "severity": "info", "node": a,
            "msg": f"'{nodes[a].title}' and '{nodes[b].title}' land in the same round on "
                   f"coupled code: {f1} and {f2} ({w} call/import edges); {score} such edges "
                   f"across their files (threshold {thr})"})
    return out


def _system_map_checks(plan: Plan, open_leaves: list[str], waves: list[dict]) -> list[dict]:
    """The checks that read the plan's system map (rules in the block above). Always adds
    missing-anchor-open (it needs only the repo); with a map, the four map checks."""
    out = _missing_anchor_open(plan, open_leaves)
    smap = _load_system_map(plan)
    if smap is None:
        return out
    nodes = plan.nodes
    anchors = {l: _anchors(plan, l) for l in open_leaves}
    out.extend(_spans_components(plan, smap, open_leaves, anchors))
    out.extend(_unclaimed_code(plan, smap, open_leaves, anchors))
    out.extend(_decision_uncited(plan, smap, open_leaves, anchors))
    out.extend(_component_clash(plan, smap, open_leaves, anchors, waves, nodes))
    return out


def analyse(plan: Plan, code_neighbours=None, co_change=None, max_parallel: int = 4) -> Analysis:
    """code_neighbours: optional callable(list[anchor]) -> set[file] (1-hop code graph
    neighbourhood) used for soft conflicts.
    co_change: optional callable(list[anchor], list[anchor]) -> {"score": float, "files":
    [[f, g], ...]} (or a bare float): weighted git co-change between the two leaves' code
    anchors (overlays.co_change_callable), a third soft signal. A score >= CO_CHANGE_MIN
    adds a soft "co-change" conflict when the two leaves land in the same wave — ranking
    only, never a dispatch blocker; a failed overlay means no signal. A code map that fails to
    load (corrupt graph.json) is not reported as "no clashes": `analyse` records a `graph-error`
    info check with the exception text, and the leaves whose neighbourhood it could not read
    take no soft-clash credit from the graph."""
    nodes = plan.nodes
    checks: list[dict] = list(plan.warnings)
    leaves_of = {nid: plan.leaves(nid) for nid in nodes}
    is_leaf = {nid: not nodes[nid].children for nid in nodes}

    # ---- declared edges -------------------------------------------------------
    edges: list[dict] = []
    declared: dict[str, set[str]] = defaultdict(set)
    dangling: dict[str, list[str]] = defaultdict(list)  # holder -> tokens that name no task
    for n in nodes.values():
        for tok in n.fl("needs"):
            tgt = resolve_need(plan, tok)
            if tgt is None:
                checks.append({"code": "dangling-need", "severity": "error", "node": n.id,
                               "msg": f"needs:: {tok} matches no task"})
                # No edge to keep (there is no target), so remember the holder:
                # every leaf under it is held below, or it looks unblocked.
                dangling[n.id].append(tok)
                continue
            if tgt == n.id or tgt in plan.ancestors(n.id) or n.id in plan.ancestors(tgt):
                checks.append({"code": "self-need", "severity": "error", "node": n.id,
                               "msg": f"needs:: {tok} points at itself or its own branch"})
                # Keep the edge: dropping it made the leaf look unblocked. Kept,
                # it becomes a self-loop in the leaf graph below and holds it.
            declared[n.id].add(tgt)
            edges.append({"source": tgt, "target": n.id})

    # ---- finished / effective status -----------------------------------------
    finished: set[str] = set()
    for nid in nodes:
        # own explicit status wins; otherwise inherit done/dropped from the nearest ancestor that says so
        if nodes[nid].f("status"):
            if nodes[nid].status in FINISHED and (not nodes[nid].children):
                finished.add(nid)
            continue
        for anc in plan.ancestors(nid):
            if nodes[anc].f("status"):
                if nodes[anc].status in FINISHED:
                    finished.add(nid)
                break
    for nid in nodes:  # parent with all leaves finished is finished
        if not is_leaf[nid] and all(l in finished for l in leaves_of[nid]):
            finished.add(nid)

    # ---- effective leaf deps --------------------------------------------------
    deps: dict[str, set[str]] = {}
    genuine_deps: dict[str, set[str]] = {}
    for leaf in (nid for nid in nodes if is_leaf[nid] and nid != plan.root):
        d: set[str] = set()
        g: set[str] = set()
        for holder in [leaf] + plan.ancestors(leaf):
            for tgt in declared.get(holder, ()):
                d.update(leaves_of[tgt])
                # A need pointing at itself or its own branch only looks like
                # a leaf-to-leaf edge after expansion over the branch. It is
                # already reported as a self-need, so it must not also make
                # a cycle out of its siblings. Only needs that are not
                # self-needs count as genuine leaf edges for cycle reports.
                if tgt != holder and tgt not in plan.ancestors(holder) \
                        and holder not in plan.ancestors(tgt):
                    g.update(leaves_of[tgt])
        # No discard of the leaf itself: a self-loop is the self-need held
        # above, and only that can put the leaf in its own deps.
        deps[leaf] = d
        genuine_deps[leaf] = g
    dependents: dict[str, set[str]] = defaultdict(set)
    for leaf, ds in deps.items():
        for x in ds:
            dependents[x].add(leaf)

    # ---- cycles (on leaf graph) ----------------------------------------------
    # Reported cycles come from genuine_deps alone: a need pointing at itself
    # or its own branch only looks like a leaf-to-leaf edge after expansion
    # over the branch, and that is already reported as a self-need. Searching
    # genuine and expanded edges in one DFS lost real cycles: closing a
    # suppressed self-need loop coloured its nodes, so a genuine cycle
    # through the same leaves was never explored. The expanded graph is
    # walked separately, only to hold every task on a loop.
    def find_cycles(graph: dict[str, set[str]]) -> list[list[str]]:
        found: list[list[str]] = []
        color: dict[str, int] = {}
        stack: list[str] = []

        def dfs(u: str) -> None:
            color[u] = 1
            stack.append(u)
            for v in sorted(graph.get(u, ())):
                if v == u:
                    continue
                if color.get(v, 0) == 0:
                    dfs(v)
                elif color.get(v) == 1 and len(found) < 5:
                    found.append(stack[stack.index(v):] + [v])
            stack.pop()
            color[u] = 2

        for u in graph:
            if color.get(u, 0) == 0:
                dfs(u)
        return found

    cycles = find_cycles(genuine_deps)

    self_loops: set[str] = set()
    suppressed: set[str] = set()
    color = {}
    stack = []

    def hold_dfs(u: str) -> None:
        color[u] = 1
        stack.append(u)
        for v in sorted(deps.get(u, ())):
            if color.get(v, 0) == 0:
                hold_dfs(v)
            elif color.get(v) == 1:
                if v == u:
                    self_loops.add(u)
                else:
                    suppressed.update(stack[stack.index(v):])
        stack.pop()
        color[u] = 2

    for u in deps:
        if color.get(u, 0) == 0:
            hold_dfs(u)
    in_cycle = {x for c in cycles for x in c} | self_loops | suppressed
    # A leaf under a holder whose need names no task waits on work that does
    # not exist: hold it like a cycle, or it reads as ready. Leaves that need
    # a held leaf already wait through blocked_by; this holds the held leaf.
    dangling_held = {leaf for leaf in deps
                     if any(h in dangling for h in [leaf] + plan.ancestors(leaf))}
    unstartable = in_cycle | dangling_held
    for c in cycles:
        checks.append({"code": "cycle", "severity": "error", "node": c[0],
                       "msg": "Dependency cycle: " + " -> ".join(nodes[x].title for x in c)})

    # ---- readiness ------------------------------------------------------------
    open_leaves = [l for l in deps if l not in finished]
    blocked_by = {l: sorted(d for d in deps[l] if d not in finished) for l in open_leaves}
    ready = sorted(
        (l for l in open_leaves if not blocked_by[l] and nodes[l].status not in ("blocked", "active", "review")
         and l not in unstartable),
        key=lambda x: nodes[x].order)

    # ---- critical path (longest remaining weighted chain) ---------------------
    w = {l: nodes[l].weight for l in open_leaves}
    longest_to_end: dict[str, float] = {}

    def lte(u: str, seen: frozenset = frozenset()) -> float:
        if u in longest_to_end:
            return longest_to_end[u]
        best = 0.0
        for v in dependents.get(u, ()):
            if v in w and v not in seen and v not in unstartable:
                best = max(best, lte(v, seen | {u}))
        longest_to_end[u] = w.get(u, 0) + best
        return longest_to_end[u]

    longest_from_start: dict[str, float] = {}

    def lfs(u: str, seen: frozenset = frozenset()) -> float:
        if u in longest_from_start:
            return longest_from_start[u]
        best = 0.0
        for v in deps.get(u, ()):
            if v in w and v not in seen and v not in unstartable:
                best = max(best, lfs(v, seen | {u}))
        longest_from_start[u] = w.get(u, 0) + best
        return longest_from_start[u]

    for l in open_leaves:
        if l not in unstartable:
            lte(l)
            lfs(l)
    critical: list[str] = []
    crit_w = 0.0
    if longest_to_end:
        start = max((l for l in longest_to_end if not [d for d in deps[l] if d in w]),
                    key=lambda x: (longest_to_end[x], -nodes[x].order), default=None)
        if start:
            crit_w = longest_to_end[start]
            cur = start
            while cur:
                critical.append(cur)
                nxt = [v for v in dependents.get(cur, ()) if v in longest_to_end]
                cur = max(nxt, key=lambda v: (longest_to_end[v], -nodes[v].order), default=None) if nxt else None
    slack = {l: round(crit_w - (longest_from_start.get(l, 0) + longest_to_end.get(l, 0) - w.get(l, 0)), 2)
             for l in longest_to_end}

    # ---- conflicts ------------------------------------------------------------
    anchors = {l: _anchors(plan, l) for l in open_leaves}
    gen = generated_paths(plan)  # build artifacts (plan or repo list): overlap on these never clashes
    neigh = {}
    graph_error = None
    if code_neighbours:
        for l, a in anchors.items():
            if a:
                try:
                    neigh[l] = code_neighbours(a)
                except (OSError, ValueError) as e:
                    # A corrupt or unreadable code map: say so instead of reading as "no clashes"
                    # (a truncated graph.json is a JSONDecodeError, a ValueError; a missing one an OSError)
                    neigh[l] = set()
                    graph_error = graph_error or f"{type(e).__name__}: {e}"
    conflicts: list[dict] = []
    hard: dict[str, set[str]] = defaultdict(set)
    ol = sorted(open_leaves, key=lambda x: nodes[x].order)
    # everything a leaf waits on, directly or through other tasks: two tasks ordered through a chain
    # can't overlap in time either, so they never clash
    upstream: dict[str, set[str]] = {}

    def _up(leaf: str) -> set[str]:
        if leaf in upstream:
            return upstream[leaf]
        upstream[leaf] = set()          # guards a cycle (reported elsewhere) from recursing forever
        out: set[str] = set()
        for d in deps.get(leaf, ()):
            out.add(d)
            out |= _up(d)
        upstream[leaf] = out
        return out
    for i, a in enumerate(ol):
        for b in ol[i + 1:]:
            if b in _up(a) or a in _up(b):
                continue  # already ordered, cannot overlap in time
            same = [f for f in _overlap(anchors[a], anchors[b]) if not _generated(f, gen)]
            if same:
                hard[a].add(b)
                hard[b].add(a)
                conflicts.append({"a": a, "b": b, "kind": "hard", "files": same})
                continue
            if neigh:
                na, nb = neigh.get(a, set()), neigh.get(b, set())
                soft = sorted(f for f in ((set(_flat(anchors[a])) & nb) | (set(_flat(anchors[b])) & na))
                              if not _generated(f, gen))
                if soft:
                    conflicts.append({"a": a, "b": b, "kind": "soft", "files": soft[:8]})

    # ---- waves: list scheduling, priority = longest remaining chain -----------
    waves: list[dict] = []
    done_sim = set(finished)
    remaining = [l for l in ol if l not in unstartable and nodes[l].status != "blocked"]
    co_entries: list[tuple[float, str, str, list]] = []
    guard = 0
    human = {"decision", "gate", "milestone"}
    while remaining and guard < 200:
        guard += 1
        avail = [l for l in remaining if all(d in done_sim for d in deps[l])]
        if not avail:
            break
        avail.sort(key=lambda x: (-longest_to_end.get(x, 0), nodes[x].order))
        chosen: list[str] = []
        deferred: list[dict] = []
        for l in avail:
            clash = [c for c in chosen if c in hard[l]]
            workers = sum(1 for c in chosen if nodes[c].kind not in human and not owner_held(nodes[c].f("owner")))
            if clash:
                deferred.append({"node": l, "because": clash[0], "reason": "clash"})
            elif nodes[l].kind not in human and not owner_held(nodes[l].f("owner")) and workers >= max_parallel:
                deferred.append({"node": l, "because": None, "reason": "parallel limit"})
            else:
                chosen.append(l)
        if co_change:
            # the third soft signal: only leaves the simulation lands in the SAME wave
            # are compared — ordered pairs and different waves never get a co-change clash
            for i, a in enumerate(chosen):
                for b in chosen[i + 1:]:
                    s, cf = _co_change_result(co_change, _flat(anchors[a]), _flat(anchors[b]))
                    if s >= CO_CHANGE_MIN:
                        co_entries.append((s, a, b, cf))
        waves.append({"index": len(waves) + 1, "nodes": chosen, "deferred": deferred,
                      "weight": max((w.get(x, 0) for x in chosen), default=0)})
        done_sim.update(chosen)
        remaining = [l for l in remaining if l not in done_sim]

    # co-change clashes: ranked by score (strongest first), then plan order. Soft by
    # construction — they shape clash ranking, they never deferred or blocked a wave.
    for s, a, b, cf in sorted(co_entries, key=lambda e: (-e[0], nodes[e[1]].order, nodes[e[2]].order)):
        conflicts.append({"a": a, "b": b, "kind": "soft", "signal": "co-change",
                          "score": round(s, 2), "files": cf})

    # A ready leaf the FIRST wave holds because it hard-clashes with a chosen leaf reads
    # ready-held, not ready — it cannot start until the other leaf lands, unlike a cap-held
    # leaf, whose slot frees up as soon as any worker finishes. Only the first wave counts:
    # a clash in a later wave means earlier waves ran first, so the status by then is
    # already in motion. Human-kind leaves keep the plain `ready` read even when held:
    # needs.py shows the owner's "Your check" / "A choice only you can make" prompt only
    # for eff in (ready, review, blocked), so a ready-held gate or decision would silently
    # drop out of the owner's needs list.
    held = ({d["node"] for d in waves[0]["deferred"]
             if d.get("reason") == "clash" and nodes[d["node"]].kind not in human}
            if waves else set())

    # ---- rollups --------------------------------------------------------------
    progress: dict[str, dict] = {}
    for nid in nodes:
        ls = [l for l in leaves_of[nid] if l != plan.root]
        if not ls:
            ls = [nid]
        live = [l for l in ls if nodes[l].status != "dropped"]
        progress[nid] = {
            "done": sum(1 for l in live if l in finished),
            "total": len(live),
            "weight_done": sum(nodes[l].weight for l in live if l in finished),
            "weight_total": sum(nodes[l].weight for l in live),
        }
    eff_status: dict[str, str] = {}
    for nid in sorted(nodes, key=lambda x: (bool(nodes[x].children), -nodes[x].level)):
        n = nodes[nid]
        if nid in finished:
            eff_status[nid] = "dropped" if n.status == "dropped" else "done"
        elif is_leaf[nid]:
            if n.status in ("active", "review", "blocked"):
                eff_status[nid] = n.status
            elif nid in blocked_by and blocked_by[nid]:
                eff_status[nid] = "waiting"
            elif nid in dangling_held:
                eff_status[nid] = "waiting"
            elif nid in ready:
                eff_status[nid] = "ready-held" if nid in held else "ready"
            else:
                eff_status[nid] = n.status
        else:
            kids = [eff_status.get(l, nodes[l].status) for l in leaves_of[nid] if l != nid]
            if not kids:
                eff_status[nid] = n.status
            elif all(k in ("done", "dropped") for k in kids):
                eff_status[nid] = "done"
            elif any(k in ("active", "review") for k in kids) or any(k == "done" for k in kids):
                eff_status[nid] = "active"
            elif any(k in ("ready", "ready-held") for k in kids):
                # a held kid is still ready to start — it just waits for the other leaf to
                # land — so the parent rolls up to ready exactly as it did before ready-held
                # existed (before, the held kid itself read plain ready)
                eff_status[nid] = "ready"
            elif any(k == "blocked" for k in kids):
                eff_status[nid] = "blocked"
            elif any(k == "waiting" for k in kids):
                eff_status[nid] = "waiting"
            else:
                eff_status[nid] = n.status

    # ---- health checks --------------------------------------------------------
    legacy = legacy_manual(plan.meta)
    preview = bool(plan.meta.get("preview"))
    asset_owners_of = _screen_asset_gaps(plan, open_leaves, deps)
    # the plan's own switches, truth-checked: an unknown value is an error, not a silent misread
    checks.extend(_unknown_meta_checks(plan.meta))
    checks.extend(_shared_landing_checks(plan))
    # an empty plan (frontmatter and title, no tasks) is a warning, not Clean
    checks.extend(_empty_plan_checks(plan))
    # `repo:` truth: a path that does not exist, or run lines that all run on another host
    checks.extend(_repo_checks(plan, open_leaves))
    checks.extend(_test_line_checks(plan, open_leaves))
    # `workspace:` truth: a dir: that does not exist, or a worktrees:<base> branch that is not in repo:
    checks.extend(_workspace_checks(plan))
    # the map the clash and risk analysis runs on: a local repo with no map, or one that fell
    # too far behind HEAD
    checks.extend(_code_map_checks(plan))
    # `screen:` lines are judged in a real browser: say now, not after a check fails, when this machine has none
    checks.extend(_screen_tool_checks(plan))
    # the plan's system map (System.md beside it): spans, uncited decisions, unclaimed
    # code, same-wave clashes over coupled code — plus missing-anchor-open, which works
    # for any plan with a local repo, map or not
    checks.extend(_system_map_checks(plan, open_leaves, waves))
    # `who::`/`owner::` names that are not who words, the owner, a Hermes profile or a role here
    checks.extend(_unknown_name_checks(plan, open_leaves))
    if graph_error:
        # A broken code map says so: the graph is unavailable, so soft clashes were not computed
        checks.append({"code": "graph-error", "severity": "info", "node": None,
                       "msg": f"The code map could not be read ({graph_error}), so clashes between tasks were not checked."})
    # (repo, repo-relative token) -> isfile, shared by the leaves below: a `repo::` lane stats
    # its own files, so two lanes never answer for each other
    desc_files: dict[tuple[str, str], bool] = {}
    for l in open_leaves:
        n = nodes[l]
        if n.kind in ("task", "research") and not n.fl("accept"):
            checks.append({"code": "no-acceptance", "severity": "warn", "node": l,
                           "msg": "No accept:: line. A worker can't know when it's done."})
        # a line a machine would misread (prose after screen:, a unittest path, empty you:)
        # fails here, at plan-write time, instead of on a builder
        for p in validate_accept(n.fl("accept")):
            checks.append({"code": p["code"], "severity": "warn", "node": l, "msg": p["msg"]})
        # an accept line naming a repo file no open task owns: the builder would be stopped as a
        # scope violation for working it — flag it at plan-write time, not on a card. Repo-backed
        # plans only (like no-anchors above): without a repo: there is no builder workspace to
        # enforce ownership against, and accept lines may name files the node will create.
        if plan.meta.get("repo"):
            foreign = accept_foreign_files(plan, l, [a.rstrip("/") for xs in anchors.values() for a in xs])
            if foreign:
                shown = ", ".join(foreign[:3]) + (f" (+{len(foreign) - 3} more)" if len(foreign) > 3 else "")
                checks.append({
                    "code": "accept-foreign-file",
                    "severity": "error" if n.status in ("active", "review") else "warn",
                    "node": l,
                    "msg": f"accept names {shown}, which no open task owns (not in any code:: list): "
                           "the builder would be stopped as a scope violation. "
                           "Add it to code:: or fix the accept line."})
        if not legacy and n.kind not in ("decision", "gate", "milestone"):
            # ask the verifier what it would run: lifted legacy lines (`npm test` passes) count as commands
            notes = [c.source_line for c in parse_accept(n.fl("accept"))
                     if c.kind == "manual" and not _BARE_YOU_RE.match(c.source_line)]
            notes = list(dict.fromkeys(notes))
            if len(notes) == 1:
                checks.append({"code": "prose-accept", "severity": "warn", "node": l,
                               "msg": f"'{notes[0][:70]}' is only a note: no test or script can check it. "
                                      "Turn it into a run: or screen: line, or start it with you: if you will check it yourself."})
            elif notes:   # one finding per task, not one identical row per line
                shown = "; ".join(f"'{x[:40]}'" for x in notes[:3]) + (f" and {len(notes) - 3} more" if len(notes) > 3 else "")
                checks.append({"code": "prose-accept", "severity": "warn", "node": l,
                               "msg": f"{len(notes)} of its done-when lines are only notes: no test or script can check them ({shown}). "
                                      "Turn each into a run: or screen: line, or start it with you: if you will check it yourself."})
        if preview and n.kind not in NON_BUILDABLE:
            ui = [a for a in n.fl("code") if UI_FILE_RE.search(a.rstrip("/"))]
            if ui and not any(_SCREEN_OR_YOU_RE.match(a.strip()) for a in n.fl("accept")):
                checks.append({"code": "ui-unseen", "severity": "warn", "node": l,
                               "msg": f"owns UI file(s) ({', '.join(ui[:3])}) but has no screen: line: "
                                      "nobody ever looks at it"})
        if l in asset_owners_of:
            for f, owners in asset_owners_of[l]:
                checks.append({"code": "screen-needs-asset", "severity": "warn", "node": l,
                               "msg": f"Its screen: lines load the page, which links {f}, but {', '.join(owners)} owns it "
                                      "and this task does not need it: the file may not exist when the page is judged "
                                      f"(404). Add needs:: {owners[0]}."})
        if n.kind not in NON_BUILDABLE and _no_stretch_without_canvas(n):
            checks.append({"code": "no-stretch-no-canvas", "severity": "warn", "node": l,
                           "msg": "screen: no-stretch measures a canvas or image, and this task only owns page markup/styles "
                                  f"({', '.join(n.fl('code')[:3])}): there is nothing to stretch. Use no-bars, "
                                  "no-page-errors or element-visible <selector> instead."})
        if n.kind not in NON_BUILDABLE:
            max_files = max_files_limit(plan, n)
            if len(n.fl("code")) > max_files:
                checks.append({"code": "too-big", "severity": "warn", "node": l,
                               "msg": f"This task touches {len(n.fl('code'))} files. A builder handles {max_files} at most in one go: "
                                      "split it into smaller tasks."})
        # A description naming a repo file this task's code:: does not cover is usually a stale
        # task shape (the file left code:: and the prose did not) — but a description may name a
        # file only to read it, so this is a question, never a stop: warn, and dispatch sends the
        # task either way. Repo-backed plans only, like accept-foreign-file above.
        if plan.meta.get("repo") and n.kind not in NON_BUILDABLE:
            repo_here = effective_repo(plan, l)
            own = [a.rstrip("/") for a in _anchors(plan, l)]
            unowned = [f for f in _desc_file_refs(n.desc, repo_here, desc_files)
                       if not any(_covers(a, f) for a in own)]
            if unowned:
                shown = ", ".join(unowned[:3]) + (f" (+{len(unowned) - 3} more)" if len(unowned) > 3 else "")
                checks.append({"code": "desc-file-unowned", "severity": "warn", "node": l,
                               "msg": f"does this task change {shown}? it is not in code:: — "
                                      "add it to code:: or drop it from the description."})
        if n.kind in ("task", "research") and n.effective_who(bool(plan.meta.get("repo"))) in ("agent", "researcher") \
                and owner_acts_in_text(n):
            checks.append({"code": "who-text-mismatch", "severity": "warn", "node": l,
                           "msg": "The task text says you do this, but it is set for your agent: "
                                  "change who, or reword the task."})
        if plan.meta.get("repo") and n.kind == "task" and not _anchors(plan, l):
            checks.append({"code": "no-anchors", "severity": "info", "node": l,
                           "msg": "No code:: anchors, so clashes with parallel work can't be computed."})
        if n.size in ("L", "XL") and n.status not in ("active", "review"):
            checks.append({"code": "oversized", "severity": "warn", "node": l,
                           "msg": f"Size {n.size} task: too big for one builder. Split it into smaller tasks before sending it."})
        if n.kind == "decision" and not n.f("owner"):
            checks.append({"code": "decision-unowned", "severity": "warn", "node": l,
                           "msg": "Decision without owner:: nobody is on the hook to make it."})
        if n.kind == "decision" and not n.desc.strip():
            # The sheet can only show the option labels: nothing says what is being chosen.
            waits = sorted(_transitive(dependents, l), key=lambda x: nodes[x].order)
            tail = ""
            if waits:
                names = ", ".join(nodes[x].title for x in waits[:4])
                more = f" and {len(waits) - 4} more" if len(waits) > 4 else ""
                tail = f" {len(waits)} {'task waits' if len(waits) == 1 else 'tasks wait'} on the answer: {names}{more}."
            checks.append({"code": "decision-no-question",
                           "severity": "error" if owner_held(n.f("owner")) else "warn", "node": l,
                           "msg": "This decision has no question, only the answers to pick from. Write the question in its description." + tail})
        if n.kind == "decision" and len(_transitive(dependents, l)) >= 3:
            checks.append({"code": "decision-bottleneck", "severity": "info", "node": l,
                           "msg": f"Decision holds up {len(_transitive(dependents, l))} later tasks. Make it early."})
        if n.status in ("active", "review") and blocked_by.get(l):
            checks.append({"code": "started-before-deps", "severity": "warn", "node": l,
                           "msg": f"Marked {n.status} while waiting on {len(blocked_by[l])} unfinished "
                                  f"{'task' if len(blocked_by[l]) == 1 else 'tasks'}: "
                                  + ", ".join(nodes[d].title for d in blocked_by[l][:3])})
        if n.status in ("active", "review") and not n.f("card") and not n.f("branch") and n.kind == "task":
            checks.append({"code": "untracked-active", "severity": "info", "node": l,
                           "msg": "Active, but no worker ticket or branch is attached, so its real progress cannot be seen. Send it to a builder or add a branch."})
    for nid, n in nodes.items():
        if n.children and n.status in FINISHED:
            open_kids = [c for c in leaves_of[nid] if nodes[c].status not in FINISHED and c != nid]
            if open_kids and n.status == "done":
                checks.append({"code": "done-with-open-children", "severity": "warn", "node": nid,
                               "msg": f"Marked done, but {len(open_kids)} {'task inside it is' if len(open_kids) == 1 else 'tasks inside it are'} not finished."})
    if critical:
        heavy = [c for c in critical if nodes[c].size in ("L", "XL")]
        for c in heavy:
            checks.append({"code": "heavy-critical", "severity": "warn", "node": c,
                           "msg": "Large node on the critical path: splitting it shortens the whole plan."})
    for c in conflicts:
        if c["kind"] == "hard":
            sa, sb = nodes[c["a"]].status, nodes[c["b"]].status
            ba, bb = nodes[c["a"]].f("branch"), nodes[c["b"]].f("branch")
            if sa in ("active", "review") and sb in ("active", "review") and not (ba and ba == bb):
                checks.append({"code": "live-collision", "severity": "error", "node": c["a"],
                               "msg": f"Being built at the same time as '{nodes[c['b']].title}', and both change {', '.join(c['files'][:3])}. "
                                      "They can overwrite each other."})
    for nid, n in nodes.items():
        if n.kind == "research" and n.status != "dropped":
            feeds = any(dependents.get(l) for l in leaves_of[nid] if l != nid) or bool(dependents.get(nid))
            if nid in finished and not n.fl("finding"):
                checks.append({"code": "research-unused", "severity": "warn", "node": nid,
                               "msg": "done with no finding:: line: the spike produced nothing downstream can use"})
            elif not feeds:
                checks.append({"code": "research-unused", "severity": "warn", "node": nid,
                               "msg": "nothing needs its findings: link the tasks it feeds with needs::, or drop it"})
    if preview:
        order = _topo_order(plan, list(deps), deps)
        playable = lambda nid: (nodes[nid].kind == "milestone"
                                or any(_SCREEN_OR_YOU_RE.match(a.strip()) for a in nodes[nid].fl("accept")))
        buildable = [x for x in order if nodes[x].kind not in NON_BUILDABLE and x not in finished]
        if buildable and not any(playable(x) for x in buildable[:3]):
            first = next((i for i, x in enumerate(order) if playable(x)), None)
            checks.append({"code": "late-playable", "severity": "warn",
                           "node": order[first] if first is not None else buildable[min(2, len(buildable) - 1)],
                           "msg": f"nothing to try until task {first + 1 if first is not None else len(order) + 1}"})

    sev = {"error": 0, "warn": 1, "info": 2}
    for c in checks:
        c.setdefault("severity", "warn")
    checks.sort(key=lambda c: (sev.get(c["severity"], 3), nodes[c["node"]].order if c.get("node") in nodes else 0))
    return Analysis(deps=deps, dependents=dict(dependents), edges=edges, finished=finished,
                    eff_status=eff_status, progress=progress, ready=ready, blocked_by=blocked_by,
                    critical=critical, critical_weight=crit_w, slack=slack, waves=waves,
                    conflicts=conflicts, checks=checks, cycles=cycles)


def _flat(anchors: list[str]) -> list[str]:
    return [a.rstrip("/") for a in anchors]


def _topo_order(plan: Plan, leaves: list[str], deps: dict[str, set[str]]) -> list[str]:
    """Leaves in dependency order: Kahn's algorithm, ties broken by file order.
    Nodes caught in a cycle keep their file order at the end (the cycle check already fires)."""
    left = {l: set(deps.get(l, ())) for l in leaves}
    by_file = lambda x: plan.nodes[x].order
    out: list[str] = []
    while left:
        avail = sorted((l for l in left if not left[l]), key=by_file)
        if not avail:
            out.extend(sorted(left, key=by_file))
            break
        for l in avail:
            out.append(l)
            del left[l]
        for ds in left.values():
            ds.difference_update(avail)
    return out


def _transitive(dependents: dict[str, set[str]], start: str) -> set[str]:
    seen: set[str] = set()
    todo = list(dependents.get(start, ()))
    while todo:
        x = todo.pop()
        if x in seen:
            continue
        seen.add(x)
        todo.extend(dependents.get(x, ()))
    return seen


def downstream(an: Analysis, nid_leaves: list[str]) -> set[str]:
    out: set[str] = set()
    for l in nid_leaves:
        out |= _transitive(an.dependents, l)
    return out
