"""scripts/release.sh --tag: a release is a commit that already ran here. The tag step reads the channel
record scripts/run_main.sh appends to, and refuses a commit that never ran, is still soaking, or was
rolled back."""
import json
import os
import re
import shutil
import subprocess
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).parent.parent
GATE = "plangraph/hermes_assets/plugins/plangraph-gate/plugin.yaml"
FILES = ("scripts/release.sh", "scripts/release_notes.py", "pyproject.toml", "CHANGELOG.md", "README.md", "docs/hermes.md", GATE)
SOAK = "12"


def _tool(name):
    """Absolute path to a tool the script needs; the repo fixture skips when bash or git is absent."""
    real = shutil.which(name)
    assert real is not None, f"needs {name}"
    return real


def _set_version(path, version):
    text = (path / "pyproject.toml").read_text()
    new_text, n = re.subn(r'(?m)^version\s*=\s*"[^"]+"', f'version = "{version}"', text, count=1)
    assert n == 1
    (path / "pyproject.toml").write_text(new_text)


@pytest.fixture
def repo(tmp_path, monkeypatch):
    """A checkout of this repo one release behind, on main, with a channel record of its own."""
    if not shutil.which("bash") or not shutil.which("git"):
        pytest.skip("needs bash and git")
    for k, v in (("GIT_AUTHOR_NAME", "t"), ("GIT_AUTHOR_EMAIL", "t@example.com"),
                 ("GIT_COMMITTER_NAME", "t"), ("GIT_COMMITTER_EMAIL", "t@example.com")):
        monkeypatch.setenv(k, v)
    path = tmp_path / "repo"
    for f in FILES:
        (path / f).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(ROOT / f, path / f)
    _set_version(path, "9.9.8")
    # the real Unreleased section may be empty (it is right after a release): give the copy something
    log = path / "CHANGELOG.md"
    log.write_text(re.sub(r"(?s)## \[Unreleased\]\n.*?(?=\n## \[)", "## [Unreleased]\n\nA test release that exists to exercise the release script, with a summary long enough to pass the check.\n\n### Fixed\n- A test entry.\n\n### Upgrading\nPlans from the last release open unchanged.\n", log.read_text(), count=1))
    git = lambda *a: subprocess.run(["git", *a], cwd=path, check=True, capture_output=True, text=True).stdout
    git("init", "-q", "-b", "main")
    git("add", "-A")
    git("commit", "-q", "-m", "before the release")
    git("update-ref", "refs/remotes/origin/main", "HEAD")     # what main is here
    return path, git, tmp_path / "channel"


def _release_commit(path, git, extra=None):
    """The commit a release pull request merges: the version files and the install docs, nothing else.
    Returns its 12-char short sha; origin/main moves to it, as it does after the merge."""
    _set_version(path, "9.9.9")
    log = path / "CHANGELOG.md"
    log.write_text(log.read_text().replace(
        "## [Unreleased]\n", "## [Unreleased]\n\n## [9.9.9] - 2026-12-10\n\nA test release that exists to exercise the release script, with a summary long enough to pass the check.\n\n### Fixed\n- A test entry.\n\n### Upgrading\nPlans from the last release open unchanged.\n", 1))
    readme = path / "README.md"
    readme.write_text(re.sub(r"--branch v\d+\.\d+\.\d+ ", "--branch v9.9.9 ", readme.read_text(), count=1))
    docs = path / "docs/hermes.md"
    docs.write_text(re.sub(r"git checkout v\d+\.\d+\.\d+ ", "git checkout v9.9.9 ", docs.read_text(), count=1))
    gate = path / GATE
    gate.write_text(re.sub(r"(?m)^version: .+$", "version: 9.9.9", gate.read_text(), count=1))
    if extra:
        more = path / extra
        more.parent.mkdir(parents=True, exist_ok=True)
        more.write_text("one more thing\n")
    git("add", "-A")
    git("commit", "-q", "-m", "Release v9.9.9")
    git("update-ref", "refs/remotes/origin/main", "HEAD")
    return git("rev-parse", "--short=12", "HEAD").strip()


