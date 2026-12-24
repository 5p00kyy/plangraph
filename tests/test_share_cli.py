"""Tests for sharing a plan: putting it on a repository's `plan` branch, and opening one someone shared."""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from plangraph import sharing, shared
from plangraph.model import sha
from tests import two_people as bench
from tests.two_people import two_people  # noqa: F401  (fixture re-export)

REL = "Projects/App.md"


def _plan_text(repo: str, *, board: str = "bo-board", autonomy: str = "shadow", extra_body: str = "") -> str:
    return (
        "---\n"
        "type: plan\n"
        "project: Demo\n"
        f"repo: {repo}\n"
        f"board: {board}\n"
        "reviewer: reviewer\n"
        f"autonomy: {autonomy}\n"
        "workspace: worktrees:shared\n"
        "test: env -u PYTHONPATH .venv/bin/python -m pytest -q\n"
        "---\n"
        "# App plan\n"
        "\n"
        "A demo plan.\n"
        "\n"
        "## First step\n"
        "id:: first\n"
        "status:: next\n"
        "card:: t_alice1\n"
        "worktree:: /srv/alice/wt/first\n"
        "size:: S\n"
        "\n"
        "## Second step\n"
        "id:: second\n"
        "status:: next\n"
        "owner:: you\n"
        "\n"
        "## Third step\n"
        "id:: third\n"
        "status:: done\n"
        "owner:: you\n"
        f"{extra_body}"
    )


def _git(cwd: Path, *args: str, env: dict[str, str] | None = None) -> str:
    r = subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True, env=env, timeout=120)
    assert r.returncode == 0, f"git {' '.join(args)} failed in {cwd}:\n{r.stderr}"
    return r.stdout.strip()


def _git_raw(cwd: Path, *args: str, env: dict[str, str] | None = None) -> str:
    r = subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True, env=env, timeout=120)
    assert r.returncode == 0, f"git {' '.join(args)} failed in {cwd}:\n{r.stderr}"
    return r.stdout


def _seed_plan(origin: Path, tmp_path: Path, text: str) -> None:
    """Put a `plan` branch holding only PLAN.md on the bare origin, beside its `dev` branch."""
    home = tmp_path / "seed-home"
    home.mkdir(exist_ok=True)
    env = bench._setup_env(home)
    seed = tmp_path / "plan-seed"
    _git(tmp_path, "clone", "-q", str(origin), str(seed), env=env)
    _git(seed, "checkout", "-q", "--orphan", shared.BRANCH, env=env)
    _git(seed, "rm", "-qrf", ".", env=env)
    (seed / shared.FILE).write_text(text, encoding="utf-8")
    _git(seed, "add", shared.FILE, env=env)
    _git(seed, "-c", "user.name=seed", "-c", "user.email=seed@example.com",
         "commit", "-qm", "Start the plan", env=env)
    _git(seed, "push", "-q", "origin", f"{shared.BRANCH}:{shared.BRANCH}", env=env)


def _origin_text(origin: Path, tmp_path: Path) -> str:
    return _git_raw(origin, "show", f"{shared.BRANCH}:{shared.FILE}", env=bench._setup_env(tmp_path / "ro-home"))


def _put(person, rel: str, text: str) -> Path:
    p = person.vault / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")
    return p


def _state_dir(person) -> Path:
    return Path(person.env["XDG_STATE_HOME"]) / "plangraph"


def _shared_json(person) -> dict:
    p = _state_dir(person) / "shared.json"
    return json.loads(p.read_text(encoding="utf-8")) if p.is_file() else {}


def _notes(person, rel: str) -> dict:
    p = _state_dir(person) / "shared" / (hashlib.sha1(rel.encode("utf-8")).hexdigest()[:12] + ".json")
    return json.loads(p.read_text(encoding="utf-8")) if p.is_file() else {}


def _json(out: str) -> dict:
    for line in reversed(out.strip().splitlines()):
        if line.startswith("JSON"):
            return json.loads(line[4:])
    raise AssertionError(f"no JSON line in output:\n{out}")


def _share(person, rel: str = REL) -> dict:
    return _json(person.run(
        "import json\n"
        "from plangraph import sharing\n"
        "from plangraph.ops import OpError\n"
        "try:\n"
        f"    r = sharing.share({rel!r})\n"
        "    print('JSON' + json.dumps({'ok': True, 'result': r}))\n"
        "except OpError as e:\n"
        "    print('JSON' + json.dumps({'ok': False, 'error': str(e)}))\n"
    ))


def _open(person, repo: str, checkout: str = "") -> dict:
    return _json(person.run(
        "import json\n"
        "from plangraph import sharing\n"
        "from plangraph.ops import OpError\n"
        "try:\n"
        f"    r = sharing.open_shared({repo!r}, {checkout!r})\n"
        "    print('JSON' + json.dumps({'ok': True, 'result': r}))\n"
        "except OpError as e:\n"
        "    print('JSON' + json.dumps({'ok': False, 'error': str(e)}))\n"
    ))


def _cli(person, argv: list[str]) -> dict:
    return _json(person.run(
        "import io, json, sys\n"
        "from plangraph import cli\n"
        "buf = io.StringIO()\n"
        "real = sys.stdout\n"
        "sys.stdout = buf\n"
        "try:\n"
        f"    code = cli.main({argv!r})\n"
        "finally:\n"
        "    sys.stdout = real\n"
        "print('JSON' + json.dumps({'code': code, 'out': buf.getvalue()}))\n"
    ))


def _load(person, rel: str) -> dict:
    return _json(person.run(
        "import json\n"
        "from plangraph import model, settings\n"
        f"p = model.load_plan(settings.plans_dir(), {rel!r})\n"
        "print('JSON' + json.dumps({'meta': p.meta, 'nodes': {n.id: n.fields for n in p.nodes.values()}}))\n"
    ))


