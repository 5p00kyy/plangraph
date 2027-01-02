"""Plan -> Kanban: turn a dispatch wave (or chosen leaves) into Kanban cards.

- Card body = the generated worker brief (owns / callers / do-not-touch / acceptance / stop).
- Card assignee = the profile that carries the task's role (`roles.role_for` -> `roles.carrier_profile`); the
  builder keeps the `assignee` the caller passed, which is the builder fallback every caller already names (see
  `card_profile`). A lane card whose role is carried by the profile it is handed to at review is refused: it
  would be reviewed by the profile that built it (see `self_review_problem`).
- Card model = what the caller pinned, else the node's `model::` field, else the plan's `builder_model:` /
  `builder_provider:` frontmatter — the plan-level pin is the BUILDER's, so a task on another role ignores it
  (see `model_for`); a pin the card's profile can't run refuses the whole wave before a card is created.
  No pin anywhere = the worker runs its profile's own model — and the journal's
  `card.dispatched` records the model that will actually run, pin or profile default (see `run_model`), so a
  card's cost and quality are attributed to that model without reconstructing it from Kanban runs. A lane-flow
  card's event also records the reviewer's later run of that same card (`reviewer_model` / `reviewer_provider`).
- Card parents = cards of the leaf's upstream nodes, so Kanban's own gating mirrors the plan.
- Idempotency key per (plan, node), so re-running never duplicates a card.
- Each created card is written back into the plan as `card::` (and `worktree::`) the moment it exists —
  a run cut short between cards never leaves a running card the plan doesn't know about.
- A card's branch is named the way a person names one — `<type>/<task id>`, e.g. `fix/landing-lock` (see
  `branch_for`) — cut once and recorded on its `card.dispatched` event (`branch`), so a rework reuses it
  (`branch_of`) and a pull request keeps its branch name for good.
- Default is a dry run. `hold=True` creates cards as blocked, so no worker starts until a human unblocks.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import threading
import time
from pathlib import Path

from . import journal, shots, overlays, people, prland, registry, shared, taking
from . import service as svc
from .analysis import owner_held
from .model import load_plan
from .ops import OpError
from .roles import BUILDER, carrier_profile, role_for

# A dir: workspace more than this many commits behind repo HEAD refuses dispatch: the shared
# folder would build (and be verified) against code that no longer exists.
STALE_WORKSPACE_COMMITS = 5
WORKTREE_DIR = ".plangraph-worktrees"


# ------------------------------------------------------- brief confinement --
_REPO_LINE_RE = re.compile(r"(?m)^Repo: `([^`]+)` at `([^`]*)` on `([^`]*)`\.(.*)$")


def confine_brief(brief: str, repo: str, workspace: str) -> str:
    """Rewrite a brief so `repo:` is never an editing root: the workspace is the only place a card writes.

    the brief opened with the repo path and two builders resolved their file
    paths against it, editing the live checkout while their cwd was the workspace. When the plan builds in a
    `dir:` workspace other than the repo, the brief names the workspace first as the edit root and keeps the repo
    line only as read-only context. A plan that builds in the repo itself (or in a per-card worktree, whose brief
    already says so) is unchanged."""
    repo, ws = (repo or "").strip(), (workspace or "").strip()
    for pre in ("dir:", "worktree:"):
        repo = repo[len(pre):].strip() if repo.startswith(pre) else repo
        ws = ws[len(pre):].strip() if ws.startswith(pre) else ws
    if not (repo and ws) or not brief or ws.startswith("worktrees:"):
        return brief
    from .verify import same_checkout
    if same_checkout(ws, repo):
        return brief
    block = [f"Workspace: `{ws}`. Edit only here; run the checks and build from it.",
             f"The live checkout `{repo}` is read-only for this card: never write to it "
             f"(anything written there ships unreviewed)."]
    m = _REPO_LINE_RE.search(brief)
    if not m:
        return "\n".join(block) + "\n" + brief
    block[-1] += m.group(4) or ""      # keep the repo line's own tail (" Read its AGENTS.md first.")
    return brief[:m.start()] + "\n".join(block) + brief[m.end():]


def _hermes(*args: str, timeout: int = 60, input: str | None = None) -> subprocess.CompletedProcess:
    registry.require_hermes()
    return subprocess.run(["hermes", "kanban", *args], input=input, capture_output=True, text=True, timeout=timeout)


def _worktrees_base(workspace: str) -> str | None:
    """The base branch of `worktrees:<base>` (one worktree per card), else None.
    The singular `worktree:<path>` prefix is a fixed workspace path and must not match."""
    ws = (workspace or "").strip()
    return ws[len("worktrees:"):].strip() if ws.startswith("worktrees:") else None


def kanban_ws(ws: str) -> str:
    """The value `hermes kanban create --workspace` accepts: scratch, worktree, worktree:<path> or
    dir:<path>. A bare path (a per-card worktree) becomes dir:<path>; the real CLI rejects bare paths
    (found on the first live dispatch)."""
    ws = (ws or "").strip()
    if not ws or ws in ("scratch", "worktree") or ws.startswith(("dir:", "worktree:")):
        return ws
    return "dir:" + ws


# Untracked-but-ignored toolchain directories a card's accept lines expect to find (`.venv/bin/python -m pytest`).
# A fresh worktree has none of them, so each is symlinked from the repo root when the repo has it and git ignores it.
_SHARED_TOOLCHAIN = (".venv", os.path.join("web", "node_modules"))


def _link_toolchain(repo: str, wt: str) -> list[str]:
    """Symlink `<wt>/.venv` (and `<wt>/web/node_modules`) to the repo's own, only where the repo root has a real
    directory there AND git ignores it (so the link never shows up as an untracked change and can't be committed
    or landed). Returns the relative paths linked. Never raises: a missing link only means the card sets up its own."""
    linked: list[str] = []
    for rel in _SHARED_TOOLCHAIN:
        src, dst = os.path.join(repo, rel), os.path.join(wt, rel)
        try:
            if not os.path.isdir(src) or os.path.lexists(dst):
                continue
            ignored = subprocess.run(["git", "-C", repo, "check-ignore", "-q", "--", rel],
                                     capture_output=True, text=True, timeout=30).returncode == 0
            if not ignored:
                continue
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            os.symlink(os.path.abspath(src), dst, target_is_directory=True)
            linked.append(rel)
        except (OSError, subprocess.SubprocessError):
            continue
    return linked


SETUP_TIMEOUT = 600  # seconds a plan's `setup:` command may take in a fresh card worktree


def _run_setup(cmd: str, wt: str) -> None:
    """Run the plan's `setup:` frontmatter command (e.g. `pnpm install --frozen-lockfile`) inside a fresh card
    worktree, for toolchains `_link_toolchain` can't share (a pnpm `node_modules` is a tree of relative symlinks
    into one checkout's store, so linking it from another checkout breaks once that checkout moves). Raises
    RuntimeError with the tail of the output when it fails or times out, so no card is sent into a worktree whose
    accept lines can't run."""
    try:
        r = subprocess.run(cmd, shell=True, cwd=wt, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                           timeout=SETUP_TIMEOUT)
    except subprocess.TimeoutExpired:
        raise RuntimeError(f"setup command timed out after {SETUP_TIMEOUT}s: {cmd}")
    if r.returncode != 0:
        raise RuntimeError(f"setup command failed ({r.returncode}): {cmd}: " + (r.stderr or r.stdout).strip()[-300:])


def _in_use(rel: str, nid: str, path: str) -> list[int]:
    """The processes still working in a copy (`factory.procs_in`), journaling `factory.kept_copy` when there are any.

    A copy with one is never removed: it is kept and the send is retried on a later tick. `factory` imports this
    module, so both names are imported lazily, inside the call."""
    from .factory import journal_kept_copy, procs_in
    pids = procs_in(Path(path))
    if pids:
        journal_kept_copy(rel, nid, path, pids, "send")
    return pids


# ------------------------------------------------------------- branch names --
# A card's branch is named the way a person names one: `<type>/<task id>`, e.g. `fix/landing-lock`,
# `feat/role-registry`, `docs/roles`. The type is the task's own `type::` when it names one of
# BRANCH_TYPES, else guessed from the task (see `branch_type`); a name another task or plan already
# holds in the repo gets a `-2`, `-3`, ... suffix, so two plans may share a task id. The name is cut
# once and recorded on the `card.dispatched` journal event (`branch`), so a rework reuses it and a
# pull request keeps its branch name for good (`branch_of` reads it back).
BRANCH_TYPES = ("feat", "fix", "docs", "test", "chore", "refactor")

# A title that opens with one of these words is a fix, the way a person would read it ("Fix the lock",
# "Do not send twice"). The trailing word boundary keeps "Notes" / "Nothing" out.
_FIX_TITLE_RE = re.compile(r"^(?:fix|stop|never|no|do not)\b", re.I)
_BRANCH_SAFE_RE = re.compile(r"[^A-Za-z0-9._-]+")


def branch_type(node) -> str:
    """The kind of change a task is, for its branch name.

    The task's own `type::` when it names one of BRANCH_TYPES (feat, fix, docs, test, chore,
    refactor); otherwise a guess, in this order: every `code::` file under docs/ or ending in .md is
    `docs`; every one under tests/ is `test`; a title that opens with Fix, Stop, Never, No or
    "Do not" is `fix`; anything else is `feat`. A `type::` naming none of the six is ignored here and
    still guessed, so a typo never stops a dispatch. `plangraph check` does not flag a bad
    `type::`; the branch name is where a mistake shows."""
    t = str(node.f("type") or "").strip().lower()
    if t in BRANCH_TYPES:
        return t
    code = [str(c).strip() for c in node.fl("code") if str(c).strip()]
    if code and all(c.startswith("docs/") or c.endswith(".md") for c in code):
        return "docs"
    if code and all(c.startswith("tests/") for c in code):
        return "test"
    if _FIX_TITLE_RE.match(str(node.title or "").strip()):
        return "fix"
    return "feat"


def _branch_id(nid: str) -> str:
    """A node id made safe for a git ref (the same scrub the legacy worktree name used)."""
    return _BRANCH_SAFE_RE.sub("-", str(nid or "")).strip("-") or "node"


def _repo_branches(repo: str) -> set[str]:
    """Every local branch name in `repo` (refs/heads); empty when there is no repo or git cannot be read."""
    if not repo:
        return set()
    try:
        r = subprocess.run(["git", "-C", repo, "for-each-ref", "--format=%(refname:short)", "refs/heads"],
                           capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return set()
    if r.returncode != 0:
        return set()
    return {line.strip() for line in r.stdout.splitlines() if line.strip()}


def branch_for(node, repo: str = "", taken: set[str] | None = None) -> str:
    """The branch to cut for `node`'s card: `<type>/<task id>`, e.g. `fix/landing-lock` (see `branch_type`).

    `repo` is the checkout the branch lives in and `taken` any names already handed out in this run:
    a name another task or plan already holds gets `-2`, `-3`, ... appended, so two plans with a task
    of the same id in one repo still get a branch each. A rework of the same task reuses the name
    `branch_of` recorded, so it is not a caller of this function."""
    base = f"{branch_type(node)}/{_branch_id(node.id)}"
    used = set(taken or ()) | _repo_branches(repo)
    if base not in used:
        return base
    n = 2
    while f"{base}-{n}" in used:
        n += 1
    return f"{base}-{n}"


def branch_of(plan: str, task_id: str) -> str | None:
    """The branch recorded for a task's newest dispatch, or None when no dispatch of it recorded one
    (a card sent before branches were named this way).

    Reads the plan's journal: the newest `card.dispatched` for `task_id` that carries a `branch`.
    That skips a later review-card dispatch of the same task, which names no branch of its own, so a
    task's build branch is still found after it has been reviewed."""
    for e in reversed(journal.read_entries(plan, kinds=["card.dispatched"])):
        if e.get("node") == task_id and e.get("branch"):
            return str(e["branch"])
    return None


def _card_worktree(repo: str, base: str, rel: str, nid: str, setup: str = "", branch: str = "") -> dict:
    """Create (or recreate) this card's own git worktree off the CURRENT tip of `base` in `repo`,
    so a card can never build on a stale branch. Returns {path, branch, base_branch, base_sha}; raises RuntimeError with
    git's message when the worktree cannot be created, or with the setup command's output when the plan's `setup:`
    fails (the half-made worktree is removed so a retry starts clean).

    `branch` is the name to cut, which dispatch settles with `branch_for`/`branch_of`; a caller that
    names none (a direct call, e.g. from a test) keeps the legacy `plangraph/<plan-hash>/<node>` name.

    A copy a process is still working in is never removed, and the send is retried on a later tick: the leftover
    copy of an earlier round stays put and this raises (the caller reports it and the next tick tries again),
    and a half-made worktree whose `setup:` left a process behind is kept with its branch."""
    h = hashlib.sha1(rel.encode()).hexdigest()[:8]
    safe = re.sub(r"[^A-Za-z0-9._-]+", "-", nid).strip("-") or "node"
    branch = (branch or "").strip() or f"plangraph/{h}/{safe}"
    path = os.path.join(os.path.dirname(os.path.abspath(repo)), WORKTREE_DIR, h, safe)
    git = lambda *a: subprocess.run(["git", "-C", repo, *a], capture_output=True, text=True, timeout=120)  # noqa: E731
    if os.path.exists(path):  # leftover from an earlier round: a fresh tip wins, the old one is dropped
        busy = _in_use(rel, nid, path)
        if busy:
            n = len(busy)
            raise RuntimeError(f"the copy {path} is still in use ({n} process{'es' if n != 1 else ''} working in it); "
                               f"kept it and the send is retried on a later tick")
        git("worktree", "remove", "--force", path)
        shutil.rmtree(path, ignore_errors=True)
        git("worktree", "prune")
    if git("rev-parse", "--verify", "-q", branch).returncode == 0:  # branch kept from an unlanded round
        git("branch", "-D", branch)
    # the real branch point, resolved BEFORE the worktree is cut: verify diffs the card against it (s-basediff).
    # Not `head` from _repo_state, which is the repo's own HEAD and need not be <base>.
    start = base or "HEAD"
    base_sha = git("rev-parse", "--verify", "-q", start + "^{commit}").stdout.strip() or None
    r = git("worktree", "add", "-b", branch, path, start)
    if r.returncode != 0:
        raise RuntimeError((r.stderr or r.stdout).strip()[-300:])
    _link_toolchain(repo, path)
    if setup.strip():
        try:
            _run_setup(setup.strip(), path)
        except RuntimeError:
            if not _in_use(rel, nid, path):     # a process the setup left behind keeps the copy and its branch
                git("worktree", "remove", "--force", path)
                shutil.rmtree(path, ignore_errors=True)
                git("worktree", "prune")
                git("branch", "-D", branch)
            raise
    base_branch = base or git("symbolic-ref", "--short", "-q", "HEAD").stdout.strip() or None
    return {"path": path, "branch": branch, "base_branch": base_branch, "base_sha": base_sha}


def _stale_workspace(repo: str, ws: str, limit: int = STALE_WORKSPACE_COMMITS) -> str | None:
    """A plain reason when `ws` (a dir: workspace) is a git checkout more than `limit` commits
    behind repo HEAD, else None (including: not a git checkout, or unjudgeable)."""
    git = lambda *a: subprocess.run(["git", "-C", *a], capture_output=True, text=True, timeout=30)  # noqa: E731
    ws_head = git(ws, "rev-parse", "--verify", "-q", "HEAD").stdout.strip()
    repo_head = git(repo, "rev-parse", "--verify", "-q", "HEAD").stdout.strip()
    if not ws_head or not repo_head or ws_head == repo_head:
        return None  # not a git checkout, or the workspace IS the repo at the same tip
    mb = git(repo, "merge-base", repo_head, ws_head)
    if mb.returncode != 0:
        return None  # unrelated histories (a separate clone): cannot judge
    try:
        behind = int(git(repo, "rev-list", "--count", f"{mb.stdout.strip()}..{repo_head}").stdout.strip())
    except ValueError:
        return None
    if behind > limit:
        return (f"the workspace branch is {behind} commits behind repo HEAD (more than {limit}); "
                f"rebase or recreate the workspace at {ws} before dispatching")
    return None


# ------------------------------------------------------------------ lane flow --
# `flow: lane` plans: ONE card per task for its whole life (key `plangraph:<plan>:<node>`, no round suffix), no
# review card. Hard code clashes with in-flight work are not sent. Cards are never chained into per-builder lanes:
# how many run at once is Hermes's `kanban.max_in_progress_per_profile`. The card body names the reviewer
# profile the builder passes to `kanban_request_review`; `--max-retries` / `--max-runtime` come from frontmatter.
_RUNTIME_RE = re.compile(r"^\d+[smhd]?$")
_REQUEST_REVIEW_BULLET = re.compile(r"^- When the acceptance lines pass, complete the card[^\n]*Don't request review[^\n]*\n?", re.M)


def _is_lane(meta: dict) -> bool:
    return str((meta or {}).get("flow") or "").strip().lower() == "lane"


def lane_settings(meta: dict, max_runtime: str = "") -> tuple[dict, list[str]]:
    """({reviewer, reviewer_light, max_retries, max_runtime}, problems) for a lane-flow plan's frontmatter.
    `max_runtime` given by the caller wins over the frontmatter. Problems are plain sentences; an empty list means go.
    `reviewer_light:` (optional) names a lighter profile that reviews the plan's T0 (lowest-risk) work at hand-off;
    anything T1+ still goes to `reviewer:` (see `light_reviewer`)."""
    problems: list[str] = []
    reviewer = str((meta or {}).get("reviewer") or "").strip()
    if not reviewer:
        problems.append("flow: lane needs a reviewer: in the plan frontmatter (the profile that reviews each task)")
    light = str((meta or {}).get("reviewer_light") or "").strip()
    raw = str((meta or {}).get("max_retries") or "").strip()
    retries = None
    if raw:
        if raw.isdigit() and int(raw) >= 1:
            retries = int(raw)
        else:
            problems.append(f"max_retries: must be a whole number of 1 or more, not '{raw}'")
    runtime = (max_runtime or str((meta or {}).get("max_runtime") or "")).strip()
    if runtime and not _RUNTIME_RE.match(runtime):
        problems.append(f"max_runtime: must be seconds or a duration like 90s, 30m, 2h, not '{runtime}'")
    return {"reviewer": reviewer, "reviewer_light": light, "max_retries": retries, "max_runtime": runtime}, problems


def lane_body(brief: str, reviewer: str, examples: list[str] | None = None) -> str:
    """The card body for a lane-flow task: the worker brief plus the hand-off section naming the reviewer. A builder
    that is not told who reviews will not say (3 of 3 left it blank in a trial) and the dispatcher
    then lets the builder review its own work. The old "complete the card, don't request review" rule is dropped:
    in the lane the review IS the hand-off."""
    brief = _REQUEST_REVIEW_BULLET.sub("", brief or "")
    section = (
        "## Hand-off (REQUIRED)\n"
        "When every command under Done when passes, do NOT call kanban_complete. Call kanban_request_review "
        f"with reviewer=\"{reviewer}\" and your report as the summary. Always name `{reviewer}`: a review with no "
        "reviewer goes back to you, and you may not review your own work.\n"
        "The reviewer answers on this same card. If changes are requested, fix them here and request review again; "
        "do not open a new card.\n\n"
        "## Commit message (REQUIRED, it is published)\n"
        "End your hand-off summary with the commit message. It becomes the public commit and pull request, word "
        "for word, so write it for someone reading the repository a year from now:\n\n"
        "COMMIT: <imperative subject under 72 characters saying what the change does, not the task title>\n\n"
        "<two to four sentences: what was wrong or missing, what the change does, and why this way>\n\n"
        "TESTING: <which tests you added or changed and what they prove; \"Docs only.\" for a docs change>\n\n"
        "Write plainly, the way a careful maintainer would: short sentences, no marketing words, no dashes "
        "standing in for commas. No task or card ids, risk tiers, model names, review process or local paths. "
        "The hand-off is refused until the message passes. The reviewer also sends back a message that says "
        "something the diff does not do, or that reads like generated or marketing text."
    )
    if examples:
        section += ("\n\nRecent commits in this repository, for the voice to match:\n\n"
                    + "\n\n".join("```\n" + e + "\n```" for e in examples))
    marker = "\n## Stop and report if"
    if marker in brief:
        i = brief.index(marker)
        return brief[:i].rstrip("\n") + "\n\n" + section + "\n" + brief[i:]
    return brief.rstrip("\n") + "\n\n" + section + "\n"


def handoff_tier(rel: str, nid: str) -> str | None:
    """The node's RISK tier at hand-off, from its own risk score: the worst of its floors and its score band
    (policy's <25 T0, 25-54 T1, >=55 T2). None where the risk cannot be scored (no node, no repo): an unreadable
    tier is never T0, so its card goes to the main reviewer. This is the risk tier at dispatch, not the final
    policy tier - `policy.decide` may still move it (changed-test floors, the trust `ceiling:`, audit sampling);
    "T0" here means the light reviewer's job at hand-off, not that the landing policy will treat it as T0."""
    from . import policy, risk
    try:
        r = risk.score(rel, nid)
    except Exception:  # noqa: BLE001 - a risk that cannot be scored is not low risk
        return None
    if (f := risk.floor_tier(r)) in ("T2", "T3"):
        return f
    raw = r.get("score")
    if raw is None:
        return None
    try:
        s = float(raw)
    except (TypeError, ValueError):
        return None
    if s >= policy.RISK_T2_FROM:
        return "T2"
    if s >= policy.RISK_T0_BELOW:
        return "T1"
    return "T0"


def light_reviewer(lane_cfg: dict, tier: str | None) -> str:
    """The lane reviewer a hand-off at `tier` goes to: the plan's `reviewer_light` when the plan names one and the
    tier is T0 (the light profile's job), else the main `reviewer`. An unreadable tier is never T0."""
    light = str((lane_cfg or {}).get("reviewer_light") or "").strip()
    if light and tier == "T0":
        return light
    return str((lane_cfg or {}).get("reviewer") or "").strip()


def _lane_clash(by: dict, hard: dict[str, set[str]], nid: str, taken: set[str]) -> str | None:
    """A plain reason when `nid` shares code with a task that is in flight (an open card outside this batch, or a
    card already chosen in it), else None. Ordered work (needs::) never clashes: the analysis leaves those out."""
    for other in sorted(hard.get(nid, ())):
        o = by.get(other) or {}
        in_flight = other in taken or (o.get("card") and o.get("eff") not in ("done", "dropped")) \
            or o.get("eff") in ("active", "review")
        if in_flight:
            return f"shares code with '{o.get('title', other)}', which is in flight; send it after that one lands"
    return None


LOCAL_FOLDER_MESSAGE = ("This part of the plan names a folder on someone's computer, "
                        "so it can't be built from a shared plan.")


def _shared_plan(rel: str) -> bool:
    """True when `rel` is a shared plan; the two-person rules apply only on shared plans."""
    return shared.entry(rel) is not None


def _own_folder_repo(plan, nid: str) -> bool:
    """True when node `nid`, or a section above it, has its own `repo::` line naming a folder on this machine.
    The plan-level `repo:` frontmatter is this machine's own setting and does not count."""
    n = plan.nodes.get(nid)
    if n is None:
        return False
    if str(n.f("repo") or "").strip():
        return True
    return any(str(plan.nodes[a].f("repo") or "").strip()
               for a in plan.ancestors(nid) if a in plan.nodes)


_STARTED_TAILS = (
    ", so this started from the code already on this machine",
    "; this started from the code already on this machine",
)


def _shared_stale_why(why: str) -> str:
    """`prland.freshen`'s reason without its "so this started from the code already on this machine" tail:
    on a shared plan that reason is a refusal and nothing was started."""
    out = str(why or "").strip()
    for tail in _STARTED_TAILS:
        if out.endswith(tail):
            return out[:-len(tail)].rstrip()
    return out


def _note_stuck(err: BaseException, held: str) -> None:
    """Name the tasks that are still held in an error leaving a send (a note and in its message when it has one)."""
    note = f"No card was created for the task taken for this send, and it is still held: {held}"
    try:
        err.add_note(note)
    except Exception:  # noqa: BLE001 - an old exception without notes still gets the message below
        pass
    if err.args and isinstance(err.args[0], str):
        err.args = (f"{err.args[0]} [{note}]",) + tuple(err.args[1:])


def _hard_conflicts(v: dict) -> dict[str, set[str]]:
    """Hard file-overlap conflicts from a view, as node -> the nodes it clashes with."""
    hard: dict[str, set[str]] = {}
    for c in v.get("conflicts") or []:
        if c.get("kind") == "hard":
            hard.setdefault(c["a"], set()).add(c["b"])
            hard.setdefault(c["b"], set()).add(c["a"])
    return hard


def _dangling_check(by: dict, nid: str) -> dict | None:
    """The dangling-need check on `nid` or one of its ancestors, else None."""
    cur = nid
    while cur:
        for c in by.get(cur, {}).get("checks") or []:
            if c.get("code") == "dangling-need":
                return c
        cur = by.get(cur, {}).get("parent")
    return None


def _need_hold(by: dict, deps: dict, nid: str) -> str | None:
    """Why `nid`'s own `needs::` lines hold it: it needs itself or its own branch, or it (or a section above it)
    needs a task that does not exist. `deps` is the view's `leaf_deps`."""
    if nid in (deps.get(nid) or []):
        return "needs itself or its own branch; fix the needs:: line first"
    dangling = _dangling_check(by, nid)
    if dangling:
        tok = dangling["msg"].removeprefix("needs:: ").removesuffix(" matches no task")
        return f"needs {tok}, which matches no task; fix the needs:: line first"
    return None


def _card_skip(n: dict, plan, nid: str, *, is_shared: bool, auto: bool, lane: bool,
               by: dict, hard: dict[str, set[str]], taken: set[str], deps: dict) -> str | None:
    """The plain sentence saying why node `nid` is not sent, from its view entry `n`, or None when it is sent.
    `plan_cards` calls this on this machine's copy of the plan; `dispatch` calls it again on the freshly
    pulled plan for a send a person asked for, so both apply the very same rules. `taken` is lane flow's
    set of nodes already chosen for sending in this batch; `deps` is the view's `leaf_deps`."""
    holder = str(n.get("taken") or "").strip()
    if n["card"]:
        return f"already has card {n['card']}"
    if n["eff"] in ("done", "dropped"):
        return f"is {n['eff']}"
    if is_shared and holder and not n.get("mine"):
        return f"{holder} has this one"
    if n["eff"] in ("active", "review"):
        return f"already {n['eff']} outside Kanban"
    if is_shared and _own_folder_repo(plan, nid):
        return LOCAL_FOLDER_MESSAGE
    if n["kind"] in ("decision", "gate", "milestone"):
        return f"is a {n['kind']} (human-owned), not worker work"
    if owner_held(n["owner"]):
        return f"is owner:: {owner_held(n['owner'])}: the owner does this one, not a worker"
    if n.get("who_explicit") and n.get("who") in ("you", "agent", "researcher"):
        return f"is who:: {n['who']}: it is not a builder's task, so it is not sent to a worker"
    if is_shared and auto and not n.get("mine"):
        return "nobody has taken this yet"
    if is_shared and n.get("mine") and taking.commands_changed(plan, nid):
        return taking.COMMANDS_CHANGED_SENTENCE
    if not n["accept"]:
        return "has no accept:: lines; a worker couldn't know when it's done"
    if lane and (why := _lane_clash(by, hard, nid, taken)):
        return why
    # last: the older reasons above win over a broken needs:: line, which only holds a task nothing else does
    return _need_hold(by, deps, nid)


def plan_cards(path: str, wave: int | None = None, nodes: list[str] | None = None,
               auto: bool = False) -> dict:
    """`auto` is the factory sending by itself: on a shared plan it only proposes tasks this person has taken."""
    v = svc.view(path)
    by = {n["id"]: n for n in v["nodes"]}
    plan = load_plan(svc.VAULT, v["path"])
    if nodes:
        chosen = []
        for nid in nodes:
            if nid not in by:
                raise KeyError(nid)
            chosen += [l for l in plan.leaves(nid) if l not in chosen]
    else:
        w = v["waves"][(wave or 1) - 1] if v["waves"] and len(v["waves"]) >= (wave or 1) else None
        chosen = list(w["nodes"]) if w else []
    out = []
    lane = _is_lane(plan.meta)
    is_shared = _shared_plan(v["path"])
    hard = _hard_conflicts(v)
    taken: set[str] = set()  # lane flow: nodes already chosen for sending in this batch
    for nid in chosen:
        n = by[nid]
        skip = _card_skip(n, plan, nid, is_shared=is_shared, auto=auto, lane=lane,
                          by=by, hard=hard, taken=taken, deps=v.get("leaf_deps") or {})
        if lane and not skip:
            taken.add(nid)
        parents = [by[d]["card"] for d in v["leaf_deps"].get(nid, []) if by[d]["card"] and by[d]["eff"] not in ("done", "dropped")]
        out.append({"node": nid, "title": n["title"], "skip": skip, "parents": parents,
                    "upstream": v["leaf_deps"].get(nid, []),
                    "brief": svc.brief(v["path"], nid) if not skip else None})
    return {"plan": v["path"], "title": v["title"], "cards": out, "base": v["base"],
            "workspace": (v.get("meta") or {}).get("workspace", "").strip()}


def card_profile(role, assignee: str) -> str:
    """The profile a card for `role` is sent to: the role's carrier profile (Settings > Roles), except the
    builder, which keeps the `assignee` the caller passed.

    `assignee` is the builder fallback: every caller names the profile its plans build on (the plan's own
    `assignee:` frontmatter, the board's assignee), so builder work still goes where it always went. A card
    whose role the owner added goes to that row's carrier profile instead — the whole point of a role. A card
    with no role to read at all is builder work too.

    Raises ValueError (roles.carrier_profile) for a role whose carrier is not a Hermes profile: there is
    nowhere to send that card, and guessing a profile would send the work somewhere undefined.
    """
    if role is None:
        return assignee
    if assignee and getattr(role, "name", "") == BUILDER:
        return assignee
    return carrier_profile(role)


def self_review_problem(profile: str, role, reviewer: str, light: str = "") -> str | None:
    """A plain reason when a card on `profile` would be signed off by the profile that built it, else None.

    One reviewer for every role: the plan's `reviewer:` reviews every role's work and its optional
    `reviewer_light:` takes the T0 (lowest-risk) hand-offs — so a role carried by the profile this card is
    handed to would review its own work. `reviewer` is that profile (see `light_reviewer`); `light` is the
    plan's quick reviewer when it names one, and only picks the wording. The message names the role, so the
    owner can see which row of Settings > Roles to point at another profile.
    """
    name = getattr(role, "name", "") or BUILDER
    reviewer = str(reviewer or "").strip()
    if not reviewer or profile != reviewer:
        return None
    if light and reviewer == light:
        return (f"the light reviewer must not be the builder profile ('{reviewer}'): role '{name}' is carried "
                f"by '{reviewer}', so its T0 cards would be approved by the profile that built them")
    return (f"the reviewer must not be the builder profile ('{reviewer}'): role '{name}' is carried by "
            f"'{reviewer}', so its card would be reviewed by the profile that built it")


def model_for(plan, nid: str, assignee: str = "", model: str = "", provider: str = "",
              role=None) -> tuple[str, str]:
    """(model, provider) to pin on this node's card, `('', '')` when the worker should run the profile default.

    First match wins: what the caller passed to `dispatch`, the node's `model::` field (one-off routing),
    then the plan's `builder_model:` / `builder_provider:` frontmatter. A pin may be written `model` or
    `provider/model`; `builder_provider` is the provider a bare plan-level model belongs to.

    `role` is the role that builds this task (roles.role_for). The plan-level pin is the BUILDER's: a task on
    any other role ignores `builder_model:` / `builder_provider:` and runs its own profile's model unless the
    caller or the node's `model::` pins one. `role=None` reads the node's own role, so a caller that hands a
    builder keeps the behaviour it had.
    """
    if model:
        return model, provider
    meta = plan.meta if plan is not None else {}
    plan_provider = str(meta.get("builder_provider") or "").strip()
    prof = registry.load_profile(assignee) if assignee else None
    known = set(getattr(prof, "providers", set()) or set()) | ({plan_provider} if plan_provider else set())
    node = plan.nodes.get(nid) if plan is not None else None
    if role is None and node is not None:
        role = role_for(meta, node)[0]
    builder = role is None or getattr(role, "name", "") == BUILDER
    spec = (node.f("model") if node else "").strip()
    if not spec and builder:   # the plan-level pin is the builder's own; another role ignores it
        spec = str(meta.get("builder_model") or "").strip()
    got_provider, got_model = registry.split_spec(spec, known)
    if not got_model:   # a lone `builder_provider:` pins nothing: it only says where a model belongs
        return "", ""
    if not got_provider and not builder:   # the builder's plan-level provider is not another role's
        return got_model, ""
    return got_model, got_provider or plan_provider


def run_model(model: str, provider: str, assignee: str) -> tuple[str, str]:
    """The (model, provider) a card will actually run: the pin when a model is pinned, else the assignee
    profile's own model and provider — an unpinned card runs the profile default, and the journal must
    say which. A profile with no model
    of its own contributes nothing rather than a guess. Only the journal uses this: the card itself gets
    a `--model` override only where a real pin exists.

    A lane-flow card is resolved again with the reviewer profile as the assignee, to record `reviewer_model` /
    `reviewer_provider` on the same `card.dispatched` event: the reviewer runs the SAME card later. A pin does
    ride that reassignment — Hermes `kanban assign` never clears the card's per-task `model_override`, and the
    gateway applies the override to every run of the card regardless of assignee — so a pinned lane card records
    the pin for both the builder's and the reviewer's runs; an unpinned card records the reviewer profile's own
    model. (Confirmed against Hermes `kanban_db.assign_task` and the kanban session setup, Nov 2026.)"""
    if model:
        return model, provider
    prof = registry.load_profile(assignee)
    if prof is not None and prof.model:
        return prof.model, prof.provider
    return "", ""


def _baseline(brief: str) -> dict | None:
    """The test baseline recorded in a probed brief ("Baseline at hand-off: exit N; ..."), if any."""
    m = re.search(r"Baseline at hand-off: exit (-?\d+); ([^\n]*)", brief or "")
    if not m:
        return None
    from .verify import parse_counts
    summ = m.group(2).strip()[:300]
    passed, failed = parse_counts(summ.replace(" / ", "\n"))
    return {"exit": int(m.group(1)), "passed": passed, "failed": failed, "summary": summ}


def _baseline_tail(test: str, cwd: str) -> str:
    """The plan's test command, run ONCE for the whole dispatch (a full suite is minutes of wall time): the
    tail of the brief's test line in exactly the shape svc.brief's probe would render it, so every card's brief
    reads the same and `_baseline()` still parses it. cwd is this dispatch's first worktree (every card forks
    off the same tip) or the repo."""
    try:
        r = subprocess.run(test, shell=True, cwd=cwd, capture_output=True, text=True, timeout=120)
    except subprocess.TimeoutExpired:
        return " (the full suite is slow: don't run it; `plangraph verify` runs the tests near your change and the whole suite runs at landing)"
    return f". Baseline at hand-off: exit {r.returncode}; " + " / ".join(_summary_keys(r.stdout, r.stderr))


_ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")


def _summary_keys(stdout: str, stderr: str) -> list[str]:
    """The up-to-3 lines of a test run that carry its pass/fail counts, ANSI colour stripped. Runners like
    vitest print their summary on stdout but app logs on stderr; taking the last "test"-looking lines of
    stdout+stderr picked log lines naming test files and the baseline parsed as None pass / None fail, so
    any later failure read as "worse than before". Count-bearing lines win; the old heuristic is the
    fallback."""
    from .verify import parse_counts
    lines = [_ANSI_RE.sub("", x).strip() for x in ((stdout or "") + "\n" + (stderr or "")).splitlines()]
    lines = [x for x in lines if x]
    counted = [x for x in lines if parse_counts(x) != (None, None)]
    if counted:
        return counted[-3:]
    return [x for x in lines if re.search(r"\b(tests?|pass(ed)?|fail(ed|ures?)?)\b", x, re.I)][-3:] or lines[-3:]


def _repo_state(path: str) -> tuple[str | None, str | None]:
    """(head sha, graph rev) of the plan's repo, read-only; None where unknown."""
    try:
        from .model import load_plan
        repo = svc._repo(load_plan(svc.VAULT, svc._safe_rel(path)))
        if not repo:
            return None, None
        gr = overlays.graph_rev(repo) or {}
        return overlays._git(repo, "rev-parse", "HEAD"), gr.get("rev")
    except Exception:  # noqa: BLE001  journaling context must never block dispatch
        return None, None


# ------------------------------------------------------- code map freshness --
# The web button was the only thing that ever ran overlays.refresh_graph, so every plan with a
# local repo and no (or stale) code map ran clash and risk blind. Now dispatch keeps the map
# fresh: a card sent for such a plan starts the refresh in a background thread — the dispatch
# itself never blocks on it or fails because of it — and the journal carries the outcome:
# graph.refreshed (seconds, node count) or graph.refresh_failed (the error).
#
# The switch: production dispatches run the kickoff (None = auto: ON). Under the test harness
# — pytest sets PYTEST_CURRENT_TEST — auto means OFF, so an ordinary dispatch test can never
# start a thread that reaches the REAL overlays.refresh_graph (engine rule: the Graphify cache
# is written only by refresh_graph, and tests never run Graphify, live or not). A test that
# wants the background thread monkeypatches refresh_graph itself AND pins MAP_REFRESH_ENABLED
# = True (tests/test_map_fresh.py); a pinned True/False always wins over the auto.
MAP_REFRESH_ENABLED: bool | None = None  # None = auto: on in production, off under pytest


def _map_refresh_enabled() -> bool:
    if MAP_REFRESH_ENABLED is not None:
        return MAP_REFRESH_ENABLED
    return not os.environ.get("PYTEST_CURRENT_TEST")


_MAP_REFRESH_THREADS: dict[str, threading.Thread] = {}


def _map_refresh_due(repo: str, ref: str | None) -> bool:
    """A cached map that is gone (no map at all) or whose recorded rev no longer matches the
    judged tip (the plan's base branch for a worktrees: plan, else the checkout's HEAD).
    Any error reads as 'not due' — a refresh must never get in the way of a dispatch."""
    try:
        gr = overlays.graph_rev(repo, ref)
    except Exception:  # noqa: BLE001
        return False
    return gr is None or gr.get("stale") is True


_MAP_FAILED_LOGGED: set[tuple[str, str]] = set()   # (repo, error) already journaled in this process


def _journal_refresh_failed(plan_rel: str, repo: str, error: str) -> None:
    """One graph.refresh_failed per repo and error per process: the factory asks every 20 s, and a failure such as
    a missing graphify fails the same way each time, so repeating it only fills the plan's journal."""
    key = (os.path.realpath(repo), error)
    if key in _MAP_FAILED_LOGGED:
        return
    _MAP_FAILED_LOGGED.add(key)
    journal.emit("graph.refresh_failed", plan_rel, actor="dispatch", repo=repo, error=error)


def journal_map_refresh(plan_rel: str, repo: str, res, ref: str | None = None, host: str = "",
                        once: bool = True) -> None:
    """Journal the outcome of ONE map refresh, whoever ran it: graph.refreshed with seconds and node count, or
    graph.refresh_failed with the error. The background worker and the refresh right after a landing both end
    here, so every real refresh leaves exactly one entry. `once` keeps a failure that repeats on the factory's
    20-second asks to one entry per repo and error per process; a landing passes False (a landing is rare and its
    refresh should always say what happened) and still marks the failure as logged, so the background kickoff
    that may follow in the same tick does not repeat it. Never raises."""
    if not isinstance(res, dict) or not res.get("ok"):
        err = str((res or {}).get("error") or "refresh failed") if isinstance(res, dict) else "refresh failed"
        if once:
            _journal_refresh_failed(plan_rel, repo, err)
        else:
            _MAP_FAILED_LOGGED.add((os.path.realpath(repo), err))
            journal.emit("graph.refresh_failed", plan_rel, actor="dispatch", repo=repo, error=err)
        return
    _MAP_FAILED_LOGGED.difference_update({k for k in _MAP_FAILED_LOGGED if k[0] == os.path.realpath(repo)})
    try:
        g = overlays.code_graph(repo, host, ref)
        nodes = g.node_count if g else 0
    except Exception:  # noqa: BLE001
        nodes = 0
    journal.emit("graph.refreshed", plan_rel, actor="dispatch", repo=repo,
                 seconds=res.get("seconds"), nodes=nodes,
                 **({"base_ref": ref} if ref else {}))


def _map_refresh_worker(plan_rel: str, repo: str, ref: str | None) -> None:
    """The background refresh itself. Never raises: the outcome is a journal entry (`journal_map_refresh`):
    graph.refreshed with seconds and node count, or graph.refresh_failed with the error (a failure, including
    graphify not being installed, which plangraph needs)."""
    try:
        res = overlays.refresh_graph(repo, ref=ref, timeout=600)
    except Exception as e:  # noqa: BLE001
        res = {"ok": False, "error": f"{type(e).__name__}: {e}"}
    journal_map_refresh(plan_rel, repo, res, ref)


def kickoff_map_refresh(plan_rel: str, repo: str, plan) -> bool:
    """Start the plan's repo map refresh in a background thread when it is due (stale or no
    map) and return whether a thread was started. False — and nothing runs — when the refresh
    switch is off (auto off under the test harness, so ordinary tests can't reach the real
    refresh_graph), when there is no local repo (a remote URL never gets a local refresh),
    the map is fresh, or a refresh for the same repo is already in flight. This function
    never blocks: the refresh and its journal entry happen on the thread."""
    if not _map_refresh_enabled():
        return False
    repo = os.path.expanduser((repo or "").strip())
    if not repo or not os.path.isdir(repo):
        return False
    ref = overlays.plan_base_ref(getattr(plan, "meta", None))
    if not _map_refresh_due(repo, ref):
        return False
    key = os.path.realpath(repo)
    old = _MAP_REFRESH_THREADS.get(key)
    if old is not None and old.is_alive():
        return False
    t = threading.Thread(target=_map_refresh_worker, args=(plan_rel, repo, ref),
                         name=f"map-refresh-{Path(key).name}", daemon=True)
    _MAP_REFRESH_THREADS[key] = t
    t.start()
    return True


def join_map_refresh(timeout: float = 60.0) -> None:
    """Wait for any in-flight background map refresh — for tests and shutdown. A dispatch
    never does this itself: that is the point of the thread."""
    for t in list(_MAP_REFRESH_THREADS.values()):
        t.join(timeout)


def integration_hold(plan_rel: str, selection: list[str] | None = None) -> dict | None:
    """The red wave integration that holds this dispatch, or None.

    A wave whose integration run is red — a regression the re-run accepts caught, or a merge
    conflict — holds every dispatch that sends work BEYOND it: no new work goes out on top of
    a combined tree a check says is broken. The hold is keyed on the red record's NODE SET, not
    on a wave number: wave numbers restart once a wave lands, so the next open wave is wave 1
    again, and only the node set says which wave a selection belongs to. A dispatch whose
    selected cards are all in a red record's node set is that wave's own rework and is allowed
    (that is the only way to fix a red wave — the red record stands, and holds, until a re-run
    of the same selection is clean, which overwrites the record).

    `selection` is the cards the dispatch would send (its non-skipped cards): an empty one
    holds nothing. `None` is a status query — any red record, no rework exemption. Returns
    the newest red record that holds (the red wave's nodes, its number — None when the run
    was not numbered — its wave id, its outcome, its culprits and its conflicted files) or None."""
    for rec in reversed(read_conflict_log(plan_rel)):
        integ = rec.get("integration")
        if not integ or integ.get("clean"):
            continue
        red = set(integ.get("nodes") or [])
        if selection is not None:
            sel = set(selection)
            if not sel or sel <= red:
                continue  # nothing to hold, or the red wave's own rework: it goes through
        return {"nodes": sorted(red), "wave": integ.get("wave_no"), "wave_id": rec.get("wave"),
                "outcome": rec.get("outcome") or "regression",
                "culprits": list(integ.get("culprits") or []),
                "files": list(rec.get("conflict_files") or [])}
    return None


def _integration_hold_error(plan_rel: str, held: dict) -> str:
    nodes = ", ".join(held["nodes"]) or "an unknown round"
    culprits = ", ".join(held["culprits"]) or "unattributed"
    re = (f"python -m plangraph.integrate '{plan_rel}' "
          + (f"--wave {held['wave']}" if isinstance(held.get("wave"), int)
             else " ".join(f"--node {n}" for n in held["nodes"])))
    return (f"wave {nodes} is red ({held['outcome']}; culprit: {culprits}): no work beyond it is "
            f"sent until it is reworked and re-integrated clean (fix the culprit, then re-run {re}); "
            f"force=True overrides the hold")


def dispatch(path: str, board: str, assignee: str, wave: int | None = None, nodes: list[str] | None = None,
             dry_run: bool = True, hold: bool = True, workspace: str = "", model: str = "",
             provider: str = "", max_runtime: str = "", skills: list[str] | None = None,
             auto: bool = False, force: bool = False) -> dict:
    """`auto` is the factory/runner sending; a plan with `autonomy: auto` counts too. In auto mode a leaf a builder
    cannot finish (size over max_size, more than max_files owned files, no machine-checkable accept line) is
    refused like a bad accept line: {node, error} in errors, no card. `force` (the lead agent, by hand) sends anyway."""
    proposal = plan_cards(path, wave, nodes, auto=auto)
    # A red wave integration holds every dispatch that sends work beyond it: no new work on
    # top of a combined tree a check says is broken. The hold is keyed on the red record's node
    # set (wave numbers restart once a wave lands, so the next open wave is wave 1 again): a
    # dispatch whose cards are all in a red set is the red wave's own rework and goes through,
    # and a clean re-run of that selection overwrites the record and lifts the hold.
    # `force` (the lead agent, by hand) bypasses the hold entirely.
    if not force:
        held = integration_hold(proposal["plan"], [c["node"] for c in proposal["cards"] if not c["skip"]])
        if held:
            return {"dry_run": dry_run, "board": board, "held": hold, "cards": [], "created": [],
                    "skipped": [], "plan_written": False, "refused": True, "integration_hold": held,
                    "errors": [{"node": "(integration-hold)",
                                "error": _integration_hold_error(proposal["plan"], held)}]}
    # Preflight: refuse before anything is created (CLI, MCP and web all come through here). It checks
    # the skills the cards will actually carry: caller-passed, node `skills::` and plan `skills:` merged.
    from .analysis import send_problems
    from .checks import validate_accept
    from .model import load_plan
    plan = load_plan(svc.VAULT, proposal["plan"])
    refuse_big = auto or str(plan.meta.get("autonomy") or "").strip().lower() == "auto"
    for c in proposal["cards"]:
        c["skills"] = svc.skills_for(plan, c["node"], skills)
        c["role"], c["role_warning"], c["profile"] = None, None, ""
        node = plan.nodes.get(c["node"])
        if node is not None:
            c["role"], c["role_warning"] = role_for(plan.meta, node)
        try:
            # Each card goes to the profile that carries its role; the builder keeps the caller's assignee.
            c["profile"] = card_profile(c["role"], assignee)
        except ValueError as e:   # a carrier that is not a Hermes profile: nowhere to send this card
            c["model"], c["provider"] = "", ""
            c["accept_problems"] = [{"msg": str(e)}]
            continue
        c["model"], c["provider"] = model_for(plan, c["node"], assignee, model, provider, role=c["role"])
        if not c["skip"]:
            # A bad accept:: line must not reach a builder: refuse the node with the plain validator
            # msg (no card for it) while the rest of the batch still dispatches.
            c["accept_problems"] = validate_accept(plan.nodes[c["node"]].fl("accept"))
            if refuse_big and not force:
                refused = send_problems(plan, c["node"])
                c["refused"] = bool(refused)
                c["accept_problems"] += [{"msg": m} for m in refused]
    # The caller's `assignee` is the builder fallback: its own profile, board and the skills of the cards it
    # takes are checked first, then each other profile a card goes to (its skills are that profile's own).
    want = list(dict.fromkeys(s for c in proposal["cards"]
                              if not c["skip"] and c["profile"] == assignee for s in c["skills"]))
    problems = registry.check(assignee, board, "", "", want)
    if provider and not model:   # a lone caller provider is still a pin worth validating (it applies to nothing)
        problems += registry.check(assignee, "", "", provider)
    for prof in dict.fromkeys(c["profile"] for c in proposal["cards"]
                              if not c["skip"] and c["profile"] and c["profile"] != assignee):
        own = list(dict.fromkeys(s for c in proposal["cards"]
                                 if not c["skip"] and c["profile"] == prof for s in c["skills"]))
        problems += registry.check(prof, "", "", "", own)
    # Each card carries its own pin (caller, then node `model::`, then the plan's builder_model for builder
    # tasks), so check every distinct pin against the profile that will run it: a plan naming a model its
    # builder profile can't run must refuse before creating. Only when the profile itself is known: an unknown
    # profile is already reported once, not per card.
    pins: dict[tuple[str, str, str], list[str]] = {}
    for c in proposal["cards"]:
        if not c["skip"] and (c["model"] or c["provider"]):
            pins.setdefault((c["profile"], c["model"], c["provider"]), []).append(c["node"])
    for (prof, m, p), nids in pins.items():
        if prof and registry.load_profile(prof) is not None:
            problems += [f"{msg} (pinned on {', '.join(nids)})" for msg in registry.check(prof, "", m, p)]
    lane = _is_lane(plan.meta)
    lane_cfg, lane_problems = lane_settings(plan.meta, max_runtime) if lane else ({}, [])
    if lane and lane_cfg["reviewer"] and registry.load_profile(lane_cfg["reviewer"]) is None:
        lane_problems.append(f"unknown reviewer profile '{lane_cfg['reviewer']}' "
                             f"(profiles: {', '.join(registry.profile_names()) or 'none'})")
    if lane and lane_cfg["reviewer_light"] and registry.load_profile(lane_cfg["reviewer_light"]) is None:
        lane_problems.append(f"unknown light reviewer profile '{lane_cfg['reviewer_light']}' "
                             f"(profiles: {', '.join(registry.profile_names()) or 'none'})")
    if lane:
        # The plan's reviewer reviews every role's work (and its quick reviewer takes the T0
        # hand-offs), so a card whose role is carried by the profile it is handed to would be signed off by
        # the profile that built it. Refused per card (the wave's other cards still go out), the message names
        # the role, and the reviewer is settled here so the hand-off and the guard can never disagree.
        for c in proposal["cards"]:
            if c["skip"] or not c["profile"]:
                continue
            c["reviewer"] = light_reviewer(lane_cfg, handoff_tier(proposal["plan"], c["node"]))
            why = self_review_problem(c["profile"], c["role"], c["reviewer"], lane_cfg["reviewer_light"])
            if why:
                c["role_refused"] = why
                c["accept_problems"] = list(c.get("accept_problems") or []) + [{"msg": why}]
    problems = problems + lane_problems
    if problems and not registry.hermes_available():
        raise registry.HermesMissing()  # no boards or profiles because Hermes isn't here: say so, not "unknown board"
    if problems:
        return {"dry_run": dry_run, "board": board, "held": hold, "cards": [], "created": [], "skipped": [],
                "plan_written": False, "refused": True,
                "errors": [{"node": "(preflight)", "error": m} for m in problems]}
    # where workers run: explicit argument, else the plan's `workspace:` frontmatter (e.g. dir:/path/to/repo)
    workspace = workspace or proposal.get("workspace", "")
    repo = svc._repo(plan)
    ws_dir = os.path.expanduser(workspace[4:].strip()) if workspace.startswith("dir:") else ""
    if repo and ws_dir:
        stale = _stale_workspace(repo, ws_dir)
        if stale:
            return {"dry_run": dry_run, "board": board, "held": hold, "cards": [], "created": [], "skipped": [],
                    "plan_written": False, "refused": True,
                    "errors": [{"node": "(preflight)", "error": stale}]}
    if _worktrees_base(workspace) is not None and not repo:
        return {"dry_run": dry_run, "board": board, "held": hold, "cards": [], "created": [], "skipped": [],
                "plan_written": False, "refused": True,
                "errors": [{"node": "(preflight)", "error": "workspace: worktrees:<base> needs repo: in the plan frontmatter"}]}
    repo = repo or ""
    if dry_run:
        return {"dry_run": True,
                **({"flow": "lane", **lane_cfg} if lane else {}),
                "errors": [{"node": c["node"], "error": p["msg"]}
                           for c in proposal["cards"] for p in c.get("accept_problems", [])],
                **proposal}
    base = _worktrees_base(workspace)
    examples: list[str] | None = None  # the repo's own recent commits, read once per dispatch (writing.examples)
    wt_of: dict[str, dict] = {}  # node -> {path, branch}: one git worktree per card, off the current tip
    used_branches: set[str] = set()  # branches handed out in this batch, so two cards never share a name
    created = []
    # nodes refused on a bad accept:: line: in errors, no card, batch continues without them
    errors = [{"node": c["node"], "error": p["msg"]}
              for c in proposal["cards"] for p in c.get("accept_problems", [])]
    batch: dict[str, str] = {}  # node -> card created in this run
    test_cmd = str(plan.meta.get("test") or "").strip()
    baseline_tail: str | None = None  # the plan's test command, run ONCE for this whole dispatch
    written = False  # card::/worktree:: have been written back for at least one created card
    is_shared = _shared_plan(proposal["plan"])
    todo = [c for c in proposal["cards"] if not c["skip"] and not c.get("accept_problems")]
    stale_base = ""
    if base and todo:
        # Bring `base` up to date with GitHub once for the whole batch, before the first card worktree is
        # cut and before a shared task is taken: a task must not start from whatever this machine last
        # fetched. On a plan that isn't shared, when that fails the batch still goes out from the local
        # tip and the caller is told why in plain words (`stale_base`); a shared plan refuses instead:
        # nothing goes out on a shared plan from old code.
        fresh, why = prland.freshen(repo, base)
        if not fresh:
            if is_shared:
                # `prland.freshen`'s sentence ends "so this started from the code already on this
                # machine", which is false for a refusal: nothing started. Say what went wrong only.
                plain = _shared_stale_why(why)
                return {"dry_run": dry_run, "board": board, "held": hold, "cards": [], "created": [],
                        "skipped": [], "plan_written": False, "refused": True, "stale_base": plain,
                        "errors": [{"node": "(preflight)",
                                    "error": f"A shared plan can't send work from old code: {plain}."}]}
            stale_base = why
    taken_here: set[str] = set()  # tasks taken only for this send; handed back if no card is created

    def hand_back_unused() -> list[tuple[str, str]]:
        """Hand back tasks taken only for this send that got no card; returns the ones that couldn't be."""
        stuck: list[tuple[str, str]] = []
        for nid in sorted(taken_here - set(batch)):
            try:
                taking.hand_back(proposal["plan"], nid)
            except Exception as e:  # noqa: BLE001 - the send already failed; report the stuck hold plainly
                stuck.append((nid, str(e)))
                errors.append({"node": nid, "error": "no card was created for this task, which was taken for "
                                                      f"this send, and it couldn't be handed back: {e}"})
        return stuck

    try:
        if is_shared and not auto:
            # A send a person asked for takes each task first and sends it only if that worked: the "still
            # free" check and the hold limit run on the freshly pulled plan inside `taking.take`, and a task
            # another person took meanwhile (or one over the hold limit) is skipped with its plain sentence.
            me = people.me()
            for c in todo:
                # Pull under the plan lock so "did this person already hold it" is read from the newest
                # plan, not this machine's last copy: a hold taken elsewhere before this send is theirs
                # already and must not be handed back if the send fails. `take`'s own pull re-checks.
                with shared.locked(proposal["plan"]):
                    try:
                        shared.pull(proposal["plan"])
                    except shared.Offline:
                        raise OpError(svc.OFFLINE_MESSAGE) from None
                    fresh = load_plan(svc.VAULT, proposal["plan"])
                    h = taking.holder(fresh.nodes.get(c["node"]))
                    was_mine = bool(h) and people.same(h, me)
                    try:
                        taking.take(proposal["plan"], c["node"])
                    except (taking.NotFree, ValueError) as e:
                        c["skip"] = str(e)
                        continue
                    if not was_mine:
                        taken_here.add(c["node"])
            todo = [c for c in todo if not c["skip"]]
            if todo:
                # The take pulled a newer plan than the one the skip rules were first read from: apply
                # the same rules (and the accept-line checks) to the freshly pulled plan before any
                # worktree or card. A repo:: line, an owner, a who:: or a card that arrived on the pull
                # is skipped with the same sentence, and a hold taken only for this send goes back.
                fv = svc.view(proposal["plan"])
                fby = {n["id"]: n for n in fv["nodes"]}
                fplan = load_plan(svc.VAULT, proposal["plan"])
                fhard = _hard_conflicts(fv)
                ftaken: set[str] = set()
                for c in todo:
                    nid = c["node"]
                    n = fby.get(nid)
                    if n is None:
                        c["skip"] = f"'{nid}' is no longer in the plan"
                        continue
                    why = _card_skip(n, fplan, nid, is_shared=True, auto=False, lane=lane,
                                     by=fby, hard=fhard, taken=ftaken, deps=fv.get("leaf_deps") or {})
                    if why:
                        c["skip"] = why
                        continue
                    if lane:
                        ftaken.add(nid)
                    probs = validate_accept(fplan.nodes[nid].fl("accept"))
                    if refuse_big and not force:
                        refused = send_problems(fplan, nid)
                        c["refused"] = bool(refused)
                        probs += [{"msg": m} for m in refused]
                    if probs:
                        c["accept_problems"] = probs
                        errors += [{"node": nid, "error": p["msg"]} for p in probs]
                todo = [c for c in todo if not c["skip"] and not c.get("accept_problems")]
        deps = {c["node"]: set(c["upstream"]) for c in todo}
        ordered: list[dict] = []
        pending = list(todo)
        while pending:  # topological: upstream cards first so children can name them as parents
            nxt = [c for c in pending if not (deps[c["node"]] & {x["node"] for x in pending})]
            if not nxt:
                nxt = pending[:1]
            ordered += nxt
            pending = [c for c in pending if c not in nxt]
        if ordered:
            # Calibration log (conflict section below): the wave's record carries the file overlaps the
            # analysis flagged at dispatch; the post-merge acceptance later attaches the observed
            # outcome to the SAME record. Written even when the predictor flags nothing: a log that
            # only kept flagged waves would bias the calibration exactly on the missed predictions,
            # the cases that would tell us whether overlap predicts conflict at all.
            log_wave(proposal["plan"], wave, nodes,
                     predicted_clashes(svc.view(proposal["plan"], overlays=False), {c["node"] for c in ordered}),
                     sent=[c["node"] for c in ordered])
        for c in ordered:
            c_ws = workspace
            if base is not None:  # worktrees:<base>: this card gets its own worktree off the current tip
                # The branch is named the way a person names one (`branch_for`); a rework reuses the name
                # the task already had (`branch_of`), so a pull request keeps its branch name for good.
                node = plan.nodes.get(c["node"])
                br = branch_of(proposal["plan"], c["node"]) or (
                    branch_for(node, repo, used_branches) if node is not None else "")
                if br:
                    used_branches.add(br)
                try:
                    w = _card_worktree(repo, base, proposal["plan"], c["node"], str(plan.meta.get("setup") or ""), br)
                except (RuntimeError, OSError) as e:
                    errors.append({"node": c["node"], "error": f"could not create card worktree: {e}"})
                    continue
                wt_of[c["node"]] = w
                c_ws = w["path"]
            if base is not None:
                c["brief"] = svc.brief(proposal["plan"], c["node"], probe=False, ws=c_ws)  # the worktree is the editing root
            else:
                c["brief"] = confine_brief(svc.brief(proposal["plan"], c["node"], probe=False), repo, workspace)
            # The full test suite takes minutes, so it is measured once per dispatch (first worktree — every card
            # forks off the same tip — else the repo), and every brief is stamped with the line the probe would
            # have rendered: same reading, and _baseline() below still parses it.
            probe_cwd = c_ws if base is not None else repo
            if test_cmd and probe_cwd:
                if baseline_tail is None:
                    baseline_tail = _baseline_tail(test_cmd, probe_cwd)
                c["brief"] = c["brief"].replace("(baseline is measured when the card is created)", baseline_tail, 1)
            if lane:
                # T0 work at hand-off goes to the light reviewer, everything else to the main one; settled with the
                # guard in the preflight (see `light_reviewer`), so the body names the profile the guard checked.
                if examples is None:
                    examples = svc.style_examples(repo, svc._plan_base(plan) or "HEAD") if repo else []
                c["brief"] = lane_body(c["brief"], c["reviewer"], examples)
            c["parents"] = sorted(set(c["parents"]) | {batch[u] for u in c["upstream"] if u in batch})
            args = ["--board", board, "create", f"{c['title']}", "--body-file", "-", "--assignee", c["profile"],
                    "--idempotency-key", f"plangraph:{proposal['plan']}:{c['node']}", "--created-by", "plangraph", "--json"]
            for p in c["parents"]:
                args += ["--parent", p]
            if hold:
                args += ["--initial-status", "blocked"]
            if c_ws:
                args += ["--workspace", kanban_ws(c_ws)]
            if c["model"]:
                args += ["--model", c["model"]] + (["--provider", c["provider"]] if c["provider"] else [])
            if lane:
                if lane_cfg["max_runtime"]:
                    args += ["--max-runtime", lane_cfg["max_runtime"]]
                if lane_cfg["max_retries"]:
                    args += ["--max-retries", str(lane_cfg["max_retries"])]
            elif max_runtime:
                args += ["--max-runtime", max_runtime]
            for sk in c["skills"]:
                args += ["--skill", sk]
            try:
                r = _hermes(*args, input=c["brief"])
            except subprocess.TimeoutExpired:
                errors.append({"node": c["node"], "error": "hermes kanban create timed out"})
                continue
            if r.returncode != 0:
                errors.append({"node": c["node"], "error": (r.stderr or r.stdout).strip()[-400:]})
                continue
            try:
                data = json.loads(r.stdout)
                tid = data.get("id") or data.get("task", {}).get("id") or data.get("task_id")
            except json.JSONDecodeError:
                import re
                m = re.search(r"\bt_[0-9a-f]{6,}\b", r.stdout)
                tid = m.group(0) if m else None
            if not tid:
                errors.append({"node": c["node"], "error": f"no task id in output: {r.stdout[:200]}"})
                continue
            batch[c["node"]] = tid
            created.append({"node": c["node"], "card": tid, "parents": c["parents"], "profile": c["profile"],
                            "model": c["model"], "provider": c["provider"]})
            # The plan learns of the card the moment it exists (card::, and worktree:: for a card worktree):
            # a run cut short between cards (shell timeout, crash) must never leave a running card the plan
            # doesn't know about, and the factory must find a usable workspace for a card that was cut short.
            wb = [{"op": "set", "node": c["node"], "field": "card", "value": tid}]
            if c["node"] in wt_of:
                wb.append({"op": "set", "node": c["node"], "field": "worktree", "value": wt_of[c["node"]]["path"]})
            try:
                svc.apply(proposal["plan"], wb, actor="dispatch")  # re-reads; lands even if the plan moved meanwhile
                written = True
            except Exception as e:  # noqa: BLE001  the card exists on the board; record the failed write-back, keep dispatching
                errors.append({"node": c["node"], "error": f"card {tid} created but its write-back to the plan failed: {e}"})
            head, grev = _repo_state(proposal["plan"])
            # the model that will run: pin or the card's own profile default (the profile this card was sent to)
            run_m, run_p = run_model(c["model"], c["provider"], c["profile"])
            rev_m, rev_p = ("", "")
            if lane:
                # Lane flow: the reviewer runs this same card later, so its run's model is settled at dispatch too
                # (a card pin rides the reassignment — else the reviewer profile's own model; see `run_model`).
                # `c["reviewer"]` is the one this hand-off goes to: the light profile for T0 work, else the main reviewer.
                rev_m, rev_p = run_model(c["model"], c["provider"], c["reviewer"])
            journal.card_dispatched(proposal["plan"], c["node"], tid, pack_hash=hashlib.sha256(c["brief"].encode()).hexdigest()[:16],
                                    graph_rev=grev, head=head, profile=c["profile"], model=run_m, provider=run_p,
                                    baseline=_baseline(c["brief"]), board=board, held=hold, parents=c["parents"],
                                    skills=c["skills"],
                                    **({"role_warning": c["role_warning"]} if c.get("role_warning") else {}),
                                    **({"flow": "lane", "reviewer": c["reviewer"], "reviewer_model": rev_m,
                                        "reviewer_provider": rev_p} if lane else {}),
                                    **({"workspace": c_ws, "base_branch": wt_of[c["node"]]["base_branch"],
                                        "base_sha": wt_of[c["node"]]["base_sha"],
                                        "branch": wt_of[c["node"]]["branch"]} if base is not None else {}))
    except BaseException as e:
        # Whatever went wrong (a failed take, a raising card create, a brief or journal error), the tasks
        # taken only for this send and left with no card go back to being free before the error leaves.
        stuck = hand_back_unused()
        if stuck:
            _note_stuck(e, ", ".join(f"'{nid}' ({why})" for nid, why in stuck))
        raise
    # A task taken just for this send whose card never got created goes back to being free: the send
    # failed, so the hold must not stay behind.
    hand_back_unused()
    # The cards went out: a plan with a local repo: whose map is stale (or missing) gets a
    # background refresh — never blocks or fails this dispatch; the journal carries the outcome.
    if created and repo:
        kickoff_map_refresh(proposal["plan"], repo, plan)
    # A wave the reviewer guard emptied (every card it had was refused) was refused as a whole: nothing was
    # created, and the caller reads `refused` to say so. A wave where only some cards were refused keeps the
    # cards that went out and reports the refused ones in `errors`.
    self_refused = any(c.get("role_refused") for c in proposal["cards"])
    return {"dry_run": False, "board": board, "held": hold, "created": created, "errors": errors,
            "workspace": workspace or "scratch",
            "skipped": [{"node": c["node"], "why": c["skip"]} for c in proposal["cards"] if c["skip"]],
            "plan_written": written,
            **({"stale_base": stale_base} if stale_base else {}),
            **({"refused": True} if self_refused and not created else {})}


# ------------------------------------------------- conflict calibration log --
# No source validates file overlap as a conflict predictor; calibrate from our own runs. Each
# dispatched wave writes ONE JSONL record: the predicted clashes (the file overlaps the analysis
# flagged at dispatch) -- and once the wave's integration is known, the observed outcome goes
# into the SAME record, keyed by wave id: a clean merge, a merge conflict, or a test regression.
# A wave the predictor flagged with ZERO overlaps still gets its record and its outcome: a log
# that only kept flagged waves would bias the calibration exactly on the missed predictions, the
# cases that would tell us whether overlap predicts conflict at all. The file lives under the
# journal dir ($PLANGRAPH_JOURNAL_DIR/conflict_log/<plan>.jsonl), so tests and scratch vaults
# redirect it the same way journal history is. Every writer is best-effort: a log failure never
# blocks a dispatch or an acceptance run.

def wave_id(wave: int | None, nodes: list[str] | None) -> str:
    """The stable id a wave's prediction and its outcome share: `wave:N` for a numbered wave
    (None = wave 1), or `nodes:` + the sorted, comma-joined node ids of an explicit selection.
    dispatch and wave_acceptance take the same (wave, nodes) selection, so both land on the
    same id."""
    if nodes:
        return "nodes:" + ",".join(sorted(nodes))
    return f"wave:{wave or 1}"


def predicted_clashes(view: dict, nodes: set[str]) -> list[dict]:
    """The wave's predicted clashes at dispatch: the plan analysis's hard (file-overlap) conflicts
    whose BOTH nodes are in the wave -- {a, b, files} per pair, in a stable order. An empty
    list is a real prediction (the predictor saw no overlap) and is logged like any other."""
    out = []
    for c in (view or {}).get("conflicts") or []:
        if c.get("kind") == "hard" and c.get("a") in nodes and c.get("b") in nodes:
            out.append({"a": c["a"], "b": c["b"], "files": list(c.get("files") or [])})
    return sorted(out, key=lambda p: (p["a"], p["b"]))


def conflict_log_file(plan_rel: str) -> Path:
    """The plan's conflict-calibration log: one JSONL line per (plan, wave id)."""
    from .model import slugify
    return journal.journal_dir() / "conflict_log" / f"{slugify(plan_rel)}.jsonl"


def read_conflict_log(plan_rel: str) -> list[dict]:
    """All of a plan's records, in file order (dispatch order); torn lines are skipped.
    [] when there is no log yet."""
    out = []
    try:
        with conflict_log_file(plan_rel).open(encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    r = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if isinstance(r, dict) and r.get("wave"):
                    out.append(r)
    except OSError:
        pass
    return out


def _write_conflict_log(plan_rel: str, records: list[dict]) -> None:
    path = conflict_log_file(plan_rel)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.parent / (path.name + ".tmp")
    with tmp.open("w", encoding="utf-8") as fh:
        for r in records:
            fh.write(json.dumps(r) + "\n")
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)


def _when(ts: float) -> dict:
    return {"ts": ts, "at": time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(ts))}


def log_wave(plan_rel: str, wave: int | None, nodes: list[str] | None, predicted: list[dict],
             sent: list[str] | None = None) -> dict | None:
    """Write (or refresh) the wave's record with its predicted clashes, at dispatch. `nodes` is
    the selection (it keys the record); `sent` is what was actually sent (defaults to the
    selection). Re-dispatching the same wave id refreshes the prediction and clears any earlier
    outcome -- a new integration is coming. Best-effort: the record on success, None on a log
    failure that must never block a dispatch."""
    try:
        sel = sorted(nodes or [])
        rec = {"plan": plan_rel, "wave": wave_id(wave, nodes), "nodes": sel,
               "sent": sorted(sent) if sent is not None else sel,
               "predicted": predicted, "dispatched": _when(time.time()),
               "outcome": None, "failed_nodes": [], "conflict_files": []}
        recs = {r["wave"]: r for r in read_conflict_log(plan_rel)}
        recs[rec["wave"]] = rec
        _write_conflict_log(plan_rel, list(recs.values()))
        return rec
    except Exception:  # noqa: BLE001 - the log must never block a dispatch
        return None


def record_wave_outcome(plan_rel: str, wave: int | None, nodes: list[str] | None, outcome: str,
                        failed: list[str] | None = None, files: list[str] | None = None,
                        sent: list[str] | None = None, integration: dict | None = None) -> dict | None:
    """Attach the observed outcome of a wave's integration to its record -- the SAME record the
    dispatch prediction went into, keyed by wave id. `wave`/`nodes` are the caller's selection (they
    key the record); `sent` is the wave's actual node list (it names the record's `nodes`/`sent`
    when a fresh record is created). `outcome` is "clean" (merged, the re-run
    accept commands pass), "regression" (a re-run accept command failed) or "merge_conflict"
    (unresolved merge in the tree; the integration work reports it from the merge itself).
    `failed` and `files` name the failing nodes and the conflicted files; they are kept on every
    record, empty where not applicable. A wave whose dispatch prediction never arrived still
    gets its outcome (a record with `predicted: None`): the outcome of a missed prediction is
    the calibration data, not a gap in it. Best-effort: the record on success, None on a
    failure that must never block an acceptance run."""
    if outcome not in ("clean", "regression", "merge_conflict"):
        raise ValueError(f"outcome must be one of clean|regression|merge_conflict, got {outcome!r}")
    try:
        recs = {r["wave"]: r for r in read_conflict_log(plan_rel)}
        wid = wave_id(wave, nodes)
        sel = sorted(sent) if sent is not None else sorted(nodes or [])
        rec = recs.get(wid) or {"plan": plan_rel, "wave": wid, "nodes": sel, "sent": sel,
                                "predicted": None, "dispatched": None,
                                "outcome": None, "failed_nodes": [], "conflict_files": []}
        rec.update({"outcome": outcome, "failed_nodes": sorted(failed or []),
                    "conflict_files": sorted(files or []), "integrated": _when(time.time())})
        if integration is not None:
            rec["integration"] = integration
        recs[wid] = rec
        _write_conflict_log(plan_rel, list(recs.values()))
        return rec
    except Exception:  # noqa: BLE001 - the log must never block an acceptance run
        return None


