"""What is only true on one machine, kept per shared plan.

A shared plan file is the same text on both people's machines, so values that belong to one person (the
repo path, the Kanban board, the card and worktree on this machine) live beside the plan instead, in
`paths.state_dir()/shared/<sha1 of the plan's path, 12 chars>.json` as `{"meta": {...}, "nodes": {...}}`.

`lay_over` puts those local values onto a shared plan after it is parsed: it first removes the
plan-level `META_KEYS` settings and each node's `card::` and `worktree::` lines from the shared text, then
puts this machine's values in. A `repo::` line on a section or task is left as written. Anything else
kept in the notes is left out of the plan, and anything else in the shared text (workspace, land, test,
setup, rebuild, generated, custom fields) stays shared. A plan that is not registered as shared is never
changed. Writes are atomic and serialized across processes under the plan's shared lock.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import TYPE_CHECKING

from . import ops, paths, shared

if TYPE_CHECKING:  # avoid model -> localnotes -> shared -> model at import time
    from .model import Plan

NODE_KEYS = ("card", "worktree")
META_KEYS = ("repo", "repo_host", "board", "assignee", "reviewer", "reviewer_light", "reviewer_heavy",
             "critic", "planner", "spec_writer", "agent_profile", "researcher_profile", "lessons_profile",
             "builder_model", "builder_provider", "autonomy", "autosend", "flow", "parallel", "notify",
             "commit_on_accept")


def _rel_key(rel: str) -> str:
    return hashlib.sha1(rel.encode("utf-8")).hexdigest()[:12]


def notes_path(rel: str) -> Path:
    """The notes file for one shared plan: `state_dir()/shared/<sha1 of rel, 12 chars>.json`."""
    return paths.state_dir() / "shared" / f"{_rel_key(rel)}.json"


def _value(value) -> str:
    if value is None:
        return ""
    return value.strip() if isinstance(value, str) else str(value).strip()


def load(rel: str) -> dict:
    """The notes kept for `rel`: `{"meta": {...}, "nodes": {id: {...}}}`; empty when none are saved."""
    p = notes_path(rel)
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"meta": {}, "nodes": {}}
    if not isinstance(data, dict):
        return {"meta": {}, "nodes": {}}
    meta = data.get("meta")
    nodes = data.get("nodes")
    return {
        "meta": dict(meta) if isinstance(meta, dict) else {},
        "nodes": {str(k): dict(v) for k, v in nodes.items() if isinstance(v, dict)} if isinstance(nodes, dict) else {},
    }


def _save(rel: str, data: dict) -> None:
    p = notes_path(rel)
    p.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps({"meta": data.get("meta") or {}, "nodes": data.get("nodes") or {}},
                      indent=2, sort_keys=True) + "\n"
    ops._write_atomic(p, text)


def set_meta(rel: str, key: str, value) -> None:
    """Set one plan-level local value; an empty value removes the key."""
    key = str(key)
    with shared.locked(rel):
        data = load(rel)
        v = _value(value)
        if v:
            data["meta"][key] = v
        else:
            data["meta"].pop(key, None)
        _save(rel, data)


def set_node(rel: str, nid: str, key: str, value) -> None:
    """Set one node's local value; an empty value removes the key."""
    nid, key = str(nid), str(key)
    with shared.locked(rel):
        data = load(rel)
        node = data["nodes"].setdefault(nid, {})
        v = _value(value)
        if v:
            node[key] = v
        else:
            node.pop(key, None)
        _save(rel, data)


def rename(rel: str, old: str, new: str) -> None:
    """Move the notes kept for node `old` to node `new`; nothing to do when `old` has no notes."""
    old, new = str(old), str(new)
    if old == new:
        return
    with shared.locked(rel):
        data = load(rel)
        if old not in data["nodes"]:
            return
        data["nodes"][new] = data["nodes"].pop(old)
        _save(rel, data)


def lay_over(plan: "Plan") -> "Plan":
    """Put this machine's notes on a shared plan, dropping the shared text's own per-machine values.

    For a shared plan only. The plan-level values in META_KEYS and each node's card and worktree are
    removed from the shared text first, so an older shared plan's own repo, board, card and worktree are
    ignored. A `repo::` line on a section or task is left as written. Then the local values in the notes
    are put into `plan.meta` and each node's `fields`. Other notes are ignored and `plan.files` stays the
    exact text on disk.
    """
    if shared.entry(plan.path) is None:
        return plan
    notes = load(plan.path)

    for key in META_KEYS:
        plan.meta.pop(key, None)
    for node in plan.nodes.values():
        for key in NODE_KEYS:
            node.fields.pop(key, None)

    for key in META_KEYS:
        v = _value(notes["meta"].get(key))
        if v:
            plan.meta[key] = v
    for nid, nd in notes["nodes"].items():
        node = plan.nodes.get(nid)
        if node is None:
            continue
        for key in NODE_KEYS:
            v = _value(nd.get(key))
            if v:
                node.fields[key] = [v]
    return plan
