"""A leaked PYTHONPATH must not break the command line.

cli.main re-execs itself once with PYTHONPATH and PYTHONHOME removed and PLANGRAPH_CLEAN_ENV set,
so plangraph runs its own installed code no matter what the worker shell leaked; every child
process then inherits that clean environment. PLANGRAPH_KEEP_PYTHONPATH opts out, a source
checkout (no site-packages in the package path) skips the re-exec, and the marker makes a second
re-exec impossible, so the pair cannot loop. The subprocess tests are the adversarial cases: the
CLI under a PYTHONPATH holding a broken pydantic_core stub must still exit 0 — the stub kills the
unfixed code on import (mcp -> pydantic -> pydantic_core), and a re-exec loop would hang until
the test's timeout."""
import os
import subprocess
import sys
from pathlib import Path

import pytest

from plangraph import cli

REPO = Path(__file__).resolve().parent.parent


class _Reexeced(Exception):
    """Raised in place of os.execve so a test can inspect the re-exec instead of running it."""


def _fake_site_packages(tmp_path: Path) -> Path:
    """A folder laid out like site-packages holding this repo's plangraph package. This venv
    installs plangraph editable, mapped at a source checkout — never under site-packages — so the
    subprocess tests build the layout the re-exec rule looks for. The symlink keeps the package
    path under a `site-packages` component without copying the repo."""
    sp = tmp_path / "site-packages"
    sp.mkdir()
    (sp / "plangraph").symlink_to(REPO / "plangraph")
    return sp


def _broken_pydantic_core(tmp_path: Path) -> Path:
    """A PYTHONPATH folder holding a pydantic_core that raises on import."""
    stub = tmp_path / "stub"
    (stub / "pydantic_core").mkdir(parents=True)
    (stub / "pydantic_core" / "__init__.py").write_text('raise ImportError("broken stub on PYTHONPATH")\n')
    return stub


def _subprocess_env(tmp_path: Path, pythonpath: str) -> dict:
    """The worker shell's environment minus anything the guard itself reads: the child starts
    with a leaked PYTHONPATH and nothing else plangraph-specific set."""
    env = {k: v for k, v in os.environ.items()
           if k not in ("PLANGRAPH_CLEAN_ENV", "PLANGRAPH_KEEP_PYTHONPATH", "PYTHONHOME")}
    env["PYTHONPATH"] = pythonpath
    env["PLANGRAPH_VAULT"] = str(tmp_path / "vault")
    env["PLANGRAPH_CONFIG"] = str(tmp_path / "settings.yaml")
    env["PLANGRAPH_JOURNAL_DIR"] = str(tmp_path / "journal")
    for v in ("XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME", "XDG_CACHE_HOME"):
        env[v] = str(tmp_path / v)
    return env


def _run_cli_subprocess(argv: list[str], cwd: Path, tmp_path: Path) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, *argv], cwd=cwd,
                          env=_subprocess_env(tmp_path, str(_broken_pydantic_core(tmp_path))),
                          capture_output=True, text=True, timeout=120)


def test_version_under_a_broken_pydantic_core_exits_0_without_a_loop(tmp_path):
    """The adversarial case from the brief: `--version` in a subprocess whose PYTHONPATH holds a
    broken pydantic_core stub. The process re-execs once onto a clean environment; a loop would
    never return and the run times out, a killed import exits non-zero."""
    sp = _fake_site_packages(tmp_path)
    proc = _run_cli_subprocess(["-m", "plangraph.cli", "--version"], sp, tmp_path)
    assert proc.returncode == 0, f"exit {proc.returncode}\nstdout: {proc.stdout}\nstderr: {proc.stderr}"
    assert proc.stdout.startswith("plangraph ")
    assert "broken stub" not in proc.stderr


def test_the_console_script_entry_survives_too(tmp_path):
    """The same, through a console script like `plangraph = plangraph.cli:main`: the script is
    replayed by its own path, not turned into a file run that breaks relative imports."""
    sp = _fake_site_packages(tmp_path)
    script = sp / "plangraph-console"
    script.write_text("import sys\nfrom plangraph.cli import main\nsys.exit(main())\n")
    proc = _run_cli_subprocess([str(script), "--version"], sp, tmp_path)
    assert proc.returncode == 0, f"exit {proc.returncode}\nstdout: {proc.stdout}\nstderr: {proc.stderr}"
    assert proc.stdout.startswith("plangraph ")
    assert "broken stub" not in proc.stderr


def test_with_the_opt_out_the_leak_really_breaks_the_cli(tmp_path):
    """The contrast that proves the adversarial case is real: with PLANGRAPH_KEEP_PYTHONPATH set
    the re-exec is skipped, the stub shadows the installed pydantic_core, and the import chain
    (mcp -> pydantic -> pydantic_core) dies — the exit 0 above is the re-exec's doing, not a
    stub that never got a chance to break anything."""
    sp = _fake_site_packages(tmp_path)
    env = _subprocess_env(tmp_path, str(_broken_pydantic_core(tmp_path)))
    env["PLANGRAPH_KEEP_PYTHONPATH"] = "1"
    proc = subprocess.run([sys.executable, "-m", "plangraph.cli", "--version"],
                          cwd=sp, env=env, capture_output=True, text=True, timeout=120)
    assert proc.returncode != 0
    assert "broken stub" in proc.stderr


