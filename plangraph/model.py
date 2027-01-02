"""Markdown plan -> node tree.

Format (plain Obsidian-friendly markdown):

    ---
    type: plan
    repo: ~/projects/example            # optional, enables git + Graphify overlays
    preview: <url or path>              # optional, enables screen: checks and the UI/first-playable checks
    legacy_manual: true                 # optional, exempts prose accept:: lines from checks
    ---
    # Plan title                         (H1 = plan root)
    Goal paragraph.

    ## A top-level node                  (H2 = node, H3 = its children, ...)
    id:: short-id                        (optional; defaults to slug of the title)
    status:: next                        idea|next|active|review|blocked|done|dropped
    kind:: task                          task|decision|milestone|gate|risk|research
    needs:: other-id, [[#Another heading]]
    code:: src/pkg/module.py, src/pkg/dir/
    repo:: ~/projects/other               (optional, per node; the repo its code:: and branch:: live in; inherited like code::)
    finding:: what a research spike learned  (required once kind:: research is done; repeatable)
    accept:: one acceptance line (repeatable)
    option:: one choice for a decision (repeatable; or write "Options: A (why), B (why)" in the body)
    answer:: the owner's decision (written by the Decide button; briefs quote it)
    size:: S|M|L|XL
    owner:: you|<agent>|<name>
    who:: you|agent|researcher|builder   (who does it; absent = inferred, see effective_who)
    card:: t_1234abcd                    (Kanban task id)
    branch:: feature/x
    skills:: review, tdd                 (worker skills; merged with the plan's skills:, capped at 3)
    plan:: [[Projects/X/Sub plan]]       (children continue in another file)

    Free text is the node description.

Nothing here is required except headings. Unknown `key:: value` fields are kept.
"""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from pathlib import Path

FIELD_RE = re.compile(r"^([a-z][a-z0-9_-]*)::[ \t]*(.*?)\s*$")
HEADING_RE = re.compile(r"^(#{1,6})[ \t]+(.+?)[ \t]*#*[ \t]*$")
FENCE_RE = re.compile(r"^\s*(```|~~~)")
WIKILINK_RE = re.compile(r"^\[\[(.+?)(?:\|.*)?\]\]$")

LIST_FIELDS = {"needs", "code", "accept", "tags", "option", "skills"}
# Repeatable one-per-line fields: values may contain commas, so they are never comma-split.
LINE_FIELDS = {"accept", "option", "prepared", "you_do"}   # repeatable: one line each; prepared:: / you_do:: feed the check cards
STATUSES = ["idea", "next", "active", "review", "blocked", "done", "dropped"]
KINDS = ["task", "decision", "milestone", "gate", "risk", "research"]
# who does a task (`who::`): you = the owner by hand, agent = the owner's own agent, researcher = a cold local
# worker, builder = code in a repo through the factory.
WHOS = ("you", "agent", "researcher", "builder")
_OWNER_SELF = re.compile(r"^(you|me|owner)$", re.IGNORECASE)
SIZE_WEIGHT = {"XS": 0.5, "S": 1.0, "M": 2.0, "L": 4.0, "XL": 8.0}


_OPTIONS_RE = re.compile(r"\boptions?\s*:\s*", re.I)
_BULLET_RE = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s+(.*\S)\s*$")


def _split_top(text: str, seps: str = ",;") -> list[str]:
    """Split on separators that are outside brackets, parentheses and quotes."""
    out, depth, cur, quote = [], 0, "", ""
    for ch in text:
        if quote:
            if ch == quote:
                quote = ""
        elif ch in "\"“":
            quote = "\"" if ch == "\"" else "”"
        elif ch in "([{":
            depth += 1
        elif ch in ")]}":
            depth = max(0, depth - 1)
        if ch in seps and depth == 0 and not quote:
            out.append(cur)
            cur = ""
        else:
            cur += ch
    out.append(cur)
    return [x.strip() for x in out if x.strip()]


