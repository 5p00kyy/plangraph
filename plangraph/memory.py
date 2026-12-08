"""Plan memory: handoff notes the engine writes, and repo-card lessons the owner approves.

Handoff notes are the plan's working memory ("plan memory is a few KB that fit in the brief").
When a node lands, the engine — not the worker — writes a note from the worker's report:
what was done, keyed to the node's `code::` anchors, with a source (the landed commit and the
card, from the `factory.landed` journal event) and a date. A note only survives while the files
it describes are unchanged: when any of its files changes since the note was written, the note
is superseded and dropped. `upstream_notes` / `brief_section` give the next task the fresh
notes from the finished nodes it needs directly; the engine's landing hook is `on_landed`,
fed the `factory.landed` journal entry and the worker's report text.

Repo cards: a lesson the reviewer kept (journaled `lesson.proposed`) is a proposal, not a fact.
Retro lists the pending ones (`retro.lessons`), and nothing is written without the owner's
approval: `approve_lesson` appends the lesson to the plan's repo card under Known pitfalls
and journals `lesson.approved`; `decline_lesson` journals `lesson.declined` and writes nothing.

Notes and the repo card live under the journal dir (the engine's own writable area):
`<journal dir>/notes/<plan>/` and `<journal dir>/repo-cards/<plan>.md` — never in the vault,
the plan file, the Kanban or the repo's git tree (the plan does not decide what is written
into a repo). A builder reads the repo card only if a later change adds it to the brief;
today the brief carries the upstream notes (`brief_section`).

The engine wires this in: `factory` calls `on_landed` after each `factory.landed` journal
entry (with the worker's report from the card), `service.accept` does the same for an owner
accept, and `service.brief` appends `brief_section` after "Builds on". The hook is wrapped so
it can never block a landing.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import time
from pathlib import Path

from . import journal, model, service as svc

NOTE_VERSION = 1
NOTE_MAX = 2000        # chars of the worker's report kept in one note: plan memory is a few KB
REPO_CARD_DIR = "repo-cards"   # under the journal dir: the card is engine-owned, not in the repo
PITFALLS_HEADER = "## Known pitfalls"
_APPROVED_KEEP = 10    # how many recent approvals retro's report shows


# ------------------------------------------------------------------- notes ---
def notes_dir(rel: str) -> Path:
    """Where the plan's handoff notes live: `<journal dir>/notes/<plan slug>/` (engine-owned)."""
    return journal.journal_dir() / "notes" / model.slugify(rel)


def note_path(rel: str, nid: str) -> Path:
    return notes_dir(rel) / f"{model.slugify(nid)}.json"


def _anchor_path(anchor: str) -> str | None:
    """The repo-relative path one `code::` anchor points at from this plan's repo.

    `new::` marks a file the node creates (still a plain relative path). A `repo::` anchor
    belongs to another repo: it cannot be checked from here, so it is unchecked."""
    a = str(anchor or "").strip()
    if a.startswith("repo::"):
        return None
    return a[len("new::"):] if a.startswith("new::") else a


def _digest(repo: Path | None, rel_path: str | None) -> str | None:
    """sha256 of the anchor's current content; None when it is absent or cannot be checked."""
    if repo is None or not rel_path:
        return None
    p = Path(rel_path)
    p = p if p.is_absolute() else repo / p
    try:
        return hashlib.sha256(p.read_bytes()).hexdigest()
    except OSError:
        return None


def _atomic_write(path: Path, text: str) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text)
    os.replace(tmp, path)


def record_handoff(rel: str, nid: str, report: str, *, files: list[str] | None = None,
                   title: str | None = None, repo: str | None = None, ts: float | None = None,
                   source: dict | None = None, actor: str = "engine") -> dict:
    """Write the node's handoff note from a worker's report. Re-landing replaces the note."""
    plan = svc.load_plan(svc.VAULT, rel)
    n = plan.nodes.get(nid)
    if n is None:
        raise ValueError(f"{nid}: no such task in {rel}")
    if files is None:
        files = [a for a in n.fl("code")]
    if repo is None:
        repo = model.effective_repo(plan, nid) or None
    r = Path(repo).expanduser() if repo else None
    digest: dict[str, str | None] = {}
    for a in files:
        p = _anchor_path(a)
        digest[a] = _digest(r, p) if p else None
    t = float(ts or time.time())
    report = str(report or "").strip()
    if len(report) > NOTE_MAX:
        report = report[: NOTE_MAX - 1].rstrip() + "…"
    note = {
        "v": NOTE_VERSION, "node": nid, "title": (title or n.title or nid), "plan": rel,
        "files": [str(a) for a in files], "digest": digest, "report": report,
        "ts": t, "time": time.strftime("%Y-%m-%d %H:%M %z", time.localtime(t)),
        "source": dict(source or {}), "actor": actor,
    }
    p = note_path(rel, nid)
    p.parent.mkdir(parents=True, exist_ok=True)
    _atomic_write(p, json.dumps(note, indent=1, ensure_ascii=False) + "\n")
    return note


