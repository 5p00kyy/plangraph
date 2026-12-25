"""Work in a shared plan's repository that no task of the plan made.

`scan(rel)` answers for one shared plan: open pull requests, pull requests merged in the last 14
days, and branches pushed in the last 14 days that did not come from a task of the plan. Each
entry is `{kind, who, title, url, files, touches}`:

- `kind`: `"pr"` for an open pull request, `"merged"` for one merged in the window, `"branch"`
  for a remote branch with no listed pull request;
- `who`: the GitHub login from the pull request, or the tip commit's author for a branch;
- `title`: the pull request title, or the tip commit's subject for a branch;
- `url`: the pull request's link, or the branch's page on GitHub;
- `files`: repo-relative paths the change touches;
- `touches`: the open tasks whose `code::` anchors those files fall under (a task inherits its
  section's anchors when it names none), in plan order.

A task made a pull request or branch when the head branch is the one `dispatch.branch_of` recorded
for a task, the `<type>/<task id>` name `dispatch.branch_for` gives (with a possible `-2`, `-3`
suffix), or a node's own `branch::` line. The local journal only knows this machine's dispatches;
the derived name covers a branch the other person's plangraph cut.

A pull request touching more than 40 files, or merging one long-lived branch into another (a
release into the base branch, say), is listed with `touches: []` and `wide: True` so a release
does not claim to touch every task in the plan.

Pull requests come from one `gh pr list --json` call, narrowed by a search so closed pull requests
cannot push open ones past the limit. Branches are read from the local repo's
`refs/remotes/origin` after a best-effort fetch, and the tip commit's date stands in for the push
time git does not record. Without a code checkout (`repo::`) only the plan-only clone is at hand,
which holds no code branches, so branches are not listed there; pull requests still are. The
base branch is `workspace: worktrees:<base>` when the plan names one, otherwise the remote's
default branch, never this machine's checked-out branch. The answer is kept for five minutes per
plan. A non-shared plan returns `[]` without running git or gh.
"""
from __future__ import annotations

import copy
import fnmatch
import json
import os
import re
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote

from . import analysis, dispatch, model, overlays as ov, shared

WINDOW_DAYS = 14
WINDOW = WINDOW_DAYS * 24 * 60 * 60
MAX_FILES = 40                    # a change touching more files than this is wide: touches nothing
TTL = 300                         # seconds a scan's answer is kept
PR_LIMIT = 1000                   # the search below keeps this window on open and recently closed PRs
FETCH_TIMEOUT = 30
PR_FIELDS = "number,title,url,author,headRefName,baseRefName,files,state,mergedAt"

# Branch names that are a branch of record rather than a piece of work: the plan's own branch, the
# landing branch, and the usual integration and release branches.
LONG_LIVED = {"main", "master", "develop", "dev", "development", "trunk", "staging",
              "prod", "production", "release", "plan"}
_RELEASE_RE = re.compile(r"^release(?:[/_-]|$)", re.I)
_GITHUB_RE = re.compile(r"github\.com[:/]+([\w.-]+/[\w.-]+?)(?:\.git)?/?$", re.I)

_CACHE: dict[str, tuple[float, list[dict]]] = {}


# ---------------------------------------------------------------- cli and clock
def _now() -> float:
    """The clock, as epoch seconds (a test sets it to a fixed time)."""
    return time.time()


def _gh(*args: str, timeout: int = 60) -> subprocess.CompletedProcess:
    return subprocess.run(["gh", *args], capture_output=True, text=True, errors="replace",
                          timeout=timeout, stdin=subprocess.DEVNULL,
                          env={**os.environ, "GH_PROMPT_DISABLED": "1", "NO_COLOR": "1"})


def _git(repo: str, *args: str, timeout: int = 120) -> subprocess.CompletedProcess:
    env = os.environ.copy()
    env.setdefault("GIT_TERMINAL_PROMPT", "0")
    env.setdefault("GIT_SSH_COMMAND", "ssh -o BatchMode=yes -o ConnectTimeout=15")
    return subprocess.run(["git", "-C", repo, *args], capture_output=True, text=True,
                          errors="replace", timeout=timeout, stdin=subprocess.DEVNULL, env=env)


def _tail(r: subprocess.CompletedProcess) -> str:
    return (r.stderr or r.stdout or "").strip()[-300:]


# ------------------------------------------------------------------- the plan
def _slug_from(text: str) -> str:
    m = _GITHUB_RE.search(str(text or "").strip())
    return m.group(1) if m else ""


def _slug(entry: shared.Shared, repo: str) -> str:
    """`owner/name` of the shared plan's repository on GitHub, from its url or the clone's origin."""
    s = _slug_from(entry.url)
    if s:
        return s
    if repo:
        r = _git(repo, "remote", "get-url", "origin", timeout=20)
        if r.returncode == 0:
            return _slug_from(r.stdout)
    return ""


def _repo_path(plan: model.Plan, entry: shared.Shared) -> str:
    """Where this machine has the plan's code checked out: the plan's local `repo`, else the shared clone."""
    raw = str(plan.meta.get("repo") or "").strip()
    if raw:
        p = Path(raw).expanduser()
        if p.is_dir():
            return str(p)
    c = Path(entry.clone) if entry.clone else None
    return str(c) if c is not None and c.is_dir() else ""


def _fetch(repo: str) -> None:
    """Bring remote-tracking branches up to date; a slow or unreachable remote changes nothing."""
    try:
        _git(repo, "fetch", "--prune", "--quiet", "origin", timeout=FETCH_TIMEOUT)
    except (OSError, subprocess.SubprocessError):
        return


def _base_branch(plan: model.Plan, repo: str) -> str:
    """The branch the plan's work lands on: `workspace: worktrees:<base>`, else the remote's default.

    Never the branch checked out in this clone: a person working on a feature branch here would
    otherwise hide that branch and list the default branch as outside work.
    """
    b = ov.plan_base_ref(plan.meta)
    if b:
        return b
    if not repo:
        return ""
    r = _git(repo, "symbolic-ref", "--short", "-q", "refs/remotes/origin/HEAD", timeout=20)
    b = r.stdout.strip() if r.returncode == 0 else ""
    if b.startswith("origin/"):
        b = b[len("origin/"):]
    if b:
        return b
    for cand in ("main", "master", "develop", "dev"):
        if _git(repo, "rev-parse", "--verify", "-q", f"refs/remotes/origin/{cand}", timeout=20).returncode == 0:
            return cand
    return ""


def _base_ref(repo: str, base: str) -> str:
    if not base:
        return ""
    for ref in (f"refs/remotes/origin/{base}", f"refs/heads/{base}"):
        if _git(repo, "rev-parse", "--verify", "-q", ref, timeout=20).returncode == 0:
            return ref
    return ""


def _is_long_lived(name: str, base: str) -> bool:
    n = str(name or "").strip()
    if not n:
        return False
    low = n.lower()
    if base and low == str(base).strip().lower():
        return True
    return low in LONG_LIVED or _RELEASE_RE.match(low) is not None


# -------------------------------------------------------- task names and files
def _task_branch_names(plan: model.Plan, rel: str) -> set[str]:
    """Every branch name a task of the plan can have, on this machine or the other person's."""
    names: set[str] = set()
    for n in plan.walk():
        nid = n.id
        rec = dispatch.branch_of(rel, nid)
        if rec:
            names.add(rec)
        names.add(f"{dispatch.branch_type(n)}/{dispatch._branch_id(nid)}")
        own = str(n.f("branch") or "").strip()
        if own:
            names.add(own)
    return names


def _made_by_task(branch: str, names: set[str]) -> bool:
    head = str(branch or "").strip()
    if not head:
        return False
    if head in names:
        return True
    # `branch_for` appends -2, -3 ... when another task or plan already holds the plain name.
    base = re.sub(r"-\d+$", "", head)
    return base in names


