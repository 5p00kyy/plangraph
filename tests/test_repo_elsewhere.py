"""Truth checks for `repo:` — the repo the plan names should be where the work happens.

A plan's `repo:` named a a local checkout while every `run:` line did
`ssh buildbox '...'`, so preview, anchors and landing pointed at the wrong machine and
`check` said Clean. Now `analyse` warns `repo-elsewhere` when at least 3 open tasks all run
over ssh to a host while `repo:` is a local path (the message names the host and points at the
remote-map research), and warns `repo-missing` when `repo:` is a local path that does not exist.

Adversarial (from the brief): a plan with one ssh check among many local ones gets no warning.
"""
from plangraph.analysis import analyse
from plangraph.model import load_plan


def plan_with(tmp_path, repo, tasks):
    """tasks: list of (id, run_command_or_None); each becomes an open `##` task (no status::)."""
    (tmp_path / "P").mkdir(exist_ok=True)
    body = []
    for i, (tid, run) in enumerate(tasks, 1):
        body.append(f"## T{i}\nid:: {tid}\n")
        if run is not None:
            body.append(f"accept:: run: {run}\n")
        body.append("")
    (tmp_path / "P" / "a.md").write_text(f"---\ntype: plan\nrepo: {repo}\n---\n# P\n\n" + "\n".join(body))
    return load_plan(tmp_path, "P/a.md")


def code(plan, name):
    return [c for c in analyse(plan).checks if c["code"] == name]


# ---- repo-elsewhere ---------------------------------------------------------------
def test_all_open_tasks_ssh_warns_and_names_host(tmp_path):
    repo = tmp_path / "checkout"
    repo.mkdir()
    tasks = [
        ("a", "ssh buildbox 'pytest -q'"),
        ("b", "ssh buildbox 'npm test'"),
        ("c", "ssh buildbox 'make check'"),
    ]
    plan = plan_with(tmp_path, str(repo), tasks)
    got = code(plan, "repo-elsewhere")
    assert len(got) == 1, got
    c = got[0]
    assert c["severity"] == "warn" and c["node"] is None
    assert "buildbox" in c["msg"], c["msg"]
    assert "remote-map" in c["msg"], c["msg"]


def test_one_ssh_among_local_checks_gets_no_warning(tmp_path):
    # the brief's adversarial case: one ssh run line among many local ones
    repo = tmp_path / "checkout"
    repo.mkdir()
    tasks = [
        ("a", "ssh buildbox 'pytest -q'"),
        ("b", "pytest -q tests/test_a.py"),
        ("c", "pytest -q tests/test_b.py"),
        ("d", "python -m pytest -q"),
    ]
    assert code(plan_with(tmp_path, str(repo), tasks), "repo-elsewhere") == []


def test_two_ssh_tasks_is_not_enough(tmp_path):
    repo = tmp_path / "checkout"
    repo.mkdir()
    tasks = [
        ("a", "ssh buildbox 'pytest -q'"),
        ("b", "ssh buildbox 'npm test'"),
    ]
    assert code(plan_with(tmp_path, str(repo), tasks), "repo-elsewhere") == []


def test_ssh_run_lines_without_local_repo_get_no_warning(tmp_path):
    # repo is a remote (scp-style) git URL: not a local path, so the check never fires
    tasks = [
        ("a", "ssh buildbox 'pytest -q'"),
        ("b", "ssh buildbox 'npm test'"),
        ("c", "ssh buildbox 'make check'"),
    ]
    plan = plan_with(tmp_path, "git@github.com:foo/bar.git", tasks)
    assert code(plan, "repo-elsewhere") == []


def test_no_run_lines_is_quiet(tmp_path):
    repo = tmp_path / "checkout"
    repo.mkdir()
    assert code(plan_with(tmp_path, str(repo), [("a", None), ("b", None), ("c", None)]),
                "repo-elsewhere") == []


