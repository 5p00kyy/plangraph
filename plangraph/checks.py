"""Accept-line validation: catch a bad ``accept::`` line at plan-write time, not on a builder.

``plangraph check`` surfaces these as warnings (see ``analysis.analyse``). The validator is
pure and importable, so dispatch preflight can refuse a node with a bad line without
re-parsing the plan.

Each problem names the offending line in plain words:

- a ``screen:`` line that names a check ``see`` doesn't know (prose written after ``screen:``
  was read as a check name, so the verifier reported ``unknown screen check``);
- a ``screen:`` line on a node whose page no open task owns (``shared-entry``, only when the
  validator is given the plan's context): the check looks at the plan's preview page, and if the
  page is in no open task's ``code::`` nothing may edit it, so the check can't pass;
- a ``run:`` line whose ``-m unittest`` target unittest can't import: a path without ``.py``
  (``tests/test_x``) or a dotted name with ``.py`` (``tests.test_x.py``);
- a ``you:`` line with no words after the prefix;
- a ``look:`` line whose glob is absolute or climbs out with ``..`` (``look-bad-glob``): a look
  check only scores screenshots inside the task's worktree;
- a ``look:`` line whose ``min N`` is not a whole number from 0 to 10, the rubric's scale, or that
  names no glob at all (``look-bad-min`` / ``look-bad-glob``);
- a ``look:`` line on a machine where no role can see (``look-no-vision``, the live roles read
  through role-settings): nothing would score the screenshots.

The known screen-check names are imported from ``see`` (``CHECKS``) rather than duplicated
here; ``see`` is imported lazily because ``see`` -> ``service`` -> ``analysis`` -> this module
would otherwise form an import cycle. ``verify`` is imported the same lazy way (it parses the
``look:`` line, so its rule for the pass mark is written once).
"""
from __future__ import annotations

import posixpath
import re
from pathlib import Path

from .model import Node, Plan, effective_repo, resolve_need

_ACCEPT_PREFIX_RE = re.compile(r"(?i)^accept::[ \t]*(.*)$")
_SCREEN_RE = re.compile(r"^screen:[ \t]*(.*)$", re.IGNORECASE)
_RUN_RE = re.compile(r"^run:[ \t]*(.*)$", re.IGNORECASE)
_LOOK_RE = re.compile(r"^look:[ \t]*(.*)$", re.IGNORECASE)
_YOU_RE = re.compile(r"^you:[ \t]*(.*)$", re.IGNORECASE)
_FINISHED = ("done", "dropped")


def _clean(line: str) -> str:
    """Trim and drop a tolerated leading ``accept::`` prefix."""
    line = (line or "").strip()
    m = _ACCEPT_PREFIX_RE.match(line)
    if m:
        line = m.group(1).strip()
    return line


def _screen_checks() -> tuple:
    """The known screen-check names, from ``see`` (never duplicated by hand)."""
    from .see import CHECKS  # lazy: avoids the see->service->analysis->checks cycle
    return CHECKS


def _parse_screen_name(target: str) -> str | None:
    """First token of a ``screen:`` target, i.e. the check name ``see`` will look up."""
    from .see import parse_check
    return parse_check(target)[0]


def _unittest_target(cmd: str) -> str | None:
    """The test target after ``unittest`` in a ``... -m unittest <target>`` command, else None.

    ``python -m unittest`` with no target (discovery) has no target to check.
    """
    toks = cmd.split()
    for i, t in enumerate(toks):
        if t.lower() == "unittest" and i > 0 and toks[i - 1] == "-m":
            return toks[i + 1] if i + 1 < len(toks) else None
    return None


def _bad_unittest_target(target: str) -> bool:
    """True when ``python -m unittest <target>`` can't import it. unittest accepts a dotted module
    (``tests.test_x``) and a real file path ending in ``.py`` (``tests/test_x.py``, which it converts);
    it fails on a path without ``.py`` (``tests/test_x``) and on a dotted name with ``.py``
    (``tests.test_x.py``)."""
    t = target.strip()
    if t.lower().endswith(".py"):
        stem = t[:-3].replace("\\", "/").rsplit("/", 1)[-1]
        return "." in stem
    return "/" in t


def _as_module(target: str) -> str:
    """A path like ``tests/test_x.py`` -> the dotted module ``tests.test_x``."""
    mod = target[:-3] if target.lower().endswith(".py") else target
    return mod.replace("/", ".")


