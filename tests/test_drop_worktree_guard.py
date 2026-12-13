"""The two throwaway worktree removals are guarded by the factory's /proc check.

`integrate._drop_worktree` (the wave integration run's throwaway tree) and `cigate._drop_copy` (the CI gate's
throwaway copy) both run the plan's own commands inside the folder they remove, so a process still working there
must not lose its working directory under it: the removal is skipped and journaled as `factory.kept_copy`
(`where` naming the site). A folder nobody is working in is still removed, and `keep=True` still returns without
touching anything.

Everything here is local: a scratch vault, a scratch journal dir and a throwaway git repo in tmp. No live vault,
no live journal, no dispatch. The process that keeps a folder is a real `sleep` whose cwd is the folder, so the
check reads it the way it reads any other process (`/proc/<pid>/cwd`).
"""
import json
import os
import shutil
import signal
import subprocess
import time
from pathlib import Path

import pytest

from plangraph import cigate, dispatch, factory, integrate, journal, model, service

REL = "Projects/WaveLab/Plan.md"
CI_REL = "Projects/Demo/Plan.md"
CI_PLAN = """---
type: plan
repo: {repo}
workspace: worktrees:master
ci_check: {ci}
---
# Demo

## Mine
status:: done
code:: a.txt
accept:: run: true
"""


