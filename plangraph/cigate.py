"""Project CI gate: the same lint, typecheck and tests GitHub Actions runs, before work lands.

A plan opts in with frontmatter:

    ci_check: pnpm lint && pnpm typecheck && pnpm test     (or `auto`: the plain test, lint and typecheck steps of .github/workflows;
    installs, builds, global git config and scripts are skipped and named; unset or `off`: no check)
    ci_check_timeout: 600                                  (seconds for all steps together, default 600)

The command is split on top-level `&&` and the steps run in order, stopping at the first red one, like the steps of a CI
job. Nothing here talks to GitHub or Kanban; callers decide what a red result blocks:

- `verify.gate` runs it (`check_handoff`) in the card's own workspace at hand-off (the builder gets the failure back as a veto).
- `service.commit_owned(ci_gate=True)` (the factory's landing; `plangraph accept` by hand is the owner's call and is
  not gated) runs it on a throwaway detached worktree of the integration branch with the card's branch merged in,
  right before the real merge (`check_merged`, plans with `workspace: worktrees:<base>`). Neither touches the card
  worktree or the integration checkout.

The unit of work is `run_ci`: a bounded run of the steps with ANSI colour off, `CI=1` and ~/.local/bin on PATH (the
factory's systemd environment has no pnpm on PATH, the same trap as the plan's `setup:` line).
"""
from __future__ import annotations

from .intake import git_identity_args
import os
import re
import shutil
import signal
import subprocess
import time
from pathlib import Path

DEFAULT_TIMEOUT = 600.0
MIN_STEP_SECONDS = 30.0        # a step with less budget than this left is not started: it could only time out
MAX_OUTPUT = 400_000           # characters of a step's output kept for the excerpt
EXCERPT_CHARS = 2500
WORKTREE_PARENT = "_ci"        # under <repo parent>/.plangraph-worktrees/

_ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")
_STAMP = re.compile(r"^\ufeff?\d{4}-\d\d-\d\dT[\d:.]+Z(?: |$)")
_INTERESTING = re.compile(r"error|✖|✗|×|\bFAIL|failed|assert|expected|SC\d{4}|exception|cannot |not ok|##\[error\]",
                          re.I)
_PATH_LINE = re.compile(r"^(?:/|\./|[\w@.-]+/)[^\s]*\.\w+$")
_INSTALL_STEP = re.compile(r"^(?:corepack\b|(?:pnpm|npm|yarn|bun)\s+(?:install|i|ci)\b|npm\s+ci\b|apt(?:-get)?\b|sudo\b|"
                           r".*\bplaywright\s+install\b|.*\bnpx\s+playwright\b)", re.I)
_SKIP_JOB = re.compile(r"e2e|playwright|deploy|release|publish", re.I)


# ------------------------------------------------------------------------------------------------ config --

_OFF = {"", "off", "none", "false", "no", "0"}


def declared(meta: dict) -> bool:
    """True when the plan asks for a CI check at all: `ci_check:` is set and is not `off`."""
    return str((meta or {}).get("ci_check") or "").strip().lower() not in _OFF


def command(meta: dict, repo: str = "", ref: str = "") -> str:
    """The plan's CI command: `ci_check:` as written, or read from the workflow files when it says `auto`
    (`derive_from_workflow`). '' when the plan declares none (or says `off`)."""
    return plan_command(meta, repo, ref)[0]


def plan_command(meta: dict, repo: str = "", ref: str = "") -> tuple[str, list[str]]:
    """`(command, skipped)`: the command as `command` gives it and, for `auto`, the workflow steps left out of it
    (each as `<step> (<why>)`) so a caller can say so."""
    raw = str((meta or {}).get("ci_check") or "").strip()
    if raw.lower() == "auto":
        return derive_with_skips(repo, ref) if repo else ("", [])
    return ("" if raw.lower() in _OFF else raw), []


def steps(cmd: str) -> list[str]:
    """The command split on top-level `&&` into the steps that are run and reported one by one. An `&&` inside
    quotes, parentheses, braces or backticks stays in its step; so does a `\\` escaped one."""
    out: list[str] = []
    cur: list[str] = []
    depth, quote, i, text = 0, "", 0, cmd or ""
    while i < len(text):
        c = text[i]
        if quote:
            if c == "\\" and quote == '"' and i + 1 < len(text):
                cur.append(c)
                i += 1
                c = text[i]
            elif c == quote:
                quote = ""
        elif c in "'\"`":
            quote = c
        elif c == "\\" and i + 1 < len(text):
            cur.append(c)
            i += 1
            c = text[i]
        elif c in "({":
            depth += 1
        elif c in ")}":
            depth = max(0, depth - 1)
        elif c == "&" and depth == 0 and text[i:i + 2] == "&&":
            out.append("".join(cur))
            cur, i = [], i + 2
            continue
        cur.append(c)
        i += 1
    out.append("".join(cur))
    return [x.strip() for x in out if x.strip()]