def _line(result, sha, hours_ago=13.0, note=""):
    """One channel record line, as scripts/run_main.sh writes it."""
    return json.dumps({"ts": int(time.time() - hours_ago * 3600), "result": result, "sha": sha, "note": note})


def _record(chan, *lines):
    chan.mkdir(parents=True, exist_ok=True)
    (chan / "channel.jsonl").write_text("".join(f"{line}\n" for line in lines))


def _env(chan):
    return {**os.environ, "PLANGRAPH_CHANNEL_DIR": str(chan), "PLANGRAPH_RELEASE_SOAK_HOURS": SOAK}


def _tag(path, chan, *extra):
    """Tag 9.9.9 with the CI check skipped, so only the run check is under test."""
    return subprocess.run([_tool("bash"), "scripts/release.sh", "--tag", "9.9.9", "--no-ci-check", *extra],
                          cwd=path, env=_env(chan), capture_output=True, text=True)


def test_tag_refuses_a_commit_that_never_ran_here(repo):
    path, git, chan = repo
    sha = _release_commit(path, git)
    r = _tag(path, chan)                              # no channel record at all
    assert r.returncode != 0
    assert f"{sha} never ran here" in r.stderr
    assert "run scripts/run_main.sh first" in r.stderr
    assert git("tag").strip() == ""


def test_tag_refuses_when_the_record_has_no_installed_line(repo):
    path, git, chan = repo
    sha = _release_commit(path, git)
    _record(chan, _line("busy", sha), _line("current", sha, hours_ago=1), _line("failed", sha))
    r = _tag(path, chan)
    assert r.returncode != 0
    assert "never ran here" in r.stderr
    assert git("tag").strip() == ""


def test_tag_accepts_a_commit_that_ran_here_and_has_soaked(repo):
    path, git, chan = repo
    sha = _release_commit(path, git)
    _record(chan, _line("installed", sha, hours_ago=13))
    r = _tag(path, chan)
    assert r.returncode == 0, r.stderr
    assert git("tag").split() == ["v9.9.9"]


def test_tag_accepts_a_later_commit_on_main_that_contains_it(repo):
    path, git, chan = repo
    sha = _release_commit(path, git)
    (path / "later.txt").write_text("a later commit on main\n")
    git("add", "-A")
    git("commit", "-q", "-m", "later")
    later = git("rev-parse", "--short=12", "HEAD").strip()
    git("update-ref", "refs/remotes/origin/main", "HEAD")     # main has moved past the release commit
    git("reset", "-q", "--hard", sha)
    _record(chan, _line("installed", later, hours_ago=13))
    r = _tag(path, chan)
    assert r.returncode == 0, r.stderr
    assert git("tag").split() == ["v9.9.9"]


def test_tag_refuses_while_the_soak_is_not_over(repo):
    path, git, chan = repo
    sha = _release_commit(path, git)
    _record(chan, _line("installed", sha, hours_ago=0.5))
    r = _tag(path, chan)
    assert r.returncode != 0
    assert re.search(r"about 11\.\dh left", r.stderr), r.stderr
    assert "PLANGRAPH_RELEASE_SOAK_HOURS=12" in r.stderr
    assert git("tag").strip() == ""


def test_tag_refuses_a_commit_that_was_rolled_back(repo):
    path, git, chan = repo
    sha = _release_commit(path, git)
    _record(chan, _line("installed", sha, hours_ago=20), _line("rolled_back", sha, hours_ago=1, note="back to old"))
    r = _tag(path, chan)
    assert r.returncode != 0
    assert "rolled back" in r.stderr
    assert git("tag").strip() == ""