def _option(text: str) -> dict:
    """'Steady (0.8s to 0.3s over 45s)' -> label 'Steady', detail '0.8s to 0.3s over 45s'."""
    text = text.strip().strip("*_ ").strip()
    m = re.match(r"^(.+?)\s*\((.*)\)\s*\.?$", text)
    if m:
        label, detail = m.group(1), m.group(2)
    else:
        m = re.match(r"^(.+?)\s*(?::|\s[-\u2013\u2014]\s)\s*(.+)$", text)
        label, detail = (m.group(1), m.group(2)) if m else (text, "")
    return {"label": label.strip(" *_"), "detail": detail.strip(), "text": text.rstrip(".")}


def parse_options(explicit: list[str], desc: str) -> list[dict]:
    """The choices of a decision. `option::` lines win; else an `Options: A (why), B (why), or C` line
    (or the bullets under it); else, failing that, bullet lines in the body."""
    if explicit:
        return [_option(x) for x in explicit if x.strip()]
    lines = desc.split("\n")
    for i, line in enumerate(lines):
        m = _OPTIONS_RE.search(line)
        if not m:
            continue
        rest = line[m.end():].strip()
        if rest:
            items = [re.sub(r"^(?:or|and)\s+", "", x, flags=re.I) for x in _split_top(rest.rstrip("."))]
            return [_option(x) for x in items]
        out = []
        for nxt in lines[i + 1:]:
            b = _BULLET_RE.match(nxt)
            if b:
                out.append(_option(b.group(1)))
            elif nxt.strip() and out:
                break
        if out:
            return out
    bullets = [_BULLET_RE.match(x) for x in lines]
    return [_option(b.group(1)) for b in bullets if b]


def slugify(text: str) -> str:
    s = re.sub(r"[`*_\[\]()]", "", text.lower())
    s = re.sub(r"[^a-z0-9]+", "-", s).strip("-")
    return s or "node"


