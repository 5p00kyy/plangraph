"""Truth checks for `workspace:` — the workspace the plan names should be where the work happens.

A plan with `workspace: dir:/home/user/projects/demo-wt/w3` named a folder that did not exist and
`check` said Clean. Now `analyse` errors `workspace-missing` when `workspace: dir:<path>` is
a path that does not exist on this machine, and when a `worktrees:<base>` branch is not in
`repo:` (a `repo:` that is not a local path or does not exist stays quiet — `repo-missing`
already says that, and a remote repo is not a local branch set to look a branch up in).

Adversarial (from the brief): `workspace: worktrees:v2` with branch v2 present gives nothing.
"""
import subprocess

from plangraph.analysis import analyse
from plangraph.model import load_plan


def code(plan, name):
    return [c for c in analyse(plan).checks if c["code"] == name]


def plan_with(tmp_path, workspace=None, repo=None):
    """A one-task plan whose frontmatter carries the given `workspace:` / `repo:` lines."""
    (tmp_path / "P").mkdir(exist_ok=True)
    fm = "type: plan\n"
    if workspace is not None:
        fm += f"workspace: {workspace}\n"
    if repo is not None:
        fm += f"repo: {repo}\n"
    (tmp_path / "P" / "a.md").write_text(f"---\n{fm}---\n# P\n\n## T1\nid:: a\naccept:: run: true\n")
    return load_plan(tmp_path, "P/a.md")


def make_git_repo(tmp_path, branches=()):
    """A local git repo with one commit plus the named branches created at HEAD."""
    repo = tmp_path / "checkout"
    repo.mkdir()

    def run(*args):
        subprocess.run(args, cwd=str(tmp_path), check=True, capture_output=True, text=True)

    run("git", "init", "-q", str(repo))
    (repo / "a.py").write_text("x = 1\n")
    run("git", "-C", str(repo), "add", "a.py")
    run("git", "-C", str(repo), "-c", "user.email=t@t", "-c", "user.name=t",
        "commit", "-q", "-m", "init")
    for b in branches:
        run("git", "-C", str(repo), "branch", b)
    return repo


# ---- dir: ---------------------------------------------------------------------------
def test_missing_dir_errors_and_names_path(tmp_path):
    # the shape: a dir: workspace that does not exist (echoing demo-wt/w3)
    missing = tmp_path / "demo-wt" / "w3"
    plan = plan_with(tmp_path, workspace=f"dir:{missing}")
    got = code(plan, "workspace-missing")
    assert len(got) == 1, got
    c = got[0]
    assert c["severity"] == "error" and c["node"] is None
    assert "does not exist" in c["msg"], c["msg"]
    assert str(missing) in c["msg"], c["msg"]


def test_existing_dir_is_quiet(tmp_path):
    d = tmp_path / "ws"
    d.mkdir()
    assert code(plan_with(tmp_path, workspace=f"dir:{d}"), "workspace-missing") == []


def test_no_workspace_is_quiet(tmp_path):
    repo = tmp_path / "checkout"
    repo.mkdir()
    assert code(plan_with(tmp_path, repo=str(repo)), "workspace-missing") == []


# ---- worktrees: ---------------------------------------------------------------------
def test_worktrees_branch_missing_in_repo_errors(tmp_path):
    make_git_repo(tmp_path)  # only the default branch exists
    repo = tmp_path / "checkout"
    plan = plan_with(tmp_path, workspace="worktrees:feature-x", repo=str(repo))
    got = code(plan, "workspace-missing")
    assert len(got) == 1, got
    c = got[0]
    assert c["severity"] == "error" and c["node"] is None
    assert "feature-x" in c["msg"], c["msg"]
    assert str(repo) in c["msg"], c["msg"]


def test_worktrees_branch_present_gives_nothing(tmp_path):
    # the brief's adversarial case: branch v2 present -> nothing
    make_git_repo(tmp_path, branches=["v2"])
    repo = tmp_path / "checkout"
    assert code(plan_with(tmp_path, workspace="worktrees:v2", repo=str(repo)),
                "workspace-missing") == []


def test_worktrees_no_repo_is_quiet(tmp_path):
    # no repo: to look the branch up in: not a workspace-missing question (dispatch flags it)
    assert code(plan_with(tmp_path, workspace="worktrees:v2"), "workspace-missing") == []


def test_worktrees_remote_repo_is_quiet(tmp_path):
    # a remote (scp-style) repo is not a local path: the branch can't be looked up here
    assert code(plan_with(tmp_path, workspace="worktrees:v2",
                          repo="git@github.com:foo/bar.git"), "workspace-missing") == []


def test_worktrees_missing_repo_path_is_quiet(tmp_path):
    # the repo path does not exist: repo-missing already says that, so workspace stays quiet
    plan = plan_with(tmp_path, workspace="worktrees:v2", repo=str(tmp_path / "nope"))
    assert code(plan, "workspace-missing") == []
    assert code(plan, "repo-missing") != []  # the real signal is repo-missing