def _unmerged_files(ws: str) -> list[str]:
    """Files with unresolved merge conflicts in the merged tree (`git diff --name-only
    --diff-filter=U`), [] when the tree has no open conflict or is not a git checkout.
    Best-effort: never raises."""
    if not ws or not os.path.isdir(ws):
        return []
    try:
        r = subprocess.run(["git", "-C", ws, "diff", "--name-only", "--diff-filter=U"],
                           capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return []
    if r.returncode != 0:
        return []
    return [l.strip() for l in r.stdout.splitlines() if l.strip()]


# ------------------------------------------------------------ wave acceptance --
# Disjoint files can still conflict semantically: merging one wave's cards can break a node whose
# files did not overlap the others'. On wave integration the wave's `run:` accept commands are re-run
# against the MERGED tree, and a failure is flagged on the specific node that failed.
_WAVE_OUT_TAIL = 2000


def _run_accept_cmd(cmd: str, cwd: str, timeout: int = 60) -> tuple[int, str]:
    """Run one accept command in `cwd`; (exit code, output). An empty command or a workspace that is not
    a directory is a non-zero exit with the reason (it reads as a failed command, not a crash); a timeout
    is exit 124, an unrunnable command 127."""
    cmd = (cmd or "").strip()
    if not cmd:
        return 2, "(empty run: command)"
    if cwd and not os.path.isdir(cwd):
        return 2, f"workspace {cwd} is not a directory"
    try:
        r = subprocess.run(cmd, shell=True, cwd=cwd or None, capture_output=True, text=True, timeout=timeout)
        return r.returncode, r.stdout + r.stderr
    except subprocess.TimeoutExpired:
        return 124, f"(command timed out after {timeout}s)"
    except OSError as e:
        return 127, f"(could not run: {e})"


def wave_acceptance(path: str, wave: int | None = None, nodes: list[str] | None = None,
                    workspace: str = "", *, runner=None, timeout: int = 60) -> dict:
    """Post-merge acceptance for one wave: re-run every node's `run:`/`test:` accept command in the wave
    against the merged tree (`workspace`) and flag the node that failed.

    No short-circuit across the wave: a failing node is flagged and the wave's remaining nodes are still
    re-run — a semantic conflict can surface in any of them, not only the first. A node whose accept has no
    machine-runnable command (only `screen:`/`you:`/`file:`/prose) is skipped, not marked failed: there is
    nothing a shell can re-run for it.

    `runner(cmd, cwd) -> (exit_code, output)` is injectable so tests can set exit codes and record which
    commands ran; the default shells each command out in `workspace`. `workspace` is the merged tree to run
    against — when empty it falls back to the plan's `workspace: dir:` or `repo:` checkout. Returns one entry
    per wave node (with a `status` of `passed`/`failed`/`skipped`) plus the `passed`/`failed`/`skipped` id
    lists, a `clean` flag (True when no node's command failed) and the wave's `outcome`:
    `merge_conflict` when the merged tree still carries unresolved merge paths, else `regression` when a
    re-run accept command failed, else `clean`. That outcome is attached to the wave's conflict-calibration
    record (see `log_wave` / `record_wave_outcome`) — the SAME record the dispatch prediction went into — so
    a prediction and its observed result stay one entry, keyed by wave id."""
    from .model import load_plan
    from .verify import parse_accept
    v = svc.view(path, overlays=False)
    by = {n["id"]: n for n in v["nodes"]}
    if nodes:
        chosen = []
        for nid in nodes:
            if nid not in by:
                raise KeyError(nid)
            chosen.append(nid)
    else:
        waves = v["waves"]
        w = waves[(wave or 1) - 1] if waves and len(waves) >= (wave or 1) else None
        chosen = list(w["nodes"]) if w else []
    ws = (workspace or "").strip()
    if not ws:
        wsf = str((v.get("meta") or {}).get("workspace") or "").strip()
        if wsf.startswith("dir:"):
            ws = os.path.expanduser(wsf[4:].strip())
        else:
            ws = svc._repo(load_plan(svc.VAULT, v["path"])) or ""
    run = runner or (lambda cmd, cwd: _run_accept_cmd(cmd, cwd, timeout))
    results: list[dict] = []
    passed: list[str] = []
    failed: list[str] = []
    skipped: list[str] = []
    for nid in chosen:
        n = by[nid]
        cmds = [c.cmd for c in parse_accept(n["accept"] or []) if c.kind in ("run", "test") and c.cmd]
        entry: dict = {"node": nid, "title": n["title"], "commands": cmds, "runs": [],
                       "status": None, "failed_command": None, "out_tail": ""}
        if not cmds:
            entry["status"] = "skipped"
            entry["reason"] = "no run: accept command to re-run (screen:/you:/file:/prose only)"
            skipped.append(nid)
            results.append(entry)
            continue
        failing: str | None = None
        failing_out = ""
        for cmd in cmds:
            code, out = run(cmd, ws)
            entry["runs"].append({"command": cmd, "exit": code, "out_tail": out[-_WAVE_OUT_TAIL:]})
            if code != 0 and failing is None:
                failing, failing_out = cmd, out
        entry["status"] = "failed" if failing else "passed"
        if failing:
            failed.append(nid)
            entry["failed_command"] = failing
            entry["out_tail"] = failing_out[-_WAVE_OUT_TAIL:]
        else:
            passed.append(nid)
        results.append(entry)
    conflicted = _unmerged_files(ws)
    if conflicted:
        outcome = "merge_conflict"
    elif failed:
        outcome = "regression"
    else:
        outcome = "clean"
    if chosen:
        # key on the CALLER'S selection (wave or nodes), exactly as the dispatch did — `chosen` is
        # the resolved list and would key a scheduled wave under a different id than its record
        record_wave_outcome(v["path"], wave, nodes, outcome, failed=failed, files=conflicted, sent=chosen)
    return {"plan": v["path"], "wave": wave, "workspace": ws, "nodes": results,
            "passed": passed, "failed": failed, "skipped": skipped, "clean": not failed,
            "outcome": outcome}


REVIEW_FORMAT = """\
## Reply format (REQUIRED)

Your result's FIRST line must be exactly one of:

    VERDICT: approve
    VERDICT: changes
    VERDICT: block

Then one line per acceptance criterion above, in order, each with the command you ran and what came back:

    - <criterion> | `<command>` | exit 0, <what you saw>

If the verdict is `changes`, finish with the fixes, numbered, one per line, exactly this shape:

    1. <file>: <change> (proves it: <check>)

A builder gets only these lines, so each must say which file, what to change, and which check will show it is
fixed. You may also add check lines, which are appended to the task's acceptance criteria:

    ADD-CHECK: run: <command that must exit 0>
    ADD-CHECK: screen: <screen check>

An ADD-CHECK must be the command itself, one that runs again later from the repo: do not point it at a script
you left in your own scratch directory (it is pruned once idle, and the check rots with it).

Rules:
- Run at least one probe yourself (a test, a grep, a script run, the diff command). A verdict with no command
  output behind it is treated as unreadable and goes back to the owner.
- `approve` = every criterion holds and the diff stays inside the owned files. `changes` = fixable, say exactly what.
  `block` = unsafe, out of scope, tests weakened, or you can't tell: the owner decides.
- You are read-only. Do not edit files, commit, or fix the work yourself.
- Close the card with this WHOLE text (verdict line and every criterion line) as the `summary`, not a
  shortened version: plangraph reads the summary."""

OWNER_FORMAT = """\
## What to do (REQUIRED)

The owner is not happy with this work and wrote the note above. Do not grade the work; work out what is wrong and
how a machine can prove it is fixed. Read the code, run things, open the screenshots. You are read-only.

Your result's FIRST line must be exactly:

    VERDICT: changes

Then, in this order:

1. One plain sentence, no jargon, restating the problem the owner described:

    PROBLEM: <one sentence>

2. One to three check lines that FAIL on the current code and would pass once the problem is fixed. Run each one
   against the current tree first and check that it really fails. A `run:` check is a shell command that exits 0
   when fixed; a `screen:` check is a screen check as described in the acceptance criteria above. The check must
   be the command itself, one that runs again later from the repo, not a path to a script in your scratch
   directory (it is pruned once idle, and the check rots with it):

    ADD-CHECK: run: <command that exits non-zero now and 0 when fixed>
    ADD-CHECK: screen: <screen check>

3. The fixes, numbered, one per line, exactly this shape (a builder gets only these lines):

    1. <file>: <change> (proves it: <check>)

Close the card with this text as the result."""

DIAGNOSE_NOTE = """\
## Diagnose request

The builder tried again and the SAME checks failed twice in a row, so this is not a quality review. Find why
they fail (run them, read the code) and answer `VERDICT: changes` with numbered fixes the builder can apply.
Answer `VERDICT: block` only if the checks cannot be met inside the owned files or are wrong."""

BRIEF_BUDGET = 9000
_PNG = re.compile(r"[^\s`'\"()<>]+\.png\b", re.I)


def _trim_mid(text: str, limit: int) -> str:
    """Keep the start and (more of) the end of a long text: reports put their summary and Looked line last."""
    text = text.strip()
    if len(text) <= limit:
        return text
    head = max(limit // 3, 0)
    return text[:head].rstrip() + "\n[... trimmed ...]\n" + text[len(text) - (limit - head - 20):].lstrip()


def _lead_context(rel: str, nid: str, builder: str | None, diagnose: list[str] | None,
                  owner_note: str = "") -> tuple[str, list[str]]:
    """(the builder's report text, extra brief sections other than the report) for the lead."""
    from . import factory
    report = ""
    if builder:
        try:
            report = factory.card_text(builder) or ""
        except Exception:  # noqa: BLE001  a missing Kanban db must not block a review
            report = ""
    extra: list[str] = []
    pngs = list(dict.fromkeys(_PNG.findall(report)))[:6]
    looked = [l.strip() for l in report.splitlines() if re.match(r"\s*(?:[-*]\s*)?\**Looked\**\s*:", l)][:3]
    if looked or pngs:
        extra += ["", "## What the builder says it looked at"] + [f"- {l[:300]}" for l in looked] + \
                 [f"- screenshot: `{x[:200]}`" for x in pngs if not any(x in l for l in looked)]
        extra += ["Open these screenshots yourself and say what you see."] if pngs else []
    fixes = [e for e in journal.read_entries(rel, kinds=["factory.rework"]) if e.get("node") == nid]
    lead = [e for e in fixes if (e.get("reason_by") == "reviewer" or e.get("lead_restated")) and e.get("fixes")][-3:]
    auto = sum(1 for e in fixes if e.get("reason_by") == "checks")
    if lead or auto:
        extra += ["", "## Earlier fix lists for this task"]
        for e in lead:
            extra += [f"Round {e.get('round')} (the lead asked):"] + [f"  {x[:240]}" for x in (e.get("fixes") or [])[:8]]
        if auto:
            extra += [f"The builder was also sent back {auto} time(s) for failing checks."]
    notes = [] if owner_note else [str(e.get("reason") or "").strip() for e in journal.read_entries(rel, kinds=["owner.action"])
             if e.get("node") == nid and e.get("action") == "changes" and str(e.get("reason") or "").strip()][-3:]
    if notes:
        extra += ["", "## The owner sent it back with these notes", "Check each one was dealt with:"] + \
                 [f"- {n[:500]}" for n in notes]
    if diagnose:
        extra += ["", DIAGNOSE_NOTE, "```"] + [x[:200] for x in diagnose[:100]] + ["```"]
    return report, extra


def _latest_event(plan: str, nid: str, kind: str) -> dict | None:
    es = [e for e in journal.read_entries(plan, kinds=[kind]) if e.get("node") == nid]
    return es[-1] if es else None


def review_brief(path: str, nid: str, verify: dict | None = None, builder: str | None = None,
                 diagnose: list[str] | None = None, owner_note: str = "") -> str:
    """The review card body: goal, acceptance, owned files, the diff command, verify summary, what the builder
    reported (trimmed so the whole brief stays near 9,000 characters), earlier fixes and owner notes, reply format.
    `diagnose` (the failure outputs) turns it into a diagnose request. `owner_note` (what the owner typed on Send back)
    turns it into a note-to-checks request: restate the problem, add failing checks, list fixes."""
    from .model import load_plan
    rel = svc._safe_rel(path)
    plan = load_plan(svc.VAULT, rel)
    n = plan.nodes[nid]
    repo = svc._repo(plan)
    where = (n.f("worktree") or "").strip() or repo  # a card worktree is where this build's diff lives
    owned = n.fl("code")
    accept = n.fl("accept")
    intro = ("You are the lead. A different worker built this and the owner is not happy with it: their note is below. "
             "Turn the note into checks and fixes." if owner_note else
             "You are the independent reviewer and the lead. A different worker built this. Check the work against the "
             "acceptance criteria by running things, not by reading the author's summary.")
    lines = [f"# Review: {n.title}", "", f"Plan: `{rel}` node `{nid}`." + (f" Repo: `{where}`." if where else ""), "", intro, ""]
    if owner_note:
        lines += ["## The owner's note (verbatim)", "```", owner_note.strip()[:2000], "```", ""]
    lines += ["## Goal", (n.desc or n.title).strip(), "", "## Acceptance criteria"]
    from .verify import legacy_manual, parse_accept
    kinds = [c.kind for c in parse_accept(accept)]
    prose = set() if legacy_manual(plan.meta) else {i for i, k in enumerate(kinds) if k == "manual"}
    lines += [f"{i}. {a}" + (" (a note: no machine runs this line; judge it yourself)" if i - 1 in prose else "")
              for i, a in enumerate(accept, 1)] or ["(none written: say so, and judge against the goal)"]
    lines += ["", "## Owned files (the only files this work may touch)"]
    lines += [f"- `{f}`" for f in owned] or ["- (none declared)"]
    if where and owned:
        quoted = " ".join(owned)
        lines += ["", "## See the change", "```", f"git -C {where} status --short -- {quoted}",
                  f"git -C {where} diff HEAD -- {quoted}", "```",
                  "New (untracked) files do not appear in `git diff`: read them directly. Anything changed "
                  "outside the owned files is a `block`."]
    if verify is None:
        verify = _latest_event(rel, nid, "verify.result")
    if verify:
        summ = verify.get("summary") or ("green" if verify.get("ok") else "red")
        lines += ["", "## Machine verification already run", f"{'GREEN' if verify.get('ok') else 'RED'}: {summ}",
                  "That proves the typed criteria ran; it does not prove the work is right. Probe what it can't see."]
    else:
        lines += ["", "## Machine verification", "None recorded. Run the criteria yourself."]
    report, extra = _lead_context(rel, nid, builder or _builder_card(rel, nid, n.f("card")), diagnose, owner_note)
    if owner_note:   # the owner's note is the task: no grading format, the note-to-checks format instead
        shot = [x for x in shots.screen_pngs(verify) if x not in report]
        extra += [f"- screenshot from the last screen check: `{x}`" for x in shot]
        tail = ["", OWNER_FORMAT]
        room = BRIEF_BUDGET - sum(len(x) + 1 for x in lines + extra + tail) - 60
        if report.strip() and room > 200:
            lines += ["", "## The last build's report (its own words: verify, don't trust)", _trim_mid(report, room)]
        return "\n".join(lines + extra + tail) + "\n"
    tail = ["", REVIEW_FORMAT, "If the build report ends with `LESSON:` lines, judge each one: where this run's evidence "
            "backs it and it is not already in the repo notes, end your report with `KEEP: <lesson>` (one line per "
            "kept lesson); drop the rest silently."]
    used = sum(len(x) + 1 for x in lines + extra + tail)
    room = BRIEF_BUDGET - used - 60
    if report.strip() and room > 200:
        lines += ["", "## The builder's report (its own words: verify, don't trust)", _trim_mid(report, room)]
    return "\n".join(lines + extra + tail) + "\n"


def _builder_card(plan_rel: str, nid: str, node_card: str) -> str | None:
    e = [x for x in journal.read_entries(plan_rel, kinds=["card.dispatched"])
         if x.get("node") == nid and x.get("role") != "review" and x.get("card")]
    return e[-1]["card"] if e else (node_card or None)


def dispatch_review(plan_path: str, nid: str, board: str, assignee: str = "reviewer", builder_card: str | None = None,
                    dry_run: bool = True, hold: bool = False, model: str = "", provider: str = "",
                    max_runtime: str = "", verify: dict | None = None, diagnose: list[str] | None = None,
                    owner_note: str = "", by_tick: bool = False) -> dict:
    """Create ONE review card for a built node. Parent = the builder card (so it only runs once the build
    is done). Same registry preflight and journaling (`card.dispatched`, role "review") as `dispatch`.
    Idempotency key is per (plan, node, review round): after a `changes` verdict the next round gets a fresh
    card. Does not write the plan file (the node's `card::` stays the builder's)."""
    from .model import load_plan
    problems = registry.check(assignee, board, model, provider)
    if problems and not registry.hermes_available():
        raise registry.HermesMissing()
    rel = svc._safe_rel(plan_path)
    plan = load_plan(svc.VAULT, rel)
    if nid not in plan.nodes:
        raise KeyError(nid)
    n = plan.nodes[nid]
    if n.children:
        problems.append("review works on a single task, not a group")
    if n.kind in ("decision", "gate", "milestone"):
        problems.append(f"is a {n.kind} (human-owned), not reviewable work")
    base = {"dry_run": dry_run, "board": board, "assignee": assignee, "node": nid, "role": "review"}
    if problems:
        return {**base, "refused": True, "created": None, "errors": [{"node": nid, "error": m} for m in problems]}
    parent = builder_card or _builder_card(rel, nid, n.f("card"))
    if owner_note:
        sent = sum(1 for e in journal.read_entries(rel, kinds=["card.dispatched"]) if e.get("node") == nid and e.get("from_owner"))
        body = review_brief(rel, nid, verify, builder=parent, owner_note=owner_note)
        key = f"plangraph:{rel}:{nid}:owner:{sent + 1}"
        card = {"title": f"Review: {n.title} (owner note)", "parents": [], "brief": body, "idempotency_key": key, "round": None}
        return _create_review(rel, plan, nid, card, base, assignee, board, dry_run, hold, model, provider, max_runtime,
                              extra={"role": "review", "from_owner": True, "for_card": parent,
                                     **({"by_tick": True} if by_tick else {})})
    # One review per build card. Counting only reviewer "changes" verdicts missed owner send-backs: the rework's
    # review reused the first round's key, Kanban handed back the old (approved) card, and the rework sat unreviewed.
    reviewed = {e.get("reviews_card") for e in journal.read_entries(rel, kinds=["card.dispatched"])
                if e.get("node") == nid and e.get("role") == "review" and e.get("reviews_card")}
    changes = sum(1 for e in journal.read_entries(rel, kinds=["review.verdict"])
                  if e.get("node") == nid and e.get("verdict") == "changes" and not e.get("from_owner"))
    rnd = 1 + max(changes, len(reviewed - {parent}))
    body = review_brief(rel, nid, verify, builder=parent, diagnose=diagnose)
    title = f"Review: {n.title}"
    key = f"plangraph:{rel}:{nid}:review:{rnd}"
    card = {"title": title, "parents": [parent] if parent else [], "brief": body, "idempotency_key": key, "round": rnd}
    return _create_review(rel, plan, nid, card, base, assignee, board, dry_run, hold, model, provider, max_runtime,
                          extra={"role": "review", "round": rnd, "reviews_card": parent,
                                 **({"diagnose": True} if diagnose else {}), **({"by_tick": True} if by_tick else {})})


def _create_review(rel: str, plan, nid: str, card: dict, base: dict, assignee: str, board: str, dry_run: bool, hold: bool,
                   model: str, provider: str, max_runtime: str, extra: dict) -> dict:
    title, body, key, parent_ids = card["title"], card["brief"], card["idempotency_key"], card["parents"]
    if dry_run:
        return {**base, "errors": [], "card": card}
    workspace = (plan.nodes[nid].f("worktree") or "").strip() or plan.meta.get("workspace", "").strip()
    args = ["--board", board, "create", title, "--body-file", "-", "--assignee", assignee, "--idempotency-key", key,
            "--created-by", "plangraph", "--json"]
    for p in parent_ids:
        args += ["--parent", p]
    if hold:
        args += ["--initial-status", "blocked"]
    if workspace:
        args += ["--workspace", kanban_ws(workspace)]
    if model:
        args += ["--model", model] + (["--provider", provider] if provider else [])
    if max_runtime:
        args += ["--max-runtime", max_runtime]
    try:
        r = _hermes(*args, input=body)
    except subprocess.TimeoutExpired:
        return {**base, "created": None, "errors": [{"node": nid, "error": "hermes kanban create timed out"}], "card": card}
    if r.returncode != 0:
        return {**base, "created": None, "errors": [{"node": nid, "error": (r.stderr or r.stdout).strip()[-400:]}], "card": card}
    try:
        data = json.loads(r.stdout)
        tid = data.get("id") or data.get("task", {}).get("id") or data.get("task_id")
    except json.JSONDecodeError:
        m = re.search(r"\bt_[0-9a-f]{6,}\b", r.stdout)
        tid = m.group(0) if m else None
    if not tid:
        return {**base, "created": None, "errors": [{"node": nid, "error": f"no task id in output: {r.stdout[:200]}"}], "card": card}
    head, grev = _repo_state(rel)
    run_m, run_p = run_model(model, provider, assignee)  # the reviewer's model: pin or the reviewer profile's own
    journal.card_dispatched(rel, nid, tid, pack_hash=hashlib.sha256(body.encode()).hexdigest()[:16], graph_rev=grev,
                            head=head, profile=assignee, model=run_m, provider=run_p, board=board, held=hold,
                            parents=parent_ids, **extra)
    return {**base, "errors": [], "created": {"node": nid, "card": tid, "parents": parent_ids, "round": extra.get("round")}, "card": card}


def start_cards(card_ids: list[str]) -> dict:
    """Unblock held cards so the Kanban dispatcher can hand them to workers. Only touches blocked cards."""
    from . import overlays as ov
    found = ov.kanban_lookup(card_ids)
    by_board: dict[str, list[str]] = {}
    skipped = []
    for cid in card_ids:
        k = found.get(cid)
        if not k or cid == "_errors":
            skipped.append({"card": cid, "why": "not found on any board"})
        elif k["status"] != "blocked":
            skipped.append({"card": cid, "why": f"is {k['status']}, not held"})
        else:
            by_board.setdefault(k["board"], []).append(cid)
    started, errors = [], []
    if card_ids and not by_board and not registry.hermes_available():
        raise registry.HermesMissing()
    for board, ids in by_board.items():
        r = _hermes("--board", board, "unblock", *ids, "--reason", "started from plangraph")
        if r.returncode == 0:
            started += ids
        else:
            errors.append({"board": board, "error": (r.stderr or r.stdout).strip()[-300:]})
    return {"started": started, "skipped": skipped, "errors": errors}