def _git(d, *a):
    r = subprocess.run(["git", "-C", str(d), "-c", "user.email=t@t", "-c", "user.name=t", *a],
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stderr or r.stdout
    return r.stdout.strip()


def _git_quiet(d, *a):
    return subprocess.run(["git", "-C", str(d), *a], capture_output=True, text=True)


def _worktree_add(repo, wt, ref="HEAD"):
    _git(repo, "worktree", "add", "--detach", "--quiet", str(wt), ref)


def _worktrees(repo) -> list[str]:
    """Every worktree git has registered for `repo`, by resolved path, the repo itself included."""
    out = []
    for line in _git(repo, "worktree", "list", "--porcelain").splitlines():
        if line.startswith("worktree "):
            out.append(str(Path(line[len("worktree "):]).resolve()))
    return out


def _registered(repo, wt) -> bool:
    return str(Path(wt).resolve()) in _worktrees(repo)


def _sleep_in(path, env):
    """A real process working in `path`: `sleep` started with its cwd there. Waits until the check can see it."""
    p = subprocess.Popen(["sleep", "120"], cwd=str(path), stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    env["procs"].append(p)
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline and p.pid not in factory.procs_in(path):
        time.sleep(0.05)
    assert p.pid in factory.procs_in(path), "the sleep's cwd never showed up in the folder"
    return p


def _pids_working_under(prefix: str) -> list[int]:
    """Every pid whose cwd is `prefix` or under it - read straight from /proc, so a cwd whose directory has
    already been deleted (`<path> (deleted)`) still matches, which `factory.procs_in` cannot (it resolves the
    path). Test cleanup only."""
    out: list[int] = []
    for d in Path("/proc").iterdir():
        if not d.name.isdigit():
            continue
        try:
            cwd = os.readlink(d / "cwd")
        except OSError:
            continue
        if cwd == prefix or cwd.startswith(prefix.rstrip("/") + "/") or cwd.startswith(prefix.rstrip("/") + " ("):
            out.append(int(d.name))
    return out


def _events(rel) -> list[dict]:
    f = journal.plan_file(rel)
    if not f.is_file():
        return []
    return [json.loads(ln) for ln in f.read_text().splitlines() if ln.strip()]


def _kept(rel) -> list[dict]:
    return [e for e in _events(rel) if e.get("kind") == "factory.kept_copy"]


def _ci_path(env, tag) -> str:
    return os.path.join(os.path.dirname(os.path.abspath(str(env["repo"]))), dispatch.WORKTREE_DIR,
                        cigate.WORKTREE_PARENT, tag)


def _ci_plan(env, ci) -> model.Plan:
    d = env["vault"] / "Projects" / "Demo"
    d.mkdir(parents=True, exist_ok=True)
    (d / "Plan.md").write_text(CI_PLAN.format(repo=env["repo"], ci=ci))
    return model.load_plan(env["vault"], CI_REL)


def _plan(env, body):
    text = f"""---
type: plan
project: WaveLab
workspace: worktrees:master
repo: {env['repo']}
---
# Wave lab

{body}"""
    d = env["vault"] / "Projects" / "WaveLab"
    d.mkdir(parents=True, exist_ok=True)
    (d / "Plan.md").write_text(text)


def _branch(repo, name, files):
    """Cut `name` off master and commit `files` {relpath: content} on it."""
    _git(repo, "checkout", "-q", "-b", name, "master")
    for rel, content in files.items():
        p = repo / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", name)
    _git(repo, "checkout", "-q", "master")


@pytest.fixture()
def env(tmp_path, monkeypatch):
    journal_dir = tmp_path / "journal"
    journal_dir.mkdir()
    vault = tmp_path / "vault"
    vault.mkdir()
    (vault / ".plangraph-scratch").write_text("scratch\n")
    holdout_dir = tmp_path / "holdout"
    holdout_dir.mkdir()
    monkeypatch.setattr(service, "VAULT", vault)
    monkeypatch.setenv("PLANGRAPH_VAULT", str(vault))
    monkeypatch.setenv("PLANGRAPH_JOURNAL_DIR", str(journal_dir))
    monkeypatch.setenv("PLANGRAPH_HOLDOUT_DIR", str(holdout_dir))
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "master")
    (repo / "a.txt").write_text("A\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "base")
    _git(repo, "branch", "card")
    _git(repo, "checkout", "-q", "card")
    (repo / "a.txt").write_text("A\ncard\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "card work")
    _git(repo, "checkout", "-q", "master")
    e = {"tmp": tmp_path, "repo": repo, "vault": vault, "journal": journal_dir, "procs": []}
    yield e
    # whatever the guard deliberately left behind: stop the processes first, then the folders. The /proc scan
    # (not just `procs_in`) also catches a process whose folder the PRE-FIX removal deleted under it, so a
    # negative-control run leaks nothing either.
    for p in e["procs"]:
        p.kill()
    for pid in _pids_working_under(str(e["tmp"])):
        if pid != os.getpid():
            try:
                os.kill(pid, signal.SIGKILL)
            except OSError:
                pass
    for p in e["procs"]:
        p.wait()
    for wt in [w for w in _worktrees(repo) if w != str(repo.resolve())]:
        _git_quiet(repo, "worktree", "remove", "--force", wt)
        shutil.rmtree(wt, ignore_errors=True)
    _git_quiet(repo, "worktree", "prune")


# ---- the integration run's throwaway worktree --------------------------------------------------

def test_drop_worktree_leaves_a_tree_a_process_is_working_in(env):
    wt = env["tmp"] / "integrate-tree"
    _worktree_add(env["repo"], wt)
    p = _sleep_in(wt, env)
    pids = integrate._drop_worktree(str(env["repo"]), str(wt), False, REL)
    assert p.pid in pids
    # the directory is in place, and git still knows the worktree
    assert os.path.isdir(wt)
    assert _registered(env["repo"], wt)
    kept = _kept(REL)
    assert len(kept) == 1
    assert kept[0]["where"] == "integration"
    assert kept[0]["worktree"] == str(wt)
    assert kept[0]["pids"] == [p.pid] and kept[0]["processes"] == 1


def test_drop_worktree_keep_true_returns_without_touching_anything(env):
    wt = env["tmp"] / "kept-tree"
    _worktree_add(env["repo"], wt)
    assert integrate._drop_worktree(str(env["repo"]), str(wt), True) == []
    assert os.path.isdir(wt)
    assert _registered(env["repo"], wt)
    assert _events(REL) == []          # nothing was consulted, so nothing was journaled


def test_drop_worktree_removes_a_tree_nobody_is_working_in(env):
    wt = env["tmp"] / "free-tree"
    _worktree_add(env["repo"], wt)
    assert integrate._drop_worktree(str(env["repo"]), str(wt), False, REL) == []
    assert not os.path.isdir(wt)
    assert not _registered(env["repo"], wt)
    assert _events(REL) == []


def test_the_integration_run_keeps_its_own_tree_when_a_check_leaves_a_process_in_it(env):
    # the node's accept line backgrounds a process, the way a real check that starts a server does
    _branch(env["repo"], "feat/a", {"src/a.py": "alpha\n"})
    _plan(env, """## Alpha
status:: done
code:: src/a.py
branch:: feat/a
accept:: run: sleep 120 >/dev/null 2>&1 &
""")
    out = integrate.run(REL, wave=1, nodes=["alpha"], workdir=str(env["tmp"] / "wt"))
    assert out["clean"] is True
    assert out["checks"]["passed"] == ["alpha"]
    # the run is over, but its throwaway tree is still there and the keep is on the journal
    assert os.path.isdir(out["worktree"])
    assert _registered(env["repo"], out["worktree"])
    kept = _kept(REL)
    assert kept and kept[0]["where"] == "integration" and kept[0]["worktree"] == out["worktree"]


# ---- the CI gate's throwaway copy ---------------------------------------------------------------

def test_ci_copy_is_removed_when_no_process_is_running_in_it(env):
    plan = _ci_plan(env, "true")
    res = cigate.check_merged(plan, str(env["repo"]), "master", "card", "guard-free")
    assert res and res["ok"] is True and [s["cmd"] for s in res["steps"]] == ["true"]
    path = _ci_path(env, "guard-free")
    assert not os.path.isdir(path)
    assert not _registered(env["repo"], path)
    assert _kept(CI_REL) == []


def test_ci_copy_is_kept_when_a_process_is_working_in_it(env):
    # the CI step leaves a process behind in the copy: the check itself passes, the copy stays
    plan = _ci_plan(env, "sleep 120 >/dev/null 2>&1 &")
    res = cigate.check_merged(plan, str(env["repo"]), "master", "card", "guard-busy")
    assert res and res["ok"] is True
    path = _ci_path(env, "guard-busy")
    assert os.path.isdir(path)
    assert _registered(env["repo"], path)
    kept = _kept(CI_REL)
    assert kept and kept[0]["where"] == "ci" and kept[0]["worktree"] == path
    assert kept[0]["processes"] >= 1
