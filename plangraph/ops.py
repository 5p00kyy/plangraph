"""Edit operations applied as minimal text edits to the plan's markdown files.

Every write is guarded by the file's content hash at read time (`base`), so an edit
from Obsidian, Syncthing or rclone bisync in between is never silently overwritten.

Operations (dicts):
  {"op": "set",      "node": id, "field": k, "value": v | [v, ...] | None}
  {"op": "status",   "node": id, "value": "done"}
  {"op": "meta",     "field": k, "value": v | [v, ...] | None}
                                                              (plan frontmatter `k:` line in the plan file:
                                                               autonomy/board/superseded_by/etc. Node fields (`set` on
                                                               root) are body `k::` lines, not frontmatter. None removes the line;
                                                               a plan without frontmatter gains a minimal block)
  {"op": "add",      "parent": id, "title": t, "fields": {...}, "desc": "...", "after": id?}
  {"op": "rename",   "node": id, "title": t}                 (pins id:: so links survive)
  {"op": "rename",   "node": id, "title": t, "id": new}      (also re-ids the node: the id is pinned to `new`
                                                              and needs:: pointing at the old id (by id or by
                                                              title, in any file of this plan) are re-pointed at it)
  {"op": "desc",     "node": id, "text": "..."}
  {"op": "link",     "from": id, "to": id}                   (from needs to)
  {"op": "unlink",   "from": id, "to": id}
  {"op": "move",     "node": id, "parent": id}               (within the plan)
  {"op": "move",     "node": id, "parent": id, "into": "Projects/X/Other plan.md"}
                                                              (to another plan: `parent` is a node of `into`;
                                                               both files are hash-guarded and written together)
  {"op": "merge",    "into": "Projects/X/Other plan.md", "parent": id}
                                                              (merge this whole plan into another: every top-level
                                                               section moves under `parent` (a node of `into`), and
                                                               the source plan gains `superseded_by: <into>` in its
                                                               frontmatter -- one op instead of one move per section.
                                                               An id the target already has is not refused: the source
                                                               node is re-id'd to <source-slug>-<id> (slug of this
                                                               plan's file name; a -2 suffix when that too is taken),
                                                               id:: pinned and needs:: re-pointed in the same
                                                               revision; source tasks with a title the target also has
                                                               come back as `duplicates` -- possible duplicates for
                                                               the owner to drop one of, nothing is changed)
  {"op": "remove",   "node": id}                             (deletes section; prefer status dropped)
  {"op": "split",    "node": id, "children": [{"title", "fields", "desc"}...]}
  {"op": "undo",     "rev": "r_1a2b3c4d"}                    (puts back what that revision wrote; a batch of its own)

Any op may carry `"reason": "why"`. A written batch is a revision: apply_ops returns `revision` (id),
`reason`, and `changes` (per written file: before/after hash, the changed line hunks and the sections
they fall in, with before/after text); service.apply journals them (journal.py) and `undo` reads them back.
"""
from __future__ import annotations

import os
import re
import tempfile
from pathlib import Path

from . import journal
from .model import (FENCE_RE, FIELD_RE, HEADING_RE, LINE_FIELDS, LIST_FIELDS, Plan, load_plan, resolve_link,
                    resolve_need, sha, slugify)

FIELD_ORDER = ["id", "kind", "status", "size", "owner", "needs", "code", "accept", "turn", "why", "prepared", "you_do", "option", "answer", "card", "branch", "plan"]

# A frontmatter key, written by `meta` and read back by model.split_frontmatter.
META_KEY_RE = re.compile(r"[A-Za-z_][\w-]*")


class Conflict(Exception):
    pass


class OpError(Exception):
    pass


def _write_atomic(path: Path, text: str) -> None:
    # mkstemp creates 0600; keep the note's own mode (or a normal 0644) so vault sync and readers still see it.
    try:
        mode = path.stat().st_mode & 0o777
    except FileNotFoundError:
        mode = 0o644
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=".pg-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def _fmt_field(key: str, value) -> list[str]:
    """One `key:: value` line per value. A newline or carriage return in the key
    or in a value would close the line early and write stray `key::` lines that
    load_plan reads back as fields nobody set, so it is rejected instead.
    `prepared` and `you_do` alone split on line breaks on purpose: one string
    with line breaks is several lines (a raw break would drop the rest into the note)."""
    if "\n" in str(key) or "\r" in str(key):
        raise OpError(f"Field {key!r} may not contain newlines or carriage returns")
    if value is None:
        return []

    def _check(v) -> None:
        if "\n" in str(v) or "\r" in str(v):
            raise OpError(f"Field {key!r} may not contain newlines or carriage returns")

    if key in LINE_FIELDS:
        vals = value if isinstance(value, list) else [value]
        if key in ("prepared", "you_do"):
            vals = [ln for v in vals for ln in str(v).splitlines()]
        else:
            for v in vals:
                _check(v)
        return [f"{key}:: {v}" for v in vals if str(v).strip()]
    if isinstance(value, list):
        for v in value:
            _check(v)
        value = ", ".join(str(v) for v in value if str(v).strip())
    else:
        _check(value)
    return [f"{key}:: {value}"] if str(value).strip() else []


def _meta_value(key: str, value) -> str:
    """A frontmatter value is one line. A raw newline or carriage return would close the `---`
    block early and drop arbitrary lines into the plan body (reachable through MCP and the web),
    so it is rejected instead of escaped."""
    s = str(value)
    if "\n" in s or "\r" in s:
        raise OpError(f"Frontmatter value for {key!r} may not contain newlines or carriage returns")
    return s.strip()


def _check_title(title) -> None:
    """A title is one heading line. A newline or carriage return would write extra heading and
    field lines into the plan, so it is refused before anything is changed."""
    if "\n" in str(title) or "\r" in str(title):
        raise OpError("Title may not contain a newline or carriage return: a title is one heading line")


def _check_desc(desc) -> None:
    """A description line the parser would read as a field or a heading would change the node's
    fields or add a task, so it is refused unless it sits inside a fenced block (the parser
    skips fenced lines, and so does this check, tracking fences the same way)."""
    fenced = False
    # Check as written and parsed, not as given: writers strip() (an indented first
    # line lands at column 0) and load_plan uses universal newlines (a bare CR is a break).
    written = str(desc or "").strip().replace("\r\n", "\n").replace("\r", "\n")
    for line in written.split("\n"):
        if FENCE_RE.match(line):
            fenced = not fenced
        elif not fenced and HEADING_RE.match(line):
            raise OpError(f"Description line {line!r} would be read as a heading; "
                          "put it in a fenced code block (```) instead")
        elif not fenced and FIELD_RE.match(line):
            raise OpError(f"Description line {line!r} would be read as a field; "
                          "put it in a fenced code block (```) instead")
    if fenced:
        # An unclosed fence swallows every following heading in the file when
        # the plan is parsed, so the nodes below this one vanish.
        raise OpError("Description ends with a fence still open; close the fence "
                      "with a ``` or ~~~ line before the end of the description")