def _screen_targets(accept_lines) -> list[str]:
    """The targets of a node's ``screen:`` lines, in order (no targets: no list)."""
    out = []
    for raw in accept_lines or []:
        m = _SCREEN_RE.match(_clean(raw))
        if m:
            out.append(m.group(1).strip())
    return out


def _covers(anchor: str, path: str) -> bool:
    """Does a code:: anchor own a file: ``web`` owns ``web/index.html``; a name owns itself."""
    a = str(anchor or "").strip().strip("/")
    e = str(path or "").strip().strip("/")
    return bool(a and e) and (a == e or e.startswith(a + "/"))


def _shared_entry_problem(accept_lines, entry: str, open_owned) -> dict | None:
    """The node's shared-entry problem, if any: it has screen: lines, the plan's preview page is
    known, and no open task's code:: covers that page."""
    if not entry or open_owned is None:
        return None
    targets = _screen_targets(accept_lines)
    if not targets or any(_covers(a, entry) for a in open_owned):
        return None
    src = next(raw.strip() for raw in (accept_lines or []) if _SCREEN_RE.match(_clean(raw)))
    return {"code": "shared-entry", "kind": "screen", "line": src,
            "msg": f"screen: '{targets[0]}' looks at {entry}, which no open task owns "
                   f"(it is in no open task's code::): the check can't pass until a task "
                   f"may edit that page"}


def _bad_look_glob(glob: str) -> str:
    """Why a ``look:`` glob is refused, in plain words (``""`` when it is fine).

    A look check scores screenshots the task itself wrote inside its worktree, so an absolute glob
    (``/tmp/x/*.png``, ``~/shots/*.png``) or one that climbs out with ``..`` would read files from
    outside it.
    """
    g = (glob or "").strip().replace("\\", "/")
    if not g:
        return "names no glob"
    if g.startswith(("/", "~")) or re.match(r"^[A-Za-z]:", g):
        return f"the glob '{glob}' is absolute"
    if ".." in g:
        return f"the glob '{glob}' contains '..'"
    return ""


def _look_vision() -> bool:
    """Whether any role can see: some role row has ``vision=True`` (the live roles, read through
    role-settings on every call).

    A look check is scored by a vision-capable model, so a ``look:`` line on a machine with no
    vision role could never pass. A settings file that cannot be read answers False: the warning
    is about what is there now, and a plan check must never crash on a broken file.
    """
    try:
        from . import settings
        return any(r.vision for r in settings.all_roles())
    except Exception:
        return False


def _look_problems(line: str, target: str, src: str) -> list[dict]:
    """The problems one ``look:`` line has, one problem each:

    - ``look-bad-min`` / ``look-bad-glob`` for a line verify.parse_look cannot use (a pass mark
      outside 0-10, or no glob at all);
    - ``look-bad-glob`` for a glob that is absolute or climbs out with ``..``;
    - ``look-no-vision`` when no role has ``vision=True``, so nothing could score the shots.
    """
    from .verify import LookError, parse_look      # lazy: see the module docstring
    out: list[dict] = []
    glob = target
    glob_reported = False
    try:
        glob = parse_look(line).glob
    except LookError as e:
        out.append({"code": e.code, "kind": "look", "line": src, "msg": f"look: {e}"})
        if e.code == "look-bad-glob":
            glob_reported = True                   # already said: there is no glob to judge
    if not glob_reported:
        why = _bad_look_glob(glob)
        if why:
            out.append({"code": "look-bad-glob", "kind": "look", "line": src,
                        "msg": f"look: {why}. A look check only scores screenshots inside the task's "
                               f"worktree: use a relative glob like shots/*.png."})
    if not _look_vision():
        out.append({"code": "look-no-vision", "kind": "look", "line": src,
                    "msg": "look: no role has vision=True, so nothing can score the screenshots. "
                           "Turn vision on for a role in Settings > Roles, or drop the look: line."})
    return out