def _apply(person, rel: str, ops_: list[dict]) -> dict:
    return _json(person.run(
        "import json\n"
        "from plangraph import service\n"
        f"ops_ = {ops_!r}\n"
        "try:\n"
        f"    r = service.apply({rel!r}, ops_, actor='cli')\n"
        "    print('JSON' + json.dumps({'ok': True, 'written': r.get('written'), 'revision': r.get('revision')}))\n"
        "except Exception as e:\n"
        "    print('JSON' + json.dumps({'ok': False, 'type': type(e).__name__, 'error': str(e)}))\n"
    ))


def _set_config(person, **values) -> None:
    person.config.write_text("".join(f"{k}: {json.dumps(str(v))}\n" for k, v in values.items()), encoding="utf-8")


@pytest.fixture
def bench_plan(two_people):  # noqa: F811
    return two_people


# ---------------------------------------------------------------- names, urls and repository keys

@pytest.mark.parametrize("url,target", [
    ("https://github.com/alice/demo.git", "alice/demo"),
    ("https://github.com/alice/demo", "alice/demo"),
    ("git@github.com:alice/demo.git", "alice/demo"),
    ("ssh://git@github.com/alice/demo.git", "alice/demo"),
    ("https://example.test/alice/demo.git", "https://example.test/alice/demo.git"),
    ("/srv/bo/code/demo.git", "/srv/bo/code/demo.git"),
])
def test_open_target_is_owner_repo_for_github_and_the_url_otherwise(url, target):
    assert sharing._open_target(url) == target


@pytest.mark.parametrize("url,target", [
    ("https://user:TOKEN@example.test/alice/demo.git", "https://example.test/alice/demo.git"),
    ("https://TOKEN@example.test:8443/alice/demo.git", "https://example.test:8443/alice/demo.git"),
    ("https://user:TOKEN@github.com/alice/demo.git", "alice/demo"),
    ("https://user:TOKEN@example.test", "https://example.test"),
    ("ssh://user:secret@example.test/alice/demo.git", "ssh://user@example.test/alice/demo.git"),
])
def test_open_target_never_prints_a_user_name_or_token(url, target):
    assert sharing._open_target(url) == target


def test_scrub_strips_http_user_info_and_ssh_passwords_but_keeps_the_ssh_user():
    assert sharing._scrub("at https://user:TOKEN@example.test/a/demo.git.") == "at https://example.test/a/demo.git."
    assert sharing._scrub("at ssh://user:secret@example.test/a/demo.git.") == "at ssh://user@example.test/a/demo.git."
    assert sharing._scrub("at ssh://git@github.com/a/demo.git.") == "at ssh://git@github.com/a/demo.git."


@pytest.mark.parametrize("url,name", [
    ("https://github.com/alice/demo.git", "demo"),
    ("git@github.com:alice/demo.git", "demo"),
    ("alice/demo", "demo"),
    ("/srv/bo/code/demo.git", "demo"),
    ("file:///srv/bo/code/demo", "demo"),
])
def test_repo_name_is_the_last_part_without_git(url, name):
    assert sharing._repo_name(url) == name


def test_two_spellings_of_the_same_remote_compare_equal():
    assert sharing._repo_key("https://github.com/Alice/Demo.git") == sharing._repo_key("git@github.com:alice/demo")
    assert sharing._repo_key("/srv/bo/code/demo.git") == sharing._repo_key("/srv/bo/code/./demo.git")
    assert sharing._repo_key("https://github.com/alice/demo") != sharing._repo_key("https://github.com/alice/other")


# ---------------------------------------------------------------- share

def test_share_puts_the_plan_on_a_new_plan_branch_holding_only_plan_md(bench_plan, tmp_path):
    alice, _bo, origin = bench_plan
    text = _plan_text(str(alice.repo))
    path = _put(alice, REL, text)

    res = _share(alice)
    assert res["ok"], res
    r = res["result"]
    assert r["rel"] == REL
    assert r["url"] == str(origin)
    assert r["target"] == str(origin)
    assert r["branch"] == "plan" and r["file"] == "PLAN.md"
    assert r["owner_you"] == [{"id": "second", "title": "Second step"}]
    assert r["moved"]["meta"] == ["autonomy", "board", "repo", "reviewer"]
    assert r["moved"]["nodes"] == {"first": ["card", "worktree"]}

    # The branch is new, empty of code and holds only PLAN.md.
    assert _git(origin, "ls-tree", "-r", "--name-only", "plan") == "PLAN.md"
    assert _git(origin, "rev-list", "--count", "plan") == "1"
    assert _git(origin, "show", "-s", "--format=%P", "plan") == ""
    assert "README.md" in _git(origin, "ls-tree", "-r", "--name-only", "dev")

    shared_text = _origin_text(origin, tmp_path)
    assert "type: plan" in shared_text
    assert "project: Demo" in shared_text
    assert "workspace: worktrees:shared" in shared_text
    assert "test: env -u PYTHONPATH" in shared_text
    assert "A demo plan." in shared_text
    for key in ("repo:", "board:", "reviewer:", "autonomy:"):
        assert f"\n{key}" not in shared_text, f"{key} stayed in the shared text"
    assert "card::" not in shared_text
    assert "worktree::" not in shared_text
    assert "owner:: you" not in shared_text
    assert "## First step" in shared_text and "## Third step" in shared_text

    # The plan file is now the shared text, and the local values are in the local notes.
    assert path.read_text(encoding="utf-8") == shared_text
    raw = _shared_json(alice)[REL]
    assert raw["url"] == str(origin)
    assert raw["seen"] == sha(shared_text)
    notes = _notes(alice, REL)
    assert notes["meta"] == {"repo": str(alice.repo), "board": "bo-board", "reviewer": "reviewer",
                             "autonomy": "shadow"}
    assert notes["nodes"] == {"first": {"card": "t_alice1", "worktree": "/srv/alice/wt/first"}}

    # Read back on the sharer's machine: the local values still show.
    loaded = _load(alice, REL)
    assert loaded["meta"]["repo"] == str(alice.repo)
    assert loaded["meta"]["board"] == "bo-board"
    assert loaded["meta"]["autonomy"] == "shadow"
    assert loaded["nodes"]["first"]["card"] == ["t_alice1"]
    assert loaded["nodes"]["first"]["worktree"] == ["/srv/alice/wt/first"]
    assert loaded["nodes"]["second"].get("owner", []) == []
    assert loaded["nodes"]["third"].get("owner", []) == []


