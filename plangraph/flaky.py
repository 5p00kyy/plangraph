"""Flaky-test registry: which test files failed and then passed on a rerun.

`verify.run` writes it whenever it reruns a red file outside the task; `recheck` reads it to go straight to
per-file reruns for a file already known to flake. One small JSON file per machine, next to the journal
(`$PLANGRAPH_FLAKY_REGISTRY` overrides, for tests and for pointing a replay somewhere harmless):

    {"<repo realpath>": {"<test file>": {"fails": n, "passed_on_rerun": n, "last_seen": iso,
                                         "last_commit": sha, "last_result": "flaky" | "red"}}}

`fails` counts runs that were red; `passed_on_rerun` counts the ones a rerun on the same commit cleared. A file
that stayed red on all its reruns is recorded `last_result: red` so a real failure never reads as flaky. Every
call is best-effort: an unreadable or unwritable registry is an empty one, never a failed verify.
"""
from __future__ import annotations

import json
import os
import subprocess
import time
from datetime import datetime
from pathlib import Path

from . import journal

RERUNS = 3                 # reruns of one red file on the same commit before it counts as really red
KNOWN_DAYS = 30            # a file that flaked within this many days is known flaky


def path() -> Path:
    env = os.environ.get("PLANGRAPH_FLAKY_REGISTRY", "").strip()
    return Path(env).expanduser() if env else journal.journal_dir() / "flaky.json"


def _key(repo: str) -> str:
    """One key per repository, not per card worktree: the git common dir (every worktree shares it), else the folder."""
    where = os.path.expanduser(repo or "")
    try:
        r = subprocess.run(["git", "-C", where, "rev-parse", "--path-format=absolute", "--git-common-dir"],
                           capture_output=True, text=True, timeout=10)
        if r.returncode == 0 and r.stdout.strip():
            return os.path.realpath(r.stdout.strip())
        return os.path.realpath(where)
    except (OSError, subprocess.SubprocessError):
        return where


def load() -> dict:
    try:
        d = json.loads(path().read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def entries(repo: str) -> dict[str, dict]:
    e = load().get(_key(repo))
    return e if isinstance(e, dict) else {}


def record(repo: str, file: str, *, passed_on_rerun: bool, commit: str = "") -> dict | None:
    """One red run of `file` on `commit`; `passed_on_rerun` when a rerun of the same commit cleared it."""
    try:
        p = path()
        d = load()
        e = d.setdefault(_key(repo), {}).setdefault(file, {"fails": 0, "passed_on_rerun": 0})
        e["fails"] = int(e.get("fails") or 0) + 1
        if passed_on_rerun:
            e["passed_on_rerun"] = int(e.get("passed_on_rerun") or 0) + 1
        e.update(last_seen=datetime.now().astimezone().isoformat(timespec="seconds"), ts=time.time(),
                 last_commit=commit, last_result="flaky" if passed_on_rerun else "red")
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_name(p.name + f".{os.getpid()}.tmp")
        tmp.write_text(json.dumps(d, indent=1, sort_keys=True), encoding="utf-8")
        os.replace(tmp, p)
        return e
    except OSError:
        return None


def known(repo: str, file: str, days: float = KNOWN_DAYS) -> bool:
    """True when `file` passed on a rerun within the last `days` and has not been seen really red since."""
    e = entries(repo).get(file)
    if not e or not int(e.get("passed_on_rerun") or 0):
        return False
    return e.get("last_result") == "flaky" and time.time() - float(e.get("ts") or 0) <= days * 86400
