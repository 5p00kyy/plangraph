"""scripts/release.sh: the bump commit points the install docs at the new release, and the tag is a
separate step run on main after the release pull request is merged."""
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).parent.parent
GATE = "plangraph/hermes_assets/plugins/plangraph-gate/plugin.yaml"
FILES = ("scripts/release.sh", "scripts/release_notes.py", "pyproject.toml", "CHANGELOG.md", "README.md", "docs/hermes.md", GATE)


def _version():
    return re.search(r'(?m)^version\s*=\s*"([^"]+)"', (ROOT / "pyproject.toml").read_text()).group(1)


def test_install_docs_name_the_current_release():
    # a test version (0.5.0rc1) leaves them on the last release, the newest dated section of the changelog
    v = re.search(r"(?m)^## \[(\d+\.\d+\.\d+)\]", (ROOT / "CHANGELOG.md").read_text()).group(1)
    assert _version() == v or re.search(r"rc\d+$", _version())
    assert f"git clone --branch v{v} https://github.com/5p00kyy/plangraph.git" in (ROOT / "README.md").read_text()
    assert f"git checkout v{v} && pipx install --force ." in (ROOT / "docs/hermes.md").read_text()


@pytest.fixture
def repo(tmp_path, monkeypatch):
    if not shutil.which("bash") or not shutil.which("git"):
        pytest.skip("needs bash and git")
    for k, v in (("GIT_AUTHOR_NAME", "t"), ("GIT_AUTHOR_EMAIL", "t@example.com"),
                 ("GIT_COMMITTER_NAME", "t"), ("GIT_COMMITTER_EMAIL", "t@example.com")):
        monkeypatch.setenv(k, v)
    for f in FILES:
        (tmp_path / f).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(ROOT / f, tmp_path / f)
    # the real Unreleased section may be empty (it is right after a release): give the copy something to release
    log = tmp_path / "CHANGELOG.md"
    log.write_text(re.sub(r"(?s)## \[Unreleased\]\n.*?(?=\n## \[)", "## [Unreleased]\n\nA test release that exists to exercise the release script, with a summary long enough to pass the check.\n\n### Fixed\n- A test entry.\n\n### Upgrading\nPlans from the last release open unchanged.\n", log.read_text(), count=1))
    git = lambda *a: subprocess.run(["git", *a], cwd=tmp_path, check=True, capture_output=True, text=True).stdout
    git("init", "-q", "-b", "main")
    git("add", "-A")
    git("commit", "-q", "-m", "base")
    return tmp_path, git


def _run(repo, *args):
    return subprocess.run(["bash", "scripts/release.sh", *args], cwd=repo, capture_output=True, text=True)


def _tool(name):
    """Absolute path to a tool release.sh needs; the repo fixture skips when bash or git is absent."""
    real = shutil.which(name)
    assert real is not None, f"needs {name}"
    return real


def _run_with_env(cwd, env, *args):
    """Like _run but with a custom environment, used to hide or fake gh."""
    return subprocess.run([_tool("bash"), "scripts/release.sh", *args], cwd=cwd, env=env, capture_output=True, text=True)


def _fake_gh(tmp_path, conclusion):
    """A bin dir whose gh echoes `conclusion`, i.e. the newest run's conclusion."""
    bin_dir = tmp_path / "fake-gh"
    bin_dir.mkdir()
    gh = bin_dir / "gh"
    gh.write_text(f'#!/usr/bin/env bash\necho "{conclusion}"\n')
    gh.chmod(0o755)
    return str(bin_dir)


def _path_without_gh(tmp_path):
    """A PATH dir holding the tools release.sh shells out to, but no gh."""
    farm = tmp_path / "no-gh"
    farm.mkdir()
    for tool in ("bash", "dirname", "git", "sed", "grep", "awk", "head", "python3"):
        (farm / tool).symlink_to(_tool(tool))
    return str(farm)


def _set_version(path, version):
    """Point the test repo's pyproject.toml at `version` so the tag step's version check passes."""
    text = (path / "pyproject.toml").read_text()
    new_text, n = re.subn(r'(?m)^version\s*=\s*"[^"]+"', f'version = "{version}"', text, count=1)
    assert n == 1
    (path / "pyproject.toml").write_text(new_text)


def test_bump_points_the_docs_at_the_new_release_and_does_not_tag(repo):
    path, git = repo
    r = _run(path, "9.9.9")
    assert r.returncode == 0, r.stderr
    assert 'version = "9.9.9"' in (path / "pyproject.toml").read_text()
    assert "git clone --branch v9.9.9 " in (path / "README.md").read_text()
    assert "git checkout v9.9.9 " in (path / "docs/hermes.md").read_text()
    assert "\nversion: 9.9.9\n" in (path / GATE).read_text()
    assert git("status", "--porcelain").strip() == ""                 # everything it changed is committed
    assert re.search(r"(?m)^## \[9\.9\.9\] - \d{4}-\d{2}-\d{2}$", (path / "CHANGELOG.md").read_text())
    assert git("log", "-1", "--format=%s").strip() == "Release v9.9.9"
    assert git("tag").strip() == ""
    assert "--tag 9.9.9" in r.stdout