def _norm_file(path: str) -> str:
    p = str(path or "").strip().replace("\\", "/")
    while p.startswith("./"):
        p = p[2:]
    return p


def _norm_anchor(anchor: str) -> str:
    return _norm_file(anchor).rstrip("/")


def _covers(anchor: str, path: str) -> bool:
    a, f = _norm_anchor(anchor), _norm_file(path)
    if not a or not f:
        return False
    if f == a or f.startswith(a + "/"):
        return True
    return any(ch in a for ch in "*?[") and fnmatch.fnmatch(f, a)


def _open_tasks(plan: model.Plan) -> list[tuple[str, list[str]]]:
    """(task id, normalised code anchors) for every open leaf, in plan order."""
    out: list[tuple[str, list[str]]] = []
    for n in plan.walk():
        if n.children or n.id == plan.root:
            continue
        if analysis._is_finished(plan, n.id):
            continue
        anchors = [_norm_anchor(a) for a in analysis._anchors(plan, n.id) if str(a).strip()]
        anchors = [a for a in anchors if a]
        if anchors:
            out.append((n.id, anchors))
    return out


def _touches(files: list[str], tasks: list[tuple[str, list[str]]]) -> list[str]:
    return [nid for nid, anchors in tasks
            if any(_covers(a, f) for f in files for a in anchors)]


# ------------------------------------------------------------------ pull requests
def _login(author) -> str:
    if isinstance(author, dict):
        return str(author.get("login") or "").strip()
    return str(author or "").strip()


def _epoch(stamp) -> float | None:
    if not stamp:
        return None
    try:
        s = str(stamp).strip()
        if s.endswith("Z"):
            s = s[:-1] + "+00:00"
        d = datetime.fromisoformat(s)
        if d.tzinfo is None:
            d = d.replace(tzinfo=timezone.utc)
        return d.timestamp()
    except (ValueError, TypeError):
        return None


def _pr_files(pr: dict) -> list[str]:
    out: list[str] = []
    for f in pr.get("files") or []:
        path = f.get("path") if isinstance(f, dict) else f
        p = _norm_file(str(path or ""))
        if p and p not in out:
            out.append(p)
    return out


def _pr_search(now: float) -> str:
    """The search that keeps `--state all` to open pull requests and ones closed in the window.

    `gh pr list --state all` walks pull requests newest creation first, so closed ones would push
    old open pull requests past the limit. GitHub search cannot OR `is:open` with `merged:>=day`,
    but `-closed:<day` keeps open pull requests (they have no closed date) and everything closed
    since that day; merged ones are then filtered by `mergedAt`. A day of slack covers the
    date comparison.
    """
    day = datetime.fromtimestamp(now - WINDOW - 86400, tz=timezone.utc).strftime("%Y-%m-%d")
    return f"-closed:<{day}"


def _list_prs(slug: str, search: str) -> list[dict]:
    """One `gh pr list --json` call: open pull requests and the recently merged ones come together."""
    r = _gh("pr", "list", "--repo", slug, "--state", "all", "--search", search,
            "--limit", str(PR_LIMIT), "--json", PR_FIELDS)
    if r.returncode != 0:
        raise RuntimeError(f"Could not list pull requests: {_tail(r)}")
    try:
        data = json.loads(r.stdout or "[]")
    except ValueError:
        raise RuntimeError("Could not list pull requests: gh did not return JSON") from None
    return data if isinstance(data, list) else []


