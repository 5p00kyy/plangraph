"""A push the repository refuses prints one plain sentence, and the plan and remote stay as they were."""
from __future__ import annotations

import json
import subprocess
import sys
from contextlib import contextmanager
from pathlib import Path

import pytest

from plangraph import paths, service, shared
from plangraph.ops import OpError
from tests import two_people as bench
from tests.two_people import two_people  # noqa: F401  (fixture re-export)

REL = "Shared/app.md"
PLAN_TEXT = """---
type: plan
project: Demo
---
# Demo plan

## First task
id:: first
status:: next

## Second task
id:: second
status:: next
"""
HELD_TEXT = PLAN_TEXT.replace("id:: first\nstatus:: next\n",
                              "id:: first\nstatus:: next\ntaken:: alice\ntaken_at:: 2026-12-22T14:05Z\n")
HOOK_SAYS = "protected branch: changes must go through a pull request"
REFUSED = ("The repository refused this change, so it wasn't made. The plan is as it was. "
           f"It said: {HOOK_SAYS}")
SET_SIZE = json.dumps([{"op": "set", "node": "first", "field": "size", "value": "M"}])


def _git(cwd: Path, *args: str, env: dict[str, str] | None = None) -> str:
    r = subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True, env=env, timeout=120)
    assert r.returncode == 0, f"git {' '.join(args)} failed in {cwd}:\n{r.stderr}"
    return r.stdout.strip()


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


def _open_alice(alice, origin: Path, text: str) -> Path:
    """Register the plan as alice, set her GitHub name, and put its current text in her vault."""
    alice.run(
        "from plangraph import settings, shared\n"
        "settings.save({'github.name': 'alice'})\n"
        f"shared.register({REL!r}, {str(origin)!r})\n"
    )
    p = alice.vault / REL
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")
    return p


@contextmanager
def _refusing_hook(origin: Path):
    """A pre-receive hook that refuses every push, the way a protected branch does."""
    hook = origin / "hooks" / "pre-receive"
    hook.parent.mkdir(parents=True, exist_ok=True)
    hook.write_text(
        "#!/bin/sh\n"
        "cat >/dev/null\n"
        f'echo "{HOOK_SAYS}" >&2\n'
        "exit 1\n", encoding="utf-8")
    hook.chmod(0o755)
    try:
        yield
    finally:
        hook.unlink(missing_ok=True)


def _cli(person, *argv: str) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, "-m", "plangraph.cli", *argv],
                          cwd=str(person.repo), env=person.env, capture_output=True, text=True, timeout=120)


def _origin_plan(origin: Path, tmp_path: Path) -> str:
    return _git(origin, "show", f"{shared.BRANCH}:{shared.FILE}", env=bench._setup_env(tmp_path / "ro-home"))


def _assert_refused(proc: subprocess.CompletedProcess) -> None:
    out = proc.stdout.strip()
    assert proc.returncode == 1, f"exit {proc.returncode}\nstdout:\n{proc.stdout}\nstderr:\n{proc.stderr}"
    assert "Traceback" not in proc.stdout + proc.stderr
    assert out.splitlines() == [f"ERROR: {REFUSED}"], out


@pytest.mark.parametrize(
    "plan_text,argv",
    [
        (PLAN_TEXT, ["take", REL, "first"]),
        (HELD_TEXT, ["hand-back", REL, "first"]),
        (PLAN_TEXT, ["apply", REL, SET_SIZE, "--write"]),
    ],
    ids=["take", "hand-back", "apply"],
)
def test_a_refused_write_prints_one_plain_sentence_and_changes_nothing(two_people, tmp_path,  # noqa: F811
                                                                       plan_text, argv):
    alice, bo, origin = two_people
    _seed_plan(origin, tmp_path, plan_text)
    p = _open_alice(alice, origin, plan_text)
    env = bench._setup_env(tmp_path / "ro-home")
    with _refusing_hook(origin):
        _assert_refused(_cli(alice, *argv))
        assert p.read_text(encoding="utf-8") == plan_text
        assert _origin_plan(origin, tmp_path) == plan_text.strip()
        assert _git(origin, "rev-list", "--count", shared.BRANCH, env=env) == "1"


def test_a_waiting_hand_edit_survives_a_refused_push_with_the_same_sentence(two_people, tmp_path):  # noqa: F811
    alice, bo, origin = two_people
    _seed_plan(origin, tmp_path, PLAN_TEXT)
    p = _open_alice(alice, origin, PLAN_TEXT)
    edited = PLAN_TEXT.replace("First task", "First task, edited by hand")
    p.write_text(edited, encoding="utf-8")
    env = bench._setup_env(tmp_path / "ro-home")
    with _refusing_hook(origin):
        _assert_refused(_cli(alice, "take", REL, "second"))
        assert p.read_text(encoding="utf-8") == edited
        assert _origin_plan(origin, tmp_path) == PLAN_TEXT.strip()
        assert _git(origin, "rev-list", "--count", shared.BRANCH, env=env) == "1"