def _prepare_leak(monkeypatch, tmp_path, *, marker=None, keep=None, site_packages=True):
    """Set the environment the guard reads: a leaked PYTHONPATH and PYTHONHOME, the marker or the
    opt-out as asked, and a package path under (or not under) a site-packages folder."""
    monkeypatch.setenv("PYTHONPATH", str(_broken_pydantic_core(tmp_path)))
    monkeypatch.setenv("PYTHONHOME", str(tmp_path / "pythonhome"))
    monkeypatch.delenv(cli._CLEAN_ENV_MARKER, raising=False)
    monkeypatch.delenv(cli._KEEP_PYTHONPATH, raising=False)
    if marker is not None:
        monkeypatch.setenv(cli._CLEAN_ENV_MARKER, marker)
    if keep is not None:
        monkeypatch.setenv(cli._KEEP_PYTHONPATH, keep)
    pkg = (_fake_site_packages(tmp_path) / "plangraph" / "cli.py") if site_packages \
        else (REPO / "plangraph" / "cli.py")
    monkeypatch.setattr(cli, "__file__", str(pkg))


def _capture_reexec(monkeypatch) -> list:
    calls = []

    def fake_execve(exe, argv, env):
        calls.append((exe, list(argv), dict(env)))
        raise _Reexeced()

    monkeypatch.setattr(os, "execve", fake_execve)
    return calls


def test_main_reexecs_once_with_a_clean_environment(monkeypatch, tmp_path):
    """The re-exec drops exactly PYTHONPATH and PYTHONHOME, keeps every other variable, carries
    the marker, and replays the same entry — here the console-script form."""
    _prepare_leak(monkeypatch, tmp_path)
    monkeypatch.setenv("PLANGRAPH_UNRELATED_KEEP", "yes")
    calls = _capture_reexec(monkeypatch)
    monkeypatch.setattr(sys, "argv", ["plangraph", "--version"])
    with pytest.raises(_Reexeced):
        cli.main(["--version"])
    assert len(calls) == 1
    exe, argv, env = calls[0]
    assert exe == sys.executable
    assert argv == [sys.executable, "plangraph", "--version"]
    assert "PYTHONPATH" not in env and "PYTHONHOME" not in env
    assert env[cli._CLEAN_ENV_MARKER] == "1"
    assert env["PLANGRAPH_UNRELATED_KEEP"] == "yes"


def test_a_module_entry_is_replayed_as_module_not_as_a_file(monkeypatch, tmp_path):
    """Under -m, sys.argv[0] is the module's file path; replaying it as a plain file would break
    the package's relative imports, so the re-exec replays `-m <module>` instead. This is also
    the env the re-exec'd child gets: the marker set, so it never re-execs again."""
    _prepare_leak(monkeypatch, tmp_path)
    calls = _capture_reexec(monkeypatch)
    monkeypatch.setattr(cli, "__name__", "__main__")
    monkeypatch.setattr(sys, "argv", [str(REPO / "plangraph" / "cli.py"), "--version"])
    with pytest.raises(_Reexeced):
        cli.main(["--version"])
    assert len(calls) == 1
    exe, argv, env = calls[0]
    assert argv == [sys.executable, "-m", "plangraph.cli", "--version"]
    assert env[cli._CLEAN_ENV_MARKER] == "1"


def test_the_marker_stops_a_second_reexec(monkeypatch, tmp_path, capsys):
    """With the marker set the guard never fires again: main runs the command itself (a loop
    would call os.execve a second time)."""
    _prepare_leak(monkeypatch, tmp_path, marker="1")
    calls = _capture_reexec(monkeypatch)
    with pytest.raises(SystemExit) as exit_info:
        cli.main(["--version"])
    assert calls == []
    assert exit_info.value.code == 0
    assert "plangraph" in capsys.readouterr().out


def test_keep_pythonpath_opts_out_of_the_reexec(monkeypatch, tmp_path, capsys):
    _prepare_leak(monkeypatch, tmp_path, keep="1")
    calls = _capture_reexec(monkeypatch)
    with pytest.raises(SystemExit) as exit_info:
        cli.main(["--version"])
    assert calls == []
    assert exit_info.value.code == 0


def test_a_source_checkout_keeps_its_pythonpath(monkeypatch, tmp_path, capsys):
    """Not installed under site-packages (a checkout, a worktree): dropping PYTHONPATH could
    un-import plangraph altogether, so the re-exec is skipped."""
    _prepare_leak(monkeypatch, tmp_path, site_packages=False)
    calls = _capture_reexec(monkeypatch)
    with pytest.raises(SystemExit) as exit_info:
        cli.main(["--version"])
    assert calls == []
    assert exit_info.value.code == 0


def test_no_pythonpath_no_reexec(monkeypatch, tmp_path, capsys):
    _prepare_leak(monkeypatch, tmp_path)
    monkeypatch.delenv("PYTHONPATH", raising=False)
    calls = _capture_reexec(monkeypatch)
    with pytest.raises(SystemExit) as exit_info:
        cli.main(["--version"])
    assert calls == []
    assert exit_info.value.code == 0