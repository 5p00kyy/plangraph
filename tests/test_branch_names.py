"""A card's branch is named the way a person names one: `<type>/<task id>`, e.g. `fix/landing-lock`.

`branch_for` names it — the task's own `type::`, else a guess — appending `-2`, `-3`, ... when the
repo already holds that name for another task or plan. `branch_of` reads the name back from the
journal, where dispatch records it, so a rework reuses it and a pull request keeps its branch name
for good. Real temp git repos and real journal files, no mocks of git (same style as
test_card_worktree_setup.py and test_base_diff.py).
"""
import json
import subprocess

import pytest

from plangraph import dispatch, journal, model, service

PLAN = "P/Plan.md"


def git(d, *a):
    r = subprocess.run(["git", "-C", str(d), "-c", "user.email=t@t", "-c", "user.name=t", *a],
                       capture_output=True, text=True)
    assert r.returncode == 0, (a, r.stderr)
    return r.stdout.strip()


@pytest.fixture
def repo(tmp_path):
    r = tmp_path / "repo"
    r.mkdir()
    git(r, "init", "-q", "-b", "main")
    (r / "a.py").write_text("A = 1\n")
    git(r, "add", "-A")
    git(r, "commit", "-qm", "one")
    return r


@pytest.fixture(autouse=True)
def journal_to_tmp(tmp_path, monkeypatch):
    """A journal dir of this test's own: a plan path reused across tests must not see another's entries."""
    monkeypatch.setenv("PLANGRAPH_JOURNAL_DIR", str(tmp_path / "journal"))


def parse(tmp_path, title, fields, rel=PLAN, node_id="landing-lock"):
    """Write a real plan file and hand back the parsed node, so `type::`/`code::` read as in a plan."""
    vault = tmp_path / "vault"
    p = vault / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(f"---\ntype: plan\n---\n# Plan\n\n## {title}\nid:: {node_id}\n{fields}\n")
    return model.load_plan(vault, rel).nodes[node_id]


def node(tmp_path, fields, title="Landing lock"):
    return parse(tmp_path, title, fields)


# ------------------------------------------------------------------ branch_for --
def test_the_type_field_names_the_branch(tmp_path):
    assert dispatch.branch_for(node(tmp_path, "type:: fix")) == "fix/landing-lock"
    assert dispatch.branch_for(node(tmp_path, "type:: docs\ncode:: src/app.py")) == "docs/landing-lock"


@pytest.mark.parametrize("t", dispatch.BRANCH_TYPES)
def test_every_known_type_is_used(tmp_path, t):
    assert dispatch.branch_for(node(tmp_path, f"type:: {t}")) == f"{t}/landing-lock"


def test_all_markdown_or_docs_files_are_docs(tmp_path):
    assert dispatch.branch_for(node(tmp_path, "code:: docs/roles.md")) == "docs/landing-lock"
    assert dispatch.branch_for(node(tmp_path, "code:: docs/a.md\ncode:: README.md")) == "docs/landing-lock"


def test_all_test_files_are_test(tmp_path):
    assert dispatch.branch_for(node(tmp_path, "code:: tests/test_x.py")) == "test/landing-lock"
    assert dispatch.branch_for(node(tmp_path, "code:: tests/a.py\ncode:: tests/b.py")) == "test/landing-lock"


@pytest.mark.parametrize("title", ["Fix the lock", "Stop sending twice", "Never send twice",
                                   "No card without a branch", "Do not send twice"])
def test_a_fixing_title_is_fix(tmp_path, title):
    assert dispatch.branch_for(parse(tmp_path, title, "code:: src/app.py")) == "fix/landing-lock"


@pytest.mark.parametrize("title", ["Notes about the lock", "Nothing to see"])
def test_a_title_that_only_starts_with_the_letters_is_not_fix(tmp_path, title):
    assert dispatch.branch_for(parse(tmp_path, title, "code:: src/app.py")) == "feat/landing-lock"


def test_anything_else_is_feat(tmp_path):
    assert dispatch.branch_for(node(tmp_path, "code:: src/app.py")) == "feat/landing-lock"
    assert dispatch.branch_for(node(tmp_path, "code:: docs/a.md\ncode:: src/app.py")) == "feat/landing-lock"


def test_a_bogus_type_falls_back_to_the_guess(tmp_path):
    assert dispatch.branch_for(node(tmp_path, "type:: bogus\ncode:: src/app.py")) == "feat/landing-lock"
    assert dispatch.branch_for(node(tmp_path, "type:: bogus\ncode:: docs/roles.md")) == "docs/landing-lock"
    assert dispatch.branch_for(parse(tmp_path, "Fix the lock", "type:: bogus\ncode:: src/app.py")) == "fix/landing-lock"


def test_a_name_the_repo_already_holds_gets_a_suffix(tmp_path, repo):
    n = node(tmp_path, "code:: src/app.py")
    assert dispatch.branch_for(n, str(repo)) == "feat/landing-lock"
    git(repo, "branch", "feat/landing-lock")
    assert dispatch.branch_for(n, str(repo)) == "feat/landing-lock-2"
    git(repo, "branch", "feat/landing-lock-2")
    assert dispatch.branch_for(n, str(repo)) == "feat/landing-lock-3"


