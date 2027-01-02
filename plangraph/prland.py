"""Landing by pull request: a plan with `land: pr` never merges into its base branch itself.

For a repository whose base branch only takes pull requests (a GitHub ruleset or branch protection with required
checks), the factory's landing becomes:

1. commit the task's files in its card worktree (`service.commit_owned(land=False)`), as before;
2. push the card branch to `origin` and open a pull request against the base branch (`open_pr`), journaled as
   `factory.pr_opened`. The title and description are the builder's own commit subject, body and testing
   paragraph; nothing else is posted on it. The task is not done yet;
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
import time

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


def _lookup(repo: str, state: str, branch: str, base: str | None, json_fields: str) -> list[dict]:
    """`gh pr list` for `branch` (into `base` when given) in `state`. Raises RuntimeError when gh cannot answer."""
    s = slug(repo)
    if not s:
        return []
    args = ["pr", "list", "--repo", s, "--state", state, "--head", branch, "--json", json_fields]
    if base:
        args += ["--base", base]
    r = _gh(*args)
    if r.returncode != 0:
        raise RuntimeError(f"listing {state} pull requests for {branch} failed: {_tail(r)}")
    try:
        found = json.loads(r.stdout or "[]")
    except json.JSONDecodeError:
        found = []
    return found if isinstance(found, list) else []


def _row_pr(row: dict, branch: str) -> dict:
    return {"pr": int(row["number"]), "url": row.get("url") or "", "branch": branch,
            "head": str(row.get("headRefOid") or "").strip()}


def find_open(repo: str, branch: str, base: str | None = None) -> dict | None:
    """The open pull request for `branch` into `base` (any base when None), or None when there is none.
    -> {pr, url, branch, head: the pull request's head commit}; raises RuntimeError when gh cannot answer."""
    found = _lookup(repo, "open", branch, base, "number,url,headRefOid")
    return _row_pr(found[0], branch) if found else None


class HeadMismatch(RuntimeError):
    """A pull request exists for the task's branch but its head cannot be shown to carry the local commit.
    `relation` is 'unknown' (ancestry could not be checked) or 'diverged' (neither head contains the other)."""

    def __init__(self, number: int, url: str, relation: str):
        self.number, self.url, self.relation = number, url, relation
        super().__init__(f"pull request #{number} does not carry the local commit ({relation})")


def _rel(repo: str, ancestor: str, descendant: str) -> bool | None:
    """True when `ancestor` is `descendant` or an ancestor of it, False when it is not, None when git cannot tell."""
    try:
        r = _git(repo, "merge-base", "--is-ancestor", ancestor, descendant, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return None
    if r.returncode == 0:
        return True
    if r.returncode == 1:
        return False
    return None


def head_relation(repo: str, number: int, head: str, sha: str) -> str:
    """How a pull request's head relates to the local commit `sha`:

    'equal'    the head is `sha`;
    'ahead'    the head is a descendant of `sha`, so the pull request carries every local commit;
    'behind'   the head is an ancestor of `sha`: commits made locally are not in the pull request;
    'diverged' neither contains the other;
    'unknown'  it could not be checked (the head commit is not local and `refs/pull/<number>/head` could not be
               fetched from origin).
    """
    head, sha = (head or "").strip(), (sha or "").strip()
    if not head or not sha:
        return "unknown"
    if head == sha:
        return "equal"
    try:
        if not _sha(repo, head):
            # the pull request's head may exist only on GitHub: fetch it so ancestry can be checked locally
            _git(repo, "fetch", "--no-tags", "origin", f"refs/pull/{number}/head", timeout=120)
            if not _sha(repo, head):
                return "unknown"
        ahead = _rel(repo, sha, head)
        if ahead is True:
            return "ahead"
        if ahead is None:
            return "unknown"
        behind = _rel(repo, head, sha)
        if behind is True:
            return "behind"
        return "diverged" if behind is False else "unknown"
    except (OSError, subprocess.SubprocessError):
        return "unknown"


def _merge_base(repo: str, a: str, b: str) -> str:
    """The best common ancestor of two commits in `repo`, '' when git cannot find one."""
    try:
        r = _git(repo, "merge-base", a, b, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return ""
    out = (r.stdout or "").strip().splitlines()
    return out[0].strip() if r.returncode == 0 and out else ""


def earlier_send(repo: str, head: str, sha: str, base: str | None) -> bool:
    """True when a pull request head that diverged from `sha` belongs to an earlier send of the same task:
    the two heads share only commits already on `base` (their merge base is an ancestor of `base`), so the
    pull request holds none of the commits made for the current round. False when they share a task commit
    not on `base` (a real divergence), when `base` is unknown, or when git cannot tell."""
    head, sha, base = (head or "").strip(), (sha or "").strip(), (base or "").strip()
    if not head or not sha or not base:
        return False
    mb = _merge_base(repo, head, sha)
    return bool(mb) and _rel(repo, mb, base) is True


def _pick(repo: str, state: str, branch: str, sha: str, base: str | None, closed_only: bool) -> dict | None:
    """The pull request in `state` for `branch` into `base` whose head is `sha` or a descendant of it. A pull
    request whose head is an ancestor of `sha` is older work and is skipped, and so is one left over from an
    earlier send of the same task (a diverged head sharing only commits already on `base` with `sha`): a new
    pull request can carry the current work. One whose head diverged over a task commit, or cannot be shown
    to carry `sha`, is remembered and raised as HeadMismatch when nothing carries the local commit."""
    fields = "number,url,headRefOid,state" if closed_only else "number,url,headRefOid"
    chosen, mismatch = None, None
    for row in _lookup(repo, state, branch, base, fields):
        if closed_only and (row.get("state") or "").upper() != "CLOSED":
            continue
        pr = _row_pr(row, branch)
        rel = head_relation(repo, pr["pr"], pr["head"], sha)
        if rel in ("equal", "ahead"):
            if chosen is None or rel == "equal":
                chosen = pr
            if rel == "equal":
                break
        elif rel == "behind":
            continue                      # an older pull request: a new one can carry the commit made since
        elif rel == "diverged" and earlier_send(repo, pr["head"], sha, base):
            continue                      # from an earlier send: a new pull request carries the current work
        elif mismatch is None:
            mismatch = (pr, rel)
    if chosen is not None:
        return chosen
    if mismatch is not None:
        pr, rel = mismatch
        raise HeadMismatch(pr["pr"], pr["url"], rel)
    return None


def find_merged(repo: str, branch: str, sha: str, base: str | None = None) -> dict | None:
    """The merged pull request for `branch` into `base` (any base when None) whose head is `sha` or a descendant
    of it (so it carries the local work), or None when there is none. One `gh pr list --state merged --head
    <branch> --base <base> --json number,url,headRefOid`. A merged pull request whose head is an ancestor of
    `sha` or from an earlier send (a diverged head sharing only commits on `base`) is skipped; a real
    divergence over a task commit, or a head that cannot be checked, raises HeadMismatch. -> {pr, url, branch,
    head}; raises RuntimeError when gh cannot answer."""
    return _pick(repo, "merged", branch, sha, base, closed_only=False)


def find_closed(repo: str, branch: str, sha: str, base: str | None = None) -> dict | None:
    """The pull request for `branch` into `base` (any base when None) closed without merging whose head is `sha`
    or a descendant of it, or None. A pull request whose head is an ancestor of `sha` or from an earlier send
    is skipped; a real divergence over a task commit, or a head that cannot be checked, raises HeadMismatch.
    -> {pr, url, branch, head}; raises RuntimeError when gh cannot answer."""
    return _pick(repo, "closed", branch, sha, base, closed_only=True)


def summarize(view: dict) -> dict:
    """`gh pr view --json state,mergeStateStatus,mergeCommit,statusCheckRollup,url` -> what the factory acts on:
    {state: OPEN|MERGED|CLOSED, merge_state, merge_commit, failed: [check names], pending: bool,
    checks: how many it reports, url}."""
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
            "pending": pending, "checks": len(view.get("statusCheckRollup") or []), "url": view.get("url") or ""}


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


SETTLE = 30.0          # seconds to wait for GitHub to work out whether a pull request can be merged
CHECKS_APPEAR = 15.0   # seconds a pull request opened a moment ago may take to report its first check


def settled(read, fresh: bool, sleep=time.sleep) -> dict:
    """`read()` (a `status`) once GitHub has made up its mind about an open pull request. Right after one is
    opened or pushed to, GitHub answers UNKNOWN for a few seconds, and a pull request opened a moment ago
    (`fresh`) has no checks yet, which looks the same as every check having passed. The last answer after
    SETTLE seconds is returned as it is."""
    waited = 0.0
    while True:
        st = read()
        unsure = st["merge_state"] in ("", "UNKNOWN")
        early = fresh and not st.get("checks") and not st["pending"] and not st["failed"] and waited < CHECKS_APPEAR
        if st["state"] != "OPEN" or not (unsure or early) or waited >= SETTLE:
            return st
        sleep(3)
        waited += 3


def merge(repo: str, number: int, subject: str | None = None, body: str | None = None) -> str:
    """Squash-merge the pull request. '' on success, else gh's error. `subject` and `body` set the squash commit's
    message (the pull request's description also carries a testing paragraph, which does not belong in history);
    without them GitHub's repository default is used."""
    extra = (["--subject", subject, "--body", body or ""] if subject else [])
    r = _gh("pr", "merge", str(number), "--repo", slug(repo), "--squash", *extra, timeout=120)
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


_UNREACHABLE = "Couldn't reach GitHub, so this started from the code already on this machine"


def _sha(repo: str, ref: str) -> str:
    """The commit `ref` names in `repo`, '' when it does not exist or git cannot read it."""
    r = _git(repo, "rev-parse", "--verify", "-q", ref + "^{commit}", timeout=30)
    return r.stdout.strip() if r.returncode == 0 else ""


def _is_ancestor(repo: str, ancestor: str, descendant: str) -> bool:
    """True when `ancestor` is the same commit as `descendant` or an ancestor of it."""
    return _git(repo, "merge-base", "--is-ancestor", ancestor, descendant, timeout=30).returncode == 0


def freshen(repo: str, base: str) -> tuple[bool, str]:
    """Bring the local `base` branch up to date with `origin/<base>` before a dispatch cuts card worktrees.

    Returns (True, "") when there is no `origin` remote, no `origin/<base>`, or local `base` is current with
    origin: the same commit, or only ahead of it (local work the remote has never seen is kept). Returns
    (False, why) with a plain sentence when the local branch could not be brought up to date: GitHub
    unreachable or the fetch timed out, the local branch and `origin/<base>` have split, or the fast-forward
    through `sync_base` failed. Never raises and never overwrites a local commit: a split branch is left
    exactly as it is."""
    repo, base = (repo or "").strip(), (base or "").strip()
    if not repo or not base:
        return True, ""
    origin_ref = f"refs/remotes/origin/{base}"
    try:
        if _git(repo, "remote", "get-url", "origin", timeout=30).returncode != 0:
            return True, ""                       # no origin remote: nothing to be behind
        # name the tracking ref explicitly so it is current whatever fetch refspec the checkout configures;
        # a fetch that times out raises TimeoutExpired, caught below.
        r = _git(repo, "fetch", "origin", f"+refs/heads/{base}:{origin_ref}", timeout=120)
    except (OSError, subprocess.SubprocessError):
        return False, _UNREACHABLE
    if r.returncode != 0:
        if "couldn't find remote ref" in ((r.stderr or "") + (r.stdout or "")).lower():
            return True, ""                       # the base branch is not on origin at all
        return False, _UNREACHABLE
    if not _sha(repo, origin_ref):
        return True, ""
    split = (f"Local {base} has commits that were never pushed and GitHub has moved on too, "
             f"so the two have split; this started from the code already on this machine")
    try:
        if not _sha(repo, f"refs/heads/{base}"):
            err = sync_base(repo, base)           # no local branch yet: sync_base creates it from origin
        elif _is_ancestor(repo, origin_ref, base):
            return True, ""                       # same commit, or local is ahead: nothing local is lost
        elif not _is_ancestor(repo, base, origin_ref):
            return False, split                   # local has commits origin never saw and origin moved too
        else:
            err = sync_base(repo, base)           # only behind: fast-forward it
    except (OSError, subprocess.SubprocessError):
        return False, _UNREACHABLE
    if err:
        return False, f"Couldn't update {base} from GitHub, so this started from the code already on this machine"
    return True, ""