def timeout_of(meta: dict) -> float:
    """`ci_check_timeout:` seconds; anything unreadable or non-positive gives the default."""
    try:
        v = float(str((meta or {}).get("ci_check_timeout") or "").strip())
    except ValueError:
        return DEFAULT_TIMEOUT
    return v if v > 0 else DEFAULT_TIMEOUT


# What `auto` keeps: a step that is plainly a test, lint, typecheck or format-check run. Everything else in a
# workflow (global git config, installs, builds, packaging scripts, heredocs) can change the machine it runs on.
_RUNNER = r"(?:pnpm|npm|yarn|bun)(?:\s+run)?"
_TASK = r"(?:test|tests|lint|typecheck|type-check|check|check-types|types|format:check|fmt:check|lint:[\w:-]+|test:[\w:-]+)"
_SAFE_STEP = re.compile(
    r"^(?:"
    r"(?:python3?\s+-m\s+)?(?:pytest|ruff|mypy|pyright|flake8|pylint|black|isort|unittest)\b.*"
    r"|(?:uv\s+run\s+)?(?:pytest|ruff|mypy|pyright)\b.*"
    r"|(?:npx\s+)?(?:tsc|eslint|vitest|jest|prettier|biome)\b.*"
    rf"|{_RUNNER}\s+{_TASK}(?:\s.*)?"
    r"|(?:go\s+(?:test|vet)|cargo\s+(?:test|clippy|check)|cargo\s+fmt\s+.*--check|deno\s+(?:test|lint|check)|make\s+(?:test|lint|check|typecheck))\b.*"
    r"|node\s+(?:--test\b.*|test/\S+)"
    r")$", re.I)
_UNSAFE_CHARS = re.compile(r"[;|<>`\\&]|\$\(|\$\{\{|\bsudo\b")
_ENV_PREFIX = re.compile(r"^(?:[A-Za-z_][A-Za-z0-9_]*=(?:\"[^\"]*\"|'[^']*'|\S*)\s+)+")
_BLOCK_SCRIPT = re.compile(r"<<|^\s*(?:if|for|while|until|case|function|fi|done|do|then|else|esac)\b|\\\s*$|\(\)\s*\{", re.M)
_GLOBAL_WRITE = re.compile(r"\bgit\s+config\b|\bpip3?\s+install\b|-m\s+pip\b|\bpipx?\s+install\b|\buv\s+(?:pip|sync)\b"
                           r"|\b(?:npm|pnpm|yarn|bun)\s+(?:install|i|ci|add)\b|\bpython3?\s+-m\s+build\b|\bapt(?:-get)?\b|\bcurl\b|\bwget\b")


def _why_skipped(line: str) -> str:
    """'' when `line` is a plain test / lint / typecheck command `auto` may run; else the reason it may not."""
    if _GLOBAL_WRITE.search(line) or _INSTALL_STEP.match(line):
        return "installs packages, builds or writes configuration"
    if _UNSAFE_CHARS.search(line):
        return "uses shell syntax beyond a plain command"
    if not _SAFE_STEP.match(_ENV_PREFIX.sub("", line)):
        return "not a test, lint or typecheck command"
    return ""


def _short(text: str) -> str:
    one = " ".join(text.split())
    return one if len(one) <= 70 else one[:67] + "..."