def read_note(rel: str, nid: str) -> dict | None:
    """The node's handoff note, or None when there is none (or it is unreadable)."""
    try:
        return json.loads(note_path(rel, nid).read_text())
    except (OSError, json.JSONDecodeError):
        return None


def stale_files(note: dict, repo: str | None) -> list[str]:
    """The note's files that changed since it was written (modified, or appeared, or vanished)."""
    r = Path(repo).expanduser() if repo else None
    out = []
    for a, d in (note.get("digest") or {}).items():
        p = _anchor_path(a)
        if (cur := _digest(r, p) if p else None) != d:
            out.append(a)
    return out


def fresh_note(rel: str, nid: str, repo: str | None = None) -> dict | None:
    """The node's note if its files are unchanged since it was written.

    A stale note is superseded and dropped: the note file is removed, so the plan never
    carries a note the files have outgrown. `repo` defaults to the node's effective repo."""
    note = read_note(rel, nid)
    if note is None:
        return None
    if repo is None:
        plan = svc.load_plan(svc.VAULT, rel)
        repo = model.effective_repo(plan, nid) or None
    if stale_files(note, repo):
        note_path(rel, nid).unlink(missing_ok=True)
        return None
    return note


def upstream_notes(rel: str, nid: str, repo: str | None = None) -> list[dict]:
    """Fresh handoff notes from the finished nodes that `nid` needs directly (its leaf deps)."""
    v = svc.view(rel, overlays=False)
    by = {x["id"]: x for x in v["nodes"]}
    out = []
    for up in v["leaf_deps"].get(nid, []):
        n = by.get(up)
        if not n or n["eff"] != "done":
            continue
        note = fresh_note(rel, up, repo=repo)
        if note:
            out.append(note)
    return out


def brief_section(rel: str, nid: str, repo: str | None = None) -> str | None:
    """The `## Upstream notes` block a brief for `nid` should carry: None when nothing is fresh."""
    notes = upstream_notes(rel, nid, repo)
    if not notes:
        return None
    out = ["## Upstream notes",
           "What finished upstream work left behind (the engine wrote these from the workers' "
           "reports; a note drops when its files change)."]
    for note in notes:
        src = note.get("source") or {}
        bits = [b for b in (f"card {src['card']}" if src.get("card") else "",
                            f"commit {src['commit']}" if src.get("commit") else "") if b]
        head = f"- {note.get('title') or note.get('node')} [{note.get('node')}]"
        if bits:
            head += ": " + ", ".join(bits)
        head += f" (landed {note.get('time') or '?'})"
        out.append(head)
        out.append("\n".join("  " + line for line in (note.get("report") or "").splitlines()))
    return "\n".join(out)


def on_landed(event: dict, report: str | None = None) -> dict | None:
    """The engine's landing hook: a `factory.landed` journal entry (or an owner accept,
    `owner.action` with action accept) plus the worker's report becomes the node's handoff
    note. Returns the note, or None when there is nothing to record (not a landing, or no
    report text)."""
    kind = str(event.get("kind") or "")
    owner = kind == "owner.action" and event.get("action") == "accept"
    if (kind != "factory.landed" and not owner) or not event.get("node") or not event.get("plan"):
        return None
    text = str(report or "").strip()
    if not text:
        return None
    source = {k: event.get(k) for k in ("card", "commit", "tier") if event.get(k)}
    source = {"kind": "owner.accept" if owner else "factory.landed", **source}
    return record_handoff(event["plan"], event["node"], text,
                          ts=float(event["ts"]) if event.get("ts") else None,
                          source=source, actor=str(event.get("actor") or "engine"))


def note_landing(event: dict | None, card: str | None = None) -> dict | None:
    """What the engine calls after it journals a landing: reads the worker's report from the
    card and writes the handoff note. It can never block or fail a landing: every error is
    swallowed (the note is a convenience, the landing is the fact)."""
    try:
        if not event:
            return None
        from . import factory   # lazily: factory imports service, which a brief imports us from
        report = factory.card_text(card) if card else ""
        return on_landed(event, report)
    except Exception:  # noqa: BLE001
        return None


# ------------------------------------------------------------------- repo cards ---
def _norm(s: str) -> str:
    return re.sub(r"\s+", " ", str(s or "")).strip().casefold()


def lesson_id(lesson: str) -> str:
    """Stable identity for a lesson: same wording (ignoring case and spacing) is the same lesson."""
    return "lc-" + hashlib.sha1(_norm(lesson).encode()).hexdigest()[:8]