def _section_lines(title: str, level: int, fields: dict, desc: str = "") -> list[str]:
    _check_title(title)
    _check_desc(desc)
    out = ["", "#" * level + " " + title.strip()]
    keys = sorted(fields, key=lambda k: (FIELD_ORDER.index(k) if k in FIELD_ORDER else 99, k))
    for k in keys:
        out.extend(_fmt_field(k, fields[k]))
    if desc.strip():
        out.append("")
        out.extend(desc.strip().split("\n"))
    return out


class Editor:
    """Holds file texts for one batch; applies ops in order, re-parsing between ops."""

    def __init__(self, vault: Path, plan_path: str, base: dict[str, str] | None):
        self.vault = Path(vault)
        self.plan_path = plan_path
        self._shared_plan = self._is_shared_plan()
        if self._shared_plan:
            from . import localnotes
            # this edit's view of the machine's notes; renames and edits land here and it is written
            # whole in commit(), after the files
            self._notes: dict = localnotes.load(plan_path)
        else:
            self._notes = {"meta": {}, "nodes": {}}
        self._notes_dirty = False
        self._notes_ops: list[tuple] = []   # the changes held here, replayed onto the notes at commit
        self.plan = load_plan(self.vault, plan_path)
        cur = self.plan.file_hashes()
        if base:
            stale = [p for p, h in base.items() if p in cur and cur[p] != h]
            if stale:
                raise Conflict(f"Changed on disk since you read it: {', '.join(stale)}. Re-read and retry.")
        self.base = base
        self.texts = dict(self.plan.files)
        self._opened = dict(self.plan.files)
        # exact bytes as opened, so a shared retry puts the remote's line endings back too
        self._opened_exact: dict[str, str] = {}
        for f in self.plan.files:
            try:
                self._opened_exact[f] = (self.vault / f).read_bytes().decode("utf-8")
            except (OSError, UnicodeDecodeError):
                pass
        self.touched: set[str] = set()
        self.targets: list[str] = []      # other plans opened by cross-plan moves
        self.log: list[str] = []
        self.warnings: list[str] = []
        self.duplicates: list[dict] = []   # a merge: source tasks titled like a target task (possible duplicates)
        self.undoes: str | None = None    # the revision this batch reverts, for an undo
        self._pre: dict[str, Plan] = {plan_path: self.plan}   # each involved plan as opened: the batch's start state
        self._renamed: dict[str, str] = {}   # re-ids from renames in the batch, old id -> new id
        self._reids: list[tuple[str, str]] = []   # every re-id this batch made, in order (old, new)
        self._finished = False

    # -- helpers ---------------------------------------------------------------
    def _is_shared_plan(self) -> bool:
        """True when this plan is registered as shared: its per-machine values live in the local notes."""
        from . import shared
        return shared.entry(self.plan_path) is not None

    def _lines(self, f: str) -> list[str]:
        return self.texts[f].split("\n")

    def _put(self, f: str, lines: list[str]) -> None:
        self.texts[f] = "\n".join(lines)
        self.touched.add(f)
        self._reparse()

    def _overlay_local(self, plan: Plan) -> None:
        """Put this edit's local notes onto a parsed plan: the per-machine keys come from the notes held
        here, never from the shared text."""
        if not self._shared_plan:
            return
        from . import localnotes
        for key in localnotes.META_KEYS:
            plan.meta.pop(key, None)
        for node in plan.nodes.values():
            for key in localnotes.NODE_KEYS:
                node.fields.pop(key, None)
        for key in localnotes.META_KEYS:
            val = self._notes["meta"].get(key)
            if val:
                plan.meta[key] = str(val)
        for nid, vals in self._notes["nodes"].items():
            node = plan.nodes.get(nid)
            if node is None:
                continue
            for key in localnotes.NODE_KEYS:
                val = vals.get(key)
                if val:
                    node.fields[key] = [str(val)]

    @staticmethod
    def _local_scalar(value) -> str | None:
        """A held local value as the stripped string localnotes stores, or None when it removes the key."""
        if value is None:
            return None
        if isinstance(value, (list, tuple)):
            s = ", ".join(str(v).strip() for v in value if str(v).strip())
        else:
            s = str(value).strip()
        return s or None

    def _hold_node(self, nid: str, key: str, value) -> None:
        """Hold a per-machine value for node `nid` in this edit's notes, not in the shared text."""
        val = self._local_scalar(value)
        cur = (self._notes["nodes"].get(nid) or {}).get(key)
        if val != (str(cur) if cur is not None else None):
            op = ("node", nid, key, val)
            _apply_note_op(self._notes, op)
            self._notes_ops.append(op)
            self._notes_dirty = True
        self._overlay_local(self.plan)

    def _hold_meta(self, key: str, value) -> str | None:
        """Hold a per-machine plan value in this edit's notes; returns it as the notes store it."""
        if value is None or (isinstance(value, str) and not value.strip()):
            val = None
        elif isinstance(value, list):
            items = [_meta_value(key, v) for v in value if str(v).strip()]
            val = f"[{', '.join(items)}]" if items else None
        else:
            val = _meta_value(key, value) or None
        old = self._notes["meta"].get(key)
        if val != (str(old) if old is not None else None):
            op = ("meta", key, val)
            _apply_note_op(self._notes, op)
            self._notes_ops.append(op)
            self._notes_dirty = True
        self._overlay_local(self.plan)
        return val

    def _notes_rename(self, old: str, new: str) -> None:
        """Move the notes kept for node `old` to node `new` in this edit's notes.

        What was kept under `new` (a removed or re-id'd-away node's notes) is dropped, not inherited,
        and an `old` with no notes leaves `new` with none. Applied in the batch's own order, so a swap
        or a re-used id moves the right notes.
        """
        if old == new:
            return
        nodes = self._notes["nodes"]
        if old not in nodes and new not in nodes:
            return
        op = ("rename", old, new)
        _apply_note_op(self._notes, op)
        self._notes_ops.append(op)
        self._notes_dirty = True

    def _reparse(self) -> None:
        # parse from in-memory texts by temporarily writing nothing: emulate via overlay
        self.plan = _load_from_texts(self.vault, self.plan_path, self.texts)
        self._overlay_local(self.plan)

    def node(self, nid: str):
        if nid not in self.plan.nodes:
            r = resolve_need(self.plan, nid)
            if not r:
                raise OpError(f"No node '{nid}'")
            nid = r
        return self.plan.nodes[nid]

    # -- field edits -----------------------------------------------------------
    def set_field(self, nid: str, key: str, value) -> None:
        n = self.node(nid)
        if self._shared_plan:
            from . import localnotes
            if key in localnotes.NODE_KEYS:
                self._hold_node(n.id, key, value)
                self.log.append(f"{n.id}.{key} = {value!r}")
                return
        lines = self._lines(n.file)
        existing = sorted(n.field_lines.get(key, []))
        new = _fmt_field(key, value)
        if existing:
            first = existing[0]
            for i in reversed(existing):
                del lines[i]
            lines[first:first] = new
        elif new:
            # insert after the last field line, else right after heading
            all_field_lines = sorted(i for v in n.field_lines.values() for i in v)
            at = (all_field_lines[-1] + 1) if all_field_lines else n.line + 1
            lines[at:at] = new
        self._put(n.file, lines)
        self.log.append(f"{n.id}.{key} = {value!r}")

    def ensure_id(self, nid: str) -> str:
        n = self.node(nid)
        if not n.explicit_id and n.id != "root":
            self.set_field(n.id, "id", n.id)
        return n.id

    def _reid(self, old_id: str, new_id: str) -> None:
        """Re-id a node: pin id:: to the new id and re-point every needs:: in the plan (any file)
        that resolves to the old node -- by id or by title -- at it, so links keep working."""
        if new_id == "root":
            raise OpError("A task or section can't take the id 'root' (that's the plan itself)")
        if new_id in self.plan.nodes:
            raise OpError(f"Plan already has an item with id '{new_id}'; pick another")
        if self._shared_plan:
            # the notes kept for the node move with it; the notes file is written at commit() so a dry
            # run or a batch that fails later writes neither the files nor the notes
            self._notes_rename(old_id, new_id)
            self._overlay_local(self.plan)
        # needs:: pointing at the old id (by id or by title, in any file of this plan)
        # are re-pointed at the new one, so links keep working across the re-id
        before = self.plan
        for x in before.nodes.values():
            toks = x.fl("needs")
            if not toks:
                continue
            retok = [new_id if resolve_need(before, t) == old_id else t for t in toks]
            if retok != toks:
                self.set_field(x.id, "needs", retok)
        self.set_field(old_id, "id", new_id)    # pin the new id (creates or replaces the id:: line)
        self._renamed[old_id] = new_id          # finish() carries node identity through the re-id
        self._reids.append((old_id, new_id))

    # -- plan frontmatter ------------------------------------------------------
    def _frontmatter_span(self) -> tuple[int, int] | None:
        """(first-key line, closing '---' line) of the plan file's frontmatter, or None when absent
        (same detection as model.split_frontmatter: line 0 is `---`, then the next `---` line)."""
        lines = self._lines(self.plan_path)
        if not lines or lines[0].strip() != "---":
            return None
        for i in range(1, len(lines)):
            if lines[i].strip() == "---":
                return 1, i
        return None

    def set_meta(self, key: str, value) -> None:
        """Plan frontmatter (the plan file's `key: value` line), not a node's body `key::` line:
        autonomy, board, superseded_by, repo, ... `value` None (or empty) removes the line.
        Values (and list items) may not contain newlines or carriage returns.
        Hash-guarded and journaled like any other write (it goes through the same commit)."""
        if not META_KEY_RE.fullmatch(str(key)):
            raise OpError(f"Frontmatter key {key!r} looks wrong: use word characters, - or _ (like `superseded_by`)")
        if self._shared_plan:
            from . import localnotes
            if str(key) in localnotes.META_KEYS:
                val = self._hold_meta(str(key), value)
                self.log.append(f"meta {key} = {val!r}" if val is not None else f"meta {key} removed")
                return
        if value is None or (isinstance(value, str) and not value.strip()):
            new_line = None
        elif isinstance(value, list):
            items = [_meta_value(key, v) for v in value if str(v).strip()]
            new_line = f"{key}: [{', '.join(items)}]" if items else None
        else:
            new_line = f"{key}: {_meta_value(key, value)}"
        lines = self._lines(self.plan_path)
        span = self._frontmatter_span()
        if span is None:
            if new_line is None:
                self.log.append(f"meta {key} = None (no frontmatter, nothing to do)")
                return
            # a plan without frontmatter gains a minimal block; the body is untouched
            self._put(self.plan_path, ["---", new_line, "---", *lines])
            self.log.append(f"meta {key} = {str(value).strip()!r}")
            return
        first, close = span
        key_re = re.compile(rf"{re.escape(key)}:(\s|$)")
        existing = [i for i in range(first, close) if key_re.match(lines[i])]
        if new_line is None:
            if not existing:
                self.log.append(f"meta {key} = None (already absent)")
                return
            for i in reversed(existing):
                del lines[i]
            self._put(self.plan_path, lines)
            self.log.append(f"meta {key} removed")
            return
        if existing:
            lines[existing[0]] = new_line
            for i in reversed(existing[1:]):    # reverse: deleting in place shifts the later indices
                del lines[i]
        else:
            lines[close:close] = [new_line]
        self._put(self.plan_path, lines)
        self.log.append(f"meta {key} = {new_line.split(':', 1)[1].strip()!r}")

    # -- ops -------------------------------------------------------------------
    def apply(self, op: dict) -> None:
        kind = op.get("op")
        if kind == "set":
            if op["field"] == "id":
                raise OpError("Change ids with rename, not set")
            self.set_field(op["node"], op["field"], op.get("value"))
            # who:: decides who does it; a leftover owner:: me/you would still keep a builder away
            if op["field"] == "who" and str(op.get("value") or "").strip() not in ("", "you"):
                from .analysis import owner_held
                if owner_held(self.node(op["node"]).f("owner")):
                    self.set_field(op["node"], "owner", None)
        elif kind == "status":
            self.set_field(op["node"], "status", op["value"])
        elif kind == "meta":
            self.set_meta(op["field"], op.get("value"))
        elif kind == "desc":
            self._set_desc(op["node"], op.get("text", ""))
        elif kind == "rename":
            _check_title(op["title"])
            n = self.node(op["node"])
            if n.id == "root":
                raise OpError("Rename the plan by editing its H1")
            old_id = n.id
            new_id = slugify(str(op["id"])) if op.get("id") else ""
            reid = bool(new_id) and new_id != old_id
            if reid:
                self._reid(old_id, new_id)
                old_id = new_id
            else:
                self.ensure_id(old_id)
            n = self.node(old_id)
            lines = self._lines(n.file)
            lines[n.line] = "#" * n.level + " " + op["title"].strip()
            self._put(n.file, lines)
            self.log.append(f"{n.id} renamed" + (f" to id {old_id}" if reid else ""))
        elif kind in ("link", "unlink"):
            src, dst = self.node(op["from"]), self.node(op["to"])
            if kind == "link" and (src.id == dst.id or dst.id in self.plan.ancestors(src.id)
                                   or src.id in self.plan.ancestors(dst.id)):
                raise OpError("Can't depend on yourself or your own branch")
            if kind == "link":
                self.ensure_id(dst.id)
            src = self.node(src.id)
            cur = src.fl("needs")
            resolved = [(t, resolve_need(self.plan, t)) for t in cur]
            if kind == "link":
                if any(r == dst.id for _t, r in resolved):
                    return
                cur.append(dst.id)
            else:
                cur = [t for t, r in resolved if r != dst.id]
            self.set_field(src.id, "needs", cur or None)
        elif kind == "undo":
            self._undo(op.get("rev"))
        elif kind == "add":
            self._add(op["parent"], op["title"], op.get("fields") or {}, op.get("desc", ""), op.get("after"))
        elif kind == "split":
            par = self.node(op["node"])
            for ch in op.get("children", []):
                self._add(par.id, ch["title"], ch.get("fields") or {}, ch.get("desc", ""), None)
        elif kind == "remove":
            n = self.node(op["node"])
            if n.id == "root":
                raise OpError("Can't remove the plan root")
            lines = self._lines(n.file)
            del lines[n.line:n.end]
            self._put(n.file, lines)
            self.log.append(f"{n.id} removed")
        elif kind == "move":
            into = op.get("into")
            if into and self._resolve_plan_file(into) != self.plan_path:
                self._move_across(op["node"], op["parent"], into)
            else:
                self._move(op["node"], op["parent"])
        elif kind == "merge":
            self._merge(op)
        else:
            raise OpError(f"Unknown op {kind!r}")

    # -- undo ------------------------------------------------------------------
    def _undo(self, rev) -> None:
        """Reverse a journaled revision's hunks on the text as it stands now. Files the revision wrote in
        another plan (a cross-plan move) are opened and guarded like any other file of this edit."""
        try:
            e = journal.find_revision(self.plan_path, rev)
        except journal.RevisionError as exc:
            raise OpError(str(exc)) from None
        if not e.get("files"):
            raise OpError(f"{e['rev']} recorded no text, so it can't be undone")
        later = journal.undone_by(self.plan_path, e["rev"])
        if later:
            raise OpError(f"{e['rev']} was already undone by {later}")
        for other in e.get("plans") or []:
            if other != self.plan_path and other not in self.targets:
                self._open_target(other)
                self.targets.append(other)
        for g in e["files"]:
            f = g["file"]
            if f not in self.texts:
                raise OpError(f"{f} is no longer part of this plan; {e['rev']} can't be undone")
            cur = self.texts[f]
            exact = f not in self.touched and journal.text_hash(cur) == g.get("after_hash")
            try:
                self.texts[f] = journal.unapply(cur, g.get("hunks") or [], exact=exact, name=f)
            except journal.UndoConflict as exc:
                raise Conflict(f"Can't undo {e['rev']}: {exc}") from None
            self.touched.add(f)
        self._reparse()
        if self._shared_plan:
            # a re-id this revision made is put back in the local notes too; held in memory until
            # commit() so a dry run or an undo that fails writes neither
            for frm, to in self._undo_note_moves(e):
                self._notes_rename(frm, to)
            self._overlay_local(self.plan)
        self.undoes = e["rev"]
        self.log.append(f"undid {e['rev']}")

    def _undo_note_moves(self, entry: dict) -> list[tuple[str, str]]:
        """The local-note id moves (from, to), in the order to apply them, that follow the text when
        revision `entry` is undone.

        The re-ids the revision made are read back by replaying its ops on a scratch editor over the
        texts it started from, so a rename named by a title set earlier in the batch, a `split` or a
        `merge` (which re-ids clashing ids) count the same as when the batch was applied. An undo
        reverses them last first, since moving one pair at a time would overwrite a pair not yet
        moved; undoing an undo moves them forward again. An undo revision names no rename in its own
        ops, so its `undoes` links are walked down to the apply that did; each link flips the
        direction.
        """
        depth, r = 0, entry
        while r.get("undoes"):
            try:
                r = journal.find_revision(self.plan_path, r["undoes"])
            except journal.RevisionError:
                return []
            depth += 1
            if depth > 50:      # a malformed chain: never loop forever
                return []
        steps = self._replayed_reids(r, depth)
        if depth % 2 == 0:      # undoing the apply: last rename first, each reversed
            return [(new, old) for old, new in reversed(steps)]
        return list(steps)      # undoing an undo: the renames again, in their own order

    def _replayed_reids(self, r: dict, depth: int) -> list[tuple[str, str]]:
        """The re-ids revision `r` made, in order, by replaying its ops on a scratch editor over the
        plan texts as they stood before `r` ran. Empty when the replay can't be made, so an undo of
        an old or hand-edited revision still goes through, just without moving notes."""
        texts = dict(self.texts)
        if depth % 2:
            # this undo of an undo leaves `self.texts` at r's after state; reverse r's own hunks to
            # reach the state its ops started from
            try:
                for g in r.get("files") or []:
                    f = g["file"]
                    if f in texts:
                        exact = journal.text_hash(texts[f]) == g.get("after_hash")
                        texts[f] = journal.unapply(texts[f], g.get("hunks") or [], exact=exact, name=f)
            except Exception:   # noqa: BLE001 -- unreadable hunks: move no notes
                return []
        try:
            scratch = Editor(self.vault, self.plan_path, None)
            scratch.texts = texts
            scratch._reparse()
            for op in r.get("ops") or []:
                if isinstance(op, dict):
                    scratch.apply(op)
        except Exception:       # noqa: BLE001 -- a replay that can't be made moves no notes
            return []
        return list(scratch._reids)

    def _set_desc(self, nid: str, text: str) -> None:
        _check_desc(text)
        n = self.node(nid)
        lines = self._lines(n.file)
        field_idx = {i for v in n.field_lines.values() for i in v}
        keep = [lines[i] for i in range(n.line + 1, n.body_end) if i in field_idx]
        block = [lines[n.line]] + keep + ([""] + text.strip().split("\n") if text.strip() else []) + [""]
        lines[n.line:n.body_end] = block
        self._put(n.file, lines)
        self.log.append(f"{n.id} description")

    def _add(self, parent_id: str, title: str, fields: dict, desc: str, after: str | None) -> str:
        if not str(parent_id or "").strip():
            raise OpError(f"No node '{parent_id}' (empty parent): use root for a top-level task")
        _check_title(title)
        _check_desc(desc)
        par = self.node(parent_id)
        # Resolve `after` before the duplicate check below, so a bad `after`
        # raises as before instead of being masked by an already-there warning.
        after_node = self.node(after) if after else None
        # Applying the same ops twice must not add copies: a child of this
        # parent with the same title, or with the id the op asks for, is
        # already there. An id made from the title does not count: a renamed
        # task keeps its old id, and a new task with the old name is a
        # different task. Only direct children count; the same title under
        # another parent still adds.
        asked_id = slugify(fields.get("id")) if fields.get("id") else ""
        for child_id in par.children:
            child = self.plan.nodes[child_id]
            if child.id == asked_id or child.title.strip().casefold() == str(title).strip().casefold():
                msg = (f"'{title}' [{asked_id or slugify(title)}] is already there under {par.id} "
                       f"(as '{child.title}' [{child.id}]); not added again")
                self.warnings.append(msg)
                self.log.append(msg)
                return child.id
        # a node whose children live in another file appends into that file
        target_file, level = par.file, par.level + 1
        if par.f("plan"):
            from .model import resolve_link
            sub = resolve_link(par.f("plan"), self.vault, par.file)
            if sub:
                target_file, level = sub, 2
        if level > 6:
            raise OpError("Markdown only has six heading levels; push detail into a plan:: file")
        lines = self._lines(target_file)
        if after_node is not None:
            if after_node.file != target_file:
                raise OpError(f"Can't add after '{after}' ({after_node.id} is in {after_node.file}, not {target_file}): "
                              "the after node must be in the file the new task lands in")
            at = after_node.end
        elif target_file != par.file:
            at = len(lines)
        else:
            at = par.end
        while at > 0 and at <= len(lines) and lines[at - 1].strip() == "":
            at -= 1
        fields = {k: v for k, v in fields.items() if v not in (None, "", [])}
        local_fields: dict = {}
        if self._shared_plan:
            # per-machine keys of a new node go to the local notes too, never into the shared text
            from . import localnotes
            local_fields = {k: fields.pop(k) for k in list(fields) if k in localnotes.NODE_KEYS}
        base_id = slugify(fields.get("id") or title)
        if base_id in self.plan.nodes:
            k = 2
            while f"{base_id}-{k}" in self.plan.nodes:
                k += 1
            fields["id"] = f"{base_id}-{k}"
        for k in ("needs", "code"):
            if isinstance(fields.get(k), str):
                fields[k] = [x.strip() for x in fields[k].split(",") if x.strip()]
        new_id = fields.get("id") or base_id
        if self._shared_plan:
            self._forget_old_notes(new_id)
        block = _section_lines(title, level, fields, desc)
        lines[at:at] = block + ([""] if at < len(lines) and lines[at].strip() else [])
        self._put(target_file, lines)
        for k, v in local_fields.items():
            self.set_field(new_id, k, v)
        self.log.append(f"added '{title}' under {par.id}")
        return new_id

    def _forget_old_notes(self, nid: str) -> None:
        """A new node starts with no local notes: drop what a node that used to have id `nid` (removed,
        or re-id'd away) left under it. A later op in the same batch may still set them. The notes file
        is only written at commit()."""
        if nid in self._notes["nodes"]:
            op = ("drop", nid)
            _apply_note_op(self._notes, op)
            self._notes_ops.append(op)
            self._notes_dirty = True
            self._overlay_local(self.plan)

    def _move(self, nid: str, new_parent: str) -> None:
        n, p = self.node(nid), self.node(new_parent)
        if n.id == "root" or p.id == n.id:
            raise OpError("Can't move a section under itself")
        if n.id in self.plan.ancestors(p.id):
            raise OpError("Can't move a section inside one of its own tasks or sections")
        if n.file != p.file:
            raise OpError("Can't move between a plan and its plan:: sub-plan files; "
                          "use `into` to move to another plan")
        self.ensure_id(n.id)
        n = self.node(n.id)
        lines = self._lines(n.file)
        moved = _relevel(lines[n.line:n.end], (p.level + 1) - n.level)
        del lines[n.line:n.end]
        self.texts[n.file] = "\n".join(lines)
        self._reparse()
        p = self.node(p.id)
        lines = self._lines(p.file)
        at = p.end
        while at > 0 and lines[at - 1].strip() == "":
            at -= 1
        lines[at:at] = [""] + moved
        self._put(p.file, lines)
        self.log.append(f"{n.id} moved under {p.id}")

    # -- moving between plans --------------------------------------------------
    def _resolve_plan_file(self, into: str) -> str:
        return resolve_plan_file(self.vault, into, self.plan_path)

    def _open_target(self, rel: str) -> Plan:
        """Load the second plan into this edit session: hash-guarded like the first, committed with it."""
        tp = load_plan(self.vault, rel, reader=self.texts.get)
        self._pre.setdefault(rel, tp)     # first open is the pre-batch state
        shared = set(tp.files) & set(self.plan.files)
        if shared:
            raise OpError(f"{rel} and {self.plan_path} share files ({', '.join(sorted(shared))}); "
                          "move within the plan instead")
        cur = {f: sha((self.vault / f).read_text(encoding="utf-8")) for f in tp.files}
        if self.base:
            stale = [f for f, h in self.base.items() if f in cur and cur[f] != h]
            if stale:
                raise Conflict(f"Changed on disk since you read it: {', '.join(stale)}. Re-read and retry.")
        for f, t in tp.files.items():
            self.texts.setdefault(f, t)
            self._opened.setdefault(f, t)
        return tp

    def _move_across(self, nid: str, new_parent: str, into: str) -> None:
        """Cut a section (with its children) from this plan and paste it under `new_parent` of plan `into`."""
        src = self.plan
        n = self.node(nid)
        if n.id == "root":
            raise OpError("Can't move the plan root")
        rel = self._resolve_plan_file(into)
        tp = self._open_target(rel)
        if rel not in self.targets:
            self.targets.append(rel)
        if new_parent not in tp.nodes:
            r = resolve_need(tp, new_parent)
            if not r:
                raise OpError(f"No node '{new_parent}' in {rel}")
            new_parent = r
        tpar = tp.nodes[new_parent]
        if tpar.file != rel:
            raise OpError(f"'{new_parent}' keeps its children in {tpar.file}; name that file in `into`")
        subtree = [x for x in src.walk(n.id)]
        if any(x.file != n.file for x in subtree):
            raise OpError(f"'{n.id}' has children in a plan:: sub-plan file; move those by hand first")
        # refuse before touching anything: every moved id must be free in the target
        clash = sorted(x.id for x in subtree if x.id in tp.nodes)
        if clash:
            raise OpError(f"{rel} already has id(s): {', '.join(clash)}. "
                          "Free an id there first (op rename with a new id) and retry.")
        # needs:: that cross the cut are reported once by finish(), for the batch's final state:
        # both ends of a need may move in the same batch and land fine together

        # pin ids on the node and every descendant so links to them survive the move and the re-level
        for x in subtree:
            self.ensure_id(x.id)
        src = self.plan
        n = self.node(n.id)
        shift = (tpar.level + 1) - n.level
        chunk = _relevel(self._lines(n.file)[n.line:n.end], shift)
        while chunk and chunk[-1].strip() == "":
            chunk.pop()
        # cut from the source plan
        lines = self._lines(n.file)
        del lines[n.line:n.end]
        self._put(n.file, lines)
        # paste under the parent in the target plan
        tlines = self.texts[rel].split("\n")
        tp = load_plan(self.vault, rel, reader=self.texts.get)
        tpar = tp.nodes[new_parent]
        at = tpar.end
        while at > 0 and tlines[at - 1].strip() == "":
            at -= 1
        tlines[at:at] = [""] + chunk + ([""] if at < len(tlines) and tlines[at].strip() else [])
        self.texts[rel] = "\n".join(tlines)
        self.touched.add(rel)
        self.log.append(f"{n.id} moved to {rel} under {new_parent} ({len(subtree)} node(s))")

    def _merge(self, op: dict) -> None:
        """Merge this whole plan into plan `into`: every top-level section moves under `parent`
        (a node of `into`) and the source plan is marked `superseded_by: <into>` in frontmatter.
        Merging two versions of a plan by hand: root can't be moved, so merging meant listing every H2 by
        hand; this is those moves in one op, with the same collision, re-level and needs
        behaviour each one has on its own. An id the target already has is not refused: the
        source node is re-id'd to `<source-slug>-<id>` (id:: pinned, needs:: re-pointed) in the
        same revision, so the moves below land on free ids; a new id that itself is taken
        gets a numeric suffix. Source tasks titled like a target task are reported in
        `self.duplicates` -- possible duplicates, nothing is changed."""
        into = op.get("into")
        if not into or not op.get("parent"):
            raise OpError("merge needs `into` (the plan the sections move into) and `parent` (a section there)")
        rel = self._resolve_plan_file(into)
        if rel == self.plan_path:
            raise OpError("Can't merge a plan into itself")
        tp = self._open_target(rel)
        if rel not in self.targets:
            self.targets.append(rel)
        parent = op.get("parent")
        if parent not in tp.nodes:
            r = resolve_need(tp, parent)
            if not r:
                raise OpError(f"No node '{parent}' in {rel}")
            parent = r
        tpar = tp.nodes[parent]
        if tpar.file != rel:
            raise OpError(f"'{parent}' keeps its children in {tpar.file}; name that file in `into`")
        tops = [nid for nid, n in self.plan.nodes.items() if n.parent == "root"]
        moving = {x.id for nid in tops for x in self.plan.walk(nid)}
        # every id the target already has gets a source-slug prefix (the slug of this plan's
        # file name) instead of refusing: the source node is re-id'd above so the move lands
        # free; the new id must be free in the target and in the source itself, so a clash of
        # the renamed form gets a numeric suffix
        taken = set(tp.nodes) | set(self.plan.nodes)
        slug = slugify(Path(self.plan_path).stem)
        renamed = {}
        for old_id in sorted(moving & set(tp.nodes)):
            new_id = f"{slug}-{old_id}"
            k = 2
            while new_id in taken:
                new_id = f"{slug}-{old_id}-{k}"
                k += 1
            taken.add(new_id)
            renamed[old_id] = new_id
            self._reid(old_id, new_id)
            self.log.append(f"merged into {rel}: {old_id} re-id'd to {new_id} (the target already has {old_id})")
        # report, without changing anything, source tasks whose title equals a target task's
        # title: possible duplicates the owner can drop one of
        target_titles = {}
        for nid, n in tp.nodes.items():
            if nid != "root":
                target_titles.setdefault(n.title, []).append(nid)
        for nid, n in self.plan.nodes.items():
            if nid != "root" and n.title in target_titles:
                self.duplicates.append({"title": n.title, "source": nid,
                                        "target": sorted(target_titles[n.title])})
        self.duplicates.sort(key=lambda d: (d["title"], d["source"]))
        for nid in tops:
            self._move_across(renamed.get(nid, nid), parent, rel)
        self.set_meta("superseded_by", rel)
        self.log.append(f"merged {len(tops)} top-level section(s) into {rel} under {parent} "
                        "(this plan is now superseded_by it)")

    def finish(self) -> None:
        """Cross-plan needs warnings, computed once for the batch's final state.

        Judging per move warned about needs whose other end moved in the same batch and landed
        fine; the end state decides instead. A need is flagged only when, at the end of the
        batch, it no longer points at the node it pointed at when the batch began: the two
        ends ended up in different plans (its needs:: dangles), or its token resolves to a
        different node than the one it meant. Within-plan moves can't produce these (needs
        are plan-local), and needs that already dangled before the batch stay silent. Node
        identity is carried through renames in the batch, so a rename-then-move still warns."""
        if self._finished or not self.targets:
            return
        self._finished = True
        involved = [self.plan_path, *self.targets]
        post = {self.plan_path: self.plan}
        for rel in self.targets:
            post[rel] = load_plan(self.vault, rel, reader=self.texts.get)
        # which plan holds each id, at the start of the batch and in its final state
        pre_owners, post_owners = {}, {}
        for p in involved:
            pl = self._pre.get(p)
            if pl is not None:
                for nid in pl.nodes:
                    pre_owners.setdefault(nid, []).append(p)
        for p in involved:
            for nid in post[p].nodes:
                post_owners.setdefault(nid, []).append(p)
        rev_renamed = {v: k for k, v in self._renamed.items()}
        renamed_images = set(self._renamed.values())

        def start_id(fid: str) -> str:
            """The node's id at the start of the batch, walking the batch's renames backwards."""
            seen = set()
            while fid in rev_renamed and fid not in seen:
                seen.add(fid)
                fid = rev_renamed[fid]
            return fid

        def end_id(sid: str) -> str:
            """The node's id in the final state, walking the batch's renames forwards."""
            seen = set()
            while sid in self._renamed and sid not in seen:
                seen.add(sid)
                sid = self._renamed[sid]
            return sid

        for p in involved:
            cur, then = post[p], self._pre.get(p)
            if then is None:
                continue
            for n in cur.nodes.values():
                if n.id == "root":
                    continue
                sid = start_id(n.id)
                if sid in then.nodes:
                    q = p                                # the plan the needer started the batch in
                else:
                    q = next((x for x in involved
                              if x in self._pre and sid in self._pre[x].nodes), None)
                if q is None:
                    continue                            # new in the batch: nothing it used to point at
                for tok in n.fl("needs"):
                    old = resolve_need(self._pre[q], tok)
                    if old is None:
                        # the token was re-pointed mid-batch (a rename): walk it back through
                        # the batch's renames to the node it pointed at when the batch began
                        # (re-pointed tokens carry the new id verbatim, so any needer works)
                        old = start_id(tok)
                        if old not in self._pre[q].nodes:
                            old = None
                    if old is None:
                        continue                        # already dangled before the batch
                    old_end = end_id(old)               # the same node's id in the final state
                    new = resolve_need(cur, tok)
                    if new is not None:
                        # the same node it meant: one plan throughout, or both ends moved
                        # q -> p with the id unambiguous on each side (an id the target plan
                        # also held before the batch is a different node, not the one it meant)
                        # -- unless the batch renamed the node it meant to that id (a merge
                        # that re-id'd a clashing id, moving it here): the end node is then
                        # the renamed form of the pre-batch node the needer pointed at
                        same = new == old_end and (
                            p == q
                            or (len(pre_owners.get(old, ())) == 1 and post_owners.get(old_end, []) == [p])
                            or (new in renamed_images and start_id(new) == old
                                and q == self.plan_path))
                        if not same:
                            self.warnings.append(
                                f"{n.id} needs '{tok}' ({old} in {q}); in {p} that now resolves to a "
                                f"different item ({new}), not the one it meant")
                        continue
                    # dangles now: where did the node it meant end up?
                    post_o = post_owners.get(old_end, [])
                    if not post_o:
                        continue                        # removed in the batch
                    if q in post_o:
                        self.warnings.append(
                            f"{n.id} needs '{tok}' ({old} in {q}), which stayed behind: "
                            f"its needs:: now dangles (cross-plan needs aren't supported)")
                    else:
                        # name the node by the id it carries in the final state (a rename in
                        # the batch may have re-id'd it, and that is what the file holds now)
                        self.warnings.append(
                            f"{n.id} needs {old_end}, which moved to {post_o[0]}: its needs:: now dangles "
                            f"(cross-plan needs aren't supported; unlink or restructure)")

    def _write_local(self) -> None:
        """Write this machine's notes for a shared plan, after the plan files exist on disk.

        The changes are held in memory through the batch and replayed in their own order onto the notes
        as they are on disk now, under the plan's lock, then saved in one write, so a swap of ids, a
        chain of renames or a rename onto a vacated id all land together and another process's notes
        written meanwhile are kept. Nothing is written for a dry run or a batch that failed before
        commit. On a failure the notes file is put back as it was before this batch touched it.
        """
        if not self._shared_plan or not self._notes_dirty:
            return
        from . import localnotes, shared
        p = localnotes.notes_path(self.plan_path)
        try:
            had = p.read_text(encoding="utf-8") if p.is_file() else None
        except OSError:
            had = None
        try:
            with shared.locked(self.plan_path):
                data = localnotes.load(self.plan_path)
                for op in self._notes_ops:
                    _apply_note_op(data, op)
                localnotes._save(self.plan_path, data)
        except BaseException:
            try:
                if had is None:
                    p.unlink(missing_ok=True)
                else:
                    _write_atomic(p, had)
            except OSError:
                pass
            raise
        self._notes_dirty = False

    def commit_notes(self) -> None:
        """Write the local notes this batch holds. For a shared plan this waits until the push lands."""
        self._write_local()

    def restore_files(self) -> None:
        """Put every file this batch wrote back as it was opened (when a shared push does not land)."""
        for f in self.touched:
            try:
                _write_atomic(self.vault / f, self._opened_exact.get(f, self._opened[f]))
            except OSError:
                pass

    def commit(self, write_notes: bool = True) -> dict:
        """Write every touched file, or none: all hashes are checked first, then the target file is written
        before the source (a crash in between duplicates a section rather than losing it). On a shared plan
        the held local notes are written after the files, so a failed batch leaves neither changed; with
        `write_notes` False the caller writes them later, once a shared push has landed."""
        order = sorted(self.touched, key=lambda f: (f in self.plan.files, f))
        for f in order:
            disk = (self.vault / f).read_text(encoding="utf-8")
            if sha(disk) != sha(self.plan_files_at_open(f)):
                raise Conflict(f"{f} changed on disk during the edit. Nothing written.")
        done: list[str] = []
        try:
            for f in order:
                _write_atomic(self.vault / f, self.final_text(f))
                done.append(f)
            if write_notes:
                self._write_local()
        except BaseException:
            for f in done:  # best-effort restore of what was already replaced
                try:
                    _write_atomic(self.vault / f, self.plan_files_at_open(f))
                except OSError:
                    pass
            raise
        return {"written": sorted(self.touched), "log": self.log, "warnings": self.warnings, "targets": self.targets}

    def plan_files_at_open(self, f: str) -> str:
        return self._opened[f]

    def final_text(self, f: str) -> str:
        """What commit writes for `f`: one trailing newline, blank runs collapsed."""
        return _collapse_blank_runs(self.texts[f].rstrip("\n") + "\n")

    def changes(self) -> list[dict]:
        """The revision's text: per touched file (target plans first, as written), before/after hash, line
        hunks (what `journal.unapply` reverses) and the sections they fall in with their before/after text."""
        out = []
        old = {p: load_plan(self.vault, p, reader=self._opened.get) for p in [self.plan_path, *self.targets]}
        new = {p: load_plan(self.vault, p, reader=lambda f: self.final_text(f) if f in self.touched else self.texts.get(f))
               for p in old}
        for f in sorted(self.touched, key=lambda f: (f in self.plan.files, f)):
            before, after = self._opened[f], self.final_text(f)
            if before == after:
                continue
            out.append({"file": f, "before_hash": journal.text_hash(before), "after_hash": journal.text_hash(after),
                        "hunks": journal.hunks_between(before, after),
                        "sections": _changed_sections(f, old, new)})
        return out


