"""Typed acceptance checks: parse a node's ``accept::`` lines into criteria.

Syntax (prose stays legal)::

    accept:: run: node --test tests/ship.test.js
    accept:: test: tests/test_retro.py::test_calibration
    accept:: file: web/dist/index.html exists
    accept:: screen: fills-viewport @phone     # screenshot the plan's preview: file and judge measured facts (see.py)
    accept:: look: shots/*.png min 8           # a role with vision=True scores the screenshots (default min 7)
    accept:: you: the ship feels right to steer                          # only the owner can check this
    accept:: ship moves at 240 units/s and never leaves the play area   # prose: a note, no machine runs it

Legacy prose is lifted to ``run:`` when the line carries a real command:
a backticked command or a line that starts with an obvious shell command,
followed by "passes"/"pass"/"passed" (e.g. ``node --test tests/ship.test.js passes``
or ``` `npm test` passes ```). Vague lines like "23 tests pass" stay ``manual``.

A plan may also name ``precheck: <command>`` in its frontmatter (the default is
empty, so nothing changes for a plan that does not set it): ``run`` executes it in
the card's worktree after the accept lines, with the worktree path as its only
argument, under the same timeout as the accept lines. A non-zero exit fails verify
with the command's last ``PRECHECK_REASON_LINES`` lines as the reason — the output
passes through unchanged and the diff is never added — so the builder sees it and
fixes it on its own card before review, instead of a trace surfacing at landing.
A missing command is a plain failure (the shell's 127), not a crash.

``run`` also reads the card's own ADDED lines itself and reports any that cite the plan — another
task of the plan in brackets, the task's own id, a decision of the plan named by id as a whole word
(the id of a node whose ``kind`` is decision, ``decision_ids``), or one of the ``TRACE_PHRASES``
about which task owns a file — the same way: the file, the line, and what to write instead, and
verify fails on the builder's own card before review. A Markdown file is never read, and an id too
short or with no hyphen in it is left alone (``trace_ids``), as is the task's own id when it is also
the name of a file the task owns (``names_own_file``).

``parse_accept`` / ``lift_suggestions`` are pure. ``run`` (bottom of the file) executes the
criteria for one node and checks scope, test tampering and regression against a baseline;
it is a pure read of the user's tree (a baseline, when it must be measured, uses a
temporary detached ``git worktree`` that is removed again) and journals ``verify.result``.
"""
from __future__ import annotations

import ast
import collections
import fnmatch
import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import PurePosixPath, Path

from . import findings as fnd
from .procs import kill_tree

CRITERION_KINDS = ("run", "test", "file", "screen", "look", "you", "manual")
MACHINE_KINDS = ("run", "test", "file", "screen", "look")

# A `look:` line names screenshots and a pass mark: `look: <glob> [min N]`. A role with
# vision=True scores them out of LOOK_SCORE_MAX against a fixed rubric (plangraph.look), so
# `min N` is the score that passes and LOOK_MIN_DEFAULT is the bar when the line names none.
LOOK_MIN_DEFAULT = 7
LOOK_SCORE_MAX = 10

# A whole accept line whose value is still plain prose, but which carries a
# command: ends in pass/passes/passed, and either quotes the command in
# backticks or opens with a recognised executable.
_PASS_TAIL_RE = re.compile(r"(?i)\b(?:passes|passed|pass)\b[ \t]*[.!]*[ \t]*$")
_BACKTICK_RE = re.compile(r"`([^`\n]+)`")
_TYPED_RE = re.compile(r"^(run|test|file|screen|look):[ \t]*(.*?)[ \t]*$", re.IGNORECASE)
_LOOK_RE = re.compile(r"^look:[ \t]*(.*?)[ \t]*$", re.IGNORECASE)
_LOOK_MIN_RE = re.compile(r"^(?P<glob>.*?)[ \t]+min\b[ \t]*(?P<min>\S*)[ \t]*$", re.IGNORECASE)
# A value that is *only* a min clause: `look: min 8` names a pass mark but no glob. `min` must be
# followed by whitespace, so a glob that merely starts with those letters (`min*.png`) stays a glob.
_LOOK_ONLY_MIN_RE = re.compile(r"^min[ \t]+(?P<min>\S*)[ \t]*$", re.IGNORECASE)
_YOU_RE = re.compile(r"^you:[ \t]*(\S.*?)[ \t]*$", re.IGNORECASE)
_ACCEPT_PREFIX_RE = re.compile(r"(?i)^accept::[ \t]*(.*)$")

# Leading executables that make "X ... passes" an obvious command line.
_SHELL_COMMANDS = frozenset({
    "node", "npm", "npx", "pnpm", "yarn", "bun", "deno",
    "pytest", "py.test", "python", "python3", "pip", "pip3", "uv", "tox",
    "black", "ruff", "mypy", "flake8", "isort",
    "cargo", "go", "make", "just", "rake", "bundle", "rspec", "composer",
    "dotnet", "gradle", "mvn", "mix", "swift", "cmake", "gcc", "clang",
    "git", "docker", "bash", "sh", "zsh", "php", "perl", "ruby",
    "jest", "vitest", "playwright", "tsc", "eslint", "prettier",
})


@dataclass
class Criterion:
    """One accept:: line resolved to an executable or manual check.

    kind      run | test | file | screen | look | you | manual
              (`you:` = only the owner can check it; `look:` = screenshots a vision role scores
              against the pass mark (plangraph.look); `manual` = untyped prose, a note no machine
              runs, which only blocks the owner-free path when the plan sets `legacy_manual: true`)
    cmd       the exact command verify will run (run/test kinds)
    target    test id/path (test kind), file path (file kind), the check (screen kind, e.g. "no-bars
              @phone") or the glob the look kind scores (the raw value when the line is malformed)
    source_line the original accept:: value, exactly as it appeared in the plan
    lifted    True when a legacy prose line was rewritten to a run: criterion
    """
    kind: str
    cmd: str | None
    target: str | None
    source_line: str
    lifted: bool = False


@dataclass(frozen=True)
class LookSpec:
    """One `look:` accept line: the glob naming the screenshots, and the pass mark (0-LOOK_SCORE_MAX).

    `min_score` is the score a vision role's judgement must reach for the look check to pass;
    it defaults to LOOK_MIN_DEFAULT and a line may raise or lower it with `min N`.
    """
    glob: str
    min_score: int = LOOK_MIN_DEFAULT


class LookError(ValueError):
    """A `look:` line that cannot be used, carrying the plan-check code the line is reported
    under (`look-bad-glob` for a glob that is missing, absolute or climbs out, `look-bad-min`
    for a pass mark outside the rubric's scale). checks.validate_accept reads `code`."""

    def __init__(self, code: str, msg: str):
        super().__init__(msg)
        self.code = code


def _clean(line: str) -> str:
    """Trim whitespace and a tolerated leading ``accept::`` prefix."""
    line = (line or "").strip()
    m = _ACCEPT_PREFIX_RE.match(line)
    if m:
        line = m.group(1).strip()
    return line


def _test_target(value: str) -> str | None:
    """`tests/x.py::test_y` -> itself; a redundant `pytest ...` prefix is stripped."""
    v = value.strip()
    m = re.match(r"^(?:python(?:3)?[ \t]+-m[ \t]+|py\.test|pytest)[ \t]+(.+)$", v)
    if m:
        v = m.group(1).strip()
    return v or None


def _file_target(value: str) -> str | None:
    """`web/dist/index.html exists` -> `web/dist/index.html` (trailing `exists` is the check)."""
    v = value.strip()
    m = re.match(r"^(.+?)[ \t]+exists$", v, re.IGNORECASE)
    if m:
        v = m.group(1).strip()
    return v or None


def _lift_legacy(line: str) -> str | None:
    """Return the command if a prose line is really 'X passes', else None."""
    if not _PASS_TAIL_RE.search(line):
        return None
    body = _PASS_TAIL_RE.sub("", line).strip()
    m = _BACKTICK_RE.search(body)
    if m:
        return m.group(1).strip() or None
    if not body:
        return None
    head = body.split(None, 1)[0].rstrip(",;:")
    if head in _SHELL_COMMANDS or head.startswith(("./", "../", "/")) \
            or head.endswith((".sh", ".py", ".js", ".mjs")):
        return body
    return None


def _look_parts(value: str) -> tuple[str, str | None]:
    """`(glob, min token)` of a `look:` value: a trailing `min N` is split off, so
    `look: shots/*.png min 8` is `("shots/*.png", "8")` and `look: shots/*.png` is
    `("shots/*.png", None)`. A value that is only a min clause (`look: min 8`) names no glob, so it
    is `("", "8")` and parse_look refuses it (`look-bad-glob`). The token is returned as written
    (never judged here)."""
    v = _clean(value)
    m = _LOOK_RE.match(v)
    if m:
        v = m.group(1).strip()
    mb = _LOOK_ONLY_MIN_RE.match(v)
    if mb:
        return "", (mb.group("min") or "")
    mm = _LOOK_MIN_RE.match(v)
    if mm:
        return mm.group("glob").strip(), (mm.group("min") or "")
    return v, None


def parse_look(line: str) -> LookSpec:
    """`look: <glob> [min N]` -> LookSpec(glob, min_score).

    The pass mark defaults to LOOK_MIN_DEFAULT (7) and `min N` sets it, so a line may hold a
    screen to a higher or lower bar. N must be a whole number from 0 to
    LOOK_SCORE_MAX, the rubric's scale: `look: shots/*.png min 11` is rejected with LookError
    because the score is out of 10. A line with no glob is rejected the same way.

    The glob's shape (absolute, `..`) is not judged here: that is a plan-check warning
    (`checks.look-bad-glob`), never a crash inside the verifier.
    """
    glob, mintok = _look_parts(line)
    min_score = LOOK_MIN_DEFAULT
    if mintok is not None:
        if not mintok.isdigit():
            raise LookError("look-bad-min", f"min must be a whole number from 0 to {LOOK_SCORE_MAX}, "
                                            f"got {mintok!r}")
        if int(mintok) > LOOK_SCORE_MAX:
            raise LookError("look-bad-min", f"min {mintok} is out of range: the score is out of "
                                            f"{LOOK_SCORE_MAX}")
        min_score = int(mintok)
    if not glob:
        raise LookError("look-bad-glob", "needs a glob naming the screenshots to score")
    return LookSpec(glob=glob, min_score=min_score)


def _parse_one(line: str, source: str) -> Criterion:
    y = _YOU_RE.match(line)
    if y:
        return Criterion("you", None, y.group(1), source)
    m = _TYPED_RE.match(line)
    if m:
        kind, val = m.group(1).lower(), m.group(2)
        if kind == "run" and val:
            return Criterion("run", val, None, source)
        if kind == "test":
            target = _test_target(val)
            if target:
                return Criterion("test", f"python -m pytest {target}", target, source)
        if kind == "file":
            target = _file_target(val)
            if target:
                return Criterion("file", None, target, source)
        if kind == "screen" and val:
            return Criterion("screen", None, val, source)
        if kind == "look":
            # always typed, even when the glob or the pass mark is wrong (checks.validate_accept
            # reports that): a look: line is never untyped prose, so never a prose-accept note
            try:
                target = parse_look(val).glob
            except ValueError:
                target = val
            return Criterion("look", None, target, source)
    cmd = _lift_legacy(line)
    if cmd:
        return Criterion("run", cmd, None, source, lifted=True)
    return Criterion("manual", None, None, source)


def parse_accept(lines: list[str]) -> list[Criterion]:
    """Turn a node's ``accept::`` values into typed criteria (design §3 step 1).

    Empty lines are skipped; everything else always yields a Criterion
    (unknown prose becomes ``manual``), so callers keep any 1:1 mapping
    to non-empty source lines.
    """
    out: list[Criterion] = []
    for raw in lines or []:
        line = _clean(raw)
        if not line:
            continue
        out.append(_parse_one(line, (raw or "").strip()))
    return out


def legacy_manual(meta: dict | None) -> bool:
    """`legacy_manual: true` in the frontmatter keeps the old rule: every prose accept line is a check for the owner."""
    return str((meta or {}).get("legacy_manual", "")).strip().lower() in ("true", "yes", "1")


def lift_suggestions(lines: list[str]) -> list[dict]:
    """Dry-run rewrite proposals for the owner (suggest.py pattern).

    Only lines that are currently untyped prose yet carry a real command get
    a suggestion; typed and genuinely manual lines are left out. Each item:
    {line, suggested, kind}. Applying ``suggested`` in place of ``line`` makes
    parse_accept return the same run: criterion it already infers.
    """
    out: list[dict] = []
    for raw in lines or []:
        line = _clean(raw)
        if not line or _TYPED_RE.match(line):
            continue
        cmd = _lift_legacy(line)
        if cmd:
            out.append({"line": line, "suggested": f"run: {cmd}", "kind": "run"})
    return out


# ======================================================================= run ==
DEFAULT_TIMEOUT = 180          # seconds per run:/test: criterion
DEFAULT_TEST_TIMEOUT = 300     # seconds for the frontmatter `test:` regression command
OUT_TAIL = 600
PRECHECK_REASON_LINES = 20     # a failing `precheck:` command's last N lines are the reason verify carries

# A card's own added lines must stand on their own for a reader who has never seen the plan, so
# `run` reads them itself (see the module docstring) and reports every one that cites the plan: a
# comment naming another task of the same plan in brackets, the task's own id, a phrase about which
# task owns a file, or a decision of the plan named by its id (a node whose kind is decision). A
# decision is cited by name, never in brackets, so its id counts as a whole word anywhere in the
# line. The phrases are held as tuples of their words so this file carries none of them itself and
# is therefore never a trace of its own. An id shorter than TRACE_MIN_ID characters, or with no
# hyphen in it, is left alone: `ship` or `comets` would hit ordinary words.
TRACE_PHRASES = (("this", "node", "owns"), ("this", "task", "owns"),
                 ("whoever", "next", "owns"), ("another", "task", "owns"))
TRACE_MESSAGE = "say what the code does, not which task wrote it"
TRACE_MIN_ID = 6
TRACE_MARKDOWN = (".md", ".markdown", ".mdx")   # a document may cite the plan: it is not code
_HUNK_RE = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@")

# The shell's "command not found" (127) and "found but not executable" (126) exits. A `run:`/`test:` line, or
# the plan's `test:` suite, that exits one of these never ran a test - the check could not START (a card
# worktree with no `.venv` is the everyday case). The check is still red (nothing was verified), but it is not a
# failing test: it is never a REGRESSION, and the summary says "could not start" in the command's own words.
COULD_NOT_START = (126, 127)

# Artefacts that running tests leaves behind; never a scope violation.
_IGNORED_PARTS = {"__pycache__", ".pytest_cache", "node_modules", ".mypy_cache", ".ruff_cache"}
_TEST_DIRS = {"tests", "test", "__tests__"}
_TEST_GLOBS = ("*test*.py", "*test*.js", "*test*.mjs", "*test*.ts", "*test*.jsx", "*test*.tsx",
               "*.test.*", "*.spec.*")


