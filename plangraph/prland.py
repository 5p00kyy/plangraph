"""Landing by pull request: a plan with `land: pr` never merges into its base branch itself.

For a repository whose base branch only takes pull requests (a GitHub ruleset or branch protection with required
checks), the factory's landing becomes:

1. commit the task's files in its card worktree (`service.commit_owned(land=False)`), as before;
2. push the card branch to `origin` and open a pull request against the base branch (`open_pr`), journaled as
   `factory.pr_opened`, and post the check summary and why the work may land as one comment on it (`comment`) -
   a comment, not the pull request body, because a squash merge copies the body into the commit; the task is not
   done yet;
3. on later ticks, read the pull request (`status`): checks still running means wait; a red check, a conflict or a
   pull request closed by hand stops the task for the owner (`factory.land_failed`); a branch that fell behind the
   base is brought up to date once (`update_branch`); green and mergeable is squash-merged (`merge`);
4. once merged, the local base branch is fast-forwarded from `origin` (`sync_base`) so the next card is cut from the
   real tip, and only then the task is marked done and `factory.landed` is journaled with the merge commit.

Everything GitHub-facing goes through the `gh` CLI with `--repo <owner/name>`, so the local checkout is never
switched or touched by it. Nothing here reads or writes the plan or the journal: the factory decides.
"""
from __future__ import annotations

import json
import re
import subprocess

from .cifix import slug_of

LAND_VALUES = ("merge", "pr")
FAILED = ("FAILURE", "CANCELLED", "TIMED_OUT", "ACTION_REQUIRED", "STARTUP_FAILURE", "ERROR")
MERGEABLE = ("CLEAN", "HAS_HOOKS", "UNSTABLE")
_PR_URL = re.compile(r"/pull/(\d+)")


def land_mode(meta: dict | None) -> str:
    """`pr` when the plan lands by pull request (`land: pr`), else `merge` (the default: a local merge)."""
    return "pr" if str((meta or {}).get("land") or "").strip().lower() == "pr" else "merge"


def slug(repo: str) -> str:
    return slug_of(repo)


def _gh(*args: str, timeout: int = 60) -> subprocess.CompletedProcess:
    return subprocess.run(["gh", *args], capture_output=True, text=True, errors="replace", timeout=timeout)


def _git(cwd: str, *args: str, timeout: int = 120) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", cwd, *args], capture_output=True, text=True, errors="replace", timeout=timeout)


def _tail(r: subprocess.CompletedProcess) -> str:
    return (r.stderr or r.stdout or "").strip()[-300:]


def open_pr(repo: str, wt: str, base: str, title: str, body: str) -> dict:
    """Push the card worktree's branch to origin and open (or find the already open) pull request into `base`.
    -> {pr, url, branch} or {error}. The push is forced: a card branch is recut from the base tip for each send,
    so its remote copy from an earlier round is not an ancestor and only this card ever writes it."""
    s = slug(repo)
    if not s:
        return {"error": "land: pr needs the repo to have a GitHub origin remote"}
    b = _git(wt, "rev-parse", "--abbrev-ref", "HEAD").stdout.strip()
    if not b or b == "HEAD":
        return {"error": "the task's working copy is not on a branch; cannot open a pull request"}
    r = _git(wt, "push", "--force", "origin", f"{b}:refs/heads/{b}")
    if r.returncode != 0:
        return {"error": f"pushing {b} failed: {_tail(r)}"}
    r = _gh("pr", "list", "--repo", s, "--head", b, "--base", base, "--state", "open", "--json", "number,url")
    if r.returncode == 0:
        try:
            found = json.loads(r.stdout or "[]")
        except json.JSONDecodeError:
            found = []
        if found:
            return {"pr": int(found[0]["number"]), "url": found[0]["url"], "branch": b}
    r = _gh("pr", "create", "--repo", s, "--base", base, "--head", b, "--title", title, "--body", body)
    if r.returncode != 0:
        return {"error": f"opening the pull request failed: {_tail(r)}"}
    url = (r.stdout or "").strip().splitlines()[-1] if (r.stdout or "").strip() else ""
    m = _PR_URL.search(url)
    if not m:
        return {"error": f"gh did not return a pull request link: {url[:200]}"}
    return {"pr": int(m.group(1)), "url": url, "branch": b}