def repo_card_path(rel: str) -> Path | None:
    """The plan's repo card: `<journal dir>/repo-cards/<plan slug>.md` (engine-owned, never in
    the repo's git tree), or None when the plan names no repo (it has nothing to be a card of)."""
    plan = svc.load_plan(svc.VAULT, rel)
    r = str(plan.meta.get("repo") or "").strip()
    return journal.journal_dir() / REPO_CARD_DIR / f"{model.slugify(rel)}.md" if r else None


def lesson_events(rel: str) -> list[dict]:
    """Every repo-card lesson the journal carries: proposed (a reviewer kept it), approved, declined."""
    out = []
    for e in journal.read_entries(rel):
        k = journal.kind_of(e)
        if k in ("lesson.proposed", "lesson.approved", "lesson.declined") and e.get("lesson"):
            out.append({"state": k.split(".", 1)[1], "lesson": str(e["lesson"]),
                        "ref": lesson_id(e["lesson"]), "node": e.get("node"), "card": e.get("card"),
                        "ts": float(e.get("ts") or 0), "actor": e.get("actor"),
                        "who": journal.who_label(e.get("actor"))})
    return out


def proposed_lessons(rel: str) -> list[dict]:
    """Proposed lessons the owner has not decided yet (in journal order, deduplicated)."""
    decided = {x["ref"] for x in lesson_events(rel) if x["state"] in ("approved", "declined")}
    seen: set[str] = set()
    out = []
    for x in lesson_events(rel):
        if x["state"] != "proposed" or x["ref"] in decided or x["ref"] in seen:
            continue
        seen.add(x["ref"])
        out.append(x)
    return out


def lessons(rel: str) -> dict:
    """Retro's repo-card proposal: what is pending for the owner, recent approvals, the card's path."""
    ev = lesson_events(rel)
    return {"plan": rel, "proposed": proposed_lessons(rel),
            "approved": [x for x in ev if x["state"] == "approved"][-_APPROVED_KEEP:],
            "card": str(p) if (p := repo_card_path(rel)) else None}


def _match_pending(rel: str, ref: str) -> dict:
    for x in proposed_lessons(rel):
        if x["ref"] == ref or (ref and _norm(x["lesson"]) == _norm(ref)):
            return x
    raise ValueError(f"{ref}: not a pending repo-card lesson for {rel}")


def _in_card(path: Path, lesson: str) -> bool:
    try:
        return _norm(lesson) in _norm(path.read_text())
    except OSError:
        return False


def _append_pitfall(path: Path, x: dict) -> None:
    bullet = (f"- {x['lesson']} _(proposed {time.strftime('%Y-%m-%d', time.localtime(x['ts']))},"
              f" card {x['card'] or 'n/a'})_")
    if path.exists():
        lines = path.read_text().splitlines()
        heads = [i for i, l in enumerate(lines) if l.strip() == PITFALLS_HEADER]
        if heads:
            i = heads[-1]
            end = len(lines)
            for j in range(i + 1, len(lines)):
                if lines[j].startswith("#"):
                    end = j
                    break
            last = i                        # append after the section's last bullet
            for j in range(i + 1, end):
                if lines[j].strip():
                    last = j
            lines.insert(last + 1, bullet)
        else:
            if lines and lines[-1].strip():
                lines.append("")
            lines += [PITFALLS_HEADER, "", bullet]
        text = "\n".join(lines) + "\n"
    else:
        path.parent.mkdir(parents=True, exist_ok=True)
        text = (f"# Repo card\n\n"
                "The plan's known pitfalls. Each lesson here was approved by the owner "
                "(retro proposes; nothing is written without the approval).\n\n"
                f"{PITFALLS_HEADER}\n\n{bullet}\n")
    _atomic_write(path, text)


def approve_lesson(rel: str, ref: str, actor: str = "owner") -> dict:
    """The owner approves one proposed lesson: it lands in the plan's repo card and is
    journaled `lesson.approved`. Approving a lesson already in the card writes nothing new."""
    x = _match_pending(rel, ref)
    card = repo_card_path(rel)
    if card is None:
        raise ValueError(f"{rel}: no repo set, so there is no repo card to write")
    written = not _in_card(card, x["lesson"])
    if written:
        _append_pitfall(card, x)
    journal.emit("lesson.approved", rel, actor, x.get("node") or "", lesson=x["lesson"],
                 ref=x["ref"], card=x.get("card"), path=str(card))
    return {"written": written, "path": str(card), "ref": x["ref"], "lesson": x["lesson"]}


def decline_lesson(rel: str, ref: str, actor: str = "owner") -> dict:
    """The owner declines a proposed lesson: journaled `lesson.declined`, nothing is written."""
    x = _match_pending(rel, ref)
    journal.emit("lesson.declined", rel, actor, x.get("node") or "", lesson=x["lesson"],
                 ref=x["ref"], card=x.get("card"))
    return {"ref": x["ref"], "lesson": x["lesson"], "declined": True}