def _apply_note_op(data: dict, op: tuple) -> None:
    """Apply one held notes change to a notes dict `{"meta": {...}, "nodes": {...}}`.

    `("meta", key, value)`, `("node", id, key, value)`, `("rename", old, new)` or `("drop", id)`. A
    `value` of None removes the key, and an emptied node entry goes too. A rename drops whatever was
    kept under `new` and puts `old`'s notes there (nothing when `old` had none), applied in the
    order the batch made them so a swap or a re-used id moves the right notes.
    """
    kind = op[0]
    meta, nodes = data["meta"], data["nodes"]
    if kind == "meta":
        _, key, val = op
        if val is None:
            meta.pop(key, None)
        else:
            meta[key] = val
    elif kind == "node":
        _, nid, key, val = op
        cur = nodes.get(nid) or {}
        if val is None:
            cur.pop(key, None)
            if cur:
                nodes[nid] = cur
            else:
                nodes.pop(nid, None)
        else:
            cur[key] = val
            nodes[nid] = cur
    elif kind == "rename":
        _, old, new = op
        if old != new:
            moved = nodes.pop(old, None)
            nodes.pop(new, None)
            if moved:
                nodes[new] = moved
    elif kind == "drop":
        nodes.pop(op[1], None)


def resolve_plan_file(vault: Path, into: str, from_file: str = "") -> str:
    """`into` (vault-relative path with or without .md, or a [[wikilink]]) -> vault-relative plan file."""
    vault = Path(vault)
    raw = str(into).strip()
    rel = None
    if raw.startswith("[["):
        rel = resolve_link(raw, vault, from_file)
    else:
        cand = vault / (raw if raw.endswith(".md") else raw + ".md")
        try:
            inside = cand.resolve().relative_to(vault.resolve())
        except ValueError:
            raise OpError(f"'into' must be a plan inside the vault: {raw}") from None
        if cand.is_file():
            rel = str(inside)
    if not rel:
        raise OpError(f"No plan at '{raw}' (use the vault-relative path of the target plan)")
    return rel