# ---------------------------------------------------------------------- branches
def _remote_branches(repo: str) -> list[dict]:
    """Remote branches, newest tip commit first: {branch, ts, who, subject, sha}."""
    r = _git(repo, "for-each-ref", "--sort=-committerdate",
             "--format=%(refname:short)%00%(committerdate:unix)%00%(authorname)%00%(subject)%00%(objectname)%00%(symref)",
             "refs/remotes/origin", timeout=30)
    if r.returncode != 0:
        return []
    out: list[dict] = []
    for line in (r.stdout or "").splitlines():
        parts = line.split("\0")
        if len(parts) != 6:
            continue
        full, date, author, subject, sha, symref = parts
        if symref:                       # origin/HEAD and other aliases are not branches
            continue
        name = full[len("origin/"):] if full.startswith("origin/") else full
        if not name or name in ("HEAD", "origin"):
            continue
        try:
            ts = float(date)
        except ValueError:
            ts = 0.0
        out.append({"branch": name, "ts": ts, "who": author.strip(),
                    "subject": subject.strip(), "sha": sha.strip()})
    return out


def _diff_files(repo: str, base_ref: str, sha: str) -> list[str]:
    """Files the branch changes against the base, from their merge-base."""
    if not base_ref or not sha:
        return []
    r = _git(repo, "diff", "--name-only", "-z", f"{base_ref}...{sha}", timeout=30)
    if r.returncode != 0:
        return []
    return [p for p in (r.stdout or "").split("\0") if p]


def _branch_url(slug: str, branch: str) -> str:
    if not slug:
        return ""
    return f"https://github.com/{slug}/tree/{quote(branch, safe='/')}"


# ------------------------------------------------------------------------- scan
def scan(rel: str) -> list[dict]:
    """Outside work in the shared plan `rel`'s repository (see the module docstring), kept five minutes."""
    now = _now()
    hit = _CACHE.get(rel)
    if hit is not None and now - hit[0] < TTL:
        return copy.deepcopy(hit[1])

    entry = shared.entry(rel)
    if entry is None:
        return []

    from . import service as svc       # lazy: service is heavy and outside is imported by the board
    plan = model.load_plan(svc.VAULT, rel)

    repo = _repo_path(plan, entry)
    if repo:
        _fetch(repo)
    base = _base_branch(plan, repo) if repo else ""
    base_ref = _base_ref(repo, base) if repo else ""
    slug = _slug(entry, repo)
    cutoff = now - WINDOW

    made = _task_branch_names(plan, rel)
    tasks = _open_tasks(plan)
    items: list[dict] = []
    pr_heads: set[str] = set()

    if slug:
        for pr in _list_prs(slug, _pr_search(now)):
            state = str(pr.get("state") or "").upper()
            head = str(pr.get("headRefName") or pr.get("headBranch") or "").strip()
            if _made_by_task(head, made):
                continue
            if state == "OPEN":
                kind = "pr"
            elif state == "MERGED":
                merged = _epoch(pr.get("mergedAt"))
                if merged is None or merged < cutoff:
                    continue
                kind = "merged"
            else:
                continue
            files = _pr_files(pr)
            base_name = str(pr.get("baseRefName") or pr.get("baseBranch") or "").strip()
            wide = (len(files) > MAX_FILES
                    or (_is_long_lived(head, base) and _is_long_lived(base_name, base)))
            item = {
                "kind": kind,
                "who": _login(pr.get("author")),
                "title": str(pr.get("title") or "").strip(),
                "url": str(pr.get("url") or "").strip(),
                "files": files,
                "touches": [] if wide else _touches(files, tasks),
            }
            if wide:
                item["wide"] = True
            items.append(item)
            if head:
                pr_heads.add(head)

    if repo:
        for b in _remote_branches(repo):
            name = b["branch"]
            if b["ts"] < cutoff:
                continue
            if name == shared.BRANCH or (base and name == base):
                continue
            if _made_by_task(name, made) or name in pr_heads:
                continue
            files = _diff_files(repo, base_ref, b["sha"])
            wide = len(files) > MAX_FILES
            item = {
                "kind": "branch",
                "who": b["who"],
                "title": b["subject"] or name,
                "url": _branch_url(slug, name),
                "files": files,
                "touches": [] if wide else _touches(files, tasks),
            }
            if wide:
                item["wide"] = True
            items.append(item)

    _CACHE[rel] = (now, copy.deepcopy(items))
    return items