def test_share_refuses_an_existing_plan_branch_and_leaves_it_alone(bench_plan, tmp_path):
    alice, _bo, origin = bench_plan
    old = "---\ntype: plan\n---\n# Someone's plan\n\n## Old task\nid:: old\nstatus:: next\n"
    _seed_plan(origin, tmp_path, old)
    before = _git(origin, "rev-parse", "plan")
    text = _plan_text(str(alice.repo))
    path = _put(alice, REL, text)

    res = _share(alice)
    assert not res["ok"]
    assert "already has a plan branch" in res["error"]
    assert f"plangraph open {origin}" in res["error"]

    assert _git(origin, "rev-parse", "plan") == before
    assert _git(origin, "rev-list", "--count", "plan") == "1"
    assert _origin_text(origin, tmp_path) == old
    assert path.read_text(encoding="utf-8") == text
    assert REL not in _shared_json(alice)
    assert _notes(alice, REL) == {}


def test_share_refuses_subplans_and_names_them(bench_plan):
    alice, _bo, origin = bench_plan
    _put(alice, "Projects/Sub.md", "---\ntype: plan\n---\n# Sub plan\n\n## Child task\nid:: child\nstatus:: next\n")
    body = (
        "\n## Parts\n"
        "id:: parts\n"
        "status:: next\n"
        "plan:: [[Projects/Sub]]\n"
    )
    text = _plan_text(str(alice.repo), extra_body=body)
    path = _put(alice, REL, text)

    res = _share(alice)
    assert not res["ok"]
    assert "plan::" in res["error"]
    assert "Parts (parts)" in res["error"]
    assert _git(origin, "branch", "--list", "plan", env=bench._setup_env(origin.parent / "git-home")) == ""
    assert path.read_text(encoding="utf-8") == text
    assert REL not in _shared_json(alice)


def test_share_refuses_repo_lines_on_a_section_or_task_and_names_them(bench_plan):
    alice, _bo, origin = bench_plan
    body = (
        "\n## Other repo\n"
        "id:: other\n"
        "status:: next\n"
        "repo:: /srv/bo/other\n"
        "\n## Task in another repo\n"
        "id:: other-task\n"
        "status:: next\n"
        "repo:: /srv/bo/third\n"
    )
    text = _plan_text(str(alice.repo), extra_body=body)
    path = _put(alice, REL, text)

    res = _share(alice)
    assert not res["ok"]
    assert "repo::" in res["error"]
    assert "Other repo (other)" in res["error"]
    assert "Task in another repo (other-task)" in res["error"]
    assert _git(origin, "branch", "--list", "plan", env=bench._setup_env(origin.parent / "git-home")) == ""
    assert path.read_text(encoding="utf-8") == text
    assert REL not in _shared_json(alice)


def test_share_refuses_a_plan_with_no_repo_setting_or_no_git_origin(bench_plan, tmp_path):
    alice, _bo, origin = bench_plan
    no_repo = _plan_text("")
    # `repo:` with an empty value is what split_frontmatter gives for a blank line
    no_repo = no_repo.replace("repo: \n", "")
    _put(alice, REL, no_repo)
    res = _share(alice)
    assert not res["ok"] and "has no repo: setting" in res["error"]

    missing = tmp_path / "not-there"
    _put(alice, REL, _plan_text(str(missing)))
    res = _share(alice)
    assert not res["ok"] and "is missing" in res["error"]

    plain = tmp_path / "plain-folder"
    plain.mkdir()
    _put(alice, REL, _plan_text(str(plain)))
    res = _share(alice)
    assert not res["ok"] and "isn't a git clone with an origin remote" in res["error"]

    assert _git(origin, "branch", "--list", "plan", env=bench._setup_env(tmp_path / "home")) == ""
    assert REL not in _shared_json(alice)


def test_share_of_a_plan_that_is_already_shared_is_refused(bench_plan):
    alice, _bo, origin = bench_plan
    _put(alice, REL, _plan_text(str(alice.repo)))
    assert _share(alice)["ok"]

    res = _share(alice)
    assert not res["ok"]
    assert "already a shared plan" in res["error"]
    assert _git(origin, "rev-list", "--count", "plan") == "1"


def test_share_when_the_remote_is_unreachable_leaves_everything_as_it_was(bench_plan):
    alice, _bo, origin = bench_plan
    text = _plan_text(str(alice.repo))
    path = _put(alice, REL, text)
    gone = origin.with_name("origin-gone")
    origin.rename(gone)
    try:
        res = _share(alice)
    finally:
        gone.rename(origin)

    assert not res["ok"]
    assert res["error"].startswith("GitHub can't be reached, so the plan wasn't shared.")
    assert path.read_text(encoding="utf-8") == text
    assert REL not in _shared_json(alice)
    assert _notes(alice, REL) == {}
    assert _git(origin, "branch", "--list", "plan", env=bench._setup_env(origin.parent / "git-home")) == ""


# ---------------------------------------------------------------- open

def test_open_shared_registers_shared_repo_md_with_checkout_and_autonomy_off(bench_plan, tmp_path):
    alice, bo, origin = bench_plan
    _put(alice, REL, _plan_text(str(alice.repo)))
    assert _share(alice)["ok"]
    shared_text = _origin_text(origin, tmp_path)

    res = _open(bo, str(origin), checkout=str(bo.repo))
    assert res["ok"], res
    r = res["result"]
    rel = "Shared/origin.md"
    assert r["rel"] == rel
    assert r["url"] == str(origin)
    assert r["target"] == str(origin)
    assert r["checkout"] == str(bo.repo.resolve())
    assert r["needs_checkout"] is False
    assert r["autonomy"] == "off"

    plan_file = bo.vault / rel
    assert plan_file.read_text(encoding="utf-8") == shared_text
    raw = _shared_json(bo)[rel]
    assert raw["url"] == str(origin)
    assert raw["seen"] == sha(shared_text)
    notes = _notes(bo, rel)
    assert notes["meta"]["repo"] == str(bo.repo.resolve())
    assert notes["meta"]["autonomy"] == "off"
    assert "board" not in notes["meta"]

    loaded = _load(bo, rel)
    assert loaded["meta"]["repo"] == str(bo.repo.resolve())
    assert loaded["meta"]["autonomy"] == "off"
    assert loaded["meta"].get("board", "") == ""
    assert "first" in loaded["nodes"] and "second" in loaded["nodes"]
    assert "card" not in loaded["nodes"]["first"]