def sha(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()[:16]


@dataclass
class Node:
    id: str
    title: str
    level: int                     # heading level (1 = plan root)
    file: str                      # vault-relative file path
    line: int                      # 0-based heading line index in file
    end: int                       # exclusive end of the whole section (incl. children)
    body_end: int                  # exclusive end of own body (before first child heading)
    fields: dict[str, list[str]] = field(default_factory=dict)
    field_lines: dict[str, list[int]] = field(default_factory=dict)
    desc: str = ""
    parent: str | None = None
    children: list[str] = field(default_factory=list)
    explicit_id: bool = False
    order: int = 0

    def f(self, key: str, default: str = "") -> str:
        v = self.fields.get(key)
        return v[0] if v else default

    def fl(self, key: str) -> list[str]:
        return list(self.fields.get(key, []))

    @property
    def status(self) -> str:
        s = self.f("status").lower()
        return s if s in STATUSES else ("idea" if not s else s)

    @property
    def kind(self) -> str:
        k = self.f("kind").lower()
        return k or "task"

    @property
    def who_explicit(self) -> str:
        """The node's own `who::` when it names one of WHOS, else ''."""
        w = self.f("who").strip().lower()
        return w if w in WHOS else ""

    def effective_who(self, has_repo: bool = False) -> str:
        """Who does this task. `who::` wins; without it: a decision or gate, or `owner:: you`, is the owner's;
        research is a researcher's; code:: in a plan that has a repo is a builder's; anything else is the owner's."""
        w = self.who_explicit
        if w:
            return w
        if self.kind in ("decision", "gate") or _OWNER_SELF.match(self.f("owner").strip()):
            return "you"
        if self.kind == "research":
            return "researcher"
        if has_repo and self.fl("code"):
            return "builder"
        return "you"

    @property
    def answer(self) -> str:
        return self.f("answer").strip()

    @property
    def options(self) -> list[dict]:
        return parse_options(self.fl("option"), self.desc)

    @property
    def size(self) -> str:
        return self.f("size").upper()

    @property
    def weight(self) -> float:
        return SIZE_WEIGHT.get(self.size, 2.0)


@dataclass
class Plan:
    path: str                      # vault-relative path of the root file
    title: str
    meta: dict[str, str]
    nodes: dict[str, Node]
    root: str
    files: dict[str, str]          # vault-relative path -> text
    warnings: list[dict] = field(default_factory=list)

    def file_hashes(self) -> dict[str, str]:
        return {p: sha(t) for p, t in self.files.items()}

    def walk(self, nid: str | None = None):
        nid = nid or self.root
        yield self.nodes[nid]
        for c in self.nodes[nid].children:
            yield from self.walk(c)

    def ancestors(self, nid: str) -> list[str]:
        out = []
        p = self.nodes[nid].parent
        while p:
            out.append(p)
            p = self.nodes[p].parent
        return out

    def leaves(self, nid: str) -> list[str]:
        n = self.nodes[nid]
        if not n.children:
            return [nid]
        out: list[str] = []
        for c in n.children:
            out.extend(self.leaves(c))
        return out


def effective_repo(plan: Plan, nid: str) -> str:
    """The repo a node's ``code::`` anchors (and ``branch::``) live in, as an expanded path.

    A node or any of its ancestors may set ``repo::`` (a single value); the nearest one wins,
    falling back to the plan's frontmatter ``repo:`` — or ``""`` when the plan names no repo.
    Cross-repo lanes are written by putting ``repo::`` on a section, so one line points every
    leaf under it at the other repo; the leaves' anchors stay plain paths, relative to it.
    """
    node = plan.nodes.get(nid)
    if node is None:
        return ""
    r = node.f("repo")
    if r:
        return str(Path(r).expanduser())
    for anc in plan.ancestors(nid):
        r = plan.nodes[anc].f("repo")
        if r:
            return str(Path(r).expanduser())
    r = plan.meta.get("repo") or ""
    return str(Path(r).expanduser()) if r else ""


def split_frontmatter(text: str) -> tuple[dict[str, str], int]:
    """Tiny YAML-subset frontmatter reader: `key: value` lines only. Returns (meta, body_start_line)."""
    lines = text.split("\n")
    if not lines or lines[0].strip() != "---":
        return {}, 0
    meta: dict[str, str] = {}
    for i in range(1, len(lines)):
        if lines[i].strip() == "---":
            return meta, i + 1
        # A frontmatter line is `key: value` (a space after the colon is not
        # required). `key:: value` is the node-field form, not a frontmatter
        # key: matching it here used to store `repo:: ~/x` as repo=": ~/x", a
        # stray colon in the path, so only the second colon is rejected.
        m = re.match(r"^([A-Za-z_][\w-]*):(?!:)\s*(.*)$", lines[i])
        if m:
            v = m.group(2).strip()
            if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
                v = v[1:-1]
            meta[m.group(1)] = v
    return {}, 0


def _split_list(value: str) -> list[str]:
    out, depth, cur = [], 0, ""
    for ch in value:
        if ch == "[":
            depth += 1
        elif ch == "]":
            depth -= 1
        if ch == "," and depth <= 0:
            out.append(cur.strip())
            cur = ""
        else:
            cur += ch
    if cur.strip():
        out.append(cur.strip())
    return [x for x in out if x]


def resolve_link(target: str, vault: Path, from_file: str) -> str | None:
    """[[Projects/X/Sub]] or [[Sub]] -> vault-relative .md path, if it exists."""
    m = WIKILINK_RE.match(target.strip())
    name = (m.group(1) if m else target.strip()).split("#")[0].strip()
    if not name:
        return None
    if not name.endswith(".md"):
        name += ".md"
    direct = vault / name
    if direct.is_file():
        return str(direct.relative_to(vault))
    sibling = (vault / from_file).parent / name
    if sibling.is_file():
        return str(sibling.resolve().relative_to(vault.resolve()))
    hits = [p for p in vault.rglob(Path(name).name) if ".obsidian" not in p.parts]
    if len(hits) == 1:
        return str(hits[0].relative_to(vault))
    return None


def _parse_file(text: str, relpath: str, start: int) -> list[tuple[int, str, int]]:
    """Return heading (line, title, level) list after the frontmatter, skipping fenced code."""
    heads, fenced = [], False
    for i, line in enumerate(text.split("\n")):
        if i < start:
            continue
        if FENCE_RE.match(line):
            fenced = not fenced
            continue
        if fenced:
            continue
        m = HEADING_RE.match(line)
        if m:
            heads.append((i, m.group(2).strip(), len(m.group(1))))
    return heads


def load_plan(vault: Path, relpath: str, reader=None) -> Plan:
    """reader: optional callable(relpath) -> text, used before disk (for in-memory edits)."""
    vault = Path(vault)

    def read(rel: str) -> str:
        if reader is not None:
            t = reader(rel)
            if t is not None:
                return t
        return (vault / rel).read_text(encoding="utf-8")
    nodes: dict[str, Node] = {}
    files: dict[str, str] = {}
    warnings: list[dict] = []
    counter = [0]

    def unique(base: str) -> str:
        nid, k = base, 2
        while nid in nodes:
            nid = f"{base}-{k}"
            k += 1
        if nid != base:
            warnings.append({"code": "duplicate-id", "node": nid,
                             "msg": f"Two items resolve to id '{base}'; set id:: to keep links stable."})
        return nid

    def parse_into(rel: str, parent: str | None, level_offset: int, visiting: set[str]) -> str | None:
        """Parse a file. Root call returns the plan root id. For a sub-plan file,
        its H1 is skipped and its H2+ become children of `parent`."""
        text = read(rel)
        files[rel] = text
        meta, start = split_frontmatter(text)
        lines = text.split("\n")
        heads = _parse_file(text, rel, start)
        root_id = None
        stack: list[tuple[int, str]] = []   # (level, node id)
        if parent is not None:  # noqa: SIM102
            stack.append((1, parent))
        for idx, (ln, title, lvl) in enumerate(heads):
            if lvl == 1:
                if parent is None and root_id is None:
                    nid = "root"
                    # body / section bounds computed below
                    n = Node(id=nid, title=title, level=1, file=rel, line=ln, end=len(lines), body_end=len(lines))
                    nodes[nid] = n
                    root_id = nid
                    stack = [(1, nid)]
                continue  # sub-plan H1s are titles of the included file
            if not stack:
                # headings before any H1: attach to a synthetic root
                if "root" not in nodes:
                    nodes["root"] = Node(id="root", title=Path(rel).stem, level=1, file=rel, line=start, end=len(lines), body_end=len(lines))
                    root_id = "root"
                stack = [(1, "root")]
            while stack and stack[-1][0] >= lvl:
                stack.pop()
            if not stack:
                stack = [(1, str(root_id or parent))]
            par = stack[-1][1]
            # section end: next heading with level <= lvl
            end = len(lines)
            for ln2, _t, lvl2 in heads[idx + 1:]:
                if lvl2 <= lvl:
                    end = ln2
                    break
            body_end = heads[idx + 1][0] if idx + 1 < len(heads) and heads[idx + 1][0] < end else end
            node = Node(id="", title=title, level=lvl, file=rel, line=ln, end=end, body_end=body_end)
            _read_body(node, lines)
            explicit = node.f("id")
            node.explicit_id = bool(explicit)
            node.id = unique(slugify(explicit) if explicit else slugify(title))
            node.parent = par
            counter[0] += 1
            node.order = counter[0]
            nodes[node.id] = node
            nodes[par].children.append(node.id)
            stack.append((lvl, node.id))
            sub = node.f("plan")
            if sub:
                target = resolve_link(sub, vault, rel)
                if not target:
                    warnings.append({"code": "missing-subplan", "node": node.id, "msg": f"plan:: {sub} not found"})
                elif target in visiting:
                    warnings.append({"code": "subplan-cycle", "node": node.id, "msg": f"plan:: {sub} would recurse"})
                else:
                    parse_into(target, node.id, 0, visiting | {target})
        if parent is None:
            if root_id is None:
                nodes["root"] = Node(id="root", title=meta.get("title") or Path(rel).stem, level=1, file=rel,
                                     line=start, end=len(lines), body_end=len(lines))
                root_id = "root"
            r = nodes[root_id]
            first_child = next((ln for ln, _t, l in heads if l > 1 and ln > r.line), len(lines))
            r.body_end = first_child
            _read_body(r, lines)
            plan_meta[0] = meta
        return root_id

    plan_meta: list[dict] = [{}]
    root = parse_into(relpath, None, 0, {relpath}) or "root"
    title = nodes[root].title
    plan = Plan(path=relpath, title=title, meta=plan_meta[0], nodes=nodes, root=root, files=files, warnings=warnings)
    from . import localnotes   # lazy: localnotes imports shared, which imports this module
    return localnotes.lay_over(plan)


def _read_body(node: Node, lines: list[str]) -> None:
    desc: list[str] = []
    fenced = False
    begin = node.line + 1
    for i in range(begin, node.body_end):
        line = lines[i]
        if FENCE_RE.match(line):
            fenced = not fenced
            desc.append(line)
            continue
        m = None if fenced else FIELD_RE.match(line)
        if m:
            key, val = m.group(1), m.group(2)
            node.field_lines.setdefault(key, []).append(i)
            if key in LIST_FIELDS and key not in LINE_FIELDS:
                node.fields.setdefault(key, []).extend(_split_list(val))
            else:
                node.fields.setdefault(key, []).append(val)
        else:
            desc.append(line)
    node.desc = "\n".join(desc).strip()


def resolve_need(plan: Plan, token: str) -> str | None:
    t = token.strip()
    m = WIKILINK_RE.match(t)
    if m:
        t = m.group(1)
    t = t.lstrip("#").split("#")[-1].strip()
    if t in plan.nodes:
        return t
    s = slugify(t)
    if s in plan.nodes:
        return s
    low = t.lower()
    for n in plan.nodes.values():
        if n.title.lower() == low:
            return n.id
    return None


def superseded_by(meta: dict, vault: Path, from_file: str) -> str:
    """Path of the plan that replaced this one (frontmatter `superseded_by:`, a vault path or a [[link]]), or \"\".
    A target that does not resolve is kept as written, so the plan still reads as replaced."""
    raw = str(meta.get("superseded_by") or "").strip()
    if not raw:
        return ""
    return resolve_link(raw, Path(vault), from_file) or raw


def find_plans(vault: Path) -> list[dict]:
    """Every markdown file in the vault whose frontmatter says `type: plan`.
    `superseded_by` is the replacing plan's path, or \"\" for a live plan."""
    out = []
    for p in Path(vault).rglob("*.md"):
        if ".obsidian" in p.parts or "Archive" in p.parts:
            continue
        try:
            with p.open(encoding="utf-8") as fh:
                head = fh.read(1200)
        except OSError:
            continue
        if not head.startswith("---"):
            continue
        meta, _ = split_frontmatter(head + "\n---" if head.count("---") < 2 else head)
        if meta.get("type") == "plan":
            out.append({"path": str(p.relative_to(vault)), "title": meta.get("title", ""),
                        "project": meta.get("project", ""), "mtime": p.stat().st_mtime,
                        "superseded_by": superseded_by(meta, vault, str(p.relative_to(vault)))})
    return sorted(out, key=lambda x: -x["mtime"])
