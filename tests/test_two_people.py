"""The bench every shared-plan test builds on: two people, one repository, no shared process or machine state."""
from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

from tests import two_people as bench
from tests.two_people import REPO, two_people  # noqa: F401  (fixture re-export)


def _git(cwd: Path, *args: str) -> str:
    r = subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, f"git {' '.join(args)} failed in {cwd}:\n{r.stderr}"
    return r.stdout.strip()


def test_origin_is_bare_with_a_dev_branch_and_two_files(two_people):
    alice, bo, origin = two_people
    assert alice.name == "alice" and bo.name == "bo"
    assert alice.repo != bo.repo
    assert _git(origin, "rev-parse", "--is-bare-repository") == "true"
    assert _git(origin, "for-each-ref", "--format=%(refname:short)", "refs/heads") == "dev"
    files = _git(alice.repo, "ls-tree", "--name-only", "-r", "dev").splitlines()
    assert len(files) == 2
    for f in files:
        assert (alice.repo / f).is_file() and (bo.repo / f).is_file()
    for p in (alice, bo):
        assert _git(p.repo, "rev-parse", "--abbrev-ref", "HEAD") == "dev"
        assert _git(p.repo, "remote", "get-url", "origin") == str(origin)


def test_each_clone_carries_its_own_identity(two_people):
    alice, bo, _ = two_people
    assert _git(alice.repo, "config", "--local", "user.name") == "alice"
    assert _git(alice.repo, "config", "--local", "user.email") == "alice@example.com"
    assert _git(bo.repo, "config", "--local", "user.name") == "bo"
    assert _git(bo.repo, "config", "--local", "user.email") == "bo@example.com"


def test_person_env_holds_their_own_folders(two_people):
    alice, bo, _ = two_people
    for p in (alice, bo):
        env = p.env
        assert env["PLANGRAPH_VAULT"] == str(p.vault)
        assert env["PLANGRAPH_JOURNAL_DIR"] == str(p.root / "journal")
        assert env["PLANGRAPH_CONFIG"] == str(p.root / "config.yaml")
        assert env["XDG_DATA_HOME"] == str(p.root / "data")
        assert env["XDG_STATE_HOME"] == str(p.root / "state")
        assert env["XDG_CONFIG_HOME"] == str(p.root / "config")
        assert env["XDG_CACHE_HOME"] == str(p.root / "cache")
        assert env["HOME"] == str(p.home)
        assert env["HERMES_HOME"] == str(p.root / "hermes")
        assert "HERMES_KANBAN_DB" not in env
        assert env["PYTHONPATH"].split(os.pathsep)[0] == str(REPO)
    assert alice.env["PLANGRAPH_VAULT"] != bo.env["PLANGRAPH_VAULT"]


def test_run_imports_the_plangraph_under_test(two_people):
    alice, bo, _ = two_people
    for p in (alice, bo):
        out = p.run("import plangraph; print(plangraph.__file__)")
        got = Path(out.strip()).resolve()
        assert got == (REPO / "plangraph" / "__init__.py").resolve()
        assert REPO.resolve() in got.parents
        assert Path(bench.REPO).resolve() == REPO.resolve()


def test_run_refuses_a_plangraph_from_outside_the_tree(two_people, monkeypatch, tmp_path):
    alice, _, _ = two_people
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.setattr(bench, "REPO", elsewhere)
    with pytest.raises(RuntimeError) as exc:
        alice.run("print('should not run')")
    assert "not from the tree under test" in str(exc.value)
    assert "should not run" not in str(exc.value)


def test_service_vault_inside_run_is_the_person_s_own(two_people):
    alice, bo, _ = two_people
    for p in (alice, bo):
        out = p.run("from plangraph import service; print(service.VAULT)")
        assert Path(out.strip()) == p.vault
    assert alice.vault != bo.vault