def derive_with_skips(repo: str, ref: str = "") -> tuple[str, list[str]]:
    """`(command, skipped)` read from the project's first usable GitHub workflow. Of every job without `needs:`
    (e2e / deploy / release jobs are left out) a `run:` step is kept only when it is a plain test, lint or typecheck
    command; a step that writes git config, installs or builds packages, uses a heredoc or any other multi-line
    script, or a `${{ }}` expression is skipped and named in `skipped` as `<step> (<why>)`. A step's
    `working-directory:` becomes `(cd <dir> && <step>)`. '' when there is no workflow or nothing usable. Read
    from git at `ref` (default HEAD), not the working tree."""
    import yaml
    ref = ref or "HEAD"

    def git(*a: str) -> str:
        r = subprocess.run(["git", "-C", repo, *a], capture_output=True, text=True, timeout=30)
        return r.stdout if r.returncode == 0 else ""
    names = sorted(n for n in git("ls-tree", "--name-only", "-r", ref, "--", ".github/workflows").splitlines()
                   if n.endswith((".yml", ".yaml")))
    for name in names:
        try:
            doc = yaml.safe_load(git("show", f"{ref}:{name}")) or {}
        except yaml.YAMLError:
            continue
        out: list[str] = []
        skipped: list[str] = []
        for jid, job in ((doc.get("jobs") or {}).items() if isinstance(doc, dict) else []):
            if not isinstance(job, dict) or job.get("needs") or _SKIP_JOB.search(f"{jid} {job.get('name', '')}"):
                continue
            for st in job.get("steps") or []:
                run = str((st or {}).get("run") or "").strip() if isinstance(st, dict) else ""
                if not run:
                    continue
                defaults = ((job.get("defaults") or {}).get("run") or {}) if isinstance(job.get("defaults"), dict) else {}
                wd = str(st.get("working-directory") or defaults.get("working-directory") or "").strip()
                lines = [ln.strip() for ln in run.splitlines() if ln.strip() and not ln.strip().startswith("#")]
                if _BLOCK_SCRIPT.search(run):
                    if not all(_INSTALL_STEP.match(ln) for ln in lines):
                        skipped.append(f"{_short(lines[0] if lines else run)} (multi-line script)")
                    continue
                for line in lines:
                    if _INSTALL_STEP.match(line):
                        continue          # a plain dependency install is the plan's `setup:` job; not worth naming
                    why = _why_skipped(line)
                    if why:
                        skipped.append(f"{_short(line)} ({why})")
                    elif wd and (wd.startswith("/") or ".." in wd.split("/") or "${{" in wd or not re.fullmatch(r"[\w./-]+", wd)):
                        skipped.append(f"{_short(line)} (working directory {wd!r})")
                    else:
                        out.append(f"(cd {wd} && {line})" if wd and wd not in (".", "./") else line)
        if out:
            return " && ".join(out), skipped
    return "", []


def derive_from_workflow(repo: str, ref: str = "") -> str:
    """The checks `auto` runs, as `a && b && c` (see `derive_with_skips`)."""
    return derive_with_skips(repo, ref)[0]


# ------------------------------------------------------------------------------------------------ output --

def excerpt(text: str, max_chars: int = EXCERPT_CHARS, tail: int = 15, picks: int = 40) -> str:
    """The part of a long failing log worth reading: when it fits it is all of it (colour and CI timestamps
    stripped); otherwise the last `picks` lines that look like errors, each with the file-name line above it
    (eslint prints the file once, then its errors), plus the last `tail` lines (summaries sit there)."""
    lines = [_STAMP.sub("", _ANSI.sub("", ln)).rstrip() for ln in (text or "").splitlines()]
    lines = [ln for ln in lines if ln.strip()]
    if sum(len(ln) + 1 for ln in lines) <= max_chars:
        return "\n".join(lines)
    keep = set(range(max(0, len(lines) - tail), len(lines)))
    hits = [i for i, ln in enumerate(lines) if _INTERESTING.search(ln)][-picks:]
    for i in hits:
        keep.add(i)
        for j in range(i - 1, max(-1, i - 30), -1):
            if _PATH_LINE.match(lines[j].strip()):
                keep.add(j)
                break
    out: list[str] = []
    prev = -2
    for i in sorted(keep):
        if out and i != prev + 1:
            out.append("  ...")
        out.append(lines[i][:220])
        prev = i
    s = "\n".join(out)
    return s if len(s) <= max_chars else "...\n" + s[-max_chars:]


def skipped_note(res: dict) -> str:
    """One line naming the workflow steps `ci_check: auto` left out of this run, '' when none."""
    sk = (res or {}).get("auto_skipped") or []
    return ("ci_check: auto skipped " + str(len(sk)) + " workflow step" + ("s" if len(sk) != 1 else "") + ": "
            + "; ".join(sk)) if sk else ""


def format_failure(res: dict) -> str:
    """The failing step and its excerpt as the plain text a builder or card reads."""
    f = res.get("failed") or {}
    head = f"CI check failed at `{f.get('cmd', '?')}`"
    if f.get("timed_out"):
        head += f" (timed out after {res.get('timeout'):g}s)" if res.get("timeout") else " (timed out)"
    elif f.get("exit") is not None:
        head += f" (exit {f['exit']})"
    if res.get("error") and not f:
        return f"CI check could not run: {res['error']}"
    return head + ":\n" + (f.get("excerpt") or "(no output)")


