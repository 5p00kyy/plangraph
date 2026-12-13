"""scripts/run_main.sh: the maintainer runs the newest main, checked, with the previous build put back
when the check fails. pipx, systemctl, curl, plangraph and the wheel build are stand-ins on PATH."""
import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).parent.parent

FAKES = {
    # pipx install --force <wheel>: remember which wheel is installed
    "pipx": 'echo "$4" > "$FAKE/installed"\n',
    # systemctl --user show -p MainPID --value <unit> | restart <unit>
    "systemctl": 'case "$2" in show) echo "${FAKE_PID:-0}";; restart) echo restarted >> "$FAKE/restarts";; esac\n',
    # the installed version carries the sha from the wheel's name, unless the build is marked broken
    "plangraph": 'w="$(cat "$FAKE/installed")"; case "$w" in *broken*) exit 1;; esac; '
                 'echo "plangraph $(basename "$w" | sed -E "s/plangraph-([^-]+)-.*/\\1/")"\n',
    "curl": 'case "$*" in */api/plans*) echo "[]";; *) echo "<html>";; esac\n',
    # python3 -m pip wheel -q --no-deps -w <dist> <src>: a wheel named from the patched version
    "fakepy": 'v="$(sed -nE "s/^version = \\"([^\\"]+)\\"/\\1/p" "$8/pyproject.toml")"; mkdir -p "$7"; '
              'touch "$7/plangraph-$v${FAKE_TAG:-}-py3-none-any.whl"\n',
}


@pytest.fixture
def env(tmp_path, monkeypatch):
    if not shutil.which("bash") or not shutil.which("git"):
        pytest.skip("needs bash and git")
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    for name, body in FAKES.items():
        p = bin_ / name
        p.write_text("#!/usr/bin/env bash\n" + body)
        p.chmod(0o755)
    repo = tmp_path / "repo"
    (repo / "scripts").mkdir(parents=True)
    shutil.copy(ROOT / "scripts/run_main.sh", repo / "scripts/run_main.sh")
    (repo / "pyproject.toml").write_text('[project]\nname = "plangraph"\nversion = "0.2.1"\n')
    git = lambda *a: subprocess.run(["git", *a], cwd=repo, check=True, capture_output=True, text=True).stdout.strip()
    for k, v in (("GIT_AUTHOR_NAME", "t"), ("GIT_AUTHOR_EMAIL", "t@example.com"),
                 ("GIT_COMMITTER_NAME", "t"), ("GIT_COMMITTER_EMAIL", "t@example.com")):
        monkeypatch.setenv(k, v)
    git("init", "-q", "-b", "main")
    git("add", ".")
    git("commit", "-qm", "one")
    monkeypatch.setenv("PATH", f"{bin_}:{os.environ['PATH']}")
    monkeypatch.setenv("FAKE", str(tmp_path))
    monkeypatch.setenv("PLANGRAPH_PY", str(bin_ / "fakepy"))
    monkeypatch.setenv("PLANGRAPH_REF", "HEAD")
    monkeypatch.setenv("PLANGRAPH_CHANNEL_DIR", str(tmp_path / "channel"))
    monkeypatch.delenv("FAKE_PID", raising=False)
    run = lambda *a: subprocess.run(["bash", str(repo / "scripts/run_main.sh"), *a], capture_output=True, text=True)
    return {"run": run, "git": git, "repo": repo, "chan": tmp_path / "channel", "tmp": tmp_path}


def _log(env):
    return [json.loads(l) for l in (env["chan"] / "channel.jsonl").read_text().splitlines()]


def test_installs_main_with_its_sha_in_the_version(env):
    r = env["run"]()
    assert r.returncode == 0, r.stderr
    sha = env["git"]("rev-parse", "--short=12", "HEAD")
    assert (env["chan"] / "current").read_text().strip() == sha
    assert f"0.2.1+g{sha}" in (env["tmp"] / "installed").read_text()
    assert _log(env)[-1]["result"] == "installed"


def test_a_second_run_on_the_same_commit_changes_nothing(env):
    env["run"]()
    r = env["run"]()
    assert "already running" in r.stdout
    assert (env["tmp"] / "restarts").read_text().count("restarted") == 1


def _service(script):
    """A stand-in service: a shell whose children are what run_main.sh looks at."""
    return subprocess.Popen(["bash", "-c", script])


def test_waits_while_the_service_runs_a_check(env, monkeypatch):
    svc = _service("sleep 30; true")                       # a child that stays: a landing check
    try:
        monkeypatch.setenv("FAKE_PID", str(svc.pid))
        monkeypatch.setenv("PLANGRAPH_GAP_WAIT", "2")
        r = env["run"]()
    finally:
        subprocess.run(["pkill", "-P", str(svc.pid)]); svc.kill(); svc.wait()
    assert r.returncode == 0 and "busy" in r.stdout
    assert not (env["tmp"] / "installed").exists()
    assert _log(env)[-1]["result"] == "busy"


def test_a_short_lived_helper_does_not_count_as_busy(env, monkeypatch):
    svc = _service("sleep 3; exec sleep 30")               # one brief child, then none
    try:
        monkeypatch.setenv("FAKE_PID", str(svc.pid))
        monkeypatch.setenv("PLANGRAPH_GAP_WAIT", "20")
        r = env["run"]()
    finally:
        svc.kill(); svc.wait()
    assert r.returncode == 0, r.stderr
    assert _log(env)[-1]["result"] == "installed"


def test_a_build_that_fails_its_check_is_rolled_back(env, monkeypatch):
    env["run"]()
    good = (env["tmp"] / "installed").read_text().strip()
    (env["repo"] / "pyproject.toml").write_text('[project]\nname = "plangraph"\nversion = "0.2.1"\n# two\n')
    env["git"]("commit", "-qam", "two")
    monkeypatch.setenv("FAKE_TAG", "broken")              # the new build's version check fails
    r = env["run"]()
    assert r.returncode == 1
    assert (env["tmp"] / "installed").read_text().strip() == good
    assert _log(env)[-1]["result"] == "rolled_back"