def test_open_shared_finds_a_clone_under_the_code_folder_whose_origin_matches(bench_plan, tmp_path):
    alice, bo, origin = bench_plan
    _put(alice, REL, _plan_text(str(alice.repo)))
    assert _share(alice)["ok"]

    code = tmp_path / "bo-code"
    code.mkdir()
    env = bench._setup_env(tmp_path / "clone-home")
    other = tmp_path / "other.git"
    _git(tmp_path, "init", "-q", "--bare", str(other), env=env)
    _git(tmp_path, "clone", "-q", str(other), str(code / "aaa-decoy"), env=env)
    nested = code / "apps" / "demo"
    nested.parent.mkdir(parents=True)
    _git(tmp_path, "clone", "-q", str(origin), str(nested), env=env)
    before = nested.resolve()
    _set_config(bo, repos_root=code)

    res = _open(bo, str(origin))
    assert res["ok"], res
    assert res["result"]["checkout"] == str(before)
    assert res["result"]["needs_checkout"] is False
    assert _notes(bo, "Shared/origin.md")["meta"]["repo"] == str(before)


def test_open_shared_without_a_checkout_asks_for_the_path_and_keeps_autonomy_off(bench_plan, tmp_path):
    alice, bo, origin = bench_plan
    _put(alice, REL, _plan_text(str(alice.repo)))
    assert _share(alice)["ok"]
    shared_text = _origin_text(origin, tmp_path)
    code = tmp_path / "empty-code"
    code.mkdir()
    _set_config(bo, repos_root=code)

    res = _open(bo, str(origin))
    assert res["ok"], res
    r = res["result"]
    rel = "Shared/origin.md"
    assert r["needs_checkout"] is True
    assert r["checkout"] == ""
    assert r["autonomy"] == "off"
    assert (bo.vault / rel).read_text(encoding="utf-8") == shared_text
    notes = _notes(bo, rel)
    assert notes["meta"] == {"autonomy": "off"}
    assert _shared_json(bo)[rel]["url"] == str(origin)


def test_open_shared_cli_without_then_with_checkout_asks_and_then_sets_it(bench_plan, tmp_path):
    alice, bo, origin = bench_plan
    _put(alice, REL, _plan_text(str(alice.repo)))
    assert _share(alice)["ok"]
    code = tmp_path / "empty-code"
    code.mkdir()
    _set_config(bo, repos_root=code)

    first = _cli(bo, ["open", str(origin)])
    assert first["code"] == 0
    lines = first["out"].strip().splitlines()
    assert len(lines) == 2
    assert lines[0] == f"Opened Shared/origin.md from {origin}."
    assert f"plangraph open {origin} --checkout PATH" in lines[1]
    assert "Autonomy is off" in lines[1]
    assert "repo" not in _notes(bo, "Shared/origin.md")["meta"]

    second = _cli(bo, ["open", str(origin), "--checkout", str(bo.repo)])
    assert second["code"] == 0
    lines = second["out"].strip().splitlines()
    assert lines == [f"Opened Shared/origin.md from {origin}.",
                     f"Your checkout is {bo.repo.resolve()}. Autonomy is off, so nothing starts building."]
    assert _notes(bo, "Shared/origin.md")["meta"]["repo"] == str(bo.repo.resolve())
    assert _notes(bo, "Shared/origin.md")["meta"]["autonomy"] == "off"


def test_open_shared_refuses_a_repository_without_a_plan_branch(bench_plan):
    _alice, bo, origin = bench_plan
    res = _open(bo, str(origin), checkout=str(bo.repo))
    assert not res["ok"]
    assert "no plan branch" in res["error"]
    assert str(origin) in res["error"]
    assert not (bo.vault / "Shared" / "origin.md").exists()
    assert "Shared/origin.md" not in _shared_json(bo)
    assert _notes(bo, "Shared/origin.md") == {}

    cli = _cli(bo, ["open", str(origin)])
    assert cli["code"] == 1
    assert cli["out"].startswith("ERROR: ")
    assert "no plan branch" in cli["out"]


def test_open_shared_refuses_a_local_plan_that_is_not_this_shared_plan(bench_plan, tmp_path):
    alice, bo, origin = bench_plan
    _put(alice, REL, _plan_text(str(alice.repo)))
    assert _share(alice)["ok"]
    mine = _put(bo, "Shared/origin.md", "---\ntype: plan\n---\n# My own plan\n")

    res = _open(bo, str(origin), checkout=str(bo.repo))
    assert not res["ok"]
    assert "There is already a plan at Shared/origin.md" in res["error"]
    assert mine.read_text(encoding="utf-8") == "---\ntype: plan\n---\n# My own plan\n"
    assert "Shared/origin.md" not in _shared_json(bo)


def test_open_shared_keeps_autonomy_off_even_when_the_shared_file_says_auto(bench_plan, tmp_path):
    _alice, bo, origin = bench_plan
    old_style = (
        "---\n"
        "type: plan\n"
        "repo: /srv/bo/code/old\n"
        "board: bo-board\n"
        "autonomy: auto\n"
        "---\n"
        "# Old shared plan\n\n"
        "## Do it\n"
        "id:: do\n"
        "status:: next\n"
        "card:: t_bo9\n"
    )
    _seed_plan(origin, tmp_path, old_style)

    res = _open(bo, str(origin), checkout=str(bo.repo))
    assert res["ok"], res
    rel = "Shared/origin.md"
    assert (bo.vault / rel).read_text(encoding="utf-8") == old_style
    loaded = _load(bo, rel)
    assert loaded["meta"]["autonomy"] == "off"
    assert loaded["meta"]["repo"] == str(bo.repo.resolve())
    assert loaded["meta"].get("board", "") == ""
    assert "card" not in loaded["nodes"]["do"]