def test_each_host_is_named_when_they_differ(tmp_path):
    repo = tmp_path / "checkout"
    repo.mkdir()
    tasks = [
        ("a", "ssh hostb 'pytest -q'"),
        ("b", "ssh hosta 'npm test'"),
        ("c", "ssh hostb 'make check'"),
    ]
    got = code(plan_with(tmp_path, str(repo), tasks), "repo-elsewhere")
    assert len(got) == 1, got
    assert "hostb" in got[0]["msg"] and "hosta" in got[0]["msg"], got[0]["msg"]


def test_ssh_user_at_host_names_the_host_not_the_user(tmp_path):
    # review round 1: `ssh alice@buildbox ...` must report the host, not the user
    repo = tmp_path / "checkout"
    repo.mkdir()
    tasks = [
        ("a", "ssh alice@buildbox 'pytest -q'"),
        ("b", "ssh alice@buildbox 'npm test'"),
        ("c", "ssh alice@buildbox 'make check'"),
    ]
    got = code(plan_with(tmp_path, str(repo), tasks), "repo-elsewhere")
    assert len(got) == 1, got
    assert "buildbox" in got[0]["msg"], got[0]["msg"]
    assert "alice" not in got[0]["msg"], got[0]["msg"]


def test_user_at_and_plain_form_are_the_same_host(tmp_path):
    repo = tmp_path / "checkout"
    repo.mkdir()
    tasks = [
        ("a", "ssh alice@buildbox 'pytest -q'"),
        ("b", "ssh buildbox 'npm test'"),
        ("c", "ssh buildbox 'make check'"),
    ]
    got = code(plan_with(tmp_path, str(repo), tasks), "repo-elsewhere")
    assert len(got) == 1, got
    assert "buildbox" in got[0]["msg"] and "alice" not in got[0]["msg"], got[0]["msg"]


def test_ssh_with_options_fails_safe_to_local(tmp_path):
    # `ssh -o ... host`: the option hides the host, so the line counts as local —
    # no false warning (the safe direction)
    repo = tmp_path / "checkout"
    repo.mkdir()
    tasks = [
        ("a", "ssh -o BatchMode=yes buildbox 'pytest -q'"),
        ("b", "pytest -q tests/test_a.py"),
        ("c", "pytest -q tests/test_b.py"),
    ]
    assert code(plan_with(tmp_path, str(repo), tasks), "repo-elsewhere") == []


# ---- repo-missing -----------------------------------------------------------------
def test_missing_local_repo_warns(tmp_path):
    plan = plan_with(tmp_path, str(tmp_path / "does-not-exist"), [("a", "pytest -q")])
    got = code(plan, "repo-missing")
    assert len(got) == 1, got
    c = got[0]
    assert c["severity"] == "warn" and c["node"] is None
    assert "does-not-exist" in c["msg"], c["msg"]
    # it is a local path that is absent, not all-ssh: repo-elsewhere stays quiet
    assert code(plan, "repo-elsewhere") == []


def test_existing_local_repo_is_quiet(tmp_path):
    repo = tmp_path / "checkout"
    repo.mkdir()
    assert code(plan_with(tmp_path, str(repo), [("a", "pytest -q")]), "repo-missing") == []


def test_remote_url_repo_is_never_reported_missing(tmp_path):
    # a remote URL is not a local path: existence can't be (and isn't) checked
    plan = plan_with(tmp_path, "git@github.com:foo/bar.git", [("a", "pytest -q")])
    assert code(plan, "repo-missing") == []


def test_no_repo_is_quiet(tmp_path):
    # no repo: line at all — nothing to check
    (tmp_path / "P").mkdir(exist_ok=True)
    (tmp_path / "P" / "a.md").write_text(
        "---\ntype: plan\n---\n# P\n\n## T1\nid:: a\naccept:: run: true\n")
    plan = load_plan(tmp_path, "P/a.md")
    assert code(plan, "repo-missing") == []
    assert code(plan, "repo-elsewhere") == []