def target_plans(vault: Path, plan_path: str, ops: list[dict]) -> list[str]:
    """Other plans that cross-plan moves, a whole-plan merge or an undo in `ops` will write (in order, no repeats)."""
    out: list[str] = []
    for op in ops:
        if not isinstance(op, dict):
            continue
        kind = op.get("op")
        if kind in ("move", "merge") and op.get("into"):
            rel = resolve_plan_file(vault, op["into"], plan_path)
            if rel != plan_path and rel not in out:
                out.append(rel)
        elif kind == "undo":
            # An undo reverses a revision's hunks in every file that revision wrote, including another plan
            # (a cross-plan move or merge). Those files are the other plans this batch will write.
            try:
                e = journal.find_revision(plan_path, str(op.get("rev") or ""))
            except journal.RevisionError as exc:
                raise OpError(str(exc)) from None
            own = set(load_plan(vault, plan_path).files)
            for g in e.get("files") or []:
                f = g.get("file") if isinstance(g, dict) else None
                if f and f != plan_path and f not in own and f not in out:
                    out.append(f)
    return out


def _relevel(chunk: list[str], shift: int) -> list[str]:
    """Shift every real heading in `chunk` by `shift` levels (not lines inside fenced code)."""
    if not shift:
        return list(chunk)
    out, fenced = [], False
    for ln in chunk:
        if FENCE_RE.match(ln):
            fenced = not fenced
        elif not fenced:
            m = HEADING_RE.match(ln)
            if m:
                lvl = len(m.group(1)) + shift
                if not 1 <= lvl <= 6:
                    raise OpError("Move would exceed six heading levels")
                ln = "#" * lvl + ln[len(m.group(1)):]
        out.append(ln)
    return out