def test_share_then_open_round_trip_edits_go_through_both_machines(bench_plan, tmp_path):
    alice, bo, origin = bench_plan
    _put(alice, REL, _plan_text(str(alice.repo)))
    assert _share(alice)["ok"]
    bo_rel = "Shared/origin.md"
    assert _open(bo, str(origin), checkout=str(bo.repo))["ok"]

    a = _apply(alice, REL, [{"op": "status", "node": "first", "value": "active", "reason": "Start first"}])
    assert a["ok"] and a["written"] == [REL], a
    b = _apply(bo, bo_rel, [{"op": "status", "node": "second", "value": "active"}])
    assert b["ok"] and b["written"] == [bo_rel], b
    alice.run(
        "from plangraph import shared\n"
        f"print(shared.pull({REL!r}))\n"
    )

    final = _origin_text(origin, tmp_path)
    assert final.count("status:: active") == 2
    assert _git(origin, "rev-list", "--count", "plan") == "3"
    assert (alice.vault / REL).read_text(encoding="utf-8") == final
    assert (bo.vault / bo_rel).read_text(encoding="utf-8") == final
    assert "card::" not in final and "owner:: you" not in final
    assert _notes(alice, REL)["nodes"]["first"]["card"] == "t_alice1"
    assert _notes(bo, bo_rel)["meta"]["repo"] == str(bo.repo.resolve())
    assert _notes(bo, bo_rel)["meta"]["autonomy"] == "off"


# ---------------------------------------------------------------- CLI

def test_cli_share_prints_two_lines_and_the_exact_open_command(bench_plan):
    alice, _bo, origin = bench_plan
    text = _plan_text(str(alice.repo)).replace("owner:: you\n", "")
    _put(alice, REL, text)

    res = _cli(alice, ["share", REL])
    assert res["code"] == 0, res
    lines = res["out"].strip().splitlines()
    assert lines == [
        f"Shared {REL} as PLAN.md on the plan branch of {origin}. Its settings and cards stay on this computer.",
        f"The other person opens it with: plangraph open {origin}",
    ]


def test_cli_share_and_open_use_owner_repo_for_a_github_remote(bench_plan, tmp_path):
    alice, bo, origin = bench_plan
    url = "https://github.com/alice/demo"
    _git(alice.repo, "remote", "set-url", "origin", url)
    _git(bo.repo, "remote", "set-url", "origin", url)
    for person in (alice, bo):
        (person.home / ".gitconfig").write_text(f'[url "{origin}"]\n\tinsteadOf = {url}\n', encoding="utf-8")
    _set_config(bo, repos_root=bo.root)
    _put(alice, REL, _plan_text(str(alice.repo)))

    shared_cli = _cli(alice, ["share", REL])
    assert shared_cli["code"] == 0, shared_cli
    lines = shared_cli["out"].strip().splitlines()
    assert len(lines) == 3
    assert lines[0] == f"Shared {REL} as PLAN.md on the plan branch of alice/demo. Its settings and cards stay on this computer."
    assert lines[1] == "These open tasks said owner:: you and are no longer held for you: Second step."
    assert lines[2] == "The other person opens it with: plangraph open alice/demo"
    assert _git(origin, "ls-tree", "-r", "--name-only", "plan") == "PLAN.md"

    open_cli = _cli(bo, ["open", "alice/demo"])
    assert open_cli["code"] == 0, open_cli
    lines = open_cli["out"].strip().splitlines()
    assert lines == [
        "Opened Shared/demo.md from alice/demo.",
        f"Your checkout is {bo.repo.resolve()}. Autonomy is off, so nothing starts building.",
    ]
    assert (bo.vault / "Shared/demo.md").read_text(encoding="utf-8") == _origin_text(origin, tmp_path)
    assert _notes(bo, "Shared/demo.md")["meta"]["repo"] == str(bo.repo.resolve())
    assert _notes(bo, "Shared/demo.md")["meta"]["autonomy"] == "off"


def test_cli_share_on_an_existing_branch_exits_one_with_a_plain_error(bench_plan, tmp_path):
    alice, _bo, origin = bench_plan
    _seed_plan(origin, tmp_path, "---\ntype: plan\n---\n# Theirs\n")
    _put(alice, REL, _plan_text(str(alice.repo)))

    res = _cli(alice, ["share", REL])
    assert res["code"] == 1
    assert res["out"].startswith("ERROR: ")
    assert "already has a plan branch" in res["out"]
    assert f"plangraph open {origin}" in res["out"]


def test_open_shared_refuses_a_checkout_folder_that_does_not_exist(bench_plan, tmp_path):
    alice, bo, origin = bench_plan
    _put(alice, REL, _plan_text(str(alice.repo)))
    assert _share(alice)["ok"]
    res = _open(bo, str(origin), checkout=str(tmp_path / "no-such-clone"))
    assert not res["ok"]
    assert "There is no folder at" in res["error"]
    assert not (bo.vault / "Shared" / "origin.md").exists()
    assert "Shared/origin.md" not in _shared_json(bo)


def test_open_shared_when_the_remote_is_unreachable_leaves_nothing(bench_plan):
    _alice, bo, origin = bench_plan
    gone = origin.with_name("origin-gone")
    origin.rename(gone)
    try:
        res = _open(bo, str(origin), checkout=str(bo.repo))
    finally:
        gone.rename(origin)
    assert not res["ok"]
    assert res["error"].startswith("GitHub can't be reached, so the plan wasn't opened.")
    assert not (bo.vault / "Shared" / "origin.md").exists()
    assert "Shared/origin.md" not in _shared_json(bo)
    assert _notes(bo, "Shared/origin.md") == {}