def test_an_unreachable_remote_keeps_its_own_offline_sentence(two_people, tmp_path):  # noqa: F811
    alice, bo, origin = two_people
    _seed_plan(origin, tmp_path, PLAN_TEXT)
    p = _open_alice(alice, origin, PLAN_TEXT)
    gone = origin.with_name("origin-gone")
    origin.rename(gone)
    try:
        proc = _cli(alice, "take", REL, "first")
    finally:
        gone.rename(origin)
    assert proc.returncode == 1
    assert "Traceback" not in proc.stdout + proc.stderr
    assert proc.stdout.strip().splitlines() == [
        "ERROR: GitHub can't be reached, so this change wasn't made. The plan is as it was."]
    assert p.read_text(encoding="utf-8") == PLAN_TEXT


def test_the_reason_is_the_remote_line_without_credentials_and_at_most_200_characters():
    long_line = "protected branch: " + "x" * 240
    err = RuntimeError(
        "git push failed: warning: https://user:TOKEN@example.test/o/r.git "
        f"remote: {long_line} "
        "To https://user:TOKEN@example.test/o/r.git\n"
        " ! [remote rejected] plan -> plan (pre-receive hook declined)\n"
        "error: failed to push some refs to 'https://user:TOKEN@example.test/o/r.git'")
    msg = str(service._refused_error(err))
    assert msg.startswith("The repository refused this change, so it wasn't made. "
                          "The plan is as it was. It said: protected branch: ")
    reason = msg.split("It said: ", 1)[1]
    assert len(reason) <= 200
    assert "TOKEN" not in msg

    url_only = str(service._refused_error(RuntimeError(
        "git push failed: error: failed to push some refs to 'https://user:TOKEN@example.test/o/r.git'")))
    assert "TOKEN" not in url_only
    assert "https://example.test/o/r.git" in url_only

    blank_remote = str(service._refused_error(RuntimeError(
        "git push failed: remote:  remote: error: something specific "
        "To /tmp/x.git ! [remote rejected] plan -> plan (pre-receive hook declined)")))
    assert blank_remote.endswith("It said: error: something specific"), blank_remote


def test_a_local_git_failure_in_pull_is_not_reported_as_a_repository_refusal(two_people, tmp_path):  # noqa: F811
    alice, bo, origin = two_people
    _seed_plan(origin, tmp_path, PLAN_TEXT)
    p = _open_alice(alice, origin, PLAN_TEXT)
    alice.run(
        "from pathlib import Path\n"
        "from plangraph import shared\n"
        f"clone = Path(shared.entry({REL!r}).clone)\n"
        "(clone / '.git' / 'index.lock').write_text('', encoding='utf-8')\n"
    )
    try:
        proc = _cli(alice, "take", REL, "first")
    finally:
        alice.run(
            "from pathlib import Path\n"
            "from plangraph import shared\n"
            f"(Path(shared.entry({REL!r}).clone) / '.git' / 'index.lock').unlink(missing_ok=True)\n"
        )
    out = proc.stdout + proc.stderr
    assert proc.returncode == 1
    assert "repository refused" not in out, out
    assert "ERROR:" not in proc.stdout, out
    assert "index.lock" in out, out
    assert p.read_text(encoding="utf-8") == PLAN_TEXT
    assert _origin_plan(origin, tmp_path) == PLAN_TEXT.strip()


def test_a_local_git_failure_in_push_restores_the_plan_and_is_not_a_refusal(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("PLANGRAPH_JOURNAL_DIR", str(tmp_path / "journal"))
    vault = tmp_path / "vault"
    p = vault / REL
    p.parent.mkdir(parents=True)
    p.write_text(PLAN_TEXT, encoding="utf-8")
    monkeypatch.setattr(service, "VAULT", vault)
    monkeypatch.setattr(service, "refresh_canvas", lambda rel: None)
    clone = tmp_path / "clone"
    clone.mkdir()
    d = paths.state_dir()
    d.mkdir(parents=True, exist_ok=True)
    (d / shared.STATE_NAME).write_text(json.dumps(
        {REL: {"url": "https://example.test/repo", "clone": str(clone), "seen": service.sha(PLAN_TEXT)}}),
        encoding="utf-8")
    shared._STATE_CACHE.clear()
    monkeypatch.setattr(shared, "pull", lambda rel: False)

    def fail(rel, text, message):
        raise RuntimeError("git couldn't run: [Errno 2] No such file or directory: 'git'")

    monkeypatch.setattr(shared, "push", fail)
    with pytest.raises(RuntimeError) as ei:
        service.apply(REL, [{"op": "set", "node": "first", "field": "size", "value": "M"}])
    assert not isinstance(ei.value, OpError)
    assert str(ei.value) == "git couldn't run: [Errno 2] No such file or directory: 'git'"
    assert p.read_text(encoding="utf-8") == PLAN_TEXT
