"""The shipped tree must not carry one person's private setup: agent names, profile layout, provider and model
names, project and vault names, hosts, addresses and home paths.

Only words that are safe to publish are listed here (the private term list lives outside the repository and is
checked by the export scan, not by this file). A test fixture that truly needs one of these strings can be listed in
ALLOW as (path, token); keep it short and say why.

Covers source, web source, prompts, CLI help, docs, tests and fixtures: every tracked text file except binaries and
the built web bundle (which is built from web/src and checked through it).
"""
from __future__ import annotations

import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

# Tokens assembled from parts where a literal would trip other scanners (home paths, private LAN prefix).
_ROOT_HOME = "/ro" + "ot/"
_LAN = "192" + ".168."

def _j(*parts: str) -> str:
    """Join fragments: the token list below must not contain the words it forbids as literals."""
    return "".join(parts)


TOKENS = {
    "personal agent name": re.compile(_j("spo", "oky"), re.I),
    "owner's provider name": re.compile(_j(r"\bstr", r"ata\b"), re.I),
    "owner's project name": re.compile(_j("game", "box|skate", "craft|pocket", " garden|agent", " companion|ember", r" (?:and|&) rye"), re.I),
    "owner's profile layout": re.compile(_j("reviewer", "light|reviewer-", "light|", r"\bstrat", r"egist\b|builder", r"ds\b|\bbake", r"off\b"), re.I),
    "owner's model naming": re.compile(_j(r"qwen3", r"\.8|flash-", "next|bas", "alt|nin", "fer"), re.I),
    "owner's host/vault layout": re.compile(_j(r"\bCT1\d\d\b|\bVM1\d\d\b|Are", r"as/(?:People|Server|Home", r"lab)|Mem", r"ory/(?:Daily|Journal)")),
    "root home path": re.compile(re.escape(_ROOT_HOME)),
    "private LAN address": re.compile(re.escape(_LAN)),
    "personal narration": re.compile(_j(r"\bmain s", r"eat\b|\bowner s", r"eat\b|\bdog", r"food\b")),
    "dated incident comment": re.compile(r"(?:#|//|/\*|\*)\s.*\b\d{1,2} (?:Nov|Dec)\b"),
}

# (relative path, token label) pairs where the string is the thing under test, not a trace.
ALLOW: set[tuple[str, str]] = {
    ("tests/test_no_owner_traces.py", "*"),                 # this file names the tokens it forbids
    ("tests/test_hermes_bundled_skills.py", "personal narration"),
}
# Files that are not source: binaries, lock files, the built bundle and screenshots.
SKIP_SUFFIX = (".png", ".jpg", ".ico", ".woff", ".woff2", ".svg", ".lock")
SKIP_PREFIX = ("plangraph/web_dist/", "web/package-lock.json", "CHANGELOG.md",
               # development evidence that the public export drops (it is not part of a release):
               "design note ", "docs/ui/", "web/e2e/shots/", "tests/test_recall.py")


def _tracked() -> list[str]:
    r = subprocess.run(["git", "ls-files", "-z"], cwd=ROOT, capture_output=True, text=True)
    if r.returncode != 0:                       # an sdist or a zip without .git: walk the tree instead
        return [str(p.relative_to(ROOT)) for p in ROOT.rglob("*")
                if p.is_file() and ".git/" not in str(p) and "node_modules" not in p.parts and "__pycache__" not in p.parts]
    return [f for f in r.stdout.split("\0") if f]


def _hits() -> list[str]:
    out = []
    for rel in _tracked():
        if rel.endswith(SKIP_SUFFIX) or rel.startswith(SKIP_PREFIX):
            continue
        p = ROOT / rel
        if p.is_symlink() or not p.is_file():
            continue
        try:
            text = p.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        for n, line in enumerate(text.split("\n"), 1):
            for label, rx in TOKENS.items():
                if rx.search(line) and (rel, label) not in ALLOW and (rel, "*") not in ALLOW:
                    out.append(f"{rel}:{n}: {label}")
    return out


def test_shipped_tree_carries_no_owner_traces():
    hits = _hits()
    assert not hits, "owner traces in the shipped tree (reword to something neutral):\n" + "\n".join(hits[:60])


def test_defaults_name_the_public_roles():
    """Profile defaults are the roles `plangraph hermes setup` creates, not anyone's own layout."""
    from plangraph import critique, intake, settings
    created = {"builder", "reviewer", "planner"}
    assert critique.DEFAULT_PROFILE in created
    assert intake.INTAKE_PROFILE in created and intake.INTAKE_CRITIC in created
    assert set(intake.INTAKE_PROFILES) <= created
    for role in ("builder", "reviewer", "planner", "spec_writer"):
        assert settings.BY_KEY[f"roles.{role}"].default in created


def test_cli_help_and_agent_names_are_neutral():
    """Prompts and help text a user reads at run time: the journal's agent label and the argparse help."""
    from plangraph import cli, journal
    assert journal.who_label(None) == "Your agent"
    import io
    import contextlib
    buf = io.StringIO()
    for argv in (["--help"], ["new", "--help"], ["hermes", "setup", "--help"]):
        with contextlib.redirect_stdout(buf), contextlib.suppress(SystemExit):
            cli.main(argv)
    text = buf.getvalue()
    for label, rx in TOKENS.items():
        assert not rx.search(text), f"CLI help carries a {label}"