def _collapse_blank_runs(text: str) -> str:
    out, blank = [], 0
    for ln in text.split("\n"):
        if ln.strip() == "":
            blank += 1
            if blank > 1:
                continue
        else:
            blank = 0
        out.append(ln)
    return "\n".join(out)


def _load_from_texts(vault: Path, plan_path: str, texts: dict[str, str]) -> Plan:
    return load_plan(vault, plan_path, reader=texts.get)


def batch_reason(ops: list[dict]) -> str:
    """Why this batch was made: the ops' `reason` values, each once, in order."""
    seen: list[str] = []
    for op in ops:
        r = str(op.get("reason") or "").strip() if isinstance(op, dict) else ""
        if r and r not in seen:
            seen.append(r)
    return "; ".join(seen)


def _node_text(plan: Plan, nid: str, f: str) -> str:
    n = plan.nodes[nid]
    return "\n".join(plan.files[f].split("\n")[n.line:n.body_end]).rstrip("\n")


def _changed_sections(f: str, old: dict[str, Plan], new: dict[str, Plan]) -> list[dict]:
    """Nodes of file `f` whose own text (heading, fields, description; children are their own entries)
    differs between the plans as opened and as written. before/after is None where the node didn't exist."""
    def texts(plans: dict[str, Plan]) -> dict[str, tuple[str, str]]:
        out = {}
        for p in plans.values():
            if f in p.files:
                for nid, n in p.nodes.items():
                    if n.file == f:
                        out[nid] = (n.title, _node_text(p, nid, f))
        return out
    a, b = texts(old), texts(new)
    order = [nid for p in new.values() for nid in p.nodes if nid in b] + [nid for nid in a if nid not in b]
    return [{"id": nid, "title": (b.get(nid) or a[nid])[0], "before": (a.get(nid) or (None, None))[1],
             "after": (b.get(nid) or (None, None))[1]}
            for nid in dict.fromkeys(order) if a.get(nid, (0, None))[1] != b.get(nid, (0, None))[1]]