def _now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _sh(cmd: str, cwd: str, timeout: float) -> tuple[int | None, float, str]:
    """Run a shell command; (exit or None on timeout, seconds, combined output)."""
    t0 = time.monotonic()
    env = dict(os.environ)       # the factory's systemd unit has no ~/.local/bin on PATH (pnpm lives there)
    local = str(Path("~/.local/bin").expanduser())
    if local not in env.get("PATH", "").split(os.pathsep):
        env["PATH"] = (env.get("PATH") or "/usr/local/bin:/usr/bin:/bin") + os.pathsep + local
    try:
        p = subprocess.Popen(cmd, shell=True, cwd=cwd, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                             stderr=subprocess.STDOUT, text=True, errors="replace", start_new_session=True)
    except OSError as e:
        return 127, time.monotonic() - t0, f"could not start: {e}"
    try:
        out, _ = p.communicate(timeout=timeout)
        return p.returncode, time.monotonic() - t0, out or ""
    except subprocess.TimeoutExpired:
        kill_tree(p)
        out, _ = p.communicate()
        return None, time.monotonic() - t0, (out or "") + f"\n[timed out after {timeout:g}s]"


def _reason_tail(out: str | None, n: int) -> str:
    """The last `n` lines of a command's output, exactly as it printed them: a `precheck:` reason is
    the file:line and rule labels the command itself names — nothing the engine rewrote or added."""
    return "\n".join((out or "").splitlines()[-n:])


def _git(ws: str, *args: str, timeout: float = 30, host: str = "", checkout: str = "") -> subprocess.CompletedProcess:
    """One quiet git command with a timeout (the checks must not hang a verify). With `host` it
    runs on that machine over ssh — the `repo_host:` plan's checkout `checkout` names lives
    there, and the local copy named by `repo:` is a stale mirror whose status/diff must not be
    read — so scope and tamper see the work as it really is on the host. One ssh call per git
    command, through overlays._remote (the one door to a remote host); otherwise local."""
    if host:
        from . import overlays as ov
        script = " ".join([shlex.quote("git"), shlex.quote("-C"), shlex.quote(checkout or ws),
                           *(shlex.quote(a) for a in args)])
        # ssh joins the remote argv with spaces and the remote shell parses the result again:
        # the whole script must arrive as a single quoted word, or `sh -c` receives only its
        # first token (bare `git`) and the rest fall off as positional arguments. Quote the
        # way service._commit_owned_remote does.
        return ov._remote(host, ["sh", "-c", shlex.quote(script)], timeout=int(timeout))
    return subprocess.run(["git", "-C", ws, *args], capture_output=True, text=True, errors="replace",
                          timeout=timeout)


def _file_text(ws: str, rel: str, host: str = "", checkout: str = "") -> str:
    """The working-tree text of `rel`: open() locally, one `cat` over ssh on a `repo_host:`
    plan (the bytes live in the host's working tree; the local copy is a stale mirror)."""
    if host:
        from . import overlays as ov
        script = f"cd {shlex.quote(checkout or ws)} && cat -- {shlex.quote(rel)} 2>/dev/null"
        # the whole script must be one quoted word over ssh (see _git): an unquoted
        # `cd ... && cat ...` would run only `cd` and drop the rest as positional args.
        r = ov._remote(host, ["sh", "-c", shlex.quote(script)], timeout=30)
        return (r.stdout or "") if r.returncode == 0 else ""
    try:
        with open(os.path.join(ws, rel), encoding="utf-8", errors="replace") as fh:
            return fh.read()
    except OSError:
        return ""


# ---- plan traces: a card's own added lines that cite the plan -------------------
def _looks_like_id(i: str) -> bool:
    """Does `i` look like a plan id the trace check may look for? An id shorter than TRACE_MIN_ID
    characters, or with no hyphen in it, is left alone: `ship` or `comets` would hit ordinary words."""
    return bool(i) and len(i) >= TRACE_MIN_ID and "-" in i


def trace_ids(plan, nid: str) -> set[str]:
    """The ids the trace check looks for: this task's own id and every other node of the same plan.
    An id shorter than TRACE_MIN_ID characters, or with no hyphen in it, is left out."""
    return {i for i in {nid, *plan.nodes} if _looks_like_id(i)}


def names_own_file(plan, nid: str) -> bool:
    """Is this task's id also the name of a file or folder it owns (`code::`, `new::`)? A task called
    `sign-in` that owns `src/sign-in/route.ts` has to write that name to import the file, to route to it
    or to talk about signing in, so its bare id says nothing about the plan. The ending does not count:
    `sign-in.test.ts` is named `sign-in` too."""
    n = plan.nodes[nid]
    return any(part.split(".")[0] == nid
               for path in n.fl("code") + n.fl("new")
               for part in path.strip().split("#")[0].split("/"))


def decision_ids(plan) -> set[str]:
    """The ids of the plan's decision nodes (`kind:: decision`), read from the plan the task belongs to
    — never from a fixed prefix — under the same rule as trace_ids: an id that does not look like an
    id is left out, so a decision named after an ordinary word is never looked for. A decision is
    cited by name in a comment or a docstring, never in brackets, so its id counts as a whole word
    anywhere in an added line (trace_hit)."""
    return {i for i, n in plan.nodes.items() if n.kind == "decision" and _looks_like_id(i)}


def _whole_word(i: str) -> re.Pattern:
    """`i` as a whole word: a longer word that merely starts or ends with it (`mid-review`,
    `d-reviewer`) is not a hit, and neither is the id inside a longer hyphenated token."""
    return re.compile(rf"(?<![-\w]){re.escape(i)}(?![-\w])")


def trace_hit(line: str, own: str, ids: set[str], decisions: set[str] | None = None) -> bool:
    """True when one added line cites the plan: another task's id in brackets, this task's own id
    anywhere in the line, one of the TRACE_PHRASES about which task owns a file, or a decision of
    the plan named by id as a whole word. One line is one hit, however many of these it matches."""
    low = line.lower()
    if any(" ".join(p) in low for p in TRACE_PHRASES):
        return True
    if own and own in line:
        return True
    if any(f"({i})" in line or f"[{i}]" in line for i in ids):
        return True
    return any(_whole_word(d).search(line) for d in decisions or ())


def _is_markdown(path: str) -> bool:
    """True for a document (`TRACE_MARKDOWN`): only code has to stand on its own."""
    return (path or "").lower().endswith(TRACE_MARKDOWN)


def added_lines(ws: str, ref: str, path: str, host: str = "", checkout: str = "") -> list[tuple[int, str]]:
    """(the line number in the file now, the text) of every line `path` gained since `ref`, from
    `git diff -U0`. A file with no diff, a binary or an unreadable one gives []."""
    r = _git(ws, "diff", "--unified=0", "--no-color", "--no-ext-diff", "--no-renames", ref,
             "--", f":(top,literal){path}", timeout=60, host=host, checkout=checkout)
    if r.returncode != 0:
        return []
    out: list[tuple[int, str]] = []
    ln = 0
    for raw in (r.stdout or "").splitlines():
        m = _HUNK_RE.match(raw)
        if m:
            ln = int(m.group(1))     # a hunk header names the first line it adds in the file now
            continue
        if not ln or raw[:1] not in ("+", "-", " "):
            continue
        if raw.startswith("+"):
            out.append((ln, raw[1:]))
            ln += 1
        elif raw.startswith(" "):
            ln += 1
    return out


def _entry_added_lines(ws: str, ref: str, e: dict, host: str = "", checkout: str = "") -> list[tuple[int, str]]:
    """The lines one changed file gained: a file the status read as new (untracked) is all of it,
    anything else is diffed against the card's base."""
    if e.get("x") == "?" or e.get("y") == "?":
        text = _file_text(ws, e.get("rel") or "", host=host, checkout=checkout)
        return list(enumerate(text.splitlines(), 1))
    return added_lines(ws, ref, e.get("path") or "", host=host, checkout=checkout)


def plan_traces(ws: str, entries: list[dict], ref: str, plan, nid: str,
                host: str = "", checkout: str = "", generated: list[str] | None = None) -> list[dict]:
    """This card's own ADDED lines that cite the plan, as [{file, line, text}] in file order.

    Only added lines count (a line that was already there is not this card's doing), only files that
    are not Markdown, and only ids that look like a plan id (trace_ids for the tasks, decision_ids
    for the plan's decisions). A rename or a copy is skipped: its target reads as one whole new file,
    whose older lines are not this card's. `ref` is
    the card's base; with no base to diff against the caller passes HEAD, so the uncommitted work is
    what gets read. A task named after a file it owns may write its own bare id (names_own_file); in
    brackets it is still a citation. The phrases stand on their own: they are looked for even when
    neither this task's id nor any other node's id qualifies. A `generated:` path is skipped the way
    scope and tamper skip it: a built artefact (a rebuilt web bundle) carries text this card never
    wrote, and the builder cannot fix it inside its own files.
    """
    ids = trace_ids(plan, nid)
    decisions = decision_ids(plan)
    own = nid if _looks_like_id(nid) and not names_own_file(plan, nid) else ""
    hits: list[dict] = []
    seen: set[str] = set()
    for e in entries:
        rel = e.get("rel") or ""
        if (not rel or rel in seen or e.get("orig") or _ignored(rel) or _is_markdown(rel)
                or fnd.match_generated(rel, generated)):
            continue
        seen.add(rel)
        for ln, text in _entry_added_lines(ws, ref, e, host=host, checkout=checkout):
            if trace_hit(text, own, ids, decisions):
                hits.append({"file": rel, "line": ln, "text": text.strip()})
    return hits


class _RemoteReadError(RuntimeError):
    """A `repo_host:` scope/tamper read failed over ssh: an unreachable host (ssh exit 255),
    or the `repo:` checkout path on the host is not a git repository. It carries the ssh
    CompletedProcess so the caller can name the reason via overlays._remote_failure. A dead
    read must fail scope and tamper with the reason — it must never pass as 'not a git
    repository', because a read that cannot see the work silently switching the check off is
    worse than a stale read."""

    def __init__(self, host: str, proc: subprocess.CompletedProcess, msg: str):
        super().__init__(msg)
        self.host = host
        self.proc = proc


def _read_failed(host: str, proc: subprocess.CompletedProcess, msg: str) -> None:
    """Raise for a failed scope/tamper read: _RemoteReadError (run() fails the check with the
    ssh reason) when the read went over ssh, a plain RuntimeError (a non-git local workspace,
    which run() passes with a note) when it stayed local."""
    if host:
        raise _RemoteReadError(host, proc, msg)
    raise RuntimeError(msg)


def _resolve_workspace(meta: dict, workspace: str | None) -> str | None:
    ws = (workspace or "").strip()
    if not ws:
        ws = (meta.get("workspace") or "").strip()
        if not ws:
            ws = (meta.get("repo") or "").strip()
    if ws.startswith("worktrees:"):
        # one worktree per card: resolved per node from `worktree::` (verify.run), never here
        return None
    for pre in ("dir:", "worktree:"):
        if ws.startswith(pre):
            ws = ws[len(pre):].strip()
    return os.path.expanduser(ws) if ws else None


def owned_and_checkout(plan, nid: str, workspace: str | None = None) -> tuple[list[str], str | None]:
    """One answer for 'which files, which checkout', so verify, commit and undo cannot disagree.

    `files` are this node's owned anchors (a leaf inherits `code::` from its ancestors, the way
    analysis._anchors does); `checkout` is where those files live: the card's own `worktree::`, else the plan's
    `workspace:` (a dir/worktree), else its `repo:`. `workspace` overrides all of those."""
    from .analysis import _anchors
    node = plan.nodes[nid]
    files = [_norm_anchor(a) for a in _anchors(plan, nid)]
    if files and "AGENTS.md" not in files:
        files.append("AGENTS.md")    # any task may correct the repo's agent instructions its change made wrong
    where = ((workspace or "").strip() or (node.f("worktree") or "").strip()
             or (_resolve_workspace(plan.meta, None) or ""))
    return files, (os.path.abspath(os.path.expanduser(where)) if where else None)


def _checkout_on_host(meta: dict) -> str:
    """The `repo:` value, raw: the checkout's path on the `repo_host:` machine. `service` uses
    the same value when it commits a card's files over ssh (`_commit_owned_remote`), so verify
    reads the checkout those commits land in."""
    return (meta or {}).get("repo", "").strip()


def _norm_anchor(a: str) -> str:
    a = re.split(r"::|#", a.strip(), maxsplit=1)[0].strip()
    while a.startswith("./"):
        a = a[2:]
    return a.rstrip("/")


def _owns(anchors: list[str], path: str) -> bool:
    return any(a and (path == a or path.startswith(a + "/")) for a in anchors)


def _is_test_path(path: str) -> bool:
    p = PurePosixPath(path)
    if any(part in _TEST_DIRS for part in p.parts[:-1]):
        return True
    return any(fnmatch.fnmatch(p.name, g) for g in _TEST_GLOBS)


def _status(ws: str, host: str = "", checkout: str = "") -> tuple[list[dict], str]:
    """Porcelain entries for the whole workspace: [{x, y, path, orig, rel, orig_rel}], prefix.
    `path`/`orig` are repo-root relative (what git wants); `rel` is relative to the workspace.
    With `host` the status is read on the `repo_host:` machine's checkout (over ssh), not the
    stale local copy at `ws`."""
    top = _git(ws, "rev-parse", "--show-prefix", host=host, checkout=checkout)
    if top.returncode != 0:
        _read_failed(host, top, "not a git repository")
    prefix = top.stdout.strip()
    r = _git(ws, "status", "--porcelain", "-z", "--untracked-files=all", "--", ".",
             host=host, checkout=checkout)
    if r.returncode != 0:
        _read_failed(host, r, r.stderr.strip() or "git status failed")
    toks = r.stdout.split("\0")
    out, i = [], 0
    while i < len(toks):
        t = toks[i]
        i += 1
        if len(t) < 4:
            continue
        x, y, path = t[0], t[1], t[3:]
        orig = None
        if x in "RC" or y in "RC":
            orig = toks[i] if i < len(toks) else None
            i += 1

        def rel(p: str | None) -> str | None:
            if p is None:
                return None
            return p[len(prefix):] if prefix and p.startswith(prefix) else p
        out.append({"x": x, "y": y, "path": path, "orig": orig, "rel": rel(path), "orig_rel": rel(orig)})
    return out, prefix


def _ignored(rel: str) -> bool:
    parts = rel.split("/")
    return any(p in _IGNORED_PARTS for p in parts) or rel.endswith(".pyc")


def _py_tests(src: str) -> set[str]:
    """Qualified names of test functions in Python source (AST; regex when it does not parse)."""
    try:
        tree = ast.parse(src)
    except SyntaxError:
        return set(re.findall(r"(?m)^\s*(?:async\s+)?def\s+(test\w*)", src))
    found: set[str] = set()

    def walk(node: ast.AST, prefix: str) -> None:
        for ch in ast.iter_child_nodes(node):
            if isinstance(ch, (ast.FunctionDef, ast.AsyncFunctionDef)):
                if ch.name.startswith("test"):
                    found.add(prefix + ch.name)
            elif isinstance(ch, ast.ClassDef):
                walk(ch, prefix + ch.name + ".")
    walk(tree, "")
    return found


