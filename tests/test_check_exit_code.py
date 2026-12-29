"""`plangraph check` exits nonzero when it prints an [error], and 0 on warnings alone."""
import os
import subprocess
import sys


def _run_check(tmp_path, name, body):
    vault = tmp_path / name
    vault.mkdir()
    (vault / ".plangraph-scratch").touch()
    (vault / "p.md").write_text(body)
    env = dict(os.environ)
    env.pop("PYTHONPATH", None)
    env["PLANGRAPH_VAULT"] = str(vault)
    env["PLANGRAPH_JOURNAL_DIR"] = str(vault / "journal")
    return subprocess.run([sys.executable, "-m", "plangraph.cli", "check", str(vault / "p.md")],
                          capture_output=True, text=True, env=env)


def test_check_with_an_error_exits_nonzero(tmp_path):
    r = _run_check(tmp_path, "error", "# Trial\n## Work\n### Design\nsize:: S\naccept:: run: true\n"
                                     "### Scaffold\nsize:: S\nneeds:: [[#Scaffold]]\naccept:: run: true\n")
    assert "[error]" in r.stdout
    assert r.returncode != 0, r.stdout


def test_check_with_only_a_warning_exits_zero(tmp_path):
    r = _run_check(tmp_path, "warn", "# Trial\n## Work\n### Design\nsize:: S\n")
    assert "[warn]" in r.stdout
    assert "[error]" not in r.stdout
    assert r.returncode == 0, r.stdout