# ------------------------------------------------------------------------------------------------ running --

def _env() -> dict:
    env = {k: v for k, v in os.environ.items() if not k.startswith(("HERMES_KANBAN_", "HERMES_DELEGATED_CHILD"))}
    local = str(Path("~/.local/bin").expanduser())
    if local not in env.get("PATH", "").split(os.pathsep):
        env["PATH"] = (env.get("PATH") or "/usr/local/bin:/usr/bin:/bin") + os.pathsep + local
    env.update(CI="1", NO_COLOR="1", FORCE_COLOR="0")
    return env


def _run_step(cmd: str, cwd: str, timeout: float) -> dict:
    t0 = time.monotonic()
    try:
        p = subprocess.Popen(cmd, shell=True, cwd=cwd, env=_env(), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                             stderr=subprocess.STDOUT, text=True, errors="replace", start_new_session=True)
    except OSError as e:
        return {"cmd": cmd, "ok": False, "exit": 127, "dur": 0.0, "timed_out": False, "out": f"could not start: {e}"}
    timed_out = False
    try:
        out, _ = p.communicate(timeout=max(1.0, timeout))
    except subprocess.TimeoutExpired:
        timed_out = True
        try:
            os.killpg(p.pid, signal.SIGKILL)
        except OSError:
            p.kill()
        out, _ = p.communicate()
        out = (out or "") + f"\n[timed out after {timeout:g}s]"
    return {"cmd": cmd, "ok": (not timed_out and p.returncode == 0), "exit": None if timed_out else p.returncode,
            "dur": round(time.monotonic() - t0, 2), "timed_out": timed_out, "out": (out or "")[-MAX_OUTPUT:]}


def run_ci(cwd: str, cmd: str, timeout: float = DEFAULT_TIMEOUT) -> dict:
    """Run the CI steps in `cwd`, in order, stopping at the first red one. Always returns, never raises:
    {ok, cmd, timeout, dur, steps: [{cmd, ok, exit, dur}], failed: {cmd, exit, dur, timed_out, excerpt} | absent,
    error: only when nothing could be run}."""
    todo = steps(cmd)
    res: dict = {"ok": True, "cmd": cmd, "timeout": timeout, "dur": 0.0, "steps": []}
    if not todo:
        return {**res, "ok": False, "error": "ci_check names no command"}
    if not cwd or not os.path.isdir(cwd):
        return {**res, "ok": False, "error": f"no working folder to run the CI check in ({cwd!r})"}
    t0 = time.monotonic()
    for step in todo:
        left = timeout - (time.monotonic() - t0)
        if left < MIN_STEP_SECONDS:
            res["ok"] = False
            res["failed"] = {"cmd": step, "exit": None, "dur": 0.0, "timed_out": True,
                             "excerpt": f"not started: only {max(left, 0):.0f}s of the {timeout:g}s CI budget was left"}
            break
        r = _run_step(step, cwd, left)
        res["steps"].append({k: r[k] for k in ("cmd", "ok", "exit", "dur")})
        if not r["ok"]:
            res["ok"] = False
            res["failed"] = {"cmd": step, "exit": r["exit"], "dur": r["dur"], "timed_out": r["timed_out"],
                             "excerpt": excerpt(r["out"])}
            break
    res["dur"] = round(time.monotonic() - t0, 2)
    return res


# ------------------------------------------------------------------------------------------------ callers --

def check_handoff(plan, ws: str, budget: float | None = None) -> dict | None:
    """Hand-off: the plan's CI check in the card's own workspace, on the work as the builder left it (uncommitted
    changes included: that is what the builder can still fix). None when the plan declares no `ci_check:`.
    `budget` caps the timeout (the seconds the caller has left, e.g. the Hermes hook limit)."""
    cmd, skipped = plan_command(plan.meta, str(plan.meta.get("repo") or ws), _base_ref(plan))
    if not cmd:
        return None
    limit = timeout_of(plan.meta)
    if budget is not None:
        limit = min(limit, budget)
    res = run_ci(ws, cmd, limit)
    if skipped:
        res["auto_skipped"] = skipped
    return res


def _base_ref(plan) -> str:
    ws = str(plan.meta.get("workspace") or "").strip()
    return ws[len("worktrees:"):].strip() if ws.startswith("worktrees:") else ""


