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
the derived name covers a branch the other person's plangraph cut. A pull request is also that
task's work when its title is exactly the task's title (spaces trimmed, case ignored) and exactly
one task of the plan has that title; the branch it came from is then not listed either.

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
plan. A pull request listing that failed is kept for a minute, so a screen that keeps asking while
GitHub is down does not call gh on every read and asks again once that has passed. A non-shared
plan returns `[]` without running git or gh.

A task someone may already have built is asked about here too. `candidates(rel)` lists each merged
outside pull request that changes at least half of an open task's `code::` anchors (an anchor counts
once when any changed file falls under it) and whose pair has not been answered. A merged pull
request titled exactly like an open task is asked about as well, even though `scan` counts it as
that task's own work, so the task is not left looking unfinished once it has merged. `answer(rel, node,
url, choice)` records one person's Yes, Partly or No on the task's `maybe_done::` line in the shared
plan, through `service.apply`, so the other machine stops asking. Yes ticks the task done with the
link added to its text, Partly keeps it open and adds the link, No only records the answer. Nothing
is ticked off without a person's answer, and of two people answering the same pair at once the
first answer stands and the second is told what it was.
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

from . import analysis, dispatch, model, overlays as ov, people, shared

WINDOW_DAYS = 14
WINDOW = WINDOW_DAYS * 24 * 60 * 60
MAX_FILES = 40                    # a change touching more files than this is wide: touches nothing
TTL = 300                         # seconds a scan's answer is kept
PR_LIMIT = 1000                   # the search below keeps this window on open and recently closed PRs
FETCH_TIMEOUT = 30
FAIL_TTL = 60                     # seconds a failed `candidates` answer is kept before gh is asked again
PR_FIELDS = "number,title,url,author,headRefName,baseRefName,files,state,mergedAt"

# Branch names that are a branch of record rather than a piece of work: the plan's own branch, the
# landing branch, and the usual integration and release branches.
LONG_LIVED = {"main", "master", "develop", "dev", "development", "trunk", "staging",
              "prod", "production", "release", "plan"}
_RELEASE_RE = re.compile(r"^release(?:[/_-]|$)", re.I)
_GITHUB_RE = re.compile(r"github\.com[:/]+([\w.-]+/[\w.-]+?)(?:\.git)?/?$", re.I)

_CACHE: dict[str, tuple[float, list[dict], list[dict]]] = {}   # rel -> (time, items, title-matched merged)
_FAILED: dict[str, tuple[float, Exception]] = {}   # rel -> (_now() of the failure, the error)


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
def _node_branch_names(rel: str, n) -> set[str]:
    """Every branch name task `n` can have, on this machine or the other person's."""
    nid = n.id
    names: set[str] = set()
    rec = dispatch.branch_of(rel, nid)
    if rec:
        names.add(rec)
    names.add(f"{dispatch.branch_type(n)}/{dispatch._branch_id(nid)}")
    own = str(n.f("branch") or "").strip()
    if own:
        names.add(own)
    return names


def _task_branch_names(plan: model.Plan, rel: str) -> set[str]:
    """Every branch name a task of the plan can have, on this machine or the other person's."""
    names: set[str] = set()
    for n in plan.walk():
        names |= _node_branch_names(rel, n)
    return names


def _norm_title(title) -> str:
    return str(title or "").strip().lower()


def _title_owners(plan: model.Plan) -> dict[str, str]:
    """{normalised title: task id} for the titles exactly one task of the plan has.

    The root, a section and a decision are not tasks. A title two tasks carry names neither, so a
    pull request titled so is not taken for either task's work.
    """
    count: dict[str, int] = {}
    owner: dict[str, str] = {}
    for n in plan.walk():
        if n.id == plan.root or n.children or n.kind == "decision":
            continue
        key = _norm_title(n.title)
        if not key:
            continue
        count[key] = count.get(key, 0) + 1
        owner[key] = n.id
    return {k: v for k, v in owner.items() if count[k] == 1}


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


def _open_leaves(plan: model.Plan) -> list[tuple[str, list[str]]]:
    """(task id, normalised code anchors) for every open leaf, in plan order; anchors may be []."""
    out: list[tuple[str, list[str]]] = []
    for n in plan.walk():
        if n.children or n.id == plan.root:
            continue
        if analysis._is_finished(plan, n.id):
            continue
        anchors = [_norm_anchor(a) for a in analysis._anchors(plan, n.id) if str(a).strip()]
        anchors = [a for a in anchors if a]
        out.append((n.id, anchors))
    return out


def _open_tasks(plan: model.Plan) -> list[tuple[str, list[str]]]:
    """(task id, normalised code anchors) for every open leaf with a `code::` anchor, in plan order."""
    return [(nid, anchors) for nid, anchors in _open_leaves(plan) if anchors]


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
    return _scan(rel)[0]


def _scan(rel: str) -> tuple[list[dict], list[dict]]:
    """`scan`'s list and the merged pull requests left out of it only because their title names a task.

    A pull request titled exactly like the one task carrying that title is that task's work, not
    outside work, so `scan` leaves it (and its branch) out; merged, it is kept beside the cached
    answer so `candidates` can still ask about it while that task is open.
    """
    now = _now()
    hit = _CACHE.get(rel)
    if hit is not None and now - hit[0] < TTL:
        return copy.deepcopy(hit[1]), copy.deepcopy(hit[2])

    entry = shared.entry(rel)
    if entry is None:
        return [], []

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
    titled = _title_owners(plan)
    tasks = _open_tasks(plan)
    items: list[dict] = []
    kept: list[dict] = []              # merged pull requests whose title is one task's title
    pr_heads: set[str] = set()

    if slug:
        for pr in _list_prs(slug, _pr_search(now)):
            state = str(pr.get("state") or "").upper()
            head = str(pr.get("headRefName") or pr.get("headBranch") or "").strip()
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
            title = str(pr.get("title") or "").strip()
            item = {
                "kind": kind,
                "who": _login(pr.get("author")),
                "title": title,
                "url": str(pr.get("url") or "").strip(),
                "files": files,
                "touches": [] if wide else _touches(files, tasks),
            }
            if wide:
                item["wide"] = True
            owner = titled.get(_norm_title(title))       # the one task carrying this exact title
            if _made_by_task(head, made):
                # a task's own branch is never outside work; a merged pull request that is also
                # titled like that same task is kept for `candidates` while the task is open
                if (kind == "merged" and owner
                        and _made_by_task(head, _node_branch_names(rel, plan.nodes[owner]))):
                    kept.append(item)
                continue
            if owner is not None:
                if kind == "merged":
                    kept.append(item)
                if head:                      # the branch it came from is that task's work too
                    pr_heads.add(head)
                continue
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

    _FAILED.pop(rel, None)
    _CACHE[rel] = (now, copy.deepcopy(items), copy.deepcopy(kept))
    return items, kept


# ------------------------------------------------- a task someone may already have built
FIELD = "maybe_done"                 # the task field the answers are kept in, in the shared plan
CHOICES = {"yes": "Yes", "partly": "Partly", "no": "No"}   # also the order the question offers them
HALF = 0.5                           # a merge covering at least this much of a task's code:: is asked about


class AlreadyAnswered(ValueError):
    """Someone answered this task and pull request pair first. Nothing was written."""


def _record(choice: str, url: str, who: str) -> str:
    """One answer as kept on the task's `maybe_done::` line: `<choice> <pull request url> [who]`."""
    return " ".join(x for x in (choice, url, who) if x)


def _answers(node) -> dict[str, tuple[str, str]]:
    """{pull request url: (choice, who)} for the pairs already answered on task `node`."""
    out: dict[str, tuple[str, str]] = {}
    for raw in node.fl(FIELD):
        for part in str(raw).split(","):
            bits = part.strip().split()
            if len(bits) < 2 or bits[0].lower() not in CHOICES:
                continue
            out[bits[1]] = (bits[0].lower(), bits[2] if len(bits) > 2 else "")
    return out


def answers(node) -> dict[str, str]:
    """{pull request url: "yes" | "partly" | "no"} for the pairs already answered on task `node`."""
    return {url: choice for url, (choice, _who) in _answers(node).items()}


def _finished_word(plan: model.Plan, nid: str) -> str:
    """`done` or `dropped` when task `nid` is finished, its own status or the nearest ancestor's, else ''."""
    n = plan.nodes[nid]
    if n.f("status"):
        return n.status if (n.status in analysis.FINISHED and not n.children) else ""
    for a in plan.ancestors(nid):
        an = plan.nodes[a]
        if an.f("status"):
            return an.status if an.status in analysis.FINISHED else ""
    return ""


def failed_at(rel: str) -> float | None:
    """`_now()` when the last `candidates(rel)` failed and the failure is still inside FAIL_TTL, else None."""
    bad = _FAILED.get(rel)
    if bad is not None and _now() - bad[0] < FAIL_TTL:
        return bad[0]
    return None


def candidates(rel: str) -> list[dict]:
    """Merged pull requests worth asking about for an open task.

    A pull request is a candidate for an open task when it changes at least half of the task's
    `code::` anchors, or when it is merged and titled exactly like that task, the one task carrying
    that title, even with no anchors and even though `scan` counts it as the task's own work. One
    entry per (task, pull request) pair: `{node, title, url, pr_title, who, covered, total}` in plan
    order, where `covered` are the task's anchors the pull request changes and `total` is how many
    anchors the task has. A pair already answered on the task is left out, as are finished tasks,
    open pull requests, branches and wide pull requests. A non-shared plan returns []. Raises
    RuntimeError when `gh` fails, as `scan` does; the failure is kept for FAIL_TTL seconds and
    raised again without calling gh, so a screen that keeps asking during an outage does not
    hammer GitHub, and the next call after that tries again.
    """
    now = _now()
    bad = _FAILED.get(rel)
    if bad is not None:
        if now - bad[0] < FAIL_TTL:
            raise bad[1] from None
        _FAILED.pop(rel, None)
    try:
        return _candidates(rel)
    except Exception as e:  # noqa: BLE001 - remembered and raised again unchanged
        _FAILED[rel] = (now, e)
        raise


def _candidates(rel: str) -> list[dict]:
    from . import service as svc
    if shared.entry(rel) is None:
        return []
    plan = model.load_plan(svc.VAULT, rel)
    leaves = _open_leaves(plan)
    if not leaves:
        return []
    listed, kept = _scan(rel)
    merged = [it for it in listed
              if it.get("kind") == "merged" and not it.get("wide") and it.get("files")]
    if not merged and not kept:
        return []
    owners = {nid: key for key, nid in _title_owners(plan).items()}  # task id -> its only title
    out: list[dict] = []
    for nid, anchors in leaves:
        done = answers(plan.nodes[nid])
        key = owners.get(nid)        # only the one task with that title, never a decision
        # `kept` are merged pull requests titled exactly like a task: its own work, left out of
        # `scan`, still asked about here while the task is open
        pool = [(it, False) for it in merged] + [
            (it, True) for it in kept if key is not None and _norm_title(it.get("title")) == key]
        for it, by_title in pool:
            url = str(it.get("url") or "").strip()
            if not url or url in done:
                continue
            covered = [a for a in anchors if any(_covers(a, f) for f in it["files"])]
            if not by_title and (not anchors or len(covered) / len(anchors) < HALF):
                continue                                 # fewer than half: the task still has its work
            out.append({"node": nid, "title": plan.nodes[nid].title, "url": url,
                        "pr_title": str(it.get("title") or ""), "who": str(it.get("who") or ""),
                        "covered": covered, "total": len(anchors)})
    return out


def _already(title: str, choice: str, who: str) -> str:
    """What the second person is told when someone else answered this pair first."""
    word = CHOICES.get(choice, choice)
    by = f"{who} already answered" if who else "Someone already answered"
    return f"{by} for {title}: {word}. That answer stands."


def _link_line(pick: str, cand: dict, url: str) -> str:
    """The sentence added to a task's text when the merged pull request that covered it was answered."""
    who, pt = cand.get("who") or "", cand.get("pr_title") or ""
    by = f" ({who} merged {pt})" if who and pt else ""
    return f"{'Done' if pick == 'yes' else 'Partly done'} in {url}{by}."


def answer(rel: str, nid: str, url: str, choice: str) -> dict:
    """Answer the question about one merged pull request and one open task, through `service.apply`.

    `choice` is "yes" (tick the task off, with the pull request's link added to its text as
    evidence), "partly" (keep the task open, add the link to its text) or "no" (ask no more about
    this pair). Every choice is written to the shared plan on the task's `maybe_done::` line with
    which pull request was answered, how and by whom, so the other machine stops asking. The task is
    only ticked off when someone answers "yes".

    `guard` runs on the freshly pulled plan on every attempt: when this pair was already answered it
    raises `AlreadyAnswered` with the answer that stands and nothing is written, so of two people
    answering at once the first answer stands and the second is told what it was. A task someone
    else has taken since the question went to both is refused too: only its holder answers for it.
    The ops are built again inside the guard from the freshly pulled task, so an answer for another
    pull request written meanwhile is kept.

    Returns `{node, title, url, answer, answered, status}`.
    """
    pick = str(choice or "").strip().lower()
    if pick not in CHOICES:
        raise ValueError("Answer Yes, Partly or No.")
    url = str(url or "").strip()
    from . import service as svc
    rel = svc._require_plan(rel)
    plan = model.load_plan(svc.VAULT, rel)
    wanted = str(nid)
    nid = wanted if wanted in plan.nodes else (model.resolve_need(plan, wanted) or "")
    if not nid:
        raise ValueError(f"'{wanted}' is not in the plan.")
    node = plan.nodes[nid]
    title = node.title
    seen = _answers(node)
    if url in seen:
        raise AlreadyAnswered(_already(title, *seen[url]))
    cand = next((c for c in candidates(rel) if c["node"] == nid and c["url"] == url), None)
    if cand is None:
        raise ValueError(f"{url or 'That pull request'} is not a merged pull request that covers {title}'s files.")
    me = people.me().strip()
    reason = f"{me or 'someone'} answered {url} for {title}: {CHOICES[pick]}"

    def ops_for(node_now) -> list[dict]:
        prior = [_record(c, u, w) for u, (c, w) in _answers(node_now).items()]
        new: list[dict] = []
        if pick in ("yes", "partly"):
            line = _link_line(pick, cand, url)
            text = f"{node_now.desc}\n\n{line}" if node_now.desc.strip() else line
            new.append({"op": "desc", "node": nid, "text": text, "reason": reason})
        if pick == "yes":
            new.append({"op": "status", "node": nid, "value": "done", "reason": reason})
        new.append({"op": "set", "node": nid, "field": FIELD,
                    "value": prior + [_record(pick, url, me)], "reason": reason})
        return new

    # built once before the apply so the batch is not empty when service.apply decides whether the
    # plan is shared (an empty batch is a local-notes-only batch), and built again inside the guard
    # from the freshly pulled task on every attempt
    ops = ops_for(node)

    def guard(p: model.Plan) -> None:
        nf = p.nodes.get(nid)
        if nf is None:
            raise ValueError(f"'{title}' is no longer in the plan.")
        now = _answers(nf)
        if url in now:
            raise AlreadyAnswered(_already(title, *now[url]))
        finished = _finished_word(p, nid)
        if finished:
            raise ValueError(f"'{title}' is already {finished}.")
        holder = str(nf.f("taken") or "").strip()
        if holder and not people.same(holder, me):
            raise ValueError(f"{title} is held by {holder} now, so only they can answer this.")
        ops[:] = ops_for(nf)

    svc.apply(rel, ops, actor=me or "cli", guard=guard)
    after = model.load_plan(svc.VAULT, rel)
    return {"node": nid, "title": title, "url": url, "answer": pick, "answered": me,
            "status": after.nodes[nid].status}