def validate_accept(accept_lines: list[str], *, entry: str = "", open_owned=None) -> list[dict]:
    """One problem per bad accept line: ``{"code", "kind", "line", "msg"}``.

    ``code`` is the health-check code (``screen-unknown-check``, ``shared-entry``,
    ``unittest-path``, ``you-empty``, ``look-bad-glob``, ``look-bad-min``, ``look-no-vision``);
    ``line`` is the accept line as written (so the owner can find it); ``msg`` is the plain-words
    problem. Clean lines produce no problems.

    ``shared-entry`` needs the plan's context and fires only when it is given: ``entry`` is the
    plan's preview page in repo-relative form, ``open_owned`` the ``code::`` anchors of every open
    leaf (``shared_entry_context`` builds both). ``open_owned=[]`` — nobody owns anything — is the
    case the warning exists for; ``open_owned=None`` (no context, today's dispatch preflight call)
    skips the check and the line rules still apply.

    ``look-no-vision`` reads the live roles itself (``settings.all_roles``), so a plan check sees
    the roles the owner has right now without being handed any context.
    """
    problems: list[dict] = []
    for raw in accept_lines or []:
        line = _clean(raw)
        if not line:
            continue
        src = raw.strip()

        m = _SCREEN_RE.match(line)
        if m:
            target = m.group(1).strip()
            name = _parse_screen_name(target)
            if name not in _screen_checks():
                what = f"'{name}'" if name else "no check"
                problems.append({"code": "screen-unknown-check", "kind": "screen", "line": src,
                                 "msg": f"screen: '{target}' names {what}, which see doesn't know "
                                        f"(it knows: {', '.join(_screen_checks())})"})
            continue

        m = _LOOK_RE.match(line)
        if m:
            problems.extend(_look_problems(line, m.group(1).strip(), src))
            continue

        m = _RUN_RE.match(line)
        if m:
            target = _unittest_target(m.group(1).strip())
            if target and _bad_unittest_target(target):
                problems.append({"code": "unittest-path", "kind": "run", "line": src,
                                 "msg": f"run: -m unittest is given the path '{target}'; "
                                        f"unittest wants a dotted module ({_as_module(target)})"})
            continue

        m = _YOU_RE.match(line)
        if m:
            if not m.group(1).strip():
                problems.append({"code": "you-empty", "kind": "you", "line": src,
                                 "msg": "you: has no words after the prefix; the owner has "
                                        "nothing to check"})
            continue

    p = _shared_entry_problem(accept_lines, entry, open_owned)
    if p:
        problems.append(p)
    return problems


# ---------------------------------------------------------------- the plan's context

def _finished_set(plan: Plan) -> set:
    """Which nodes are finished (done/dropped). The same set analysis.analyse builds — kept in
    sync with it on purpose: 'no open task owns' counts open tasks only."""
    finished = set()
    for nid, n in plan.nodes.items():
        if n.f("status"):
            if n.status in _FINISHED and not n.children:
                finished.add(nid)
            continue
        for anc in plan.ancestors(nid):
            if plan.nodes[anc].f("status"):
                if plan.nodes[anc].status in _FINISHED:
                    finished.add(nid)
                break
    if plan.root and plan.root in plan.nodes:
        for nid in plan.nodes:
            p = plan.nodes[nid].parent
            if p and p not in finished and all(x in finished for x in plan.leaves(p)):
                finished.add(nid)
    return finished


def _anchors(plan: Plan, n: Node) -> list[str]:
    """The node's code:: anchors: its own ``code::`` or the nearest ancestor's — the rule a card
    is read with (analysis._anchors and verify._anchors do the same). ``code::`` is a list
    field (comma-split and repeatable), so read it with ``fl``: ``f`` keeps only the first
    anchor, and a page owned as a later anchor would read as unowned."""
    a = n.fl("code")
    if a:
        return a
    for anc in plan.ancestors(n.id):
        a = plan.nodes[anc].fl("code")
        if a:
            return a
    return []


def shared_entry_context(plan: Plan) -> tuple[str, list[str]]:
    """``(entry, open_owned)`` — what the plan check passes to ``validate_accept`` for the
    shared-entry warning.

    ``entry`` is the plan's preview page in repo-relative form (``preview_root`` applied:
    ``preview: index.html`` plus ``preview_root: web`` is ``web/index.html``); ``open_owned`` the
    code:: anchors (own or inherited) of every open leaf. ``entry`` is ``""`` when the plan has
    no ``preview:`` line, and the warning never fires then.

    The page is resolved the way ``see`` serves it: a ``.`` ``preview_root`` is the repo itself
    (``see.serve_base``), ``preview: .`` is the served folder's ``index.html``, and a folder
    entry (``preview: web``) is served as ``web/index.html`` (``see.preview_target``)."""
    entry = str(plan.meta.get("preview", "")).strip().strip("/")
    proot = str(plan.meta.get("preview_root", "")).strip().strip("/")
    if proot == ".":                       # see.serve_base: a "." root is the repo itself
        proot = ""
    if entry == ".":                       # preview: . serves the folder's index.html
        entry = "index.html"
    if entry and proot and entry != proot and not entry.startswith(proot + "/"):
        entry = proot + "/" + entry
    if entry:
        entry = posixpath.normpath(entry)
    if entry and "." not in entry.rsplit("/", 1)[-1]:
        entry += "/index.html"             # see.preview_target: a folder serves its index.html
    owned: list[str] = []
    finished = _finished_set(plan)
    plan_repo = str(plan.meta.get("repo") or "").strip()
    plan_repo_exp = str(Path(plan_repo).expanduser()) if plan_repo else ""
    for nid in plan.nodes:
        n = plan.nodes[nid]
        if n.children or nid == plan.root or nid in finished:
            continue
        if plan_repo_exp and effective_repo(plan, nid) != plan_repo_exp:
            continue    # its code:: lives in another repo; it cannot own this plan's preview page
        for a in _anchors(plan, n):
            if a not in owned:
                owned.append(a)
    return entry, owned