def _git(repo: str, *a: str, timeout: float = 120) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", repo, *a], capture_output=True, text=True, errors="replace", timeout=timeout)


def base_head(repo: str, base: str | None) -> str:
    """Short sha of the integration branch tip (the repo's HEAD when `base` is None); '' when unknown."""
    return _git(repo, "rev-parse", "--verify", "-q", (base or "HEAD") + "^{commit}").stdout.strip()[:12]


def _drop_copy(repo: str, path: str, rel: str = "") -> list[int]:
    """Remove the throwaway CI copy at `path` and its git admin entry, unless a process is still working in it.

    Returns the pids that kept it ([] when it was removed). `factory.procs_in` is the same /proc check the factory
    uses for a card copy, imported lazily (`factory` imports this module): the copy is where the plan's `setup:`
    and CI steps ran, so a process still inside it must not lose its working directory under it. The keep is
    journaled as `factory.kept_copy` and nothing retries the removal here - these copies are short-lived, and
    `check_merged` clears a stale one at the start of the next landing."""
    from .factory import journal_kept_copy, procs_in
    pids = procs_in(Path(path))
    if pids:
        journal_kept_copy(rel, None, path, pids, "ci")
        return pids
    _git(repo, "worktree", "remove", "--force", path)
    shutil.rmtree(path, ignore_errors=True)
    _git(repo, "worktree", "prune")
    try:
        os.rmdir(os.path.dirname(path))
    except OSError:
        pass
    return []


def check_merged(plan, repo: str, base: str | None, branch: str, tag: str) -> dict | None:
    """Landing: the CI check on what the integration branch would hold after the merge. A throwaway detached
    worktree of `base` (the repo's HEAD when None) gets `branch` merged in, the plan's `setup:` (dependency
    install) runs there, then the steps. None when the plan declares no check; {"skipped": why} when the merge
    does not apply cleanly (the real merge reports that conflict itself); else the `run_ci` result plus `base`
    and `head` (the shas tested). Nothing outside the throwaway folder is touched, and the folder is removed
    again when the check is done - left in place, journaled as `factory.kept_copy`, while a process is still
    working inside it (`_drop_copy`)."""
    from . import dispatch
    cmd, skipped = plan_command(plan.meta, repo, base or "HEAD")
    if not cmd:
        return None
    start = base or "HEAD"
    base_sha = _git(repo, "rev-parse", "--verify", "-q", start + "^{commit}").stdout.strip()
    if not base_sha:
        return {"ok": False, "cmd": cmd, "error": f"cannot find the integration branch {start!r} to test against"}
    tag = re.sub(r"[^A-Za-z0-9._-]+", "-", tag).strip("-") or "card"
    path = os.path.join(os.path.dirname(os.path.abspath(repo)), dispatch.WORKTREE_DIR, WORKTREE_PARENT, tag)
    if os.path.exists(path):
        _git(repo, "worktree", "remove", "--force", path)
        shutil.rmtree(path, ignore_errors=True)
        _git(repo, "worktree", "prune")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    r = _git(repo, "worktree", "add", "--detach", path, base_sha)
    if r.returncode != 0:
        return {"ok": False, "cmd": cmd, "error": "could not make the throwaway worktree: "
                + (r.stderr or r.stdout).strip()[-200:]}
    try:
        m = subprocess.run(["git", "-C", path, *git_identity_args(path),
                            "merge", "--no-edit", "--", branch], capture_output=True, text=True, timeout=120)
        if m.returncode != 0:
            subprocess.run(["git", "-C", path, "merge", "--abort"], capture_output=True, text=True, timeout=60)
            return {"skipped": "the card branch does not merge cleanly onto the integration branch",
                    "base": base_sha[:12]}
        head = _git(path, "rev-parse", "HEAD").stdout.strip()
        dispatch._link_toolchain(repo, path)
        setup = str(plan.meta.get("setup") or "").strip()
        if setup:
            try:
                dispatch._run_setup(setup, path)
            except RuntimeError as e:
                return {"ok": False, "cmd": cmd, "base": base_sha[:12], "head": head[:12],
                        "error": f"the plan's setup command failed in the test folder: {e}"[:400]}
        res = run_ci(path, cmd, timeout_of(plan.meta))
        res.update(base=base_sha[:12], head=head[:12])
        if skipped:
            res["auto_skipped"] = skipped
        return res
    finally:
        _drop_copy(repo, path, str(getattr(plan, "path", "") or ""))