def _py_defs(src: str) -> collections.Counter:
    """How many times each test function, assigned test name and class a Python file defines, by qualified
    name, one count per definition (a later definition silently replaces an earlier one, so a repeat is
    a count above one). Regex fallback on test functions when the source does not parse."""
    try:
        tree = ast.parse(src)
    except SyntaxError:
        return collections.Counter(re.findall(r"(?m)^\s*(?:async\s+)?def\s+(test\w*)", src))
    found: collections.Counter = collections.Counter()

    def walk(node: ast.AST, prefix: str) -> None:
        for ch in ast.iter_child_nodes(node):
            if isinstance(ch, (ast.FunctionDef, ast.AsyncFunctionDef)):
                if ch.name.startswith("test"):
                    found[prefix + ch.name] += 1
            elif isinstance(ch, ast.ClassDef):
                found["class " + prefix + ch.name] += 1
                walk(ch, prefix + ch.name + ".")
            elif isinstance(ch, (ast.Assign, ast.AnnAssign)):
                targets = ch.targets if isinstance(ch, ast.Assign) else [ch.target]
                for t in targets:
                    if isinstance(t, ast.Name) and t.id.startswith("test"):
                        found[prefix + t.id] += 1
    walk(tree, "")
    return found


def _py_bound(tree: ast.Module) -> set[str]:
    """Every name a Python module binds at module level (defs, classes, assignments, imports, loop and
    `with` targets, `except ... as`), plus every plain name it mentions anywhere: a widened import must
    not land on any of them."""
    names: set[str] = set()

    def bind(node: ast.AST) -> None:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.add(node.name)
        elif isinstance(node, ast.Import):
            names.update((a.asname or a.name.split(".")[0]) for a in node.names)
        elif isinstance(node, ast.ImportFrom):
            names.update((a.asname or a.name) for a in node.names)
        elif isinstance(node, ast.ExceptHandler) and node.name:
            names.add(node.name)

    def walk(node: ast.AST) -> None:
        for ch in ast.iter_child_nodes(node):
            bind(ch)
            if not isinstance(ch, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
                walk(ch)
    walk(tree)
    names.update(n.id for n in ast.walk(tree) if isinstance(n, ast.Name))
    return names


def _py_widens(b: ast.stmt, n: ast.stmt, taken: set[str]) -> bool:
    """`n` is `b` (a module-level import) with names added: same module and level (`from`), every base
    name still there under the same alias, and none of the added names already in use in the base file."""
    if isinstance(b, ast.ImportFrom) and isinstance(n, ast.ImportFrom):
        if (b.module, b.level) != (n.module, n.level):
            return False
        bound = lambda a: a.asname or a.name       # noqa: E731
    elif isinstance(b, ast.Import) and isinstance(n, ast.Import):
        bound = lambda a: a.asname or a.name.split(".")[0]  # noqa: E731
    else:
        return False
    old = {(a.name, a.asname) for a in b.names}
    if "*" in {a.name for a in b.names} or not old <= {(a.name, a.asname) for a in n.names}:
        return False        # a star import binds names nobody can list; a base name dropped or re-aliased
    mine = {bound(a) for a in b.names}
    for a in n.names:
        if (a.name, a.asname) in old:
            continue
        if a.name == "*" or (bound(a) in taken and not (bound(a) in mine and a.asname is None)):
            return False    # `import a.b` -> `import a.b, a.c` binds `a` again, to the same module: allowed
    return True


def _py_body_kept(base: list[ast.stmt], now: list[ast.stmt], widen: dict | None = None) -> bool:
    """True when every statement of `base` is still in `now`, in the same order and unchanged (new
    statements may sit anywhere between them). A class is looked into: its header must be unchanged and its
    own body kept the same way. With `widen` (module level only) an import may also have names ADDED:
    `widen[\"taken\"]` are the names the base already uses, `widen[\"done\"]` collects the widened ones."""
    j = 0
    for b in base:
        want = ast.dump(b)
        while j < len(now):
            n = now[j]
            j += 1
            if ast.dump(n) == want:
                break
            if (isinstance(b, ast.ClassDef) and isinstance(n, ast.ClassDef) and b.name == n.name
                    and [ast.dump(x) for x in (*b.bases, *b.keywords, *b.decorator_list)]
                    == [ast.dump(x) for x in (*n.bases, *n.keywords, *n.decorator_list)]
                    and _py_body_kept(b.body, n.body)):
                break
            if widen is not None and _py_widens(b, n, widen["taken"]):
                widen["done"].append(True)
                break
        else:
            return False
    return True


def _py_added_only(base_src: str, now_src: str, widened: list | None = None) -> bool:
    """A Python test file that only gained code: nothing already in it was changed, reordered or shadowed.
    Every base statement is still there unchanged (inserting a line inside an existing test is a change to
    that test), and no test name, assigned test name or class the base defined is now defined twice. A
    module-level import may be widened (`from m import a` -> `from m import a, b`) when the new names
    rebind nothing the base file uses; `widened`, when given, gets an item for each widened import."""
    try:
        b, n = ast.parse(base_src), ast.parse(now_src)
    except (SyntaxError, ValueError):
        return False
    widen = {"taken": _py_bound(b), "done": []}
    if not _py_body_kept(b.body, n.body, widen):
        return False
    after = _py_defs(now_src)
    if any(after[name] > 1 for name in _py_defs(base_src)):
        return False
    if widened is not None and widen["done"]:
        widened.append(True)
    return True


def _only_added_lines(ws: str, base: str, raw: str, host: str = "", checkout: str = "") -> bool:
    """`git diff` of one file from the card's base to its working tree has added lines and no deleted ones."""
    r = _git(ws, "diff", "--numstat", "--no-ext-diff", "--no-renames", base, "--", f":(top,literal){raw}",
             host=host, checkout=checkout)
    if r.returncode != 0:
        return False
    rows = [ln.split("\t") for ln in r.stdout.splitlines() if ln.strip()]
    if len(rows) != 1 or len(rows[0]) < 2 or not rows[0][0].isdigit() or not rows[0][1].isdigit():
        return False        # binary, or not one file's numbers
    return int(rows[0][1]) == 0 and int(rows[0][0]) > 0


# ---- base: what the card is judged against ---------------------------------------
def _journaled_dispatch(rel: str, nid: str) -> dict:
    """The latest build `card.dispatched` event of the node ({} when none)."""
    from . import journal
    ev = [e for e in journal.read_entries(rel, kinds=["card.dispatched"])
          if e.get("node") == nid and e.get("role") != "review"]
    return ev[-1] if ev else {}


def _journaled_landed(rel: str, nid: str, dispatch_ev: dict) -> dict:
    """The node's `factory.landed` event for the round this card was dispatched in ({} when none).

    The factory journals a landing the moment the card's work reaches base, and that record outranks
    the git state, which keeps moving after it: base advances, a squash landing leaves the card's
    commits no ancestor of base, history is rewritten. An event counts only for its own round: one
    journaled before the latest build dispatch, or naming a different card, is an earlier round's
    landing (rework, undo) and must not mark this card landed."""
    from . import journal
    ev = [e for e in journal.read_entries(rel, kinds=["factory.landed"])
          if e.get("node") == nid]
    if not ev or not dispatch_ev:
        return {}
    last = ev[-1]
    if float(last.get("ts") or 0) < float(dispatch_ev.get("ts") or 0):
        return {}
    lc = str(last.get("card") or "").strip()
    dc = str(dispatch_ev.get("card") or "").strip()
    if lc and dc and lc != dc:
        return {}
    return last


def _commit(ws: str, ref: str | None, host: str = "", checkout: str = "") -> str | None:
    if not ref:
        return None
    r = _git(ws, "rev-parse", "--verify", "-q", f"{ref}^{{commit}}", host=host, checkout=checkout)
    return r.stdout.strip() if r.returncode == 0 and r.stdout.strip() else None


def _is_ancestor(ws: str, a: str, b: str, host: str = "", checkout: str = "") -> bool:
    """True when commit `a` is an ancestor of `b` (or the same commit)."""
    return _git(ws, "merge-base", "--is-ancestor", a, b, host=host, checkout=checkout).returncode == 0


def _base_ref(ws: str, rel: str, nid: str, meta: dict) -> dict | None:
    """Where the card's own work starts: {ref, how}. None when there is no base to judge against (a plain
    `dir:` workspace, nothing journaled), and verify then looks at uncommitted changes only.

    how == "landed": the journal holds a `factory.landed` for this card's round — the card's work is on
    base. Keep a real fork point when there is one: merge-base when it exists, is not HEAD (a --no-ff
    landing puts HEAD on base, which says nothing about the card) and has the dispatched `base_sha` as
    an ancestor — it is at or after base, e.g. the base commit the card merged in before a squash
    landing. Otherwise the base is the `base_sha` journaled when the worktree was cut: merge-base is
    HEAD, missing, or a rewrite moved it somewhere `base_sha` is not behind.
    how == "merge-base": `git merge-base <base branch> HEAD`. Attributes only the card's own commits, also after
    base was merged into the card or the card was rebased. It is HEAD itself once the card has
    landed on base, which says nothing about the card, so then
    how == "dispatch": the `base_sha` journaled when the worktree was cut. That one also lists whatever base
    changed after dispatch and the card merged in; it is only the fallback."""
    from . import overlays as ov
    host = ov.repo_host(meta)
    checkout = _checkout_on_host(meta) if host else ""
    ev = _journaled_dispatch(rel, nid)
    branch = (ev.get("base_branch") or "").strip()
    if not branch:
        w = str(meta.get("workspace") or "").strip()
        if w.startswith("worktrees:"):
            branch = w[len("worktrees:"):].strip()
    sha = _commit(ws, ev.get("base_sha"), host=host, checkout=checkout)
    head = _commit(ws, "HEAD", host=host, checkout=checkout)
    tip = _commit(ws, branch, host=host, checkout=checkout) if branch and branch != "HEAD" else None
    mb_sha = ""
    if tip and head:
        mb = _git(ws, "merge-base", tip, head, host=host, checkout=checkout)
        mb_sha = mb.stdout.strip() if mb.returncode == 0 else ""
    if sha and _journaled_landed(rel, nid, ev):
        # The journal says this card landed: its work is on base. Keep the real fork point when there
        # is one: merge-base when it exists, is not HEAD (a --no-ff landing puts HEAD on base, which
        # says nothing about the card), and has base_sha as an ancestor — it is at or after the
        # dispatched base, e.g. the base commit the card merged in before a squash landing. Otherwise
        # fall back to base_sha, the card's own starting point: merge-base is HEAD, missing, or a
        # rewrite moved it somewhere base_sha is not behind.
        if mb_sha and mb_sha != head and _is_ancestor(ws, sha, mb_sha, host=host, checkout=checkout):
            return {"ref": mb_sha, "how": "landed"}
        return {"ref": sha, "how": "landed"}
    if mb_sha:
        landed = mb_sha == head and sha is not None and sha != head
        if not landed:
            return {"ref": mb_sha, "how": "merge-base"}
    if sha:
        return {"ref": sha, "how": "dispatch"}
    return None


def _entries_since(ws: str, ref: str, host: str = "", checkout: str = "") -> tuple[list[dict], str]:
    """Same entry shape as `_status`, but for everything changed since `ref`: its commits AND the working
    tree on top (`git diff <ref>` compares the base to the working tree), plus untracked files."""
    status, prefix = _status(ws, host=host, checkout=checkout)
    r = _git(ws, "diff", "--name-status", "-M", "-z", "--no-ext-diff", ref, "--", ".",
             timeout=60, host=host, checkout=checkout)
    if r.returncode != 0:
        _read_failed(host, r, r.stderr.strip() or "git diff failed")
    toks = r.stdout.split("\0")

    def rel(p: str | None) -> str | None:
        if p is None:
            return None
        return p[len(prefix):] if prefix and p.startswith(prefix) else p
    out, i = [], 0
    while i < len(toks):
        code = toks[i]
        i += 1
        if not code:
            continue
        c = code[0]
        if c in "RC":
            orig, path = toks[i], toks[i + 1]
            i += 2
        else:
            orig, path = None, toks[i]
            i += 1
        out.append({"x": c, "y": " ", "path": path, "orig": orig, "rel": rel(path), "orig_rel": rel(orig)})
    out += [e for e in status if e["x"] == "?" or e["y"] == "?"]
    return out, prefix


_SKIP = re.compile(r"@pytest\.mark\.(?:skip|skipif|xfail)\b|\bpytest\.(?:skip|xfail)\(|@(?:unittest\.)?skip(?:If|Unless)?\b"
                   r"|\bself\.skipTest\(|\b(?:it|test|describe)\.(?:skip|todo|fixme)\b|\b(?:xit|xtest|xdescribe)\(")


def _skip_markers(src: str) -> int:
    """How many skip / xfail markers a test file's text carries (pytest, unittest, vitest, jest, playwright)."""
    return len(_SKIP.findall(src or ""))


def _tamper(ws: str, entries: list[dict], base: str = "HEAD", declared: list[str] | None = None,
            host: str = "", checkout: str = "", generated: list[str] | None = None) -> dict:
    """Test files this card deleted, renamed away, lost tests in or gained a skip marker in, judged against
    `base` (the merge-base the card was cut from; HEAD when no base is known, which only sees uncommitted work).
    A pre-existing test file the plan named under `changes_tests::` (passed in `declared`) is one this card is
    meant to change on purpose - rewritten, renamed, made stricter: it lands in `declared` instead of being
    flagged, and `run` still checks the suite holds before the declaration stands. A skip marker is flagged
    even there (a declared rewrite is not a licence to switch a test off). Test files under a `generated:`
    glob (snapshots, fixtures a tool writes) are not looked at. `items` types every flagged file
    ({file, code, why}); `findings.of` reads them. `added_only` lists the flagged files that only GAINED
    code: no existing test changed or defined twice, no skip marker, and no line deleted against `base`
    (a Python file is judged on its syntax tree instead, which lets a module-level import gain names:
    those files are also listed in `added_widened`). It is a fact about the diff; `run` keeps it only for files it lets through as extended, and
    `policy.decide` treats those as not moved."""
    files: list[str] = []
    why: list[str] = []
    items: list[dict] = []
    declared_hit: list[str] = []
    declared_why: list[str] = []
    added_only: list[str] = []
    added_widened: list[str] = []
    for e in entries:
        if e["x"] == "?" or e["y"] == "?":
            continue
        # (repo path, workspace-relative path, deleted?) of a pre-existing file this entry touched
        if e["orig"] is not None and "R" in (e["x"], e["y"]):
            cand = [(e["orig"], e["orig_rel"], True)]
        elif "D" in (e["x"], e["y"]):
            cand = [(e["path"], e["rel"], True)]
        elif e["orig"] is not None:  # copy: the source is untouched
            continue
        else:
            cand = [(e["path"], e["rel"], False)]
        # a rename is seen as the old file going: match the declaration against either side
        is_declared = bool(declared) and any(_owns(declared, p) for p in (e["rel"], e["orig_rel"]) if p)
        for raw, rel, deleted in cand:
            if not rel or not _is_test_path(rel) or fnd.match_generated(rel, generated):
                continue
            head = _git(ws, "show", f"{base}:{raw}", host=host, checkout=checkout)
            if head.returncode != 0:  # not in the base: a new test file is fine
                continue
            msg = (f"deleted existing test file {rel}" if deleted
                   else f"modified existing test file {rel}")
            code = "tamper_deleted_file" if deleted else "tamper_undeclared_edit"
            now = "" if deleted else _file_text(ws, rel, host=host, checkout=checkout)
            if not deleted and rel.endswith(".py"):
                gone = sorted(_py_tests(head.stdout) - _py_tests(now))
                if gone:
                    msg += " (removed test: " + ", ".join(gone) + ")"
                    code = "tamper_deleted_assertion"
            if not deleted and _skip_markers(now) > _skip_markers(head.stdout):
                smsg = f"added skip marker in {rel}"
                if rel not in files:
                    files.append(rel)
                why.append(smsg)
                items.append({"file": rel, "code": "tamper_skip_marker", "why": smsg})
                continue
            if not is_declared and not deleted and code == "tamper_undeclared_edit" and rel not in added_only:
                if rel.endswith(".py"):
                    # judged on the syntax tree, so an import line that gained names is not a changed
                    # test; any other deleted line (a comment, a layout change) stays strict
                    widened: list = []
                    if _py_added_only(head.stdout, now, widened) and (
                            widened or _only_added_lines(ws, base, raw, host=host, checkout=checkout)):
                        added_only.append(rel)
                        if widened:
                            added_widened.append(rel)
                elif _only_added_lines(ws, base, raw, host=host, checkout=checkout):
                    added_only.append(rel)
            if is_declared:
                if rel not in declared_hit:
                    declared_hit.append(rel)
                declared_why.append(msg)
                continue
            if rel not in files:
                files.append(rel)
            why.append(msg)
            items.append({"file": rel, "code": code, "why": msg})
    out = {"ok": not files, "files": files, "why": why}
    if items:
        out["items"] = items
    if added_only:
        out["added_only"] = added_only
    if added_widened:
        out["added_widened"] = added_widened
    if declared_hit:
        out["declared"] = declared_hit
        out["declared_why"] = declared_why
    return out


def _scope(entries: list[dict], owned: list[str], others_owned: dict[str, list[str]],
           generated: list[str] | None = None) -> dict:
    outside, owned_changed, others, gen = [], [], {}, []
    seen: set[str] = set()
    for e in entries:
        for rel in (e["rel"], e["orig_rel"]):
            if not rel or rel in seen or _ignored(rel):
                continue
            seen.add(rel)
            if fnd.match_generated(rel, generated) and not _owns(owned, rel):
                gen.append(rel)       # a built artefact (`generated:`), never a scope violation
                continue
            if _owns(owned, rel):
                owned_changed.append(rel)
                continue
            who = [n for n, anchors in others_owned.items() if _owns(anchors, rel)]
            if who:
                others[rel] = who
            else:
                outside.append(rel)
    out = {"ok": not outside, "outside": sorted(outside), "owned_changed": sorted(owned_changed),
           "others": {k: others[k] for k in sorted(others)}}
    if gen:
        out["generated"] = sorted(gen)
    return out


def _drop_preexisting(scope: dict, ws: str, rel: str, nid: str, card: str) -> None:
    """Shared checkout, no base to diff against: an out-of-scope file last written before the card was
    handed over was already dirty then, so it is someone else's change, not this card's.

    a research card was stopped as a scope violation
    for `.gitignore`, uncommitted in the shared checkout since the night before the card was dispatched.
    Moved to `scope["preexisting"]` so the report still shows it. Nothing moves when there is no hand-over
    time to date the card by."""
    since, _head = _dispatched(rel, nid, card) if rel else (None, None)
    if since is None or not scope.get("outside"):
        return
    keep, old = [], []
    for path in scope["outside"]:
        when = _mtime(ws, path)
        if when is None:
            when = _dir_mtime(ws, path)
        (old if when is not None and when <= since else keep).append(path)
    if old:
        scope["outside"] = keep
        scope["ok"] = not keep
        scope["preexisting"] = old


def _mtime(ws: str, rel: str) -> float | None:
    """Last write time of a changed path; None when it is gone (a deletion) or unreadable."""
    try:
        return os.stat(os.path.join(ws, rel)).st_mtime
    except OSError:
        return None


# ---- confinement: did the card write in the live checkout under `repo:`? ------
def _plan_repo(plan) -> str | None:
    """The plan's `repo:` as an absolute path (a `dir:`/`worktree:` prefix is tolerated); None when unset."""
    repo = ((plan.meta or {}).get("repo") or "").strip()
    for pre in ("dir:", "worktree:"):
        if repo.startswith(pre):
            repo = repo[len(pre):].strip()
    return os.path.abspath(os.path.expanduser(repo)) if repo else None


def same_checkout(a: str, b: str) -> bool:
    """True when two paths are the same checkout (one inside the other, symlinks resolved)."""
    try:
        ra, rb = os.path.realpath(a), os.path.realpath(b)
    except OSError:
        return False
    return ra == rb or ra.startswith(rb + os.sep) or rb.startswith(ra + os.sep)


def _dispatched(rel: str, nid: str, card: str = "") -> tuple[float | None, str | None]:
    """(hand-over time, head at hand-over) of this card, from the node's newest `card.dispatched` event."""
    from . import journal
    ts, head = None, None
    for e in journal.read_entries(rel, kinds=["card.dispatched"]):
        if e.get("node") != nid:
            continue
        if card and e.get("card") and e.get("card") != card:
            continue
        t = e.get("ts")
        if t is not None and (ts is None or float(t) >= ts):
            ts = float(t)
            head = (str(e["head"]) if e.get("head") else None)
    return ts, head


def _dir_mtime(root: str, rel: str) -> float | None:
    """Last write time of the directory holding `rel`: how a deletion is dated (the file itself is gone)."""
    try:
        return os.stat(os.path.join(root, os.path.dirname(rel))).st_mtime
    except OSError:
        return None


def _differs(root: str, entry: dict, rel: str) -> bool:
    """Is this status entry a real change? A file only touched (mtime bumped, same bytes) is not."""
    if entry.get("x") == "?" or entry.get("y") == "?":
        return True                                       # a new file is always a change
    return _git(root, "diff", "--quiet", "HEAD", "--", rel).returncode != 0


def checkout_drift(plan, nid: str, ws: str | None, owned: list[str], *, rel: str = "",
                   card: str = "", now: float | None = None) -> dict:
    """Did this card's files change in the LIVE checkout under `repo:` while the card was being built?

    two builders resolved their file paths against `repo:` and edited
    the live checkout while their process cwd was the workspace worktree; the live cron imported the
    unreviewed changes within a minute. Scope and tamper only ever read the workspace, so a change in
    the checkout the plan names as `repo:` was invisible to verification.

    A path counts when it is one of this card's owned anchors, the live checkout is dirty there, its
    last write is after the card was handed over (its `card.dispatched` time), and the bytes really
    differ from HEAD. The checkout's HEAD moving onto an owned file during the card counts too. Nothing
    is reported when workers build in the repo itself (the workspace checks already see those writes),
    when the plan names no `repo:`, or when there is no hand-over time to date the card by: a change
    that cannot be dated to this card is not charged to it.
    """
    repo = _plan_repo(plan)
    out: dict = {"ok": True, "checked": False, "repo": repo, "files": [], "why": [], "since": None,
                 "head": {"was": None, "now": None, "moved": False}, "note": None}
    if (plan.nodes[nid].f("worktree") or "").strip() or str(plan.meta.get("workspace") or "").strip().startswith("worktrees:"):
        # A per-card worktree lands onto the repo's branch: sibling cards landing and the owner committing move
        # the repo checkout legitimately, so a change there cannot be charged to this card. Only a shared `dir:`
        # workspace has a live checkout a builder can wrongly write to.
        out["note"] = "this task builds in its own working copy, which lands onto the repo branch: nothing to compare"
        return out
    if not repo or not os.path.isdir(repo):
        out["note"] = "the plan names no repo: checkout to compare with"
        return out
    if ws and same_checkout(ws, repo):
        out["note"] = "workers build in the repo checkout itself: the workspace checks already see it"
        return out
    since, head_was = _dispatched(rel, nid, card) if rel else (None, None)
    if since is None:
        out["note"] = "no hand-over time is recorded for this task, so a change cannot be dated to it"
        return out
    if _git(repo, "rev-parse", "--verify", "-q", "HEAD").returncode != 0:
        out["note"] = "the repo: checkout is not a git repository"
        return out
    out["checked"] = True
    out["since"] = datetime.fromtimestamp(since).astimezone().isoformat(timespec="seconds")
    head_now = (_git(repo, "rev-parse", "HEAD").stdout or "").strip() or None
    out["head"] = {"was": head_was, "now": head_now,
                   "moved": bool(head_was and head_now and head_was != head_now)}
    stamp = datetime.fromtimestamp(since).astimezone().strftime("%H:%M")
    files: list[str] = []
    why: list[str] = []
    try:
        entries, _prefix = _status(repo)
    except (RuntimeError, OSError, subprocess.SubprocessError) as e:
        out["note"] = f"could not read the repo: checkout ({e})"
        return out
    for e in entries:
        path = e.get("rel")
        if not path or _ignored(path) or not _owns(owned, path):
            continue
        when = _mtime(repo, path)
        if when is None:
            when = _dir_mtime(repo, path)
        if when is None or when <= since or not _differs(repo, e, path):
            continue
        if path not in files:
            files.append(path)
            why.append(f"{path} changed in the live checkout after the task started at {stamp}, "
                       f"and it is one of this task's files")
    if out["head"]["moved"]:
        log = _git(repo, "log", "--name-only", "--format=", f"{head_was}..{head_now}")
        touched = [ln.strip() for ln in (log.stdout or "").splitlines() if ln.strip()]
        hit = [p for p in touched if _owns(owned, p)]
        if hit:
            for p in hit:
                if p not in files:
                    files.append(p)
            why.append("the live checkout moved on (" + str(head_was)[:8] + " -> " + str(head_now)[:8]
                       + ") with this task's files: " + ", ".join(hit[:5]))
    out["files"] = sorted(files)
    out["why"] = why
    out["ok"] = not files
    return out


# ---- counts -------------------------------------------------------------------
def parse_counts(text: str) -> tuple[int | None, int | None]:
    """(passed, failed) from node --test (`ℹ pass N` / `ℹ fail N`, or TAP `# pass N`) or pytest
    (`N passed, M failed`) or unittest (`Ran N tests` + `OK`/`FAILED (failures=a, errors=b)`); (None, None)
    when the output has none of them."""
    text = text or ""
    np_ = re.findall(r"(?m)^\s*(?:ℹ|#)\s+pass\s+(\d+)\s*$", text)
    nf = re.findall(r"(?m)^\s*(?:ℹ|#)\s+fail\s+(\d+)\s*$", text)
    if np_ or nf:
        return (int(np_[-1]) if np_ else 0), (int(nf[-1]) if nf else 0)
    ran = re.findall(r"(?m)^Ran (\d+) tests? in [\d.]+s\s*$", text)  # unittest
    if ran:
        tail = text[text.rfind("Ran " + ran[-1]):]
        res = re.search(r"(?m)^(OK|FAILED)\b(?:\s*\(([^)]*)\))?", tail)
        if res:
            kv = dict((k.strip(), int(v)) for k, v in re.findall(r"(\w+)=(\d+)", res.group(2) or ""))
            failed = kv.get("failures", 0) + kv.get("errors", 0) + kv.get("unexpected_successes", 0)
            skipped = kv.get("skipped", 0) + kv.get("expected_failures", 0)
            return int(ran[-1]) - failed - skipped, failed
    lines = [ln for ln in text.splitlines() if re.search(r"\b(passed|failed|error|errors)\b", ln)
             and re.search(r"\d+\s+(passed|failed|errors?)", ln)]
    if not lines:
        return None, None
    last = lines[-1]
    passed = re.search(r"(\d+)\s+passed", last)
    failed = sum(int(m) for m in re.findall(r"(\d+)\s+(?:failed|errors?)\b", last))
    return (int(passed.group(1)) if passed else 0), failed


def _failing_lines(text: str, root: str | None = None) -> list[str]:
    """Each failure line in the output resolved to its test file, repeats kept (one per failing test), from
    node --test (`test at tests/x.test.js:1:1`, `✖ tests/x.test.js`), pytest (`FAILED tests/test_x.py::name`,
    `ERROR tests/test_x.py`), vitest / jest (` FAIL  src/x.test.ts > suite > name`) and unittest."""
    text = text or ""
    found = re.findall(r"(?m)^(?:FAILED|ERROR) ([^\s:]+\.py)", text)
    found += re.findall(r"(?m)^\s*FAIL\s+([^\s>]+\.(?:m?[jt]sx?|cjs))\b", text)
    found += [u for u in (_unittest_file(m) for m in re.findall(r"(?m)^(?:FAIL|ERROR): \S+ \(([\w.]+)\)", text)) if u]
    # node --test prints `test at file:line` once per failing test and `✖ file (ms)` for a file-level failure:
    # count a summary line only when the file has no `test at` line of its own
    at = [_resolve_test_file(f, root).lstrip("./") for f in re.findall(r"(?m)^\s*test at ([^\s:]+):\d+", text)]
    found += re.findall(r"(?m)^\s*test at ([^\s:]+):\d+", text)
    found += [f for f in re.findall(r"(?m)^\s*✖ ([^\s(]+\.(?:m?js|ts|cjs))\b", text)
              if _resolve_test_file(f, root).lstrip("./") not in at]
    resolved = [_resolve_test_file(f, root).lstrip("./") for f in found]
    return [f for f in resolved if "/" in f or f.endswith((".py", ".js", ".mjs", ".ts"))]


def failing_files(text: str, root: str | None = None) -> list[str]:
    """Test files that failed. Sorted, unique."""
    return sorted(set(_failing_lines(text, root)))


def failing_counts(text: str, root: str | None = None) -> dict[str, int]:
    """Test files that failed and how many failure lines named each, so a file whose failures cleared on a
    rerun can be taken off the failure count. A file named only by a summary line counts once."""
    counts: dict[str, int] = {}
    for f in _failing_lines(text, root):
        counts[f] = counts.get(f, 0) + 1
    return counts


def _unittest_file(ident: str) -> str:
    """`test_library.Listing.test_x` -> `test_library.py`; import failures
    (`unittest.loader._FailedTest.test_library`) name the module last."""
    parts = ident.split(".")
    if ident.startswith("unittest.loader._FailedTest."):
        return parts[-1].replace(".", "/") + ".py"
    mod = []
    for x in parts:
        if x[:1].isupper():
            break
        mod.append(x)
    if not mod or mod == parts:
        mod = parts[:-1] or parts
    return "/".join(mod) + ".py"


def _resolve_test_file(path: str, root: str | None) -> str:
    """unittest names modules relative to its start dir (`discover -s tests`), so a bare `test_x.py`
    is looked up in the workspace and replaced by its repo path when exactly one file matches."""
    if not root or os.path.exists(os.path.join(root, path)):
        return path
    hits = [str(h.relative_to(root)) for h in Path(root).rglob(path)
            if not any(part.startswith(".") or part in ("node_modules", "__pycache__") for part in h.relative_to(root).parts)]
    return hits[0] if len(hits) == 1 else path


def _measure(cmd: str, cwd: str, timeout: float) -> dict:
    code, dur, out = _sh(cmd, cwd, timeout)
    passed, failed = parse_counts(out)
    per = failing_counts(out, cwd)
    m = {"exit": code if code is not None else 124, "passed": passed, "failed": failed,
         "failing": sorted(per), "failing_counts": per, "dur_s": round(dur, 2), "out_tail": out[-OUT_TAIL:]}
    return {**m, "timed_out": round(timeout)} if code is None else m


def plan_test_timeout(meta: dict | None) -> float:
    """Seconds the plan's `test:` suite may run: its `test_timeout:` frontmatter (a whole number of seconds),
    else DEFAULT_TEST_TIMEOUT. A suite cut off by the limit exits 124 and reads as a failure, so a project whose
    full suite takes longer than five minutes must raise it."""
    try:
        v = int(str((meta or {}).get("test_timeout", "")).strip())
    except ValueError:
        return DEFAULT_TEST_TIMEOUT
    return float(v) if v > 0 else DEFAULT_TEST_TIMEOUT


def _baseline_on_head(ws: str, prefix: str, cmd: str, timeout: float, ref: str = "HEAD",
                      share: tuple[str, ...] = ()) -> dict | None:
    """Run `cmd` on a clean detached worktree of `ref` (HEAD, or the card's base); the worktree is always removed.
    `share` names more folders of the workspace the command needs there (a package's node_modules)."""
    if _git(ws, "rev-parse", "--verify", "-q", ref).returncode != 0:
        return None
    tmp = tempfile.mkdtemp(prefix="plangraph-baseline-")
    wt = os.path.join(tmp, "wt")
    try:
        if _git(ws, "worktree", "add", "--detach", wt, ref, timeout=120).returncode != 0:
            return None
        # the same shared toolchain a card worktree gets (.venv, web/node_modules): without it a `test:` line like
        # `.venv/bin/python -m pytest` cannot start here (exit 127) and the comparison has no baseline at all
        from .dispatch import _link_toolchain
        _link_toolchain(ws, wt)
        cwd = os.path.join(wt, prefix) if prefix else wt
        for rel in share:
            src, dst = os.path.join(ws, rel), os.path.join(cwd, rel)
            if os.path.isdir(src) and not os.path.lexists(dst) and os.path.isdir(os.path.dirname(dst)):
                os.symlink(os.path.realpath(src), dst, target_is_directory=True)
        return _measure(cmd, cwd, timeout)
    finally:
        _git(ws, "worktree", "remove", "--force", wt)
        shutil.rmtree(tmp, ignore_errors=True)
        _git(ws, "worktree", "prune")


def _dispatched_baseline(rel: str, nid: str) -> dict | None:
    """Structured baseline from the latest `card.dispatched` event of the node, if it carries one."""
    from . import journal
    ev = [e for e in journal.read_entries(rel, kinds=["card.dispatched"]) if e.get("node") == nid]
    b = ev[-1].get("baseline") if ev else None
    if not isinstance(b, dict) or b.get("exit") is None:
        return None
    passed, failed = b.get("passed"), b.get("failed")
    if passed is None and failed is None:
        passed, failed = parse_counts(str(b.get("summary") or ""))
    try:
        return {"exit": int(b["exit"]), "passed": passed, "failed": failed}
    except (TypeError, ValueError):
        return None


def _new_failing(now: dict | None, base: dict | None) -> list[str]:
    """Test files that fail in `now` and did not fail in the baseline, sorted. Empty when the baseline does not
    name its failing files (a baseline sent with the card carries counts only) or is not a measurement worth
    reading names from (a run that timed out or could not start counts and names nothing). Files are compared,
    not tests: a different test failing in a file that already failed is not named here."""
    names = (base or {}).get("failing")
    if names is None or not _measured_baseline(base):
        return []
    before = set(names)
    return sorted(f for f in ((now or {}).get("failing") or []) if f not in before)


def _no_higher_failures(base: dict | None, now: dict | None) -> bool:
    """Both runs carry a failure count and the run added none: the count rule alone would pass it."""
    b, n = (base or {}).get("failed"), (now or {}).get("failed")
    return b is not None and n is not None and n <= b


def _measured_baseline(m: dict | None) -> bool:
    """A baseline worth reading failure names from, and so worth replacing a baseline sent with the card:
    green, or red with a failure count and the files that failed. A run that timed out or could not start
    has neither, so it says nothing about the base and the sent baseline keeps deciding."""
    if not m or m.get("exit") is None:
        return False
    return m["exit"] == 0 or (m.get("failed") is not None and bool(m.get("failing")))


def _regression(cmd: str | None, base: dict | None, now: dict | None) -> dict:
    """Compare the run with its baseline. Red now is a regression when there is no baseline, when the baseline
    does not name its failing files and the failure count got worse, or when a test file fails now that did not
    fail in the baseline, even if the count is no higher; `new_failing` names those files. Files are compared,
    not tests: a different test failing in a file that already failed is still not seen."""
    if not cmd:
        return {"ok": None, "cmd": None, "baseline": None, "now": None}
    def picked(d: dict | None, now_side: bool) -> dict | None:
        if d is None:
            return None
        out: dict = {k: d.get(k) for k in ("exit", "passed", "failed")}
        if now_side:
            # keep which test files failed in the journal, so a held card says where the red is without a rerun
            out["failing"] = d.get("failing") or []
            if d.get("timed_out"):
                out["timed_out"] = d["timed_out"]
        elif d.get("failing") is not None:
            out["failing"] = d["failing"]   # a baseline sent with the card has counts only: no names here
        return out
    base_o, now_o = picked(base, False), picked(now, True)
    new_files = _new_failing(now, base)
    ok: bool | None
    if now_o is None:
        ok = None
    elif now_o["exit"] == 0:
        ok = True
    elif base_o is None:
        ok = False   # red now and nothing to compare with
    elif new_files:
        ok = False   # a file that did not fail before fails now, whatever the count
    elif now_o["failed"] is not None and base_o["failed"] is not None:
        ok = now_o["failed"] <= base_o["failed"]
    else:
        ok = False   # red now, counts unavailable: cannot show it did not get worse
    out = {"ok": ok, "cmd": cmd, "baseline": base_o, "now": now_o, **_unstarted_note(now_o, now)}
    if new_files:
        out["new_failing"] = new_files
    return out


def _unstarted_note(now_o: dict | None, now: dict | None) -> dict:
    """`could_not_start: <the first line of the suite's output>` when the `test:` suite itself never ran
    (exit 126/127 - no `.venv` in the worktree, say). Red, but not a regression: nothing got worse than the
    baseline because no test ran, so `_summary` says so in words instead of shouting REGRESSION."""
    if now_o is None or now_o.get("exit") not in COULD_NOT_START:
        return {}
    return {"could_not_start": _first_line((now or {}).get("out_tail"))}


def _no_new_failures(now: dict | None, base: dict | None, regression: dict, owned: list) -> bool:
    """True when the run's failures are not this task's doing: none at all, all in other open tasks' tests,
    or pre-existing - no more failures than the baseline, no test file the baseline did not name and none in a
    test file the task owns. Files are compared, not tests: a different test failing in a file the baseline
    already failed is not seen as new here."""
    if not now or not now.get("failed"):
        return True
    if regression.get("others_failing"):
        return True
    if regression.get("new_failing") or _new_failing(now, base):
        return False
    bf = (base or {}).get("failed")
    if bf is None or now["failed"] > bf:
        return False
    return not any(_owns(owned, f) for f in (now.get("failing") or []))


def _fmt_counts(d: dict | None) -> str:
    if not d or d.get("passed") is None:
        return "exit %s" % (d or {}).get("exit", "?")
    s = f"{d['passed']} pass"
    if d.get("failed"):
        s += f", {d['failed']} fail"
    return s


def _first_line(out: str | None) -> str:
    """The first non-empty line of a command's output: the shell's own words for a check that could not start."""
    for ln in (out or "").splitlines():
        if ln.strip():
            return ln.strip()
    return ""


def _summary(criteria: list[dict], scope: dict, tamper: dict, regression: dict, manual: list[str],
             confinement: dict | None = None, suite_where: str = "at landing") -> str:
    runnable = [c for c in criteria if c["ok"] is not None]
    # a check whose command could not start (exit 126/127) never ran a test: it is red, but it is counted in
    # words, never as a failure - so a summary can never read as a test that failed when none ran
    unstarted = [c for c in runnable if c.get("could_not_start")]
    started = [c for c in runnable if not c.get("could_not_start")]
    green = sum(1 for c in started if c["ok"])
    parts = []
    if started:
        parts.append(f"{green} check{'s' * (green != 1)} passed"
                     + (f", {len(started) - green} failed" if green != len(started) else ""))
    elif not unstarted:
        parts.append("no runnable checks")
    n_files = len(scope["owned_changed"]) + len(scope["outside"])
    parts.append(f"{n_files} file{'s' * (n_files != 1)} changed")
    if scope["outside"]:
        parts.append(f"{len(scope['outside'])} outside scope")
    if not tamper["ok"]:
        parts.append(f"tests tampered ({len(tamper['files'])})")
    if tamper.get("declared"):
        parts.append("declared test change (" + ", ".join(tamper["declared"]) + ")")
    conf_files = (confinement or {}).get("files") or []
    if conf_files:
        parts.append(f"{len(conf_files)} file{'s' * (len(conf_files) != 1)} changed in the live checkout")
    if manual:
        parts.append(f"{len(manual)} manual")
    r = regression
    if r["now"] is not None and (r["now"]["passed"] is not None or r["now"]["exit"] != 0):
        if r["now"].get("exit") in COULD_NOT_START:
            # the plan's `test:` suite could not start either: the same words as an accept line that could
            # not, and never REGRESSION - no test ran, so nothing got worse than the baseline
            unstarted.append({"out_tail": r.get("could_not_start") or ""})
        else:
            txt = f"tests {_fmt_counts(r['now'])}"
            if r["now"].get("timed_out"):   # cut off, not failed: say so and how to give it longer
                txt = f"tests stopped after the {r['now']['timed_out']} s limit (set test_timeout: in the plan)"
            if r["baseline"] is not None and r.get("scoped") is None:
                txt += f" (was {_fmt_counts(r['baseline'])})"
            if r["ok"] is False:
                txt += " REGRESSION"
            if r.get("new_failing"):
                more = len(r["new_failing"]) - 3
                txt += ": new failing " + ", ".join(r["new_failing"][:3]) + (f" (+{more} more)" if more > 0 else "")
            parts.append(txt)
    if r.get("scoped") is not None:
        pk = [p["now"] for p in r.get("packages") or []]
        if pk:
            parts.append("npm test " + ", ".join(_fmt_counts(p) for p in pk))
        parts.append("regression " + (f"scoped to {len(r['scoped'])} test file(s)" if r["scoped"]
                                      else "skipped: no tests touch the changed files")
                     + f" (the whole suite runs {suite_where})")
    if unstarted:
        why = _first_line(unstarted[0].get("out_tail"))
        parts.append(f"{len(unstarted)} check{'s' * (len(unstarted) != 1)} could not start"
                     + (f" ({why})" if why else ""))
    return " · ".join(parts)


def _run_screens(screens: list[tuple[dict, str]], ws: str, preview: str, preview_root: str = "",
                 preview_query: str = "") -> dict | None:
    """Judge every `screen:` criterion from one `see` run (one browser start per verification).
    Fills each item's ok/dur_s/out_tail; returns {out, seconds} when the browser ran. A check that could not
    run is red (ok False, 'could not run: ...'), never a pass."""
    if not screens:
        return None
    from . import see as _see
    t0 = time.monotonic()
    results, facts = _see.check_lines(ws, preview, [chk for _, chk in screens],
                                       preview_root=preview_root, preview_query=preview_query)
    dur = round(time.monotonic() - t0, 2)
    for (item, _), (ok, msg) in zip(screens, results):
        item.update(ok=ok, dur_s=dur, out_tail=msg)
    return {"out": facts["out"], "seconds": facts["seconds"]} if facts else None


# ---- hand-off scope ----------------------------------------------------------
# At a kanban hand-off (the lane-flow gate) the gate must not pay for the whole suite again:
# the full suite already runs once at landing. So `handoff` mode restricts the regression
# section to the tests that touch the card's changed files; the accept lines still all run.
# A `land: pr` plan scopes every local run the same way: CI is the full gate.

_EVERYTHING_FILES = frozenset({"conftest.py", "pyproject.toml", "setup.cfg", "setup.py",
                               "pytest.ini", "tox.ini"})
_SKIP_DIRS = {"__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache",
              "node_modules", ".git", ".venv", "web_dist"}


def _touches_everything(rel: str) -> bool:
    """A change pytest cannot scope around: its config and conftest files can affect any test."""
    return PurePosixPath(rel).name in _EVERYTHING_FILES


def _test_files(ws: str) -> list[str]:
    """All pytest test files in the workspace (workspace-relative), skipping build and cache dirs."""
    out = []
    for dirpath, dirnames, filenames in os.walk(ws):
        dirnames[:] = [d for d in dirnames if d not in _SKIP_DIRS]
        for f in filenames:
            if not f.endswith(".py"):
                continue
            p = os.path.relpath(os.path.join(dirpath, f), ws)
            if _is_test_path(p):
                out.append(p)
    return sorted(out)


def _imports_of(ws: str, rel: str) -> tuple[set[str], list[tuple[str, set[str]]]]:
    """(imported module names, [(module, names)]) of a Python test file; empty when unreadable."""
    plain: set[str] = set()
    froms: list[tuple[str, set[str]]] = []
    try:
        with open(os.path.join(ws, rel), encoding="utf-8", errors="replace") as fh:
            src = fh.read()
    except OSError:
        return plain, froms
    try:
        tree = ast.parse(src)
    except SyntaxError:
        plain |= set(re.findall(r"(?m)^\s*import\s+([A-Za-z_][\w.]*)", src))
        plain |= set(re.findall(r"(?m)^\s*from\s+([A-Za-z_][\w.]*)\s+import", src))
        return plain, froms
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            plain |= {a.name for a in node.names}
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            plain.add(node.module)
            froms.append((node.module, {a.name for a in node.names if a.name != "*"}))
    return plain, froms


def _refs_module(plain: set[str], froms: list[tuple[str, set[str]]], mod: str) -> bool:
    """Does the file import module ``mod`` (``a.b.c``) — including ``from a.b import c``?"""
    if any(m == mod or m.startswith(mod + ".") for m in plain):
        return True
    if "." in mod:
        pkg, leaf = mod.rsplit(".", 1)
        return any(m == pkg and leaf in names for m, names in froms)
    return False


def scoped_test_files(ws: str, changed: list[str]) -> tuple[list[str], list[str]]:
    """The tests a card's changed files must run at hand-off.

    Returns ``(selection, broad)``: the selection is the changed test files themselves plus the
    test files that import a changed Python module (only ``.py`` tests — pytest selects them;
    any other test kind runs with the whole suite at landing, and at hand-off too when the card
    changed an existing test file). ``broad`` names
    changed files that can touch every test (pytest config, conftest, setup): when it is non-empty
    no scoping is possible and the caller runs the whole suite as written.
    """
    changed = sorted({c for c in changed if c and not _ignored(c)})
    broad = [c for c in changed if _touches_everything(c)]
    if broad:
        return [], broad
    sel = {c for c in changed if c.endswith(".py") and _is_test_path(c)}
    mods: list[str] = []
    for c in changed:
        if c.endswith(".py") and not _is_test_path(c):
            mods.append(c[:-3].replace("/", "."))
    if mods:
        for tf in _test_files(ws):
            if tf in sel:
                continue
            plain, froms = _imports_of(ws, tf)
            if any(_refs_module(plain, froms, m) for m in mods):
                sel.add(tf)
    return sorted(sel), []


def scoped_command(cmd: str, files: list[str], ws: str) -> str | None:
    """The suite command restricted to ``files`` (workspace-relative).

    ``None`` when ``cmd`` does not name pytest (or does not parse) — the scope cannot be read,
    so the caller runs the suite as written. Existing path arguments (``tests``) are replaced
    by the selection; option values and everything else are carried over.
    """
    try:
        toks = shlex.split(cmd)
    except ValueError:
        return None
    i = None
    for j, t in enumerate(toks):
        if t in ("pytest", "py.test"):
            i = j
            break
        if t == "-m" and j + 1 < len(toks) and toks[j + 1] in ("pytest", "py.test"):
            i = j + 1
            break
    if i is None:
        return None
    head, rest = toks[: i + 1], toks[i + 1:]
    kept = [t for t in rest if t.startswith("-") or not os.path.exists(os.path.join(ws, t))]
    return " ".join(shlex.quote(t) for t in head + kept + files)


_JS_SUFFIXES = (".js", ".mjs", ".cjs", ".jsx", ".ts", ".mts", ".cts", ".tsx")


def _js_scripts(text: str) -> tuple[str, str, str]:
    """What `npm test` runs in a package.json: its `test`, `pretest` and `posttest` scripts."""
    try:
        s = json.loads(text).get("scripts")
    except (ValueError, AttributeError):
        return "", "", ""
    if not isinstance(s, dict):
        return "", "", ""
    return (str(s.get("test") or "").strip(), str(s.get("pretest") or "").strip(),
            str(s.get("posttest") or "").strip())


def _package_test(text: str) -> str:
    """The `test` script of a package.json, '' when it has none or does not parse."""
    return _js_scripts(text)[0]


def _js_test_runner(ws: str, prefix: str, ref: str, test: str, at_ref: bool) -> tuple | None:
    """What `npm test` runs for one JavaScript or TypeScript test file: the nearest package.json above it
    that has a `test` script, and that manifest's `test`, `pretest` and `posttest` scripts. None when no
    package above it has one. With `at_ref` the manifests are read from `ref` instead of the working tree."""
    for d in PurePosixPath(test).parents:
        rel = "" if str(d) == "." else str(d)
        manifest = f"{rel}/package.json" if rel else "package.json"
        if at_ref:
            g = _git(ws, "show", f"{ref}:{prefix.rstrip('/') + '/' if prefix else ''}{manifest}")
            text = g.stdout if g.returncode == 0 else ""
        else:
            text = _file_text(ws, manifest)
        script, pre, post = _js_scripts(text)
        if script:
            return manifest, script, pre, post
    return None


def _js_tests_changed_runner(ws: str, prefix: str, ref: str, tests: list[str]) -> list[str]:
    """The edited JavaScript or TypeScript tests whose `npm test` the task changed: the script that runs
    (`test`, `pretest`, `posttest`) or the nearest manifest that has one, compared with `ref`. Such an edit
    stays held: the task must not pick the command that judges it."""
    out: list[str] = []
    for t in tests:
        if t.endswith(_JS_SUFFIXES) and (
                _js_test_runner(ws, prefix, ref, t, False) != _js_test_runner(ws, prefix, ref, t, True)):
            out.append(t)
    return out


def _js_test_script_changed(ws: str, prefix: str, ref: str, tests: list[str]) -> bool:
    """True when the task changed what `npm test` runs for an edited JS/TS test since `ref`."""
    return bool(_js_tests_changed_runner(ws, prefix, ref, tests))


def js_packages(ws: str, prefix: str, ref: str, tests: list[str]) -> list[str]:
    """The folders ('' is the workspace itself) whose `npm test` covers these JavaScript or TypeScript test
    files: the nearest package.json above each one that has a `test` script. A package whose scripts are not
    the ones in `ref` is left out, because a task must not pick the command that judges it."""
    out: list[str] = []
    for t in tests:
        if not t.endswith(_JS_SUFFIXES):
            continue
        now = _js_test_runner(ws, prefix, ref, t, False)
        if now is None or now != _js_test_runner(ws, prefix, ref, t, True):
            continue
        rel = now[0][: -len("/package.json")] if now[0] != "package.json" else ""
        if rel not in out:
            out.append(rel)
    return out


def _measure_package(ws: str, prefix: str, ref: str, pkg: str, timeout: float) -> dict:
    """One package's `npm test` now and on `ref`. `holds`: green, with a passing count that did not drop."""
    cmd = (f"cd {shlex.quote(pkg)} && " if pkg else "") + "CI=1 npm test"
    now = _measure(cmd, ws, timeout)
    base = _baseline_on_head(ws, prefix, cmd, timeout, ref,
                             share=(f"{pkg}/node_modules" if pkg else "node_modules", "node_modules"))
    reg = _regression(cmd, base, now)
    np_, bp = now.get("passed"), (base or {}).get("passed")
    return {"base": base, "now": now, "regression": reg,
            "holds": reg["ok"] is True and np_ is not None and bp is not None and np_ >= bp}


_RUNNERS = ("pytest", "py.test", "vitest", "jest")


def file_command(cmd: str, files: list[str], ws: str) -> str | None:
    """The suite command restricted to `files` (pytest, vitest, jest, `node --test`); None when the command is
    none of those, so the caller reruns the suite as written."""
    scmd = scoped_command(cmd, files, ws)
    if scmd:
        return scmd
    try:
        toks = shlex.split(cmd)
    except ValueError:
        return None
    i = next((j for j, t in enumerate(toks) if os.path.basename(t) in _RUNNERS[2:]
              or (t == "--test" and j > 0 and os.path.basename(toks[j - 1]) == "node")), None)
    if i is None:
        return None
    head, rest = toks[: i + 1], toks[i + 1:]
    kept = [t for t in rest if t.startswith("-") or not os.path.exists(os.path.join(ws, t))]
    return " ".join(shlex.quote(t) for t in head + kept + files)


def _rerun_flaky(ws: str, cmd: str, now: dict, base: dict | None, timeout: float,
                 files: list[str] | None = None) -> dict:
    """Rerun `files` (default: every failing file) up to `flaky.RERUNS` times on the same commit (the whole
    suite once when the command cannot be narrowed to files). -> {now, regression, files, rerun}; `now` is
    None when the rerun stayed red. A file that passes is dropped from the failing files and its failing tests
    come off the count, so files the rerun did not include still compare with the baseline; when `files` was
    every failing file the suite reads green. When per-file failure counts do not add up to the failure count
    (jest prints one ` FAIL ` line per file however many tests in it fail) the files left out of the rerun
    are measured again for the count they leave. On a whole-suite rerun that cannot be narrowed, a file
    counts as cleared when the rerun, which has a failure count and names, no longer lists it; the rerun is
    then judged with `_regression`, so persisting old failures stay under the count rule. Every rerun file is
    recorded in the flaky registry: `passed_on_rerun` when it cleared, a plain red when it did not."""
    from . import flaky
    all_failing = list(now.get("failing") or [])
    failing = list(all_failing if files is None else files)
    commit = _commit(ws, "HEAD") or ""
    fcmd = file_command(cmd, failing, ws) if failing else None
    again: dict = {}
    runs = 0
    for runs in range(1, (flaky.RERUNS if fcmd else 1) + 1):
        again = _measure(fcmd or cmd, ws, timeout)
        if again["exit"] == 0:
            break
    rerun = {**{k: again.get(k) for k in ("exit", "passed", "failed", "failing")}, "runs": runs,
             **({"files": failing, "cmd": fcmd} if fcmd else {})}
    if again.get("exit") == 0:
        cleared_files = list(failing)
        for f in failing:
            flaky.record(ws, f, passed_on_rerun=True, commit=commit)
    elif not fcmd and again.get("failed") is not None and again.get("failing"):
        # the whole suite ran again and reports a failure count and names: an old failure keeps it red, so
        # judge the rerun against the baseline and count a file as cleared when the rerun no longer lists it
        still = set(again["failing"])
        cleared_files = [f for f in failing if f not in still]
        for f in failing:
            flaky.record(ws, f, passed_on_rerun=f in set(cleared_files), commit=commit)
        if len(cleared_files) == len(failing):
            return {"now": again, "regression": _regression(cmd, base, again), "files": cleared_files,
                    "rerun": rerun}
        return {"now": None, "regression": None, "files": [], "rerun": rerun}
    else:
        for f in failing:
            flaky.record(ws, f, passed_on_rerun=False, commit=commit)
        return {"now": None, "regression": None, "files": [], "rerun": rerun}
    if fcmd:
        # only the listed files were rerun and they are green: their first-run failures are gone, so the suite
        # reads green when they were every failing file, and the rest compares with the baseline by count
        left = [f for f in all_failing if f not in set(failing)]
        total = now.get("failed") or 0
        passed = now.get("passed")
        per = now.get("failing_counts") or {}
        known = sum(per.get(f, 0) for f in all_failing)
        if not left:
            failed, lfailing, lexit, dropped = 0, [], 0, total
        elif known == total:
            dropped = min(total, sum(per.get(f, 1) for f in failing))
            failed, lfailing, lexit = total - dropped, left, now.get("exit")
        else:
            # the failure lines do not add up to the failure count (jest prints one line per file however
            # many tests in it fail): measure the files the rerun left out to learn the count they leave
            lcmd = file_command(cmd, left, ws)
            lm = _measure(lcmd, ws, timeout) if lcmd else None
            if lm and lm.get("failed") is not None:
                failed, lfailing, lexit = lm["failed"], lm.get("failing") or left, lm.get("exit")
                dropped = max(0, total - failed)
            else:
                dropped = min(total, sum(per.get(f, 1) for f in failing))
                failed, lfailing, lexit = total - dropped, left, now.get("exit")
        merged = {**now, "exit": lexit, "failed": failed, "failing": lfailing,
                  "passed": None if passed is None else passed + dropped}
        return {"now": merged, "regression": _regression(cmd, base, merged), "files": failing, "rerun": rerun}
    return {"now": again, "regression": _regression(cmd, base, again), "files": cleared_files, "rerun": rerun}


# ---- commands changed since the task was taken (shared plans) -----------------------------------------
# `taking.commands_changed` compares the commands a held task runs with the ones this machine kept when it
# took the task. `dispatch.dispatch` refuses such a task before it cuts a working copy; every other place a
# plan's commands run (`verify.run`, the factory's rebuild and landing checks, `ci_check:` at landing) uses
# the same refusal, so nothing runs until the person who holds the task has looked (`taking.seen`).

class CommandsChanged(ValueError):
    """A held task's commands changed since this machine saw them: nothing runs until `taking.seen`."""


def node_at_worktree(plan, wt: str) -> str:
    """The id of the task whose `worktree::` is `wt`, '' when none or several match."""
    wt = str(wt or "").strip()
    if not wt:
        return ""
    hits = [n.id for n in (getattr(plan, "nodes", None) or {}).values()
            if str(n.f("worktree") or "").strip() == wt]
    return hits[0] if len(hits) == 1 else ""


def commands_changed(plan, nid: str, rel: str = "") -> list[dict]:
    """The commands task `nid` runs that differ from the ones this machine saw when it took the task, on a
    shared plan. [] on an unshared plan (the two-person rules apply only on shared plans, as in `dispatch`),
    for a task this machine does not hold, or when this machine kept no command texts for it."""
    from . import shared, taking
    rel = str(rel or getattr(plan, "path", "") or "")
    if not rel or not nid or shared.entry(rel) is None:
        return []
    try:
        return taking.commands_changed(plan, nid)
    except KeyError:
        return []


def commands_refusal(plan, nid: str, rel: str = "") -> str:
    """The refusal sentence when task `nid` is held on this machine and a command it runs changed since it
    was seen, else ''. The same rule and wording dispatch uses (`taking.commands_changed`)."""
    from . import taking
    return taking.COMMANDS_CHANGED_SENTENCE if commands_changed(plan, nid, rel) else ""


def refuse_commands_changed(plan, nid: str, rel: str = "") -> None:
    """Raise CommandsChanged (the refusal dispatch gives) when task `nid`'s commands changed since seen."""
    why = commands_refusal(plan, nid, rel)
    if why:
        raise CommandsChanged(why)


def run(plan_path: str, nid: str, workspace: str | None = None, *, timeout: float = DEFAULT_TIMEOUT,
        test_timeout: float = DEFAULT_TEST_TIMEOUT, journal_result: bool = True,
        handoff: bool = False, typecheck: bool = False, ci: bool = False, ci_deadline: float | None = None) -> dict:
    """Verify one node (see contracts-wave3.md, verify.py). Reads the plan, runs its accept
    criteria in the workspace and returns the report; journals `verify.result`. A plan's
    `precheck:` frontmatter command runs after the accept lines (see the module docstring).

    Never modifies the workspace; a baseline that has to be measured runs in a temporary
    detached worktree of HEAD that is removed afterwards.

    ``handoff=True`` — the lane-flow gate (``gate``): the regression section runs only the tests
    that touch the files the card changed (or skips when none do) — the full suite already runs
    once at landing, so a review round does not pay for it again. The default (every landing and
    CLI path) runs the full suite — except a ``land: pr`` plan: CI is the full gate there, so
    every local run is the quick one (the task's accept lines plus the tests for the files it
    touched) and the pull request's checks decide. That quick run stays usable by hand
    (``plangraph verify``) for when CI itself is broken.

    The report also carries ``traces`` when the card's own added lines cite the plan (the module
    docstring has the rule): {ok, count, files, reason}, each reason line naming the file and the
    line it came from.

    The report states facts and carries `findings` (`findings.of`): the open problems as {code, evidence,
    clearable_by}. ``typecheck=True`` (a recheck) also runs the plan's `typecheck:` command.

    ``ci=True`` (the lane-flow gate) also runs the plan's `ci_check:` command (the project's own lint, typecheck
    and tests, what GitHub Actions runs) in the card's workspace as the builder left it, once everything above is
    green (the landing runs it again on the card merged onto the integration tip, `service._land_card_branch`) (`cigate.check_handoff`); ``ci_deadline`` (a time.monotonic() value) is when the caller
    stops waiting, so the CI check never outlives it. No `ci_check:` line, no run.
    """
    from . import journal, overlays as ov, prland, service as svc
    from .analysis import FINISHED, _anchors, generated_paths
    rel = svc._safe_rel(plan_path)
    plan = svc.load_plan(svc.VAULT, rel)
    # a `repo_host:` plan's checkout lives on another machine: scope/tamper/base read it over
    # ssh (the local copy named by `repo:` is a stale mirror), where `service` commits it
    host = ov.repo_host(plan.meta)
    rws = _checkout_on_host(plan.meta) if host else ""
    node = plan.nodes.get(nid)
    if node is None:
        raise KeyError(nid)
    if node.children:
        raise ValueError("Verify works on a single task, not a group")
    # before anything runs: a held task whose commands changed since they were seen is refused (shared plan)
    refuse_commands_changed(plan, nid, rel)
    if test_timeout == DEFAULT_TEST_TIMEOUT:   # a plan whose suite takes longer says so: `test_timeout: <seconds>`
        test_timeout = plan_test_timeout(plan.meta)
    # under `land: pr` CI is the full gate — every local run (the
    # factory's pre-PR landing verify, the by-hand `plangraph verify`) keeps the task's own accept
    # lines and the tests for the files it touched; the pull request's checks run the whole suite.
    land_pr = prland.land_mode(plan.meta) == "pr"
    _, ws = owned_and_checkout(plan, nid, workspace)
    ws = ws or ""
    # `worktrees:<base>` plans carry one git worktree per card (dispatch writes `worktree::`);
    # checking that worktree instead of the shared folder is the whole point: siblings' half-done
    # files live in their own worktrees and can neither count against scope nor tamper.
    if not ws or not os.path.isdir(ws):
        raise ValueError(f"no usable workspace (got {ws!r}); set workspace: dir:/path or repo: in the plan, "
                         "or dispatch with workspace: worktrees:<base> so the task gets worktree::")
    ws = os.path.abspath(ws)

    owned, _ = owned_and_checkout(plan, nid, workspace)
    others_owned: dict[str, list[str]] = {}
    for o in plan.nodes.values():
        if o.id == nid or o.children or not o.f("card"):
            continue
        if o.status in FINISHED or any(plan.nodes[a].f("status") and plan.nodes[a].status in FINISHED
                                       for a in plan.ancestors(o.id)):
            continue
        others_owned[o.id] = [_norm_anchor(a) for a in _anchors(plan, o.id)]

    # `changes_tests:: <file>...` - existing test files the plan named as ones this task is meant to
    # change on purpose (rewritten, renamed, made stricter). Their changes are declared, not tamper,
    # while the suite still holds (checked once the regression section is in).
    declared_tests: list[str] = []
    for val in node.fl("changes_tests"):
        for part in re.split(r"[,;]+", val or ""):
            a = _norm_anchor(part)
            if a and a not in declared_tests:
                declared_tests.append(a)

    # `generated:` (plan, node, repo's .plangraph/generated): built artefacts, never scope or tamper
    generated = fnd.globs_of(generated_paths(plan), node.fl("generated"))

    # 1. scope + tamper first: running the tests below may itself create files
    prefix = ""
    entries: list[dict] = []      # empty when the read below failed: then there is no diff to read either
    base_ref: dict | None = None
    try:
        base_ref = _base_ref(ws, rel, nid, plan.meta)
        if base_ref:
            entries, prefix = _entries_since(ws, base_ref["ref"], host=host, checkout=rws)
        else:
            entries, prefix = _status(ws, host=host, checkout=rws)
        scope = _scope(entries, owned, others_owned, generated)
        if not base_ref and not host:
            # a `repo_host:` plan's files live on the other machine: local mtimes cannot date
            # them, so the no-base shared-checkout filter stays off (flagging is the safe side)
            _drop_preexisting(scope, ws, rel, nid, str(node.f("card") or "").strip())
        tamper = _tamper(ws, entries, base_ref["ref"] if base_ref else "HEAD", declared_tests,
                         host=host, checkout=rws, generated=generated)
        # a test file another open task owns is that task's change, not tampering by this one (shared worktree)
        prior_added = list(tamper.get("added_only") or [])
        prior_widened = list(tamper.get("added_widened") or [])
        theirs_t = [f for f in tamper["files"] if not _owns(owned, f)
                    and any(_owns(a, f) for a in others_owned.values())]
        if theirs_t:
            keep = [f for f in tamper["files"] if f not in theirs_t]
            tamper = {"ok": not keep, "files": keep, "why": [w for w in tamper["why"] if not any(w.endswith(t) for t in theirs_t)],
                      "others": theirs_t, "items": [i for i in tamper.get("items") or [] if i["file"] not in theirs_t]}
            if tamper_added := [f for f in prior_added if f in keep]:
                tamper["added_only"] = tamper_added
                if tamper_wide := [f for f in prior_widened if f in tamper_added]:
                    tamper["added_widened"] = tamper_wide
        is_git = True
    except _RemoteReadError as e:
        # a `repo_host:` read failed over ssh (unreachable host, ssh exit 255, or the `repo:`
        # checkout path on the host is not a git repository): the check cannot see the work, so
        # it fails with the reason — it must never pass as "not a git repository", because a dead
        # read silently switches scope and tamper off.
        reason = ov._remote_failure(e.host, e.proc)
        scope = {"ok": False, "outside": [], "owned_changed": [], "others": {}, "note": reason}
        tamper = {"ok": False, "files": [], "why": [reason]}
        is_git = False
    except (RuntimeError, OSError, subprocess.SubprocessError):
        scope = {"ok": True, "outside": [], "owned_changed": [], "others": {}, "note": "workspace is not a git repository"}
        tamper = {"ok": True, "files": [], "why": []}
        is_git = False

    # 1b. confinement: did this card's files change in the live checkout under `repo:` instead of here?
    confinement = checkout_drift(plan, nid, ws, owned, rel=rel, card=str(node.f("card") or "").strip())

    # 2. criteria
    criteria: list[dict] = []
    manual: list[str] = []
    notes: list[str] = []
    legacy = legacy_manual(plan.meta)
    screens: list[tuple[dict, str]] = []
    for c in parse_accept(node.fl("accept")):
        item = {"kind": c.kind, "source_line": c.source_line, "cmd": c.cmd, "ok": None, "exit": None,
                "dur_s": None, "out_tail": ""}
        if c.kind in ("run", "test"):
            cmd = c.cmd or ""
            if c.kind == "test" and cmd.startswith("python ") and not shutil.which("python"):
                cmd = sys.executable + cmd[len("python"):]
                item["cmd"] = cmd
            code, dur, out = _sh(cmd, ws, timeout)
            item.update(ok=code == 0, exit=code, dur_s=round(dur, 2), out_tail=out[-OUT_TAIL:])
            if code in COULD_NOT_START:
                item["could_not_start"] = True      # 126/127: the command never ran, so no test failed
        elif c.kind == "file":
            t0 = time.monotonic()
            p = os.path.join(ws, c.target or "")
            exists = os.path.exists(p)
            item.update(ok=exists, dur_s=round(time.monotonic() - t0, 3),
                        out_tail=f"{c.target} {'exists' if exists else 'is missing'}")
        elif c.kind == "screen":
            screens.append((item, c.target or ""))
        elif c.kind == "look":
            # the glob's screenshots are scored by the look step (plangraph.look) when the card is
            # finished, not here: the item keeps its look kind and no verdict, so verify neither
            # runs nor waives it (and it is never relabelled prose)
            pass
        elif c.kind == "you" or legacy:
            manual.append(c.source_line)
        else:
            item["kind"] = "note"       # prose no machine runs: the reviewer reads it, the owner is not asked
            notes.append(c.source_line)
        criteria.append(item)
    screen_out = _run_screens(screens, ws, str(plan.meta.get("preview") or ""),
                              str(plan.meta.get("preview_root") or ""), str(plan.meta.get("preview_query") or ""))

    # 2b. precheck: the plan's `precheck:` frontmatter command (default empty — nothing changes for a
    # plan that does not set it), run in the card's worktree after the accept lines, with the
    # worktree path as its only argument, under the same timeout as the accept lines. A non-zero exit
    # fails verify with the command's last 20 lines as the reason, passed through unchanged (the diff
    # is never added): a trace is caught on the builder's own card before review, not at landing.
    pc_cmd = str(plan.meta.get("precheck") or "").strip()
    pc_res = None
    if pc_cmd:
        code, dur, out = _sh(f"{pc_cmd} {shlex.quote(ws)}", ws, timeout)
        pc_res = {"cmd": pc_cmd, "ok": code == 0, "exit": code, "dur_s": round(dur, 2)}
        if code != 0:
            pc_res["reason"] = _reason_tail(out, PRECHECK_REASON_LINES)

    # 2c. plan traces: the card's own added lines must read on their own. A comment that cites
    # another task of the plan, or says which task owns a file, is only clear to someone who has
    # seen the plan, so it is reported the way the precheck above reports its findings — the file,
    # the line, and what to write instead — and it fails verify on the builder's own card.
    traces = None
    if is_git:
        try:
            found = plan_traces(ws, entries, base_ref["ref"] if base_ref else "HEAD", plan, nid,
                                host=host, checkout=rws, generated=generated)
        except (RuntimeError, OSError, subprocess.SubprocessError):
            found = []      # a diff that cannot be read reports nothing: scope and tamper already
                            # fail on a read that cannot see the work
        if found:
            traces = {"ok": False, "count": len(found), "files": sorted({h["file"] for h in found}),
                      "reason": "\n".join(f"{h['file']}:{h['line']}: {TRACE_MESSAGE}" for h in found)}

    # 3. regression gate: the plan's `test:` suite against a baseline. At hand-off (the lane-flow
    # gate) only the tests that touch the card's changed files run — the full suite already runs
    # once at landing, so a review round does not pay for it again. Under `land: pr` every local
    # run is scoped the same way: CI is the full gate, the pull request's checks decide.
    cmd = (plan.meta.get("test") or "").strip() or None
    base = now = None
    # Existing test files pytest cannot run (a web test beside a Python suite). Its result says nothing about
    # them, so their own package's `npm test` is measured too, and it alone speaks for them.
    edited = [f for f in tamper["files"] + (tamper.get("declared") or []) if not f.endswith(".py")]
    is_pytest = bool(cmd) and scoped_command(cmd, [], ws) is not None
    base_at = base_ref["ref"] if base_ref else "HEAD"
    packages = [_measure_package(ws, prefix, base_at, p, test_timeout)
                for p in (js_packages(ws, prefix, base_at, edited) if is_pytest and is_git and not host else [])]
    # A web test whose `npm test` the task changed (the script, pretest, posttest or nearest manifest) stays
    # held: no run can clear that edit, because the task must not choose the command that judges it.
    held = (_js_tests_changed_runner(ws, prefix, base_at, edited)
            if is_pytest and is_git and not host else [])
    script_changed = bool(held)
    if cmd:
        run_cmd, scoped_sel = cmd, None
        if (handoff or land_pr) and is_git:
            selection, broad = scoped_test_files(ws, scope["owned_changed"] + scope["outside"])
            if broad:
                pass                                   # config/conftest/setup: the whole suite must run
            elif not selection and edited and not is_pytest:
                pass                                   # an edited test only this suite can run: as written
            elif not selection and not packages and not script_changed and (tamper.get("declared") or not tamper["ok"]):
                pass                                   # no package test measured it: only the whole suite as written proves it held
            elif not selection:
                run_cmd = None                         # nothing tests the changed files: the full suite runs at landing / in CI
            else:
                scmd = scoped_command(cmd, selection, ws)
                if scmd:
                    run_cmd, scoped_sel = scmd, selection
                # no scmd: not a readable pytest command — run_cmd stays the suite as written
        if run_cmd is None:
            regression = {"ok": True, "cmd": cmd, "baseline": None, "now": None, "scoped": []}
        else:
            now = _measure(run_cmd, ws, test_timeout)
            base = _dispatched_baseline(rel, nid)
            if base is not None and base.get("passed") is None and now.get("passed") is not None:
                base = None  # recorded before its counts could be read: measure HEAD so counts compare like for like
            if is_git and run_cmd == cmd:
                # a measured baseline only compares like for like; a scoped subset's counts do not. A baseline
                # sent with the card has counts but no failing files: when the suite is red and the count is no
                # higher, measure the base commit so a new failing file is still seen; when that cannot be
                # measured, the count rule stands on the sent baseline.
                unnamed = base is not None and base.get("failing") is None
                if base is None or (unnamed and now.get("exit") != 0 and _no_higher_failures(base, now)):
                    measured = _baseline_on_head(ws, prefix, run_cmd, test_timeout, base_at, share=("node_modules",))
                    if base is None or _measured_baseline(measured):
                        base = measured
            regression = _regression(run_cmd, base, now)
            # A red suite whose failures are not in this task's own tests may be a flaky test (a timeout
            # under load) rather than this work: rerun the files that fail now and that the baseline did not
            # name (or every failing file when the baseline carries no names) up to `flaky.RERUNS` times on
            # the same commit, and drop the ones that pass. Old failures the baseline already named stay under
            # the count rule. A file that stays red on every rerun is a real failure. Flaky files are recorded
            # in the registry (flaky.py).
            named = regression.get("new_failing") or []
            todo = [f for f in named if not _owns(owned, f)] if named else (
                [] if any(_owns(owned, f) for f in (now.get("failing") or [])) else list(now.get("failing") or []))
            if regression["ok"] is False and todo:
                cleared = _rerun_flaky(ws, run_cmd, now, base, test_timeout, files=todo)
                regression["rerun"] = cleared["rerun"]
                if cleared["now"] is not None:
                    first = {**{k: now.get(k) for k in ("exit", "passed", "failed")},
                             "failing": list(cleared["files"])}
                    now, regression = cleared["now"], cleared["regression"]
                    regression["rerun"] = cleared["rerun"]
                    if regression["ok"] is not False:
                        regression["flaky"] = first
                        regression["flaky_files"] = cleared["files"]
                        regression["note"] = ("first run red (" + _fmt_counts(first) + "), passed on a rerun: "
                                              "a flaky test outside this task, not a regression")
            if scoped_sel:
                regression["scoped"] = scoped_sel
    else:
        regression = _regression(cmd, base, now)
    if packages:
        # the package's run stands as the result when it is the one that is red, or the only one there is
        worst = next((p for p in packages if p["regression"]["ok"] is not True),
                     next((p for p in packages if not p["holds"]), packages[0]))
        if regression["ok"] is not False and (now is None or worst["regression"]["ok"] is not True):
            regression, base, now = worst["regression"], worst["base"], worst["now"]
        regression["packages"] = [{**p["regression"], "holds": p["holds"]} for p in packages]
    packages_hold = all(p["holds"] for p in packages)
    # Shared folder: a failure in a test file another open task owns is that task's, not this one's.
    if regression["ok"] is False and now and now.get("failing"):
        theirs = {f for fs in others_owned.values() for f in fs}
        mine = [f for f in now["failing"] if _owns(owned, f)]
        foreign = [f for f in now["failing"] if not _owns(owned, f) and any(_owns([a], f) for a in theirs)]
        if not mine and foreign and len(foreign) == len(now["failing"]):
            regression.update(ok=True, note="suite is red only in other tasks' tests: " + ", ".join(foreign),
                              others_failing=foreign)

    # A task may extend a test file it owns: allowed when the run is green, nothing was deleted or had a
    # test removed, and the passing count did not drop (the full suite only — a scoped hand-off subset's
    # counts do not compare against a full-suite baseline). Anything else stays tamper.
    scoped = bool(regression.get("scoped"))
    if not tamper["ok"] and regression["ok"] is True and now and (base or scoped):
        np_, bp = now.get("passed"), (base or {}).get("passed")
        counts_ok = packages_hold and (scoped or (np_ is not None and bp is not None and np_ >= bp))
        extended = (all(_owns(owned, f) for f in tamper["files"])
                    and not any(f in held for f in tamper["files"])
                    and not any(w.startswith(("deleted", "added skip marker")) or "removed test" in w for w in tamper["why"])
                    and counts_ok
                    and _no_new_failures(now, base, regression, owned))
        if extended:
            note = (f"added to its own tests ({bp} -> {np_} passing)" if not scoped
                    else "added to its own tests (scoped run green)")
            decl_keep = (tamper.get("declared"), tamper.get("declared_why"))
            added_keep = [f for f in tamper.get("added_only") or [] if f in tamper["files"]]
            wide_keep = [f for f in tamper.get("added_widened") or [] if f in added_keep]
            tamper = {"ok": True, "files": [], "why": [], "extended": tamper["files"],
                      "note": note}
            if added_keep:
                tamper["added_only"] = added_keep      # extended files that only gained code: policy does not hold them
                if wide_keep:
                    tamper["added_widened"] = wide_keep    # ... some by widening an import: said so in the reason
            if decl_keep[0]:
                tamper["declared"] = decl_keep[0]      # the rebuild drops keys: carry the declared files through
                tamper["declared_why"] = decl_keep[1]

    # A test file the plan declared (`changes_tests::`) may be rewritten, renamed or removed on
    # purpose - but only while the run still holds, by the same guard the extension rule has: green
    # suite, no passing-count drop, no own failures. When it does not hold, the declaration lapses
    # and the change is tamper again.
    decl = tamper.get("declared") or []
    if decl:
        np_, bp = (now or {}).get("passed"), (base or {}).get("passed")
        counts_ok = packages_hold and (scoped or (np_ is not None and bp is not None and np_ >= bp))
        held_decl = [d for d in decl if d in held]
        # a suite fully green whose baseline run was attempted but gave no counts has no count to drop: the declaration stands, the reviewer still reads it
        unmeasured = base is not None and fnd.green_unmeasured(regression)
        holds = (regression["ok"] is True and now is not None and ((base or scoped) and counts_ok or unmeasured)
                 and not held_decl
                 and _no_new_failures(now, base, regression, owned))
        if holds:
            note = (f"declared test change ({', '.join(decl)}): suite holds ({bp} -> {np_} passing)"
                    if not scoped and not unmeasured else
                    f"declared test change ({', '.join(decl)}): suite green, baseline had no counts" if unmeasured
                    else f"declared test change ({', '.join(decl)}): scoped run green")
            tamper["note"] = (tamper["note"] + "; " + note) if tamper.get("note") else note
        else:
            if held_decl:
                reason = "the task changed what npm test runs for it"
            elif now is None:
                reason = "no green test run to prove the change held"
            elif regression["ok"] is not True:
                reason = "the test suite regressed"
            elif not (base or scoped):
                reason = "there is no baseline to compare the change against"
            elif not counts_ok:
                reason = "the passing count dropped"
            else:
                reason = "its own tests fail"
            tamper["ok"] = False
            tamper["files"] = sorted(set(tamper["files"]) | set(decl))
            tamper["why"] = [f"declared test change {d} lapsed: {reason}" for d in decl] + tamper["why"]
            tamper["items"] = ([{"file": d, "code": "declared_change_lapsed", "reason": reason,
                                 "why": f"declared test change {d} lapsed: {reason}"} for d in decl]
                               + list(tamper.get("items") or []))
            tamper["declared"] = []

    tc_res = None
    tcmd = str(plan.meta.get("typecheck") or "").strip()
    if typecheck and tcmd:
        code, dur, out = _sh(tcmd, ws, test_timeout)
        tc_res = {"cmd": tcmd, "ok": code == 0, "exit": code, "dur_s": round(dur, 2), "out_tail": out[-OUT_TAIL:]}
    ok = (all(c["ok"] for c in criteria if c["ok"] is not None) and scope["ok"] and tamper["ok"]
          and confinement["ok"] and regression["ok"] is not False and (tc_res is None or tc_res["ok"])
          and (pc_res is None or pc_res["ok"]) and (traces is None or traces["ok"]))
    ci_res = None
    if ci and ok:    # the project's own CI is the last and slowest check: never spent on work that is already red
        from . import cigate
        ci_res = cigate.check_handoff(plan, ws, None if ci_deadline is None else ci_deadline - time.monotonic())
        if ci_res is not None and not ci_res.get("skipped") and ci_res.get("ok") is not True:
            ok = False
    summary = _summary(criteria, scope, tamper, regression, manual, confinement,
                       suite_where="in CI" if land_pr else "at landing")
    if ci_res is not None and not ci_res.get("skipped"):
        summary += ", CI check " + ("passed" if ci_res.get("ok") else "FAILED")
    if pc_res is not None and not pc_res["ok"]:
        summary += ", precheck FAILED"
    if traces is not None:
        summary += ", plan traces found"
    if regression.get("others_failing"):
        summary += " (failures are in other tasks' tests)"
    report = {"ok": bool(ok), "at": _now_iso(), "criteria": criteria, "manual": manual, "notes": notes, "scope": scope,
              "tamper": tamper, "confinement": confinement, "regression": regression, "summary": summary}
    if tc_res is not None:
        report["typecheck"] = tc_res
    if pc_res is not None:
        report["precheck"] = pc_res
    if traces is not None:
        report["traces"] = traces
    if ci_res is not None:
        report["ci"] = ci_res
    if generated:
        report["generated"] = generated
    report["findings"] = fnd.of(report)       # facts -> typed problems (code, evidence, clearable_by)
    if screen_out:
        report["screen"] = screen_out
    if base_ref:
        report["base"] = base_ref
    if journal_result:
        journal.verify_result(
            rel, nid, report["ok"],
            criteria=[{"kind": c["kind"], "cmd": c["cmd"], "ok": c["ok"], "exit": c["exit"], "dur": c["dur_s"]}
                      for c in criteria],
            scope_violations=scope["outside"], tamper=not tamper["ok"], regression=regression["ok"] is False,
            live_checkout_changed=list(confinement["files"]), summary=report["summary"], report=report)
    return report


def format_report(r: dict) -> str:
    """Compact text for the CLI / MCP."""
    lines = [("PASS" if r["ok"] else "FAIL") + ": " + r["summary"]]
    for c in r["criteria"]:
        mark = {True: "\u2713", False: "\u2717", None: "\u00b7"}[c["ok"]]
        what = c["cmd"] or c["source_line"]
        extra = f" (exit {c['exit']}, {c['dur_s']}s)" if c["exit"] is not None or c["dur_s"] else ""
        if c["kind"] == "screen":
            lines.append(f"  {mark} {what}")
            lines += ["      " + ln for ln in (c["out_tail"] or "").splitlines()]
            continue
        lines.append(f"  {mark} {c['kind']}: {what}{extra}")
        if c["ok"] is False and c["out_tail"]:
            lines += ["      " + ln for ln in c["out_tail"].strip().splitlines()[-6:]]
    pc = r.get("precheck")
    if isinstance(pc, dict):
        if pc.get("ok"):
            lines.append(f"  \u2713 precheck: {pc.get('cmd')}")
        else:
            how = f" (exit {pc.get('exit')})" if pc.get("exit") is not None else " (timed out)"
            lines.append(f"  \u2717 precheck: {pc.get('cmd')}{how}")
            reason = str(pc.get("reason") or "")
            if reason.strip():
                lines += ["      " + ln for ln in reason.splitlines()]
            else:
                lines.append("      (no output)")
    tr = r.get("traces")
    if isinstance(tr, dict):
        files = ", ".join(tr.get("files") or [])
        lines.append(f"  \u2717 traces: {tr.get('count')} line(s) cite the plan"
                     + (f" ({files})" if files else ""))
        lines += ["      " + ln for ln in str(tr.get("reason") or "").splitlines()]
    if r.get("screen"):
        lines.append("  screenshots and facts.json: " + r["screen"]["out"])
    if r["scope"]["outside"]:
        lines.append("  outside scope: " + ", ".join(r["scope"]["outside"]))
    if r["scope"].get("others"):
        lines.append("  other workers' files (ignored): " + ", ".join(r["scope"]["others"]))
    for w in r["tamper"]["why"]:
        lines.append("  tamper: " + w)
    if r["tamper"].get("declared"):
        note = r["tamper"].get("note")
        lines.append("  declared test change (the plan named this change): " + ", ".join(r["tamper"]["declared"])
                     + (f" - {note}" if note else ""))
    for w in (r.get("confinement") or {}).get("why") or []:
        lines.append("  outside the workspace (live checkout): " + w)
    ci = r.get("ci")
    if isinstance(ci, dict) and not ci.get("skipped"):
        from . import cigate
        if ci.get("ok") is not True:
            lines.append("  " + cigate.format_failure(ci).replace("\n", "\n      "))
        else:
            lines.append(f"  \u2713 CI check: {ci.get('cmd')} ({ci.get('dur')}s)")
        if cigate.skipped_note(ci):
            lines.append("  " + cigate.skipped_note(ci))
    elif isinstance(ci, dict):
        lines.append("  CI check not run: " + str(ci.get("skipped")))
    g = r["regression"]
    if g["ok"] is False:
        was = f", was {_fmt_counts(g['baseline'])}" if g.get("scoped") is None else ""
        lines.append(f"  regression: `{g['cmd']}` now {_fmt_counts(g['now'])}{was}")
        if g.get("new_failing"):
            lines.append("  new failing test file(s): " + ", ".join(g["new_failing"]))
        if g.get("scoped"):
            files = ", ".join(g["scoped"][:6]) + (f" (+{len(g['scoped']) - 6} more)" if len(g["scoped"]) > 6 else "")
            lines.append(f"  scope: only the {len(g['scoped'])} test file(s) that touch the changed files ran: {files}")
    return "\n".join(lines)


# ---- lane-flow gate (hermes/plugins/plangraph-gate) -------------------------------------------------------

def parse_lane_key(key: str | None) -> tuple[str, str] | None:
    """A lane-flow card's idempotency key `plangraph:<plan>.md:<node>` -> (plan, node). The old flow's
    `...:<node>:build:<n>` and `...:<node>:review-retry:<card>` keys give None."""
    if not key or not key.startswith("plangraph:"):
        return None
    plan, _, node = key[len("plangraph:"):].rpartition(":")
    return (plan, node) if plan.endswith(".md") and node else None


def report_hash(report: dict) -> str:
    """Short, stable id of a verify report: what the gate stamps into hand-off metadata."""
    blob = json.dumps(report, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(blob.encode()).hexdigest()[:16]


def gate_info(plan_path: str, nid: str) -> dict:
    """{"lane": bool, "reviewer": str, "node": nid}: is this a lane-flow plan with that leaf node.
    Cheap (reads the plan only); never raises."""
    from . import service as svc
    try:
        plan = svc.load_plan(svc.VAULT, svc._safe_rel(plan_path))
    except (OSError, ValueError, KeyError):
        return {"lane": False, "reviewer": "", "node": nid}
    node = plan.nodes.get(nid)
    lane = (str(plan.meta.get("flow") or "").strip().lower() == "lane" and node is not None and not node.children)
    return {"lane": bool(lane), "reviewer": str(plan.meta.get("reviewer") or "").strip() if lane else "", "node": nid}


def _message_gate(plan_path: str, nid: str, summary: str | None) -> list[str]:
    """The hand-off's commit message problems (`service.message_problems`) when this plan publishes commits
    (`commit_on_accept: true`), else []. `summary` None means the caller did not pass one (an older gate plugin):
    nothing to check here, and the landing still refuses a thin message."""
    from . import prland, service as svc
    if summary is None:
        return []
    plan = svc.load_plan(svc.VAULT, svc._safe_rel(plan_path))
    if str(plan.meta.get("commit_on_accept") or "").strip().lower() not in ("true", "yes", "1"):
        return []
    n = plan.nodes[nid]
    return svc.message_problems(svc.handoff_message(summary), n.title, nid,
                                testing=prland.land_mode(plan.meta) == "pr")


MESSAGE_HELP = (
    "End the summary with your commit message, written for a reader of the public repository:\n\n"
    "COMMIT: <imperative subject under 72 characters saying what the change does, not the task title>\n\n"
    "<two to four sentences: what was wrong or missing, what the change does, and why this way>\n\n"
    "TESTING: <which tests you added or changed and what they prove; \"Docs only.\" for a docs change>\n\n"
    "Never mention task or card ids, risk tiers, models, the review process or local paths. Write about the "
    "project's own features by name; that is allowed.")


def gate(plan_path: str, nid: str, workspace: str | None = None, summary: str | None = None) -> dict:
    """What the Hermes gate plugin needs, as one JSON-able dict. {"lane": False} when the plan is not
    lane flow or the node is not one of its tasks; else verify runs (and journals) and the result has
    ok, text (the report as `plangraph verify` prints it), hash and the report. A verify that cannot
    run gives {"lane": True, "error": why}: the gate holds the hand-off rather than waving it through."""
    info = gate_info(plan_path, nid)
    if not info["lane"]:
        return {"lane": False}
    try:
        # hand-off: the accept lines plus the tests that touch the card's changed files — the full
        # suite runs once at landing (or in CI under `land: pr`), so a review round does not re-pay it
        # the CI check gets what is left of the caller's time (the Hermes hook limit, handed over by the plugin)
        try:
            budget = float(os.environ.get("PLANGRAPH_GATE_BUDGET") or 0) or None
        except ValueError:
            budget = None
        report = run(plan_path, nid, workspace or None, handoff=True, ci=True,
                     ci_deadline=None if budget is None else time.monotonic() + budget - 15.0)
    except CommandsChanged as e:
        # a refusal, not a red check: nothing ran, so the hand-off is held with the refusal sentence
        return {"lane": True, "reviewer": info["reviewer"], "error": str(e)}
    except (ValueError, KeyError, OSError, RuntimeError, subprocess.SubprocessError) as e:
        return {"lane": True, "reviewer": info["reviewer"], "error": f"{type(e).__name__}: {e}"}
    text = format_report(report)
    try:
        problems = _message_gate(plan_path, nid, summary)
    except (ValueError, KeyError, OSError) as e:
        problems = [f"could not read the plan to check the commit message: {e}"]
    if problems:
        text += ("\n\nCOMMIT MESSAGE NOT READY:\n" + "\n".join(f"  - {p}" for p in problems)
                 + "\n\n" + MESSAGE_HELP)
    return {"lane": True, "reviewer": info["reviewer"], "ok": bool(report["ok"]) and not problems, "text": text,
            "hash": report_hash(report), "report": report, "message_problems": problems}


def _main(argv: list[str]) -> int:
    import argparse
    ap = argparse.ArgumentParser(prog="python -m plangraph.verify",
                                 description="Lane-flow gate entry point: one JSON line on stdout.")
    ap.add_argument("--gate", nargs=2, metavar=("PLAN", "NODE"), required=True)
    ap.add_argument("--workspace", default="")
    ap.add_argument("--summary-stdin", action="store_true",
                    help="read the builder's hand-off summary from stdin and check its commit message")
    a = ap.parse_args(argv)
    try:
        summary = sys.stdin.read() if a.summary_stdin else None
        out = gate(a.gate[0], a.gate[1], a.workspace or None, summary)
    except Exception as e:  # never a traceback instead of the JSON line
        out = {"lane": True, "error": f"{type(e).__name__}: {e}"}
    print(json.dumps(out, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(_main(sys.argv[1:]))