def test_machine_variables_do_not_reach_a_person(two_people, monkeypatch, tmp_path):
    alice, bo, _ = two_people
    machine = {
        "PLANGRAPH_VAULT": str(tmp_path / "machine-vault"),
        "PLANGRAPH_JOURNAL_DIR": str(tmp_path / "machine-journal"),
        "PLANGRAPH_CONFIG": str(tmp_path / "machine-config.yaml"),
        "PLANGRAPH_EXTRA": "from-the-machine",
        "XDG_CONFIG_HOME": str(tmp_path / "machine-config"),
        "XDG_DATA_HOME": str(tmp_path / "machine-data"),
        "XDG_STATE_HOME": str(tmp_path / "machine-state"),
        "XDG_CACHE_HOME": str(tmp_path / "machine-cache"),
        "HERMES_HOME": str(tmp_path / "machine-hermes"),
        "HERMES_KANBAN_DB": str(tmp_path / "machine-hermes" / "kanban.db"),
    }
    for k, v in machine.items():
        monkeypatch.setenv(k, v)
    for p in (alice, bo):
        out = p.run("""
import json, os
from plangraph import overlays, registry, service, settings
print(json.dumps({
    "vault": str(service.VAULT),
    "settings": str(settings.path()),
    "home": os.environ["HOME"],
    "hermes": str(overlays.HERMES),
    "registry_hermes": str(registry.HERMES),
    "env": {k: v for k, v in sorted(os.environ.items()) if k.startswith(("PLANGRAPH_", "XDG_", "HERMES_"))},
}))
""")
        got = json.loads(out)
        assert got["vault"] == str(p.vault)
        assert got["settings"] == str(p.root / "config.yaml")
        assert got["home"] == str(p.home)
        assert got["hermes"] == str(p.root / "hermes")
        assert got["registry_hermes"] == str(p.root / "hermes")
        assert got["env"]["PLANGRAPH_VAULT"] == str(p.vault)
        assert got["env"]["PLANGRAPH_JOURNAL_DIR"] == str(p.journal)
        assert got["env"]["PLANGRAPH_CONFIG"] == str(p.config)
        assert "PLANGRAPH_EXTRA" not in got["env"]
        assert got["env"]["HERMES_HOME"] == str(p.root / "hermes")
        assert "HERMES_KANBAN_DB" not in got["env"]
        for key in ("XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME", "XDG_CACHE_HOME"):
            assert got["env"][key] != machine[key]
            assert got["env"][key].startswith(str(p.root))
        assert str(tmp_path / "machine") not in out


def test_two_people_do_not_see_each_other_s_files(two_people):
    alice, bo, _ = two_people
    alice.run("open(r'%s', 'w').write('alice only')\n" % (alice.vault / "plan.md").as_posix())
    assert (alice.vault / "plan.md").read_text() == "alice only"
    out = bo.run("""
import json
from pathlib import Path
from plangraph import service
print(json.dumps(sorted(p.name for p in Path(service.VAULT).iterdir())))
""")
    assert json.loads(out) == []


def test_run_raises_with_stderr_on_failure(two_people):
    alice, _, _ = two_people
    with pytest.raises(RuntimeError) as exc:
        alice.run("import sys; print('the reason', file=sys.stderr); sys.exit(3)")
    msg = str(exc.value)
    assert "the reason" in msg
    assert "exit 3" in msg


def test_people_commit_as_themselves_and_share_through_origin(two_people):
    alice, bo, origin = two_people
    alice.run("""
import subprocess
open('alice.txt', 'w').write('from alice\\n')
subprocess.run(['git', 'add', 'alice.txt'], check=True)
subprocess.run(['git', 'commit', '-qm', 'alice change'], check=True)
subprocess.run(['git', 'push', '-q', 'origin', 'dev'], check=True)
""")
    assert _git(origin, "log", "-1", "--format=%an <%ae>", "dev") == "alice <alice@example.com>"
    bo.run("""
import subprocess
subprocess.run(['git', 'pull', '-q', '--ff-only'], check=True)
""")
    assert (bo.repo / "alice.txt").read_text() == "from alice\n"
    assert _git(bo.repo, "rev-parse", "HEAD") == _git(origin, "rev-parse", "dev")
