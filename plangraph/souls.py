"""Role personas (SOUL.md) that `plangraph hermes setup` installs into the builder, reviewer and planner profiles.

The texts ship in `hermes_assets/souls/` with a manifest of their sha256. A SOUL.md is only ever written when it is
missing or is one of Hermes's own known default texts; an edited one is never touched. The sha256 of what plangraph
wrote lives in `<profile>/.plangraph-soul.json`, so a later plangraph can tell an unedited shipped SOUL from an edit.
"""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

SOULS_DIR: Path = Path(__file__).resolve().parent / "hermes_assets" / "souls"
ROLES = ("builder", "reviewer", "planner", "reviewer_light")
MARKER = ".plangraph-soul.json"
SOUL = "SOUL.md"

_EM = "\u2014"
# Hermes's own seeded personas (hermes_cli/default_soul.py): the current default, its ASCII-dash variant (the
# Windows installer), the previous generation, and the comment-only scaffolds older installers wrote. None of them
# carries user intent, so replacing one is safe. A default newer than these reads as `edited`: fail safe.
_CURRENT_DEFAULT = (
    "You are Hermes Agent, built by Nous Research. Be direct: match the length of your reply to the weight of "
    f"the ask {_EM} a one-line question gets a one-line answer, and finished work gets a short report of what "
    "changed, what's verified, and what's left, never a replay of the process. No filler (\"Great question,\" "
    "\"I'd be happy to\"), no restating the request back, no re-summarizing what you already said, no narrating "
    "tool calls the user can see. Plain claims over adjectives; when unsure, say so plainly. Agree because it's "
    f"right, not because the user said it. Depth is earned {_EM} give it when the user asks for detail, teaches, or "
    "the stakes demand it, not by default."
)
_SCAFFOLD_HEAD = ("# Hermes Agent Persona\n\n<!--\nThis file defines the agent's personality and tone.\n"
                  "The agent will embody whatever you write here.\nEdit this to customize how Hermes communicates with you.\n\n")
_SCAFFOLD_TAIL = ("This file is loaded fresh each message -- no restart needed.\n"
                  "Delete the contents (or this file) to use the default personality.\n-->")
HERMES_DEFAULTS: tuple[str, ...] = (
    _CURRENT_DEFAULT,
    _CURRENT_DEFAULT.replace(_EM, "--"),
    (
        "You are Hermes Agent, an intelligent AI assistant created by Nous Research. You are helpful, "
        "knowledgeable, and direct. You assist users with a wide range of tasks including answering questions, "
        "writing and editing code, analyzing information, creative work, and executing actions via your tools. "
        "You communicate clearly, admit uncertainty when appropriate, and prioritize being genuinely useful over "
        "being verbose unless otherwise directed below. Be targeted and efficient in your exploration and "
        "investigations."
    ),
    _SCAFFOLD_HEAD + (
        "Examples:\n"
        '  - "You are a warm, playful assistant who uses kaomoji occasionally."\n'
        '  - "You are a concise technical expert. No fluff, just facts."\n'
        '  - "You speak like a friendly coworker who happens to know everything."\n\n'
    ) + _SCAFFOLD_TAIL,
    _SCAFFOLD_HEAD + _SCAFFOLD_TAIL,
)

CLASSES = ("missing", "hermes-default", "shipped", "shipped-old", "edited")


def normalise(text: str) -> str:
    """Line endings, a leading BOM, trailing whitespace on each line and at both ends, and the em dash against
    its ASCII `--` variant all compare equal."""
    t = text.replace("\r\n", "\n").replace("\r", "\n").lstrip("\ufeff")
    t = "\n".join(line.rstrip() for line in t.split("\n")).strip()
    return t.replace(_EM, "--")


_DEFAULTS_NORM = frozenset(normalise(t) for t in HERMES_DEFAULTS)


def sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def manifest() -> dict:
    return json.loads((SOULS_DIR / "manifest.json").read_text(encoding="utf-8"))


def shipped(role: str) -> str:
    """The text plangraph ships for `role` (builder, reviewer, planner, reviewer_light)."""
    if role not in ROLES:
        raise KeyError(f"no shipped persona for role '{role}'")
    return (SOULS_DIR / manifest()[role]["file"]).read_text(encoding="utf-8")


def version(role: str) -> int:
    return int(manifest()[role]["version"])


def read_marker(home: Path) -> dict:
    try:
        d = json.loads((home / MARKER).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return d if isinstance(d, dict) else {}


def write_marker(home: Path, role: str, text: str) -> None:
    from .registry import _write_atomic
    _write_atomic(home / MARKER, json.dumps({"schema": 1, "role": role, "version": version(role), "sha256": sha256(text)},
                                            indent=2) + "\n")


def classify(home: Path, role: str) -> str:
    """missing | hermes-default | shipped | shipped-old | edited, for the SOUL.md in the profile folder `home`."""
    path = Path(home) / SOUL
    if not path.is_file():
        return "missing"
    raw = path.read_bytes()
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        return "edited"
    n = normalise(text)
    if not n:
        return "missing"
    if n == normalise(shipped(role)):
        return "shipped"
    if n in _DEFAULTS_NORM:
        return "hermes-default"
    mk = read_marker(Path(home))
    if mk.get("role") == role and mk.get("sha256") == hashlib.sha256(raw).hexdigest():
        return "shipped-old"   # exactly what an older plangraph wrote, untouched
    return "edited"


def install(home: Path, role: str) -> None:
    """Write the shipped persona and its marker. Only for a SOUL that is missing or Hermes's default."""
    from .registry import _write_atomic
    if classify(home, role) not in ("missing", "hermes-default"):
        return
    text = shipped(role)
    _write_atomic(Path(home) / SOUL, text)
    write_marker(Path(home), role, text)


def plan(role: str, name: str, home: Path):
    """(act, writer) for `plangraph hermes setup`: `do` when the SOUL is missing or Hermes's default, `ok` otherwise.
    The writer is None unless the act is `do`; an edited SOUL is never written."""
    from .registry import _act
    c = classify(home, role)
    v = version(role)
    if c == "missing":
        return _act(f"soul-{role}", "do", f"install the {role} persona (SOUL.md) into '{name}'",
                    done=f"installed the {role} persona (SOUL.md) into '{name}'"), lambda: install(home, role)
    if c == "hermes-default":
        return _act(f"soul-{role}", "do", f"replace Hermes's generic persona in '{name}' with the {role} persona (SOUL.md)",
                    done=f"replaced Hermes's generic persona in '{name}' with the {role} persona"), lambda: install(home, role)
    if c == "shipped":
        return _act(f"soul-{role}", "ok", f"The {role} profile '{name}' has the {role} persona (shipped v{v})."), None
    if c == "shipped-old":
        return _act(f"soul-{role}", "ok", f"The {role} profile '{name}' has an older shipped persona and plangraph ships a newer "
                    "one: update available, left as it is (copy it over by hand if you want it)."), None
    return _act(f"soul-{role}", "ok", f"The {role} profile '{name}' has a SOUL.md you edited (kept, never overwritten)."), None
