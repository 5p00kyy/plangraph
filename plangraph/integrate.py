"""Wave integration run: when a wave lands, re-derive the combined result and re-check it.

Each card was verified alone (its own worktree, its own checks), but two changes that pass
alone can still break each other once merged — and the hidden checks (the stored holdouts the
draftees never saw) have never run on a tree that carries more than one card's work. This
module is the wave's integration command:

- it cuts a THROWAWAY worktree at the wave's base commit and merges the wave's branches into
  it — a merge conflict names the node whose branch could not merge, and the conflicting files;
- on a clean merge it re-runs the whole wave's machine-runnable accepts (every node's `run:` /
  `test:` line, through `dispatch.wave_acceptance` in the merged tree) and the hidden checks
  (`holdout.run` per node) against that tree;
- a check that passes alone but fails in the merged tree is a regression: the failing node is
  re-tested in fresh throwaway worktrees — on its own branch (it fails there: its landing was
  broken, culprit: itself), against each co-wave node's merge (that node's work breaks the
  check: the culprit is named), or only against the whole combined merge (the combination
  breaks it: the co-wave is named as a set);
- the outcome (`clean` / `regression` / `merge_conflict`) with its culprits is attached to the
  wave's conflict-calibration record (`dispatch.record_wave_outcome`) and journaled
  (`wave.integrated`); a red outcome HOLDS THE NEXT WAVE — `dispatch` refuses to send any work
  beyond the red wave's node set until the owner re-runs this command clean; the red wave's own
  rework (and `force`) goes through (`dispatch.integration_hold`).

The throwaway worktree is removed when the run finishes (kept with `keep=True`, and left in place - journaled as
`factory.kept_copy` - while a process is still working inside it). Run as a
command: `python -m plangraph.integrate <plan> [--wave N] [--node X]... [--base REF]`.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from . import dispatch, holdout, journal, service as svc
from .model import Plan, load_plan

__all__ = ["run", "wave_nodes", "main"]

_WORKTREE_BRANCH_RE = re.compile(r"plangraph-worktrees/([^/]+)/([^/]+)$")
_TAIL = 400


def _git(repo: str, *args: str, timeout: int = 120) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", repo, *args], capture_output=True, text=True, timeout=timeout)


def _git_ok(repo: str, *args: str, timeout: int = 120) -> bool:
    return _git(repo, *args, timeout=timeout).returncode == 0


def wave_nodes(plan_rel: str, wave: int | None = None, nodes: list[str] | None = None) -> list[str]:
    """The wave's node ids, in selection order. An explicit `nodes` list wins (validated against
    the plan). Otherwise, for a numbered wave: the last integration's recorded selection (a
    re-run), else the dispatch record's sent list (landed, not yet integrated), else the plan's
    open-wave analysis (the wave not yet landed — note its numbering restarts once a wave
    lands, so it is only trustworthy as a last resort). Returns [] when the wave cannot be
    resolved (the caller reports it)."""
    v = svc.view(plan_rel, overlays=False)
    by = {n["id"]: n for n in v["nodes"]}
    if nodes:
        for nid in nodes:
            if nid not in by:
                raise KeyError(nid)
        return list(dict.fromkeys(nodes))
    w = v["waves"][(wave or 1) - 1] if v["waves"] and len(v["waves"]) >= (wave or 1) else None
    wid = dispatch.wave_id(wave, None) if isinstance(wave, int) else None
    for rec in dispatch.read_conflict_log(plan_rel):
        # a wave that was integrated before: its recorded selection is the ground truth for a re-run
        integ = rec.get("integration")
        if integ and isinstance(wave, int) and integ.get("wave_no") == wave:
            return [n for n in (integ.get("nodes") or []) if n in by]
        if wid and rec.get("wave") == wid:
            # dispatched but not yet integrated: what the dispatch sent as that numbered wave
            sent = [n for n in (rec.get("sent") or rec.get("nodes") or []) if n in by]
            if sent:
                return sent
    if w and w.get("nodes"):
        # an open wave: still in the plan's future
        return list(w["nodes"])
    return []


def _branch_of(plan_rel: str, plan: Plan, nid: str, repo: str) -> tuple[str | None, str]:
    """The node's landed branch in `repo` and where the name came from; (None, '') when the node
    has no branch there (its work was never cut, or the branch is gone). First match wins: the name
    dispatch recorded for the card (`dispatch.branch_of`, `<type>/<task id>`), then the node's own
    `branch::`, then the branch naming of its `worktree::` path, then the card-worktree naming
    convention dispatch cut before branches were named that way (`plangraph/<plan-hash>/<node>`).

    The recorded name is only a candidate, not an answer: a card whose branch was deleted falls
    through to the older namings, and a card sent before dispatch recorded names has none at all —
    both are still found."""
    n = plan.nodes.get(nid)
    if n is None or not repo:
        return None, ""
    cands: list[tuple[str, str]] = []
    rec = dispatch.branch_of(plan_rel, nid)
    if rec:
        cands.append((rec, "dispatch"))
    b = n.f("branch").strip()
    if b:
        cands.append((b, "branch::"))
    m = _WORKTREE_BRANCH_RE.search(n.f("worktree").strip())
    if m:
        cands.append((f"plangraph/{m.group(1)}/{m.group(2)}", "worktree::"))
    h = hashlib.sha1(plan_rel.encode()).hexdigest()[:8]
    safe = re.sub(r"[^A-Za-z0-9._-]+", "-", nid).strip("-") or "node"
    cands.append((f"plangraph/{h}/{safe}", "card worktree"))
    for name, src in cands:
        if _git_ok(repo, "rev-parse", "--verify", "-q", f"{name}^{{commit}}"):
            return name, src
    return None, ""


def _resolve_base(repo: str, base: str | None, branches: list[str], base_branch: str | None) -> str:
    """The wave's base commit: the state the branches were cut from, before any of the wave's
    work landed. An explicit `base` wins. With two or more branches, their common ancestor
    (dispatch cuts every card of a wave off the same tip). With a single branch, the base-side
    parent of its landing merge on the plan's base branch (when it already landed there), else
    the plain merge-base. Raises ValueError when the base cannot be determined — the caller says
    `--base` is available."""
    if base:
        r = _git(repo, "rev-parse", "--verify", "-q", f"{base}^{{commit}}")
        if r.returncode != 0:
            raise ValueError(f"base {base!r} is not a revision in {repo}")
        return r.stdout.strip()
    if len(branches) >= 2:
        r = _git(repo, "merge-base", "--all", *branches)
        if r.returncode == 0 and r.stdout.strip():
            return r.stdout.strip()
    if len(branches) == 1 and base_branch and _git_ok(repo, "rev-parse", "--verify", "-q", base_branch):
        b = branches[0]
        if _git_ok(repo, "merge-base", "--is-ancestor", b, base_branch):
            # already landed: the base-side parent of the landing merge is the pre-wave tip
            r = _git(repo, "rev-list", "--merges", "--parents", base_branch)
            if r.returncode == 0:
                tip = _git(repo, "rev-parse", b).stdout.strip()
                for line in r.stdout.splitlines():
                    parts = line.split()
                    if len(parts) >= 3 and tip in parts[1:]:
                        other = [p for p in parts[1:] if p != tip]
                        if other:
                            return other[0]
        r = _git(repo, "merge-base", b, base_branch)
        if r.returncode == 0 and r.stdout.strip():
            return r.stdout.strip()
    raise ValueError("the round's base cannot be determined; pass --base <rev>")


def _new_worktree(repo: str, base_sha: str, parent: Path) -> str:
    """A fresh throwaway worktree of `repo` detached at `base_sha`, under `parent`."""
    wt = tempfile.mkdtemp(prefix="plangraph-integrate-", dir=parent)
    r = _git(repo, "worktree", "add", "--detach", "--quiet", wt, base_sha)
    if r.returncode != 0:
        shutil.rmtree(wt, ignore_errors=True)
        raise RuntimeError(f"could not cut the integration worktree: {(r.stderr or r.stdout).strip()[-_TAIL:]}")
    return wt


def _busy_in(wt: str, rel: str, where: str) -> list[int]:
    """The pids still working inside `wt` (`factory.procs_in`, imported lazily: `factory` imports this module).

    Non-empty means the throwaway worktree is not ours to delete: the run's own commands (the plan's `setup:`
    line, the accept commands and the hidden checks) execute inside it, so a process still there - a check that
    outlived its command, a shell someone left open - must not lose its working directory under it. The keep is
    journaled as `factory.kept_copy`, the same line the factory writes for a card copy, `where` naming the site."""
    from .factory import journal_kept_copy, procs_in
    pids = procs_in(Path(wt))
    if pids:
        journal_kept_copy(rel, None, wt, pids, where)
    return pids


def _drop_worktree(repo: str, wt: str, keep: bool, rel: str = "", where: str = "integration") -> list[int]:
    """Remove the throwaway worktree at `wt`, unless it is kept or a process is still working in it.

    `keep` returns immediately, touching nothing (the caller wants the tree to look at). A process inside the
    tree (`_busy_in`) skips the removal, journaled: the tree is short-lived, so nothing retries the removal -
    the next run cuts its own. Returns the pids that kept the tree ([] when it was removed)."""
    if keep:
        return []
    pids = _busy_in(wt, rel, where)
    if pids:
        return pids
    _git(repo, "worktree", "remove", "--force", wt)
    shutil.rmtree(wt, ignore_errors=True)
    return []


def _merge_branch(repo: str, wt: str, branch: str) -> subprocess.CompletedProcess:
    return _git(wt, "merge", "--no-edit", "--", branch)


def _conflicted_files(wt: str) -> list[str]:
    r = _git(wt, "diff", "--name-only", "--diff-filter=U")
    return [x.strip() for x in r.stdout.splitlines() if x.strip()]


def _bisect(plan_rel: str, repo: str, base_sha: str, parent: Path,
            by: dict[str, tuple[str | None, str]], selected: list[str],
            failing: dict[str, dict]) -> tuple[list[str], list[dict]]:
    """Name the culprit(s) for each failing node's failing check: it fails on its own branch
    (culprit: itself — its landing was broken, no interference); it fails when one specific
    co-wave node's work is merged alongside it (that node broke it, named); it fails only when
    the WHOLE wave is combined (the combination broke it, the co-wave named as a set). The
    check is re-evaluated in every tree: an accept command is re-run; a hidden check (run:,
    test: or file: — the last two have no command of their own) is re-run through holdout.run
    in the tree."""
    culprits: set[str] = set()
    detail: list[dict] = []
    for nid in sorted(failing):
        spec = failing[nid]
        cmd = spec.get("command")
        hidden = spec.get("hidden")

        def fails_in(tree: str) -> bool:
            if cmd:
                code, _ = dispatch._run_accept_cmd(cmd, tree, timeout=60)
                return code != 0
            rep = holdout.run(plan_rel, nid, workspace=tree, actor="integrate")
            for c in rep.get("criteria") or []:
                if str(c.get("id")) == str((hidden or {}).get("id")):
                    return not c.get("ok")
            return True  # the criterion vanished in this tree: treat it as failing

        others = [y for y in selected if y != nid]
        # its own work alone: the base + (its branch, when it has one)
        t = _new_worktree(repo, base_sha, parent)
        try:
            br = by[nid][0]
            if br:
                _merge_branch(repo, t, br)
            fails = fails_in(t)
        finally:
            _drop_worktree(repo, t, False, plan_rel)
        if fails:
            culprits.add(nid)
            detail.append({"node": nid, "command": cmd, "blamed": [nid],
                           "why": "fails on its own branch: its landing was broken, not an interference"})
            continue
        blamed: list[str] = []
        for y in [o for o in others if by[o][0]]:
            yb = by[y][0]
            t = _new_worktree(repo, base_sha, parent)
            try:
                if br:
                    _merge_branch(repo, t, br)
                _merge_branch(repo, t, yb)
                if fails_in(t):
                    blamed.append(y)
            finally:
                _drop_worktree(repo, t, False, plan_rel)
        if blamed:
            culprits |= set(blamed)
            for y in blamed:
                detail.append({"node": nid, "command": cmd, "blamed": [y],
                               "why": f"merging {y}'s work breaks it"})
        else:
            rest = [o for o in others if by[o][0]] or others
            culprits |= set(rest)
            detail.append({"node": nid, "command": cmd, "blamed": sorted(set(rest)),
                           "why": "breaks only when the whole round is combined"})
    return sorted(culprits), detail


def run(plan_rel: str, wave: int | None = None, nodes: list[str] | None = None, *,
        repo: str | None = None, base: str | None = None, workdir: str | None = None,
        timeout: int = 60, keep: bool = False) -> dict:
    """Run the wave's integration and return its report.

    Merges the wave's landed branches into a throwaway worktree at the wave's base, re-runs
    every node's `run:`/`test:` accept command and the node's hidden holdout checks against the
    merged tree, names the culprit(s) of any red result (the node whose work broke a check that
    passed alone), and records the outcome so the next wave is held while the wave is red.

    `repo` defaults to the plan's `repo::` (a local checkout); `base` to the wave's branch-point
    (see `_resolve_base`); `workdir` to a system temp dir (the throwaway worktree is created
    under it); `keep` keeps the throwaway worktree (and its bisection trees are dropped either
    way once the run ends). Returns `{"error": ...}` instead of raising where the run cannot
    start (no local repo, undeterminable base, git failure)."""
    plan = load_plan(svc.VAULT, plan_rel)
    repo = repo or svc._repo(plan) or ""
    if not repo or not os.path.isdir(repo):
        return {"error": "the plan has no local repo to integrate in (repo::)", "plan": plan_rel}
    repo = os.path.expanduser(repo)
    chosen = wave_nodes(plan_rel, wave, nodes)
    if not chosen:
        return {"error": f"round {wave or 1} of {plan_rel} has no tasks to integrate", "plan": plan_rel}
    by = {nid: _branch_of(plan_rel, plan, nid, repo) for nid in chosen}  # nid -> (branch|None, source)
    branches = [b for b, _ in by.values() if b]
    base_branch = None
    try:
        from . import overlays
        base_branch = overlays.plan_base_ref(plan.meta)
    except Exception:  # noqa: BLE001 - a base-branch hint must never block the run
        base_branch = None
    try:
        base_sha = _resolve_base(repo, base, branches, base_branch)
    except (ValueError, RuntimeError, subprocess.SubprocessError) as e:
        return {"error": str(e), "plan": plan_rel, "wave": wave}
    parent = Path(workdir) if workdir else Path(tempfile.gettempdir())
    parent.mkdir(parents=True, exist_ok=True)
    wt = _new_worktree(repo, base_sha, parent)
    outcome, conflicts, merged, failed_all, culprits, detail = None, [], [], [], [], []
    checks: dict = {}
    hidden: dict[str, dict] = {}
    try:
        # merge the wave's branches, in selection order; the first that cannot merge names the conflict
        for nid in chosen:
            br, _src = by[nid]
            if not br:
                continue  # no branch: nothing to merge for it, its checks still run in the tree
            m = _merge_branch(repo, wt, br)
            if m.returncode != 0:
                files = _conflicted_files(wt)
                _git(wt, "merge", "--abort")
                conflicts.append({"node": nid, "branch": br, "files": files,
                                  "tail": (m.stderr or m.stdout).strip()[-_TAIL:]})
                break
            merged.append({"node": nid, "branch": br,
                           "sha": _git(wt, "rev-parse", "HEAD").stdout.strip()})
        if conflicts:
            outcome = "merge_conflict"
            culprits = [c["node"] for c in conflicts]
            detail = [{"node": c["node"], "command": None, "blamed": [c["node"]],
                       "why": f"its branch could not merge into the combined tree; conflicted files: {', '.join(c['files']) or 'unknown'}"}
                      for c in conflicts]
        else:
            # the merged tree stands: re-run the wave's accepts in it, plus the hidden checks
            checks = dispatch.wave_acceptance(plan_rel, wave=wave, nodes=chosen, workspace=wt, timeout=timeout)
            failed = list(checks.get("failed") or [])
            for nid in chosen:
                if holdout.get(plan_rel, nid):
                    hidden[nid] = holdout.run(plan_rel, nid, workspace=wt, actor="integrate")
                    if not hidden[nid].get("ok"):
                        failed.append(nid)
            failed_all = sorted(dict.fromkeys(failed))
            outcome = "regression" if failed_all else "clean"
            if failed_all:
                # One re-runnable failure per failing node, to bisect: its failed accept
                # command (re-run in each bisection tree), or the first failing hidden check —
                # re-evaluated through holdout.run in each tree, which works for file: and test:
                # criteria too (they have no command of their own, but holdout.run re-runs them).
                failing: dict[str, dict] = {}
                for entry in checks.get("nodes") or []:
                    if entry.get("failed_command") and entry["node"] in failed_all:
                        failing[entry["node"]] = {"command": entry["failed_command"], "hidden": None}
                for nid, rep in hidden.items():
                    if nid in failed_all and nid not in failing:
                        for c in rep.get("criteria") or []:
                            if not c.get("ok"):
                                failing[nid] = {"command": None,
                                                "hidden": {"id": str(c.get("id") or ""),
                                                           "kind": str(c.get("kind") or "")}}
                                break
                culprits, detail = _bisect(plan_rel, repo, base_sha, parent, by, chosen, failing)
        clean = outcome == "clean"
        # record it: the same conflict-calibration record the dispatch prediction went into —
        # keyed by the RESOLVED selection, so a re-run of a wave lands on its existing record
        dispatch.record_wave_outcome(plan_rel, wave, chosen, outcome, failed=failed_all,
                                     files=[f for c in conflicts for f in c["files"]], sent=chosen,
                                     integration={"clean": clean, "culprits": culprits,
                                                  "hidden_failed": sorted(n for n, r in hidden.items() if not r.get("ok")),
                                                  "wave_no": wave if isinstance(wave, int) else None,
                                                  "nodes": chosen})
        journal.wave_integrated(plan_rel, dispatch.wave_id(wave, chosen), chosen, clean,
                                culprit=", ".join(culprits) or None,
                                results=[{"node": m["node"], "branch": m["branch"], "sha": m["sha"]} for m in merged]
                                        + [{"node": c["node"], "conflict": True, "files": c["files"]} for c in conflicts],
                                outcome=outcome, base=base_sha)
        return {"plan": plan_rel, "wave": wave, "wave_id": dispatch.wave_id(wave, chosen),
                "base": base_sha, "worktree": wt, "kept": keep,
                "merged": merged, "conflicts": conflicts, "checks": checks, "hidden": hidden,
                "failed": failed_all, "culprits": culprits, "culprit_detail": detail,
                "outcome": outcome, "clean": clean}
    except Exception as e:  # noqa: BLE001 - a git/check failure is a report, not a crash
        return {"error": f"{type(e).__name__}: {e}", "plan": plan_rel, "wave": wave, "worktree": wt, "kept": keep}
    finally:
        _drop_worktree(repo, wt, keep, plan_rel)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m plangraph.integrate",
                                 description="Run a wave's integration: merge its landed branches in a throwaway "
                                             "worktree and re-run every run:/test: accept and the hidden checks.")
    ap.add_argument("plan", help="the plan's vault-relative path")
    ap.add_argument("--wave", type=int, default=None, help="the wave to integrate (default: the whole selection)")
    ap.add_argument("--node", dest="nodes", action="append", default=None, help="an explicit node (repeatable)")
    ap.add_argument("--base", default=None, help="the base revision to merge from (default: the wave's branch point)")
    ap.add_argument("--workdir", default=None, help="where the throwaway worktree goes (default: the system temp dir)")
    ap.add_argument("--timeout", type=int, default=60, help="per-command timeout in seconds")
    ap.add_argument("--keep", action="store_true", help="keep the throwaway worktree")
    args = ap.parse_args(argv)
    out = run(args.plan, wave=args.wave, nodes=args.nodes, base=args.base, workdir=args.workdir,
              timeout=args.timeout, keep=args.keep)
    print(json.dumps(out, indent=2))
    if "error" in out:
        return 2
    return 0 if out["clean"] else 1


if __name__ == "__main__":
    sys.exit(main())
