"""Screenshots a worker or lead reported, and which of them the web may show.

A report names PNG files by path. Only files that exist, start with the PNG signature and were written into the
plan's journal (`shots` lists on events, or the screen check's output folder in a verify report) are ever served.
"""
from __future__ import annotations

import os
import re

from . import journal

_PNG = re.compile(r"[^\s`'\"()<>\[\]]+\.png\b", re.I)
_SIGNATURE = b"\x89PNG\r\n\x1a\n"
SCREEN_FILES = ("desktop.png", "phone.png")      # what see.py writes next to facts.json
MAX_SHOTS = 6


def is_png(path: str) -> bool:
    """A real file named .png whose first bytes are the PNG signature (a symlink to something else fails)."""
    if not str(path).lower().endswith(".png"):
        return False
    try:
        with open(path, "rb") as fh:
            return fh.read(8) == _SIGNATURE
    except OSError:
        return False


def png_paths(text: str, base: str | None = None, limit: int = MAX_SHOTS) -> list[str]:
    """PNG files named in a report text that exist: absolute paths, `base` resolves relative ones."""
    out: list[str] = []
    for raw in _PNG.findall(text or ""):
        p = os.path.expanduser(raw)
        if not os.path.isabs(p):
            if not base:
                continue
            p = os.path.join(base, p)
        p = os.path.abspath(p)
        if p not in out and is_png(p):
            out.append(p)
    return out[:limit]


def screen_pngs(report: dict | None) -> list[str]:
    """The desktop/phone shots of a verify report's `screen` run, when they are on disk."""
    out = ((report or {}).get("screen") or {}).get("out")
    if not out or not isinstance(out, str):
        return []
    return [p for p in (os.path.join(out, f) for f in SCREEN_FILES) if is_png(p)]


def recorded(plan: str) -> list[str]:
    """Every PNG path the plan's journal has recorded, oldest first."""
    seen: list[str] = []
    for e in journal.read_entries(plan):
        found = [x for x in e.get("shots") or [] if isinstance(x, str)]
        rep = e.get("report")
        if isinstance(rep, dict):
            found += screen_pngs(rep)
        for x in found:
            if x not in seen:
                seen.append(x)
    return seen


def servable(plan: str, file: str) -> str | None:
    """The real path to serve for `file`, or None unless the journal recorded it for this plan and it is a PNG."""
    if not file or not file.lower().endswith(".png"):
        return None
    want = os.path.realpath(file)
    for r in recorded(plan):
        if os.path.realpath(r) == want and is_png(want):
            return want
    return None