def test_tag_step_tags_only_the_released_version(repo):
    path, git = repo
    assert _run(path, "9.9.9").returncode == 0
    refused = _run(path, "--tag", "9.9.8")
    assert refused.returncode != 0 and "not 9.9.8" in refused.stderr
    r = _run(path, "--tag", "9.9.9")
    assert r.returncode == 0, r.stderr
    assert git("tag").split() == ["v9.9.9"]
    assert git("cat-file", "-t", "v9.9.9").strip() == "tag"          # annotated
    assert _run(path, "--tag", "9.9.9").returncode != 0               # never re-tags


def test_the_gateway_client_reports_the_installed_version():
    import plangraph
    from plangraph import hermes_gateway
    assert hermes_gateway.CLIENT["version"] == plangraph.__version__


def test_bump_dates_the_section_and_adds_no_boilerplate(repo):
    path, git = repo
    assert _run(path, "9.9.9").returncode == 0
    changelog = (path / "CHANGELOG.md").read_text()
    assert re.search(r"(?m)^## \[9\.9\.9\] - \d{4}-\d{2}-\d{2}\n\nA test release", changelog)
    assert "Plan format" not in changelog


def _release_section(path, git, body):
    _set_version(path, "9.9.9")
    (path / "scripts").mkdir(exist_ok=True)
    shutil.copy(ROOT / "scripts/release_notes.py", path / "scripts/release_notes.py")
    (path / "CHANGELOG.md").write_text("# Changelog\n\n## [Unreleased]\n\n## [9.9.9] - 2026-12-10\n\n" + body)
    git("add", "-A")
    git("commit", "-q", "-m", "setup")
    return _run(path, "--tag", "9.9.9", "--no-ci-check")


def test_tag_refuses_notes_without_a_summary_or_upgrading_section(repo):
    path, git = repo
    r = _release_section(path, git, "### Fixed\n- A fix.\n")
    assert r.returncode != 0
    assert "summary" in r.stderr and "Upgrading" in r.stderr
    assert git("tag").strip() == ""


def test_tag_refuses_the_old_plan_format_shorthand(repo):
    path, git = repo
    r = _release_section(path, git, "Plan format: unchanged\n\nA test release that exists to exercise the release script, with a summary long enough to pass the check.\n\n### Fixed\n- A test entry.\n\n### Upgrading\nPlans from the last release open unchanged.\n")
    assert r.returncode != 0 and "Plan format" in r.stderr


def test_tag_accepts_ready_notes(repo):
    path, git = repo
    r = _release_section(path, git, "A test release that exists to exercise the release script, with a summary long enough to pass the check.\n\n### Fixed\n- A test entry.\n\n### Upgrading\nPlans from the last release open unchanged.\n")
    assert r.returncode == 0, r.stderr
    assert git("tag").split() == ["v9.9.9"]


def _tag_with_fake_ci(repo, tmp_path, conclusion, *extra):
    """Bump, give the repo a remote so CI would be checked, and tag via a fake gh."""
    path, git = repo
    assert _run(path, "9.9.9").returncode == 0
    git("remote", "add", "origin", "https://github.com/example/plangraph.git")
    env = {**os.environ, "PATH": f"{_fake_gh(tmp_path, conclusion)}:{os.environ['PATH']}"}
    return _run_with_env(path, env, "--tag", "9.9.9", *extra), git


def test_tag_accepts_when_the_newest_ci_run_is_green(repo, tmp_path):
    r, git = _tag_with_fake_ci(repo, tmp_path, "success")
    assert r.returncode == 0, r.stderr
    assert git("tag").split() == ["v9.9.9"]


def test_tag_refuses_when_the_newest_ci_run_is_not_green(repo, tmp_path):
    r, git = _tag_with_fake_ci(repo, tmp_path, "failure")
    assert r.returncode != 0
    assert "did not succeed" in r.stderr
    assert git("tag").strip() == ""


def test_tag_refuses_when_no_ci_run_is_found(repo, tmp_path):
    r, git = _tag_with_fake_ci(repo, tmp_path, "")
    assert r.returncode != 0
    assert "no CI run" in r.stderr
    assert git("tag").strip() == ""


def test_no_ci_check_skips_the_ci_check_and_says_so(repo, tmp_path):
    # the fake gh would refuse if the CI check ran; --no-ci-check must skip it entirely
    r, git = _tag_with_fake_ci(repo, tmp_path, "failure", "--no-ci-check")
    assert r.returncode == 0, r.stderr
    assert "skipping the CI check" in r.stdout
    assert git("tag").split() == ["v9.9.9"]


def test_tag_refuses_when_gh_is_missing(repo, tmp_path):
    path, git = repo
    assert _run(path, "9.9.9").returncode == 0
    env = {**os.environ, "PATH": _path_without_gh(tmp_path)}
    r = _run_with_env(path, env, "--tag", "9.9.9")
    assert r.returncode != 0
    assert "gh is not installed" in r.stderr
    assert git("tag").strip() == ""