def comment(repo: str, number: int, text: str) -> dict:
    """Post `text` as one comment on pull request `number`: one `gh pr comment`. -> {url} (gh's link to the comment,
    '' when it printed none) or {error}, the same shape and error handling `open_pr` has - and it never raises: a
    comment that could not be posted is the caller's to journal, and the pull request is open either way."""
    s = slug(repo)
    if not s:
        return {"error": "commenting on a pull request needs the repo to have a GitHub origin remote"}
    try:
        r = _gh("pr", "comment", str(number), "--repo", s, "--body", text)
    except (OSError, subprocess.SubprocessError) as e:
        return {"error": f"{type(e).__name__}: {e}"}
    if r.returncode != 0:
        return {"error": f"commenting on pull request #{number} failed: {_tail(r)}"}
    return {"url": (r.stdout or "").strip().splitlines()[-1] if (r.stdout or "").strip() else ""}


def summarize(view: dict) -> dict:
    """`gh pr view --json state,mergeStateStatus,mergeCommit,statusCheckRollup,url` -> what the factory acts on:
    {state: OPEN|MERGED|CLOSED, merge_state, merge_commit, failed: [check names], pending: bool, url}."""
    failed, pending = [], False
    for c in view.get("statusCheckRollup") or []:
        name = c.get("name") or c.get("context") or "a check"
        if (c.get("conclusion") or "").upper() in FAILED or (c.get("state") or "").upper() in FAILED:
            failed.append(name)
        elif c.get("__typename") == "CheckRun" and (c.get("status") or "").upper() != "COMPLETED":
            pending = True
        elif (c.get("state") or "").upper() in ("PENDING", "EXPECTED"):
            pending = True
    mc = view.get("mergeCommit") or {}
    return {"state": (view.get("state") or "").upper(), "merge_state": (view.get("mergeStateStatus") or "").upper(),
            "merge_commit": (mc.get("oid") or "") if isinstance(mc, dict) else "", "failed": failed,
            "pending": pending, "url": view.get("url") or ""}


def status(repo: str, number: int) -> dict:
    """The pull request as `summarize` reads it. Raises RuntimeError when gh cannot read it."""
    r = _gh("pr", "view", str(number), "--repo", slug(repo), "--json",
            "state,mergeStateStatus,mergeCommit,statusCheckRollup,url")
    if r.returncode != 0:
        raise RuntimeError(f"reading pull request #{number} failed: {_tail(r)}")
    try:
        return summarize(json.loads(r.stdout or "{}"))
    except json.JSONDecodeError as e:
        raise RuntimeError(f"reading pull request #{number}: gh returned no JSON ({e})")


def merge(repo: str, number: int) -> str:
    """Squash-merge the pull request. '' on success, else gh's error."""
    r = _gh("pr", "merge", str(number), "--repo", slug(repo), "--squash", timeout=120)
    return "" if r.returncode == 0 else _tail(r)


def update_branch(repo: str, number: int) -> str:
    """Bring a pull request that fell behind its base up to date (GitHub merges the base into it, CI runs again)."""
    r = _gh("api", "-X", "PUT", f"repos/{slug(repo)}/pulls/{number}/update-branch")
    return "" if r.returncode == 0 else _tail(r)


def sync_base(repo: str, base: str) -> str:
    """Fast-forward the local `base` branch to origin's, wherever it lives: in the worktree that has it checked
    out (only a fast-forward, so local work is never overwritten), else the branch ref itself. '' when it is
    current, else why it could not move (the landing still counts: the work is on origin)."""
    r = _git(repo, "fetch", "origin", base)
    if r.returncode != 0:
        return f"fetching {base} failed: {_tail(r)}"
    from . import overlays
    where = overlays.worktree_path_of_branch(repo, base)
    if where:
        r = _git(where, "merge", "--ff-only", f"origin/{base}")
    else:
        r = _git(repo, "fetch", ".", f"origin/{base}:{base}")
    return "" if r.returncode == 0 else f"{base} could not fast-forward to origin/{base}: {_tail(r)}"