def shared_entry_problems(plan: Plan) -> list[dict]:
    """The plan's shared-entry problems: one per open node whose screen: lines look at a page no
    open task owns (each carries the ``node`` id). This is the plan check's warning in one call;
    ``analysis.analyse`` shows it when its owner wires ``shared_entry_context`` into the
    ``validate_accept`` calls it already makes (two lines there: build the context once, pass
    ``entry=`` and ``open_owned=``)."""
    entry, owned = shared_entry_context(plan)
    if not entry:
        return []
    finished = _finished_set(plan)
    out = []
    for nid in plan.nodes:
        n = plan.nodes[nid]
        if n.children or nid == plan.root or nid in finished:
            continue
        p = _shared_entry_problem(n.fl("accept"), entry, owned)
        if p:
            p = dict(p, node=nid)
            out.append(p)
    return out


# ---------------------------------------------------------------- the island check
# A top-level section (depth 2 under the plan root) with open work but no needs:: edge to
# the rest of the plan, in either direction, is an island: its cards dispatch with no
# dependency on — or from — anything else in the plan, so two lanes of one plan drift
# apart without a word. `island:: yes` on the section says "a deliberate separate concern"
# and exempts it. Plans with a single top-level section never warn: there is nothing
# outside to link to. A section with only done/dropped leaves has no open work, so it
# never warns — and a section whose only outside link is a done node's edge is still
# linked: the edge exists, so the sections are tied together.


def _subtree(plan: Plan, nid: str) -> set[str]:
    """Every node in `nid`'s branch (itself included), across sub-plan files."""
    out = {nid}
    todo = [nid]
    while todo:
        for c in plan.nodes[todo.pop()].children:
            if c not in out:
                out.add(c)
                todo.append(c)
    return out


def _needs_edges(plan: Plan) -> list[tuple[str, str]]:
    """Every declared needs:: edge that resolves (holder, target). A dangling need
    resolves to nothing and says nothing about linking (analysis already reports it as
    `dangling-need`); a self-need stays inside one branch and cannot cross a section."""
    edges: list[tuple[str, str]] = []
    for n in plan.nodes.values():
        for tok in n.fl("needs"):
            tgt = resolve_need(plan, tok)
            if tgt is not None:
                edges.append((n.id, tgt))
    return edges


def _island_exempt(node: Node) -> bool:
    """`island:: yes` (also true/1): the section is a deliberate separate concern."""
    return node.f("island").strip().lower() in ("yes", "true", "1")


def island_problems(plan: Plan) -> list[dict]:
    """The plan's island warnings: one per top-level section that is an island — it has
    at least one open leaf, and no resolvable needs:: edge between any of its nodes and
    any node outside it, in either direction.

    Each problem is ``{"code": "island", "severity": "warn", "node": <section id>, "msg": ...}``;
    the message names the section and suggests ``plangraph relink <plan> <section>`` with
    the plan's path and the section id filled in. Stays quiet for a plan with a single
    top-level section, a section marked ``island:: yes``, a section whose leaves are all
    done/dropped, and a section with at least one needs:: edge across its border — a
    done node's edge still counts as a link, in either direction.
    """
    sections = plan.nodes[plan.root].children if plan.root in plan.nodes else []
    if len(sections) < 2:
        return []
    finished = _finished_set(plan)
    edges = _needs_edges(plan)
    out: list[dict] = []
    for sec in sections:
        n = plan.nodes[sec]
        if _island_exempt(n):
            continue
        open_leaves = [l for l in plan.leaves(sec) if l not in finished]
        if not open_leaves:
            continue
        inside = _subtree(plan, sec)
        if any((h in inside) != (t in inside) for h, t in edges):
            continue
        out.append({
            "code": "island",
            "severity": "warn",
            "node": sec,
            "msg": (f"Section '{n.title}' is an island: {len(open_leaves)} open task(s) with no "
                    f"needs:: edge to the rest of the plan, in either direction. "
                    f"Link it with: plangraph relink {plan.path} {sec}, or mark it island:: yes "
                    f"if it is a deliberate separate concern.")
        })
    return out