def test_tag_accepts_the_release_commit_when_its_parent_ran_here(repo):
    # The release commit (the version bump a pull request merges) never ran here, but the commit it
    # builds on did.
    path, git, chan = repo
    parent = git("rev-parse", "--short=12", "HEAD").strip()
    _release_commit(path, git)
    _record(chan, _line("installed", parent, hours_ago=13))
    r = _tag(path, chan)
    assert r.returncode == 0, r.stderr
    assert git("tag").split() == ["v9.9.9"]


def test_tag_refuses_the_release_commit_while_its_parent_is_soaking(repo):
    path, git, chan = repo
    parent = git("rev-parse", "--short=12", "HEAD").strip()
    _release_commit(path, git)
    _record(chan, _line("installed", parent, hours_ago=1))
    r = _tag(path, chan)
    assert r.returncode != 0
    assert f"{parent} ran here" in r.stderr
    assert re.search(r"about 11\.\dh left", r.stderr), r.stderr
    assert git("tag").strip() == ""


def test_tag_refuses_the_release_commit_that_changes_more_than_the_release(repo):
    # only the version files and the install docs ride on the parent's run: a release commit that
    # carries anything else has to have run itself
    path, git, chan = repo
    parent = git("rev-parse", "--short=12", "HEAD").strip()
    sha = _release_commit(path, git, extra="plangraph/checks.py")
    _record(chan, _line("installed", parent, hours_ago=13))
    r = _tag(path, chan)
    assert r.returncode != 0
    assert f"{sha} never ran here" in r.stderr
    assert git("tag").strip() == ""


def test_tag_accepts_the_release_commit_when_the_parent_was_rolled_back_after_running(repo):
    # the parent ran and stayed up; a later commit was the one that was rolled back
    path, git, chan = repo
    parent = git("rev-parse", "--short=12", "HEAD").strip()
    _release_commit(path, git)
    _record(chan, _line("installed", parent, hours_ago=13),
            _line("rolled_back", "0123456789ab", hours_ago=2, note="back to it"))
    r = _tag(path, chan)
    assert r.returncode == 0, r.stderr
    assert git("tag").split() == ["v9.9.9"]


def test_tag_accepts_the_release_commit_the_bump_itself_made(repo):
    # the file set the bump mode commits is the one the parent's run covers
    path, git, chan = repo
    parent = git("rev-parse", "--short=12", "HEAD").strip()
    r = subprocess.run([_tool("bash"), "scripts/release.sh", "9.9.9"], cwd=path, env=_env(chan),
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    git("update-ref", "refs/remotes/origin/main", "HEAD")     # the pull request was merged
    _record(chan, _line("installed", parent, hours_ago=13))
    r = _tag(path, chan)
    assert r.returncode == 0, r.stderr
    assert git("tag").split() == ["v9.9.9"]


def test_no_run_check_skips_the_run_check_and_says_so(repo):
    path, git, chan = repo
    _release_commit(path, git)                        # no record: without the flag this refuses
    r = _tag(path, chan, "--no-run-check")
    assert r.returncode == 0, r.stderr
    assert "skipping the run check" in r.stdout
    assert git("tag").split() == ["v9.9.9"]


def test_the_run_check_needs_this_checkout_to_know_main(repo):
    # Without an origin/main there is no main to read the record against (a test copy, or a clone with
    # no remote): the check is skipped and says so, as the CI check does without a remote.
    path, git, chan = repo
    _release_commit(path, git)
    git("update-ref", "-d", "refs/remotes/origin/main")
    r = _tag(path, chan)
    assert r.returncode == 0, r.stderr
    assert "no origin/main" in r.stdout
    assert git("tag").split() == ["v9.9.9"]


def test_bump_mode_does_not_read_the_record(repo):
    path, git, chan = repo
    r = subprocess.run([_tool("bash"), "scripts/release.sh", "9.9.9"], cwd=path, env=_env(chan),
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    assert git("log", "-1", "--format=%s").strip() == "Release v9.9.9"
    assert git("tag").strip() == ""