def test_cli_open_rejects_a_bad_repository_name(bench_plan):
    _alice, bo, _origin = bench_plan
    res = _cli(bo, ["open", "not a repo"])
    assert res["code"] == 1
    assert res["out"].startswith("ERROR: ")
    assert "owner/repo" in res["out"]


# ---------------------------------------------------------------- defects fixed after review

def test_cli_share_does_not_print_a_token_from_the_origin_url(bench_plan, tmp_path):
    alice, _bo, origin = bench_plan
    url = "https://user:TOKEN@example.test/alice/demo.git"
    _git(alice.repo, "remote", "set-url", "origin", url)
    (alice.home / ".gitconfig").write_text(f'[url "{origin}"]\n\tinsteadOf = {url}\n', encoding="utf-8")
    _put(alice, REL, _plan_text(str(alice.repo)))

    res = _cli(alice, ["share", REL])
    assert res["code"] == 0, res
    out = res["out"]
    assert "TOKEN" not in out
    assert "user:" not in out
    assert "The other person opens it with: plangraph open https://example.test/alice/demo.git" in out
    assert _git(origin, "ls-tree", "-r", "--name-only", "plan") == "PLAN.md"


def test_share_on_an_existing_branch_does_not_print_a_token(bench_plan, tmp_path):
    alice, _bo, origin = bench_plan
    _seed_plan(origin, tmp_path, "---\ntype: plan\n---\n# Theirs\n")
    url = "https://user:TOKEN@example.test/alice/demo.git"
    _git(alice.repo, "remote", "set-url", "origin", url)
    (alice.home / ".gitconfig").write_text(f'[url "{origin}"]\n\tinsteadOf = {url}\n', encoding="utf-8")
    _put(alice, REL, _plan_text(str(alice.repo)))

    res = _share(alice)
    assert not res["ok"]
    assert "TOKEN" not in res["error"]
    assert "already has a plan branch" in res["error"]
    assert "plangraph open https://example.test/alice/demo.git" in res["error"]


def test_share_again_does_not_print_a_token_from_the_recorded_url(bench_plan, tmp_path):
    alice, _bo, origin = bench_plan
    url = "https://user:TOKEN@example.test/alice/demo.git"
    _git(alice.repo, "remote", "set-url", "origin", url)
    (alice.home / ".gitconfig").write_text(f'[url "{origin}"]\n\tinsteadOf = {url}\n', encoding="utf-8")
    _put(alice, REL, _plan_text(str(alice.repo)))

    first = _share(alice)
    assert first["ok"], first
    assert "TOKEN" not in json.dumps(first["result"])
    again = _share(alice)
    assert not again["ok"]
    assert "already a shared plan" in again["error"]
    assert "TOKEN" not in again["error"]
    assert "user:" not in again["error"]
    assert "at https://example.test/alice/demo.git" in again["error"]


def test_share_keeps_an_edit_made_while_it_runs_and_the_next_pull_sends_it(bench_plan, tmp_path):
    alice, _bo, origin = bench_plan
    text = _plan_text(str(alice.repo))
    path = _put(alice, REL, text)
    extra = "\n## Added during share\nid:: added\nstatus:: next\ncard:: t_added9\n"

    res = _json(alice.run(
        "import json\n"
        "from plangraph import sharing, shared, settings\n"
        "from plangraph.ops import OpError\n"
        "real = shared.register\n"
        "def slow_register(rel, url):\n"
        "    p = settings.plans_dir() / rel\n"
        f"    p.write_text(p.read_text(encoding='utf-8') + {extra!r}, encoding='utf-8')\n"
        "    return real(rel, url)\n"
        "shared.register = slow_register\n"
        "try:\n"
        f"    r = sharing.share({REL!r})\n"
        "    print('JSON' + json.dumps({'ok': True, 'result': r}))\n"
        "except OpError as e:\n"
        "    print('JSON' + json.dumps({'ok': False, 'error': str(e)}))\n"
    ))
    assert res["ok"], res
    local = path.read_text(encoding="utf-8")
    assert "## Added during share" in local and "id:: added" in local
    assert "card::" not in local and "worktree::" not in local and "owner:: you" not in local
    assert "\nrepo:" not in local and "\nboard:" not in local and "\nautonomy:" not in local
    assert _notes(alice, REL)["meta"]["repo"] == str(alice.repo)
    assert _notes(alice, REL)["nodes"]["added"]["card"] == "t_added9"

    # The branch was pushed before the edit; the local file differs from what this machine saw, so the
    # next pull sends the edit instead of share having overwritten it.
    assert "## Added during share" not in _origin_text(origin, tmp_path)
    alice.run("from plangraph import shared\n" f"shared.pull({REL!r})\n")
    final = _origin_text(origin, tmp_path)
    assert "## Added during share" in final and "id:: added" in final
    assert "card::" not in final
    assert _git(origin, "rev-list", "--count", "plan") == "2"
    assert path.read_text(encoding="utf-8") == final


def test_share_refuses_when_the_shared_plan_list_is_damaged_and_pushes_no_branch(bench_plan, tmp_path):
    alice, _bo, origin = bench_plan
    text = _plan_text(str(alice.repo))
    path = _put(alice, REL, text)
    state = _state_dir(alice)
    state.mkdir(parents=True, exist_ok=True)
    (state / "shared.json").write_text("{not json", encoding="utf-8")

    res = _share(alice)
    assert not res["ok"]
    assert "damaged" in res["error"]
    assert "nothing was changed" in res["error"]
    assert _git(origin, "branch", "--list", "plan", env=bench._setup_env(origin.parent / "git-home")) == ""
    assert path.read_text(encoding="utf-8") == text
    assert _notes(alice, REL) == {}