def test_a_test_version_leaves_the_notes_and_install_docs_for_the_release(repo):
    path, git = repo
    before = {f: (path / f).read_text() for f in ("CHANGELOG.md", "README.md", "docs/hermes.md")}
    last = re.search(r"compare/v(.*)\.\.\.HEAD", before["CHANGELOG.md"]).group(1)
    r = _run(path, "9.9.0rc1")
    assert r.returncode == 0, r.stderr
    assert 'version = "9.9.0rc1"' in (path / "pyproject.toml").read_text()
    assert "\nversion: 9.9.0rc1\n" in (path / GATE).read_text()
    assert before == {f: (path / f).read_text() for f in before}
    t = _run(path, "--tag", "9.9.0rc1")
    assert t.returncode == 0, t.stderr
    # the release after it: dated, and compared with the last release rather than the test version
    r = _run(path, "9.9.0")
    assert r.returncode == 0, r.stderr
    log = (path / "CHANGELOG.md").read_text()
    assert re.search(r"(?m)^## \[9\.9\.0\] - \d{4}-\d{2}-\d{2}$", log)
    assert f"compare/v{last}...v9.9.0\n" in log and "rc1" not in log
    assert _run(path, "--tag", "9.9.0").returncode == 0
    assert git("tag").split() == ["v9.9.0", "v9.9.0rc1"]


@pytest.mark.parametrize("bad", ["9.9.0rc", "9.9.0rc0", "9.9.0-rc1", "9.9.0beta1"])
def test_other_spellings_of_a_test_version_are_refused(repo, bad):
    assert _run(repo[0], bad).returncode == 2


@pytest.mark.parametrize("version,flag", [("9.9.0rc1", True), ("9.9.0", False)])
def test_only_a_test_version_is_published_as_a_pre_release(repo, tmp_path, version, flag):
    path, git = repo
    assert _run(path, version).returncode == 0
    git("tag", f"v{version}")
    git("init", "-q", "--bare", "origin.git")
    git("remote", "add", "origin", str(path / "origin.git"))
    git("push", "-q", "origin", f"v{version}")
    bin_dir = tmp_path / "gh-bin"
    bin_dir.mkdir()
    gh = bin_dir / "gh"
    gh.write_text(f"""#!/usr/bin/env bash
case "$1 $2" in
  "release view") [[ -f "{tmp_path}/made" ]] && echo url || exit 1 ;;
  "run list") echo "1 success" ;;
  "run download") touch "${{@: -1}}/a.whl" "${{@: -1}}/a.tar.gz" ;;
  "release create") echo "$*" > "{tmp_path}/made" ;;
esac
""")
    gh.chmod(0o755)
    r = _run_with_env(path, {**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}"}, "--publish", version)
    assert r.returncode == 0, r.stderr
    assert ("--prerelease" in (tmp_path / "made").read_text()) is flag


def test_an_urgent_patch_is_tagged_on_its_own_release_branch(repo):
    path, git = repo
    git("update-ref", "refs/remotes/origin/main", "HEAD")
    assert _run(path, "9.8.1").returncode == 0
    refused = _run(path, "--tag", "9.8.1", "--no-run-check")
    assert refused.returncode != 0 and "not on origin/main" in refused.stderr
    git("update-ref", "refs/remotes/origin/release/9.7", "HEAD")      # another minor's branch does not count
    assert _run(path, "--tag", "9.8.1", "--no-run-check").returncode != 0
    git("update-ref", "refs/remotes/origin/release/9.8", "HEAD")
    r = _run(path, "--tag", "9.8.1", "--no-run-check")
    assert r.returncode == 0, r.stderr


def test_a_test_version_is_tagged_from_its_own_version_branch(repo):
    path, git = repo
    base = git("rev-parse", "HEAD").strip()
    assert _run(path, "9.5.0rc1").returncode == 0
    git("update-ref", "refs/remotes/origin/main", base)                # main does not hold the unreleased minor
    refused = _run(path, "--tag", "9.5.0rc1", "--no-run-check")
    assert refused.returncode != 0
    assert "not on origin/main or origin/9.5" in refused.stderr
    git("update-ref", "refs/remotes/origin/9.6", "HEAD")               # another minor's branch does not count
    assert _run(path, "--tag", "9.5.0rc1", "--no-run-check").returncode != 0
    git("update-ref", "refs/remotes/origin/9.5", "HEAD")
    r = _run(path, "--tag", "9.5.0rc1", "--no-run-check")
    assert r.returncode == 0, r.stderr
    assert git("tag").split() == ["v9.5.0rc1"]


def test_a_final_version_is_not_tagged_from_the_version_branch(repo):
    path, git = repo
    base = git("rev-parse", "HEAD").strip()
    assert _run(path, "9.5.0").returncode == 0
    git("update-ref", "refs/remotes/origin/main", base)
    git("update-ref", "refs/remotes/origin/9.5", "HEAD")
    refused = _run(path, "--tag", "9.5.0", "--no-run-check")
    assert refused.returncode != 0 and "not on origin/main" in refused.stderr
    assert git("tag").strip() == ""