# ---------------------------------------------------------------- the role checks
# A task's `role::` names a row of Settings > Roles (plangraph/roles.py). Two warnings, both
# reading the role through roles.role_for, so the plan check and the send agree on who builds
# the task:
#
#   unknown-role  the name is no row -- the owner removed it, or it is one of the fixed settings
#                 (reviewer, planner). The task is built by the builder instead, so the plan is
#                 not doing what it says.
#   role-too-big  the task's size:: is above the max size of the role it names: that role takes
#                 nothing that big, so sending the card would refuse it.
#
# Only a task that WRITES a `role::` line is judged. A task with no role is built by the builder
# under today's plan-level limits (analysis.send_refusals reads the plan's `max_size::`), so a
# plan that uses no roles produces exactly the checks it produced before roles existed. A name
# nobody has gets unknown-role only: its size is judged once the role exists.
#
# Sizes sit on the repo's one scale (model.SIZE_WEIGHT, analysis.SIZE_ORDER): XS < S < M < L < XL.
# A role's max_size is one of S, M or L (roles.MAX_SIZES).
_SIZE_ORDER = ("XS", "S", "M", "L", "XL")
# Kinds the engine never sends to a builder (analysis.NON_BUILDABLE): a `role::` line on one of
# them names nobody's work -- a decision is the owner's, a research task the researcher's.
_NOT_BUILDER_KINDS = ("decision", "gate", "milestone", "research")


def _size_rank(size: str) -> int | None:
    """Where a size sits on the scale, or None when it names no size the engine knows."""
    s = (size or "").strip().upper()
    return _SIZE_ORDER.index(s) if s in _SIZE_ORDER else None


def _node_role_problems(plan: Plan, n: Node) -> list[dict]:
    """The role warnings one node has: unknown-role, or role-too-big (never both).

    Quiet for a node with no `role::` line, and for a kind the engine never builds (a decision,
    gate, milestone or research task): `role::` names a builder's work, and those have none.
    """
    from .roles import role_for      # lazy: roles -> settings is a read the plan check does live
    named = str(n.f("role") or "").strip()
    if not named or n.kind in _NOT_BUILDER_KINDS:
        return []
    try:
        role, warning = role_for(plan.meta, n)
    except ValueError:
        # A hand-broken settings store (roles.validate refuses a bad row): say nothing rather
        # than take the whole plan check down -- the rule the look checks follow too.
        return []
    if warning:
        return [{"code": "unknown-role", "severity": "warn", "node": n.id,
                 "msg": f"role: {warning}. Add the role in Settings > Roles, or point the task "
                        f"at one that exists."}]
    size, cap = _size_rank(n.size), _size_rank(role.max_size)
    if size is not None and cap is not None and size > cap:
        return [{"code": "role-too-big", "severity": "warn", "node": n.id,
                 "msg": f"size {n.size} is above the {role.name} role's max size {role.max_size}: "
                        f"that role takes nothing that big, so sending this task would refuse it. "
                        f"Split the task, or raise the role's max size in Settings > Roles."}]
    return []


def role_problems(plan: Plan, nid: str | None = None) -> list[dict]:
    """The plan's role warnings: one per open build task that names a role the plan can't honour.

    Each is ``{"code", "severity", "node", "msg"}`` -- the shape every other check in this module
    uses. ``unknown-role`` names the role the plan asked for and says the task is built by the
    builder (roles.role_for's own words, so the check and the send agree); ``role-too-big`` names
    the task's size and the role's max size.

    Finished work (done/dropped, own or inherited), section nodes and the root are skipped, as in
    ``shared_entry_problems``. ``nid`` judges one node and returns ``[]`` for an id the plan does
    not have.
    """
    finished = _finished_set(plan)
    ids = [nid] if nid is not None else list(plan.nodes)
    out: list[dict] = []
    for x in ids:
        n = plan.nodes.get(x)
        if n is None or n.children or x == plan.root or x in finished:
            continue
        out.extend(_node_role_problems(plan, n))
    return out
