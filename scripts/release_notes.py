"""Print or check one version's section of CHANGELOG.md, which is also that version's release notes.

    python scripts/release_notes.py 0.4.0            print the notes (what goes on the GitHub Release)
    python scripts/release_notes.py --check 0.4.0    exit 1 with the reasons when the notes are not ready

A section is ready when it opens with a short summary paragraph (what the release is about, before any
heading), has at least one of Added, Changed, Fixed or Removed, ends with an Upgrading section that says
what an upgrading user does about their plans, and reads like a person wrote it: no dash used as
punctuation and nothing from the house style's avoid list. Whether it is clear and true stays the
maintainer's judgment.
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
KINDS = ("Added", "Changed", "Fixed", "Removed", "Security", "Deprecated")


def section(version: str, text: str | None = None) -> str:
    """The body under `## [version]`, up to the next version or the link list, trimmed."""
    text = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8") if text is None else text
    if re.fullmatch(r"\d+\.\d+\.\d+rc\d+", version):
        version = "Unreleased"      # a test version: its notes are dated when the release itself is cut
    m = re.search(rf"(?m)^## \[{re.escape(version)}\][^\n]*\n", text)
    if not m:
        return ""
    rest = text[m.end():]
    end = re.search(r"(?m)^(## \[|\[[^\]]+\]: )", rest)
    return (rest[:end.start()] if end else rest).strip()


def problems(body: str) -> list[str]:
    out: list[str] = []
    if not body:
        return ["there is no section for this version in CHANGELOG.md"]
    heads = re.findall(r"(?m)^### (.+?)\s*$", body)
    summary = re.split(r"(?m)^### ", body, maxsplit=1)[0].strip()
    if len(summary) < 80 or summary.startswith("- "):
        out.append("it needs a summary first: a sentence or two on what this release is about, before any heading")
    if not any(h in KINDS for h in heads):
        out.append("it lists no changes under Added, Changed, Fixed or Removed")
    if not heads or heads[-1] != "Upgrading":
        out.append("it must end with an '### Upgrading' section saying what an upgrading user does about their plans")
    else:
        up = re.split(r"(?m)^### Upgrading\s*$", body)[-1].strip()
        if len(up) < 20:
            out.append("the Upgrading section is empty")
    if re.search(r"(?m)^Plan format:", body):
        out.append("'Plan format:' is internal shorthand; say it in the Upgrading section in plain words")
    sys.path.insert(0, str(ROOT))
    try:
        from plangraph.service import style_problems
    except Exception:  # noqa: BLE001  the structure checks still hold without the engine
        style_problems = None
    if style_problems:
        out += style_problems(body)
    return out


def main(argv: list[str]) -> int:
    check = "--check" in argv
    args = [a for a in argv if a != "--check"]
    if len(args) != 1:
        print("usage: release_notes.py [--check] X.Y.Z[rcN]", file=sys.stderr)
        return 2
    body = section(args[0])
    if check:
        bad = problems(body)
        for p in bad:
            print(f"release notes for {args[0]}: {p}", file=sys.stderr)
        return 1 if bad else 0
    if not body:
        print(f"no CHANGELOG.md section for {args[0]}", file=sys.stderr)
        return 1
    print(body)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