def _edited(vault: Path, plan_path: str, ops: list[dict], base: dict[str, str] | None) -> Editor:
    if any(isinstance(o, dict) and o.get("op") == "undo" for o in ops) and len(ops) > 1:
        raise OpError("An undo is a batch of its own: send it without other ops")
    ed = Editor(vault, plan_path, base)
    for op in ops:
        ed.apply(op)
    ed.finish()        # cross-plan needs warnings, once for the batch's final state
    return ed


def _batch_result(ed: Editor, plan_path: str, ops: list[dict], diff: str, changes: list[dict],
                  plans: list[str]) -> dict:
    return {"written": sorted(ed.touched), "log": ed.log, "warnings": ed.warnings, "targets": ed.targets,
            "diff": diff, "duplicates": ed.duplicates,
            "revision": journal.new_rev_id(plan_path, ops), "reason": batch_reason(ops), "changes": changes,
            "plans": plans, "undoes": ed.undoes}


def apply_ops(vault: Path, plan_path: str, ops: list[dict], base: dict[str, str] | None = None,
              dry_run: bool = False) -> dict:
    ed = _edited(vault, plan_path, ops, base)
    diff = _diff(ed._opened, ed.texts, ed.touched)
    changes = ed.changes()
    plans = [plan_path, *ed.targets]
    if dry_run:
        return {"dry_run": True, "diff": diff, "log": ed.log, "warnings": ed.warnings,
                "duplicates": ed.duplicates,
                "would_write": sorted(ed.touched), "targets": ed.targets, "changes": changes,
                "reason": batch_reason(ops), "undoes": ed.undoes}
    ed.commit()
    return _batch_result(ed, plan_path, ops, diff, changes, plans)


def apply_ops_holding_notes(vault: Path, plan_path: str, ops: list[dict],
                            base: dict[str, str] | None = None) -> tuple[dict, Editor]:
    """Apply ops and write the plan files, holding any local notes for the caller to write later.

    Used for a shared plan: the notes move only once the pushed text has landed. The returned editor's
    `commit_notes()` writes them after a winning push; `restore_files()` puts the files back when it didn't.
    """
    ed = _edited(vault, plan_path, ops, base)
    diff = _diff(ed._opened, ed.texts, ed.touched)
    changes = ed.changes()
    plans = [plan_path, *ed.targets]
    ed.commit(write_notes=False)
    return _batch_result(ed, plan_path, ops, diff, changes, plans), ed


def _diff(before: dict[str, str], after: dict[str, str], touched: set[str]) -> str:
    import difflib
    out = []
    for f in sorted(touched):
        out.extend(difflib.unified_diff(before[f].split("\n"), after[f].split("\n"),
                                        fromfile=f, tofile=f, lineterm="", n=1))
    return "\n".join(out)
