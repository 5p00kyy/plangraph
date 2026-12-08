"""scripts/release.sh: the bump commit points the install docs at the new release, and the tag is a
separate step run on main after the release pull request is merged."""
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).parent.parent
GATE = "plangraph/hermes_assets/plugins/plangraph-gate/plugin.yaml"
FILES = ("scripts/release.sh", "pyproject.toml", "CHANGELOG.md", "README.md", "docs/hermes.md", GATE)


def _version():
    return re.search(r'(?m)^version\s*=\s*"([^"]+)"', (ROOT / "pyproject.toml").read_text()).group(1)


def test_install_docs_name_the_current_release():
    v = _version()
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
    log.write_text(log.read_text().replace("## [Unreleased]\n", "## [Unreleased]\n\n### Fixed\n- A test entry.\n", 1))
    git = lambda *a: subprocess.run(["git", *a], cwd=tmp_path, check=True, capture_output=True, text=True).stdout
    git("init", "-q", "-b", "main")
    git("add", "-A")
    git("commit", "-q", "-m", "base")
    return tmp_path, git


def _run(repo, *args):
    return subprocess.run(["bash", "scripts/release.sh", *args], cwd=repo, capture_output=True, text=True)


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