def test_names_taken_in_this_run_are_skipped_too(tmp_path):
    n = node(tmp_path, "code:: src/app.py")
    assert dispatch.branch_for(n, "", {"feat/landing-lock"}) == "feat/landing-lock-2"


# ------------------------------------------------------------------- branch_of --
def test_branch_of_is_none_for_a_card_sent_before_this_change(tmp_path):
    journal.card_dispatched(PLAN, "landing-lock", "t_1")               # no branch recorded
    assert dispatch.branch_of(PLAN, "landing-lock") is None


def test_branch_of_returns_the_newest_branch(tmp_path):
    journal.card_dispatched(PLAN, "landing-lock", "t_1", branch="feat/landing-lock")
    assert dispatch.branch_of(PLAN, "landing-lock") == "feat/landing-lock"
    journal.card_dispatched(PLAN, "landing-lock", "t_2", branch="fix/landing-lock")   # sent twice
    assert dispatch.branch_of(PLAN, "landing-lock") == "fix/landing-lock"


def test_branch_of_skips_a_later_entry_that_names_no_branch(tmp_path):
    """A review card is dispatched for the same task after the build and names no branch of its own."""
    journal.card_dispatched(PLAN, "landing-lock", "t_1", branch="feat/landing-lock")
    journal.card_dispatched(PLAN, "landing-lock", "t_2", role="review")
    assert dispatch.branch_of(PLAN, "landing-lock") == "feat/landing-lock"


def test_branch_of_ignores_another_task_and_another_plan(tmp_path):
    journal.card_dispatched(PLAN, "other-task", "t_1", branch="feat/other-task")
    journal.card_dispatched("P/Other.md", "landing-lock", "t_2", branch="fix/landing-lock")
    assert dispatch.branch_of(PLAN, "landing-lock") is None


# ------------------------------------------------------------------- dispatch --
def hermes_env(tmp_path, monkeypatch, repo, vault, plans):
    from plangraph import overlays, registry
    for rel in plans:
        p = vault / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(f"---\ntype: plan\nrepo: {repo}\nworkspace: worktrees:main\n---\n# Demo\n\n"
                     f"## Landing lock\nid:: landing-lock\ncode:: a.py\naccept:: run: true\n")
    home = tmp_path / "hermes"
    for cfg in ("config.yaml", "profiles/builder/config.yaml"):
        f = home / cfg
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text("model: {default: m, provider: lan}\n")
    (home / "kanban" / "boards" / "plans").mkdir(parents=True)
    monkeypatch.setattr(registry, "HERMES", home)
    monkeypatch.setattr(overlays, "HERMES", home)
    monkeypatch.setattr(service, "VAULT", vault)
    monkeypatch.setattr(dispatch, "_hermes", lambda *a, timeout=60, input=None: type(
        "R", (), {"returncode": 0, "stdout": json.dumps({"id": "t_00000001"}), "stderr": ""})())


def test_dispatch_cuts_and_records_a_person_named_branch(tmp_path, monkeypatch, repo):
    vault = tmp_path / "vault"
    hermes_env(tmp_path, monkeypatch, repo, vault, [PLAN])
    r = dispatch.dispatch(PLAN, "plans", "builder", dry_run=False, hold=True)
    assert not r["errors"], r["errors"]
    ev = journal.read_entries(PLAN, kinds=["card.dispatched"])
    assert ev[-1]["branch"] == "feat/landing-lock"
    assert git(repo, "for-each-ref", "--format=%(refname:short)", "refs/heads/feat/landing-lock") == "feat/landing-lock"
    assert dispatch.branch_of(PLAN, "landing-lock") == "feat/landing-lock"


def test_two_plans_with_one_task_id_get_different_branches(tmp_path, monkeypatch, repo):
    vault = tmp_path / "vault"
    hermes_env(tmp_path, monkeypatch, repo, vault, ["P/A.md", "P/B.md"])
    ra = dispatch.dispatch("P/A.md", "plans", "builder", dry_run=False, hold=True)
    rb = dispatch.dispatch("P/B.md", "plans", "builder", dry_run=False, hold=True)
    assert not ra["errors"] and not rb["errors"], (ra["errors"], rb["errors"])
    a = journal.read_entries("P/A.md", kinds=["card.dispatched"])[-1]["branch"]
    b = journal.read_entries("P/B.md", kinds=["card.dispatched"])[-1]["branch"]
    assert a == "feat/landing-lock" and b == "feat/landing-lock-2"


def test_a_rework_keeps_the_branch_name(tmp_path, monkeypatch, repo):
    """The task is sent again; its branch already exists and is recorded, so the name is reused."""
    vault = tmp_path / "vault"
    hermes_env(tmp_path, monkeypatch, repo, vault, [PLAN])
    assert not dispatch.dispatch(PLAN, "plans", "builder", dry_run=False, hold=True)["errors"]
    p = vault / PLAN
    p.write_text("\n".join(ln for ln in p.read_text().splitlines() if not ln.strip().startswith("card::")) + "\n")
    r2 = dispatch.dispatch(PLAN, "plans", "builder", dry_run=False, hold=True)
    assert not r2["errors"], r2["errors"]
    assert [e["branch"] for e in journal.read_entries(PLAN, kinds=["card.dispatched"])] == \
        ["feat/landing-lock", "feat/landing-lock"]
    assert git(repo, "for-each-ref", "--format=%(refname:short)", "refs/heads/feat/landing-lock-2") == ""   # never bumped