def test_share_after_a_register_failure_reports_the_new_branch_and_a_rerun_finishes(bench_plan, tmp_path):
    alice, _bo, origin = bench_plan
    text = _plan_text(str(alice.repo))
    path = _put(alice, REL, text)
    res = _json(alice.run(
        "import json\n"
        "from plangraph import sharing, shared\n"
        "def broken(rel, url):\n"
        "    raise shared.Offline(\"GitHub didn't answer in time, so the plan couldn't be synced.\")\n"
        "shared.register = broken\n"
        "try:\n"
        f"    sharing.share({REL!r})\n"
        "    print('JSON' + json.dumps({'ok': True}))\n"
        "except Exception as e:\n"
        "    print('JSON' + json.dumps({'ok': False, 'error': str(e)}))\n"
    ))
    assert not res["ok"]
    assert "was created with this plan" in res["error"]
    assert f"plangraph share {REL}" in res["error"]
    assert f"plangraph open {origin}" in res["error"]
    pushed = _origin_text(origin, tmp_path)
    assert "## First step" in pushed and "card::" not in pushed and "owner:: you" not in pushed
    assert _git(origin, "rev-list", "--count", "plan") == "1"
    assert path.read_text(encoding="utf-8") == text
    assert REL not in _shared_json(alice)

    again = _share(alice)
    assert again["ok"], again
    assert _git(origin, "rev-list", "--count", "plan") == "1"
    assert _origin_text(origin, tmp_path) == path.read_text(encoding="utf-8")
    assert _notes(alice, REL)["meta"]["repo"] == str(alice.repo)
    assert _notes(alice, REL)["nodes"]["first"]["card"] == "t_alice1"


def test_open_again_with_another_url_spelling_keeps_the_other_persons_edits(bench_plan, tmp_path):
    alice, bo, origin = bench_plan
    _put(alice, REL, _plan_text(str(alice.repo)))
    assert _share(alice)["ok"]
    bo_rel = "Shared/origin.md"
    assert _open(bo, str(origin), checkout=str(bo.repo))["ok"]

    changed = _apply(alice, REL, [{"op": "status", "node": "first", "value": "active"}])
    assert changed["ok"], changed
    newest = _origin_text(origin, tmp_path)
    assert "status:: active" in newest
    assert _git(origin, "rev-list", "--count", "plan") == "2"

    again = _open(bo, "file://" + str(origin), checkout=str(bo.repo))
    assert again["ok"], again
    assert again["result"]["url"] == str(origin)
    assert again["result"]["target"] == str(origin)
    assert _origin_text(origin, tmp_path) == newest
    assert _git(origin, "rev-list", "--count", "plan") == "2"
    assert "Edit the plan by hand" not in _git(origin, "log", "--format=%s", "plan")
    assert (bo.vault / bo_rel).read_text(encoding="utf-8") == newest
    assert _shared_json(bo)[bo_rel]["url"] == str(origin)


def test_open_again_after_the_shared_clone_is_gone_keeps_the_other_persons_edits(bench_plan, tmp_path):
    alice, bo, origin = bench_plan
    _put(alice, REL, _plan_text(str(alice.repo)))
    assert _share(alice)["ok"]
    bo_rel = "Shared/origin.md"
    assert _open(bo, str(origin), checkout=str(bo.repo))["ok"]
    assert _apply(alice, REL, [{"op": "status", "node": "first", "value": "active"}])["ok"]
    newest = _origin_text(origin, tmp_path)

    clone = Path(_shared_json(bo)[bo_rel]["clone"])
    shutil.rmtree(clone)
    again = _open(bo, str(origin), checkout=str(bo.repo))
    assert again["ok"], again
    assert _origin_text(origin, tmp_path) == newest
    assert _git(origin, "rev-list", "--count", "plan") == "2"
    assert "Edit the plan by hand" not in _git(origin, "log", "--format=%s", "plan")
    assert (bo.vault / bo_rel).read_text(encoding="utf-8") == newest
    assert _shared_json(bo)[bo_rel]["seen"] == sha(newest)


def test_open_again_saves_a_hand_edit_beside_the_plan_when_the_remote_moved(bench_plan, tmp_path):
    alice, bo, origin = bench_plan
    _put(alice, REL, _plan_text(str(alice.repo)))
    assert _share(alice)["ok"]
    bo_rel = "Shared/origin.md"
    assert _open(bo, str(origin), checkout=str(bo.repo))["ok"]
    assert _apply(alice, REL, [{"op": "status", "node": "first", "value": "active"}])["ok"]
    newest = _origin_text(origin, tmp_path)
    plan_file = bo.vault / bo_rel
    plan_file.write_text(
        plan_file.read_text(encoding="utf-8") + "\n## My hand edit\nid:: mine\nstatus:: next\n",
        encoding="utf-8")
    clone = Path(_shared_json(bo)[bo_rel]["clone"])
    shutil.rmtree(clone)

    again = _open(bo, str(origin), checkout=str(bo.repo))
    assert again["ok"], again
    assert _origin_text(origin, tmp_path) == newest
    assert _git(origin, "rev-list", "--count", "plan") == "2"
    assert plan_file.read_text(encoding="utf-8") == newest
    kept = _shared_json(bo)[bo_rel].get("kept")
    assert kept
    kept_text = (plan_file.parent / kept).read_text(encoding="utf-8")
    assert "## My hand edit" in kept_text
    assert "type: plan" not in kept_text


def test_open_again_sends_a_hand_edit_when_the_remote_has_not_moved(bench_plan, tmp_path):
    alice, bo, origin = bench_plan
    _put(alice, REL, _plan_text(str(alice.repo)))
    assert _share(alice)["ok"]
    bo_rel = "Shared/origin.md"
    assert _open(bo, str(origin), checkout=str(bo.repo))["ok"]
    plan_file = bo.vault / bo_rel
    plan_file.write_text(
        plan_file.read_text(encoding="utf-8") + "\n## My hand edit\nid:: mine\nstatus:: next\n",
        encoding="utf-8")
    clone = Path(_shared_json(bo)[bo_rel]["clone"])
    shutil.rmtree(clone)

    again = _open(bo, str(origin), checkout=str(bo.repo))
    assert again["ok"], again
    final = _origin_text(origin, tmp_path)
    assert "## My hand edit" in final and "id:: mine" in final
    assert _git(origin, "rev-list", "--count", "plan") == "2"
    assert "Edit the plan by hand" in _git(origin, "log", "--format=%s", "plan")
    assert plan_file.read_text(encoding="utf-8") == final


