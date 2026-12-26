"""Owner context for intake: which vault notes the planner may read, chosen by the vault's own config.

The vault carries `.plangraph/context.json`:

    {"sources": [{"name": "Current situation", "kind": "daily-now", "path": "Daily", "days": 3},
                 {"name": "Recent journal",    "kind": "daily",     "path": "Daily", "days": 4},
                 {"name": "Projects",          "kind": "notes",     "path": "Projects"}],
     "exclude": ["Notes/Contacts", "Diary"],
     "budget_chars": 8000}

Source kinds: `daily-now` = the `## Now` section of the last N daily notes (files named YYYY-MM-DD.md);
`daily` = the bullets of the last N daily notes that share a word with the goal; `notes` = the notes under a folder
ranked by how many goal words they carry (the best few). `exclude` paths (and the request's `context_exclude`) are
never read: a path equal to an entry or under it is skipped before it is opened, symlinks included. The whole block
stays within `budget_chars`. No config file (or an unreadable one) means no context: intake behaves as it always did.

Each item says what it is (`name`: the project folder for a `Plan.md`, never just "Plan") and why it was picked
(`why`). A `notes` source over `Projects` (or one with `"needs_name": true`) only offers a project whose name the goal
mentions (every word of the name, short words and numbers included), unless the owner asks for all of them
(`include_projects`): a camping trip must not read the plant-watering plan just because both are called Plan.md.
"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path

CONFIG_REL = ".plangraph/context.json"
DEFAULT_BUDGET = 8000
MAX_NOTES_PER_SOURCE = 4
MAX_FILES_SCANNED = 3000
SCAN_CHARS = 20000          # how much of a note is read to rank it
_DAILY_RE = re.compile(r"^\d{4}-\d{2}-\d{2}\.md$")
_STOP = set("""about above after again also been before being between both could does doing down during each from
further have having here into just like more most only other over same should some such than that their them then
there these they this those through under until very want were what when where which while will with would your
need needs make this week next""".split())


def _vault() -> Path:
    from . import service as svc
    return svc.VAULT


def _norm(rel: str) -> str:
    return str(rel or "").strip().strip("/").replace("\\", "/")


def load_config(vault: Path | None = None) -> dict | None:
    """The vault's context config, or None when there is none (or it cannot be read)."""
    f = (vault or _vault()) / CONFIG_REL
    try:
        cfg = json.loads(f.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return cfg if isinstance(cfg, dict) else None


def excluded(rel: str, exclude: list[str]) -> bool:
    """True when the vault-relative path `rel` is an exclude entry or sits under one (`.md` on an entry is optional)."""
    r = _norm(rel).lower()
    r_noext = r[:-3] if r.endswith(".md") else r
    for e in exclude or []:
        e = _norm(e).lower()
        if not e:
            continue
        e_noext = e[:-3] if e.endswith(".md") else e
        if r in (e, e_noext) or r_noext == e_noext or r.startswith(e_noext + "/") or r.startswith(e + "/"):
            return True
    return False


def terms(goal: str) -> list[str]:
    """The goal's distinctive words as crude stems (move/moving/moves all give `mov`)."""
    out: list[str] = []
    for w in re.findall(r"[A-Za-z][A-Za-z0-9'-]{3,}", goal or ""):
        w = w.lower().strip("'-")
        if w in _STOP:
            continue
        s = _stem(w)
        if len(s) >= 3 and s not in out:
            out.append(s)
    return out


def _stem(w: str) -> str:
    w = w.lower()
    if len(w) > 4:
        w = re.sub(r"(ing|ed|es|s)$", "", w)
    if len(w) > 3:
        w = w[:-1] if w.endswith("e") else w
    return w


# Plain function words that say nothing about which project a goal is on. They are still part of a name and must
# be matched (a goal naming `IT Build` has to say `it`); the list only decides whether a name has a word that
# makes it worth naming at all, so a name of only these words is never named.
_FUNCTION_WORDS = _STOP | set("""a an the to of in on at by for and or as is are was be it its my me we us our you i he
she his her him do did so if no not up out off too per via vs""".split())
_FUNCTION_STEMS = {_stem(w) for w in _FUNCTION_WORDS}


def word_stems(text: str) -> list[str]:
    """Every word of `text` as a crude stem (`move`/`moving` both give `mov`), short words, function words and
    numbers included.

    Unlike `terms`, which drops words under four letters and is kept for ranking notes, this is what a project
    name is matched against: `NAS Build` needs `nas` as well as `build` in the goal, and `IT Build` needs `it`."""
    out: list[str] = []
    for w in re.findall(r"[A-Za-z0-9][A-Za-z0-9'-]*", text or ""):
        lw = w.lower().strip("'-")
        if not lw:
            continue
        s = _stem(lw)
        if s and s not in out:
            out.append(s)
    return out


def goal_words(goal: str) -> dict[str, str]:
    """The goal's distinctive stems, each with the first word the goal used for it (for saying why a note was picked)."""
    out: dict[str, str] = {}
    for w in re.findall(r"[A-Za-z][A-Za-z0-9'-]{3,}", goal or ""):
        lw = w.lower().strip("'-")
        if lw in _STOP:
            continue
        st = _stem(lw)
        if len(st) >= 3 and st not in out:
            out[st] = lw
    return out


_GENERIC_NAMES = {"plan", "readme", "index", "overview", "notes", "note", "main"}
_GENERIC_STEMS = {_stem(x) for x in _GENERIC_NAMES} | {"project"}   # matched after stemming, like the name


def note_label(rel: str, source_folder: str = "") -> str:
    """What to call a note: its project folder for a generic file name (`Projects/Move house/Plan.md` -> `Move house`),
    else the file's name. Never just `Plan`."""
    parts = Path(rel).parts
    stem = Path(rel).stem
    if stem.lower() in _GENERIC_NAMES and len(parts) >= 2 and parts[-2].lower() != Path(_norm(source_folder)).name.lower():
        return parts[-2]
    return stem


def _project_name(rel: str, source_folder: str) -> str:
    """The project a note under a notes folder belongs to: its folder under the source, else the file's own name."""
    base = _norm(source_folder)
    sub = _norm(rel)[len(base):].lstrip("/") if base and _norm(rel).startswith(base) else _norm(rel)
    parts = sub.split("/")
    return parts[0][:-3] if len(parts) == 1 and parts[0].lower().endswith(".md") else parts[0]


def names_project(goal_terms: list[str], name: str) -> bool:
    """True when the goal mentions the project: every word of its name is in the goal, short words and numbers
    included (generic words like `plan` do not count), and the name has at least one word that is neither a
    function word nor generic, so `IT` or `This Week` alone is never named.

    `goal_terms` must be the goal's stems from `word_stems`, not `terms`: the ranking stems have lost the short
    words, so `build` alone would name `NAS Build`."""
    stems = word_stems(name)
    required = [x for x in stems if x not in _GENERIC_STEMS]
    distinctive = any(x not in _FUNCTION_STEMS and x not in _GENERIC_STEMS for x in stems)
    return distinctive and bool(required) and all(x in goal_terms for x in required)


def _needs_name(src: dict) -> bool:
    if "needs_name" in src:
        return bool(src.get("needs_name"))
    return _norm(str(src.get("path") or "")).lower() == "projects" or _norm(str(src.get("path") or "")).lower().startswith("projects/")


def _count(text: str, stems: list[str]) -> dict[str, int]:
    words = [_stem(w) for w in re.findall(r"[A-Za-z][A-Za-z0-9'-]*", text.lower())]
    hits: dict[str, int] = {}
    for w in words:
        if w in stems:
            hits[w] = hits.get(w, 0) + 1
    return hits


class _Reader:
    """Reads vault files only when they are inside the vault and not under an exclude entry."""

    def __init__(self, vault: Path, exclude: list[str]):
        self.root = vault.resolve()
        self.exclude = [_norm(e) for e in exclude if _norm(e)]
        self.skipped: list[str] = []

    def ok(self, f: Path) -> str | None:
        """The vault-relative path of `f` when it may be read, else None. Symlinks are resolved first."""
        try:
            rel = str(f.relative_to(self.root))
            real = f.resolve()
            real_rel = str(real.relative_to(self.root))
        except (ValueError, OSError):
            return None
        if excluded(rel, self.exclude) or excluded(real_rel, self.exclude):
            self.skipped.append(rel)
            return None
        if any(part.startswith(".") for part in Path(rel).parts):
            return None
        return rel

    def read(self, f: Path, limit: int | None = None) -> tuple[str, str] | None:
        rel = self.ok(f)
        if rel is None or f.suffix.lower() != ".md":
            return None
        try:
            with open(f, encoding="utf-8", errors="replace") as fh:
                return rel, (fh.read(limit) if limit else fh.read())
        except OSError:
            return None


def _daily_files(rd: _Reader, folder: str, days: int) -> list[Path]:
    d = rd.root / _norm(folder)
    if not d.is_dir() or excluded(_norm(folder), rd.exclude):
        return []
    files = sorted((f for f in d.iterdir() if _DAILY_RE.match(f.name)), key=lambda f: f.name, reverse=True)
    return files[:max(1, days)]


def _section(text: str, heading: str) -> str:
    out, on = [], False
    for ln in text.splitlines():
        m = re.match(r"^(#{1,6})\s+(.*?)\s*#*\s*$", ln)
        if m:
            if on:
                break
            on = m.group(2).strip().lower() == heading.lower() and len(m.group(1)) == 2
            continue
        if on:
            out.append(ln)
    return "\n".join(out).strip()


def _strip_frontmatter(text: str) -> str:
    if text.startswith("---"):
        end = text.find("\n---", 3)
        if end != -1:
            return text[end + 4:].lstrip()
    return text


def _candidates(src: dict, goal_terms: list[str], rd: _Reader, words: dict[str, str] | None = None,
                include_projects: bool = False, project_terms: list[str] | None = None) -> list[tuple[str, str, str]]:
    """The (vault path, text, why) blocks one source offers, best first. `why` says in a few words why it was picked.
    `project_terms` are the goal's stems for judging project names (`word_stems`); `goal_terms` rank the notes."""
    kind = str(src.get("kind") or "").strip().lower()
    folder = str(src.get("path") or "")
    words = words or {}
    project_terms = goal_terms if project_terms is None else project_terms
    say = lambda stems: ", ".join(f"“{words.get(x, x)}”" for x in stems)   # noqa: E731
    out: list[tuple[str, str, str]] = []
    if kind in ("daily-now", "daily"):
        try:
            days = int(src.get("days") or 3)
        except (TypeError, ValueError):
            days = 3
        seen: set[str] = set()
        for f in _daily_files(rd, folder, days):
            got = rd.read(f)
            if not got:
                continue
            rel, text = got
            if kind == "daily-now":
                body = _section(text, "Now")
                lines = [ln.rstrip() for ln in body.splitlines() if ln.strip() and ln.strip() not in seen]
            else:
                lines = []
                for ln in _strip_frontmatter(text).splitlines():
                    if re.match(r"^\s*[-*+]\s+\S", ln) and ln.strip() not in seen and any(
                            t in _count(ln, goal_terms) for t in goal_terms):
                        lines.append(ln.rstrip())
            seen.update(ln.strip() for ln in lines)
            if lines:
                out.append((rel, "\n".join(lines), "what you wrote under Now in your daily note" if kind == "daily-now"
                            else "journal lines that mention your words"))
    elif kind == "notes":
        base = rd.root / _norm(folder)
        if not base.is_dir() or excluded(_norm(folder), rd.exclude):
            return []
        scored: list[tuple[float, str, str, str]] = []
        gate = _needs_name(src) and not include_projects
        scanned = 0
        for dirpath, dirnames, filenames in os.walk(base):
            here = Path(dirpath)
            keep = []
            for d in sorted(dirnames):
                if d.startswith("."):
                    continue
                try:
                    drel = str((here / d).resolve().relative_to(rd.root))
                except (ValueError, OSError):
                    continue
                if excluded(str((here / d).relative_to(rd.root)), rd.exclude) or excluded(drel, rd.exclude):
                    continue
                keep.append(d)
            dirnames[:] = keep
            for name in sorted(filenames):
                if not name.lower().endswith(".md") or name.startswith("."):
                    continue
                scanned += 1
                if scanned > MAX_FILES_SCANNED:
                    break
                got = rd.read(here / name, SCAN_CHARS)
                if not got:
                    continue
                rel, text = got
                hits = _count(rel[:-3].replace("/", " ") , goal_terms)
                body = _count(text, goal_terms)
                distinct = len(set(hits) | set(body))
                score = 3 * len(hits) + sum(min(c, 5) for c in body.values()) + len(body)
                # one shared word is noise; a note needs two distinct goal words (or one in its own name and body)
                if score > 0 and (distinct >= 2 or (hits and body)):
                    proj = _project_name(rel, folder)
                    if gate and not names_project(project_terms, proj):
                        continue          # a project the goal does not name is not read unless the owner asks for it
                    shared = [x for x in goal_terms if x in hits or x in body]
                    why = (f"your goal names the project “{proj}”" if gate
                           else f"shares {say(shared[:4])} with your goal")
                    scored.append((score, rel, _strip_frontmatter(text), why))
        scored.sort(key=lambda x: (-x[0], x[1]))
        top = scored[0][0] if scored else 0
        out = [(rel, text, why) for sc, rel, text, why in scored[:MAX_NOTES_PER_SOURCE] if sc >= top * 0.5]
    return out


def _item_name(rel: str, src: dict) -> str:
    """The name the form shows for a note: a daily note says so, a generic file name takes its project folder's."""
    if str(src.get("kind") or "").lower() in ("daily-now", "daily"):
        return Path(rel).stem
    return note_label(rel, str(src.get("path") or ""))


def gather(goal: str, exclude: list[str] | None = None, vault: Path | None = None,
           config: dict | None = None, include_projects: bool = False) -> dict:
    """The owner context for `goal`: {text, items: [{path, name, chars, why}], skipped}.

    `exclude` adds to the config's own exclude list. `include_projects` reads the best-matching project notes even when
    the goal does not name them. No config, or no source that matches, gives an empty context."""
    vault = vault or _vault()
    cfg = config if config is not None else load_config(vault)
    empty = {"text": "", "items": [], "skipped": []}
    if not cfg:
        return empty
    sources = [s for s in (cfg.get("sources") or []) if isinstance(s, dict)]
    ex = [str(e) for e in (cfg.get("exclude") or []) if isinstance(e, str)] + [str(e) for e in (exclude or []) if isinstance(e, str)]
    try:
        budget = int(cfg.get("budget_chars") or DEFAULT_BUDGET)
    except (TypeError, ValueError):
        budget = DEFAULT_BUDGET
    budget = max(500, min(budget, 40000))
    rd = _Reader(vault, ex)
    gterms = terms(goal)
    pterms = word_stems(goal)
    words = goal_words(goal)
    left = budget
    blocks: list[str] = []
    items: dict[str, dict] = {}
    for i, src in enumerate(sources):
        if left < 200:
            break
        cands = _candidates(src, gterms, rd, words, include_projects, pterms) if (src.get("kind") != "notes" or gterms) else []
        if not cands:
            continue
        share = left // (len(sources) - i)
        cap = max(200, share // len(cands))
        used = 0
        label = str(src.get("name") or src.get("kind") or "notes")
        for rel, text, why in cands:
            text = text.strip()
            if not text:
                continue
            room = min(cap, left - used)
            if room < 120:
                break
            body = text[:room].rstrip() + ("\n[... cut here]" if len(text) > room else "")
            blocks.append(f"--- [{rel}] ({label})\n{body}")
            used += len(body)
            it = items.setdefault(rel, {"path": rel, "name": _item_name(rel, src), "chars": 0, "why": ""})
            it["chars"] += len(body)
            if why and why not in it["why"]:
                it["why"] = (it["why"] + "; " if it["why"] else "") + why
        left -= used
    return {"text": "\n\n".join(blocks), "items": list(items.values()), "skipped": list(dict.fromkeys(rd.skipped))}


def drop_excluded(paths: list[str], exclude: list[str]) -> list[str]:
    """`paths` without any that sit under an exclude entry (used for the notes the owner named)."""
    return [p for p in paths if not excluded(p, exclude)]