def test_open_again_without_a_checkout_keeps_the_noted_checkout(bench_plan, tmp_path):
    alice, bo, origin = bench_plan
    _put(alice, REL, _plan_text(str(alice.repo)))
    assert _share(alice)["ok"]
    bo_rel = "Shared/origin.md"
    assert _open(bo, str(origin), checkout=str(bo.repo))["ok"]
    noted = str(bo.repo.resolve())

    # No clone in the code folder: reopening keeps asking-free, with the noted checkout.
    code = tmp_path / "empty-code"
    code.mkdir()
    _set_config(bo, repos_root=code)
    again = _open(bo, str(origin))
    assert again["ok"], again
    assert again["result"]["checkout"] == noted
    assert again["result"]["needs_checkout"] is False

    # A clone in the code folder does not replace the checkout the person chose.
    code2 = tmp_path / "code2"
    code2.mkdir()
    env = bench._setup_env(tmp_path / "clone-home")
    _git(tmp_path, "clone", "-q", str(origin), str(code2 / "origin"), env=env)
    _set_config(bo, repos_root=code2)
    again = _open(bo, str(origin))
    assert again["ok"], again
    assert again["result"]["checkout"] == noted
    assert _notes(bo, bo_rel)["meta"]["repo"] == noted

    # Once that folder is gone, opening again asks for the path.
    gone = str(tmp_path / "gone-clone")
    _set_config(bo, repos_root=code)
    bo.run(
        "from plangraph import localnotes\n"
        f"localnotes.set_meta({bo_rel!r}, 'repo', {gone!r})\n"
    )
    missing = _open(bo, str(origin))
    assert missing["ok"], missing
    assert missing["result"]["needs_checkout"] is True
    assert missing["result"]["checkout"] == ""


@pytest.mark.parametrize("spelling", ["dot-slash", "double-slash", "absolute"])
def test_share_keeps_the_real_name_for_another_spelling_of_the_plan_path(bench_plan, tmp_path, spelling):
    alice, _bo, origin = bench_plan
    path = _put(alice, REL, _plan_text(str(alice.repo)))
    typed = {
        "dot-slash": "./" + REL,
        "double-slash": "Projects//App.md",
        "absolute": str(path),
    }[spelling]

    res = _share(alice, typed)
    assert res["ok"], res
    r = res["result"]
    assert r["rel"] == REL
    assert list(_shared_json(alice)) == [REL]
    assert _shared_json(alice)[REL]["url"] == str(origin)
    assert path.read_text(encoding="utf-8") == _origin_text(origin, tmp_path)
    assert list(_notes(alice, REL)["meta"]) and _notes(alice, "Projects//App.md") == {}

    # The plan under its real name is the shared plan and keeps its local settings.
    loaded = _load(alice, REL)
    assert loaded["meta"]["repo"] == str(alice.repo)
    assert loaded["meta"]["board"] == "bo-board"
    assert loaded["meta"]["reviewer"] == "reviewer"
    assert loaded["meta"]["autonomy"] == "shadow"
    assert loaded["nodes"]["first"]["card"] == ["t_alice1"]
    assert _notes(alice, REL)["meta"]["repo"] == str(alice.repo)
    again = _share(alice, REL)
    assert not again["ok"]
    assert "already a shared plan" in again["error"]
    changed = _apply(alice, REL, [{"op": "status", "node": "first", "value": "active"}])
    assert changed["ok"], changed
    assert "status:: active" in _origin_text(origin, tmp_path)


def test_share_refuses_a_plan_outside_the_plans_folder_and_pushes_no_branch(bench_plan, tmp_path):
    alice, _bo, origin = bench_plan
    text = _plan_text(str(alice.repo))
    outside = tmp_path / "Elsewhere" / "Outside.md"
    outside.parent.mkdir(parents=True, exist_ok=True)
    outside.write_text(text, encoding="utf-8")
    git_env = bench._setup_env(origin.parent / "git-home")

    res = _share(alice, str(outside))
    assert not res["ok"]
    assert "outside the plans folder" in res["error"]
    res = _share(alice, "../Outside.md")
    assert not res["ok"]
    assert "outside the plans folder" in res["error"]
    link = alice.vault / "Projects" / "Link.md"
    link.parent.mkdir(parents=True, exist_ok=True)
    os.symlink(outside, link)
    res = _share(alice, "Projects/Link.md")
    assert not res["ok"]
    assert "outside the plans folder" in res["error"]

    assert _git(origin, "branch", "--list", "plan", env=git_env) == ""
    assert outside.read_text(encoding="utf-8") == text
    assert _shared_json(alice) == {}
    assert _notes(alice, REL) == {}


def test_share_writes_a_crlf_plan_as_lf_so_the_next_pull_sends_nothing(bench_plan, tmp_path):
    alice, _bo, origin = bench_plan
    path = _put(alice, REL, _plan_text(str(alice.repo)).replace("\n", "\r\n"))

    res = _share(alice)
    assert res["ok"], res
    pushed = _origin_text(origin, tmp_path)
    assert "\r" not in pushed
    assert path.read_text(encoding="utf-8") == pushed
    assert _git(origin, "rev-list", "--count", "plan") == "1"

    alice.run("from plangraph import shared\n" f"shared.pull({REL!r})\n")
    assert _git(origin, "rev-list", "--count", "plan") == "1"
    assert "Edit the plan by hand" not in _git(origin, "log", "--format=%s", "plan")
    assert path.read_text(encoding="utf-8") == pushed


def test_open_refuses_a_repository_this_computer_already_shares(bench_plan):
    alice, _bo, origin = bench_plan
    _put(alice, REL, _plan_text(str(alice.repo)))
    assert _share(alice)["ok"]

    res = _open(alice, str(origin), checkout=str(alice.repo))
    assert not res["ok"]
    assert "already shares this repository" in res["error"]
    assert REL in res["error"]
    assert not (alice.vault / "Shared" / "origin.md").exists()
    assert list(_shared_json(alice)) == [REL]
