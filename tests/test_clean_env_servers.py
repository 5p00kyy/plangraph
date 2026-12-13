"""The MCP and serve entry points survive a leaked PYTHONPATH, the way the CLI does.

`plangraph.cli` re-execs itself once onto a clean environment. `plangraph-mcp`
(`plangraph.mcp_server:main`) and `plangraph-serve` (`plangraph.api:main`) import third-party
packages (`mcp.server.mcpserver`, `fastapi`) at module import time, so each runs the same guard
*before* those imports: a leaked PYTHONPATH (a worker shell's, another virtualenv's) that shadows
a dependency would otherwise kill the entry point on import, before `main` could act. These are
the adversarial subprocess cases: under a PYTHONPATH holding a broken `pydantic_core` stub (both
`mcp` and `fastapi` reach it through pydantic) each of the three entry points must still start —
the stub kills the unfixed import chain; `PLANGRAPH_KEEP_PYTHONPATH` opts out, and the stub then
really kills the process, proving the exit 0 was the re-exec's doing; and a process that already
carries the re-exec marker does not re-exec a second time.

Two shapes are covered, because the re-exec has to replay the entry point the way it was started:
the console-script harnesses below (argv[0] is the script, cli's own case), and the
`python -m plangraph.mcp_server` / `-m plangraph.api` modules — under -m sys.argv[0] is the
module's file path, which replayed as a plain script breaks the package's relative imports, so
each server module replays `-m <its own name>` instead.

The harness scripts are written inside the fake site-packages folder: after the re-exec drops
PYTHONPATH, `plangraph` is still importable because the replayed script's own folder is sys.path[0]
(exactly the console-script layout `plangraph-mcp = plangraph.mcp_server:main` uses). The `-m`
runs are started from that folder too, so `-m` finds the package there once PYTHONPATH is gone.
"""
import json
import os
import select
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent

# Each harness is the console script's own shape — import the entry module and call its main —
# with the thing main() would block on stubbed out, so the run reaches its last line. The guard
# has already run at import time by then.
_MCP_ENTRY = """\
import json, os
from plangraph import mcp_server
mcp_server.mcp.run = lambda *a, **k: None      # do not actually serve
mcp_server.main()
print(json.dumps({"pythonpath_kept": "PYTHONPATH" in os.environ}))
"""

_SERVE_ENTRY = """\
import json, os
import uvicorn
uvicorn.run = lambda app, **kw: None           # do not actually bind a port
from plangraph import api
api.main()
print(json.dumps({"pythonpath_kept": "PYTHONPATH" in os.environ}))
"""

_CLI_ENTRY = """\
import json, os
from plangraph import cli
cli.main(["list"])
print(json.dumps({"pythonpath_kept": "PYTHONPATH" in os.environ}))
"""

_ENTRIES = [("plangraph-mcp", _MCP_ENTRY), ("plangraph-serve", _SERVE_ENTRY), ("plangraph-cli", _CLI_ENTRY)]


def _fake_site_packages(tmp_path: Path) -> Path:
    """A folder laid out like site-packages holding this repo's plangraph package. This venv
    installs plangraph editable, mapped at a source checkout — never under site-packages — so the
    subprocess tests build the layout the re-exec rule looks for. The symlink keeps the package
    path under a `site-packages` component without copying the repo."""
    sp = tmp_path / "site-packages"
    sp.mkdir(parents=True)
    (sp / "plangraph").symlink_to(REPO / "plangraph")
    return sp


def _broken_pydantic_core(tmp_path: Path) -> Path:
    """A PYTHONPATH folder holding a pydantic_core that raises on import. mcp and fastapi both
    reach it through pydantic, so the one stub shadows a dependency of both server entry points."""
    stub = tmp_path / "stub"
    (stub / "pydantic_core").mkdir(parents=True)
    (stub / "pydantic_core" / "__init__.py").write_text('raise ImportError("broken stub on PYTHONPATH")\n')
    return stub


def _harmless_pythonpath(tmp_path: Path) -> Path:
    """A PYTHONPATH folder that shadows nothing: the marker test needs the leak to be harmless so
    the entry point starts either way and the run can report whether it re-exec'd."""
    d = tmp_path / "harmless"
    d.mkdir(parents=True)
    return d


def _subprocess_env(tmp_path: Path, pythonpath: str) -> dict:
    """The worker shell's environment minus anything the guard itself reads: the child starts with
    a leaked PYTHONPATH and nothing else plangraph-specific set."""
    env = {k: v for k, v in os.environ.items()
           if k not in ("PLANGRAPH_CLEAN_ENV", "PLANGRAPH_KEEP_PYTHONPATH", "PYTHONHOME")}
    env["PYTHONPATH"] = pythonpath
    env["PLANGRAPH_VAULT"] = str(tmp_path / "vault")
    env["PLANGRAPH_CONFIG"] = str(tmp_path / "settings.yaml")
    env["PLANGRAPH_JOURNAL_DIR"] = str(tmp_path / "journal")
    for v in ("XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME", "XDG_CACHE_HOME"):
        env[v] = str(tmp_path / v)
    return env


def _run_entry(tmp_path: Path, name: str, body: str, pythonpath: Path, **extra) -> subprocess.CompletedProcess:
    """Write the harness inside the fake site-packages folder and run it there."""
    sp = _fake_site_packages(tmp_path)
    entry = sp / name
    entry.write_text(body)
    env = _subprocess_env(tmp_path, str(pythonpath))
    env.update(extra)
    return subprocess.run([sys.executable, str(entry)], cwd=sp, env=env,
                          capture_output=True, text=True, timeout=120)


def _pythonpath_kept(proc: subprocess.CompletedProcess) -> bool:
    """The last stdout line the harness prints: whether the process still has PYTHONPATH, i.e.
    whether the guard left it alone (True) or re-exec'd onto a clean environment (False)."""
    return json.loads(proc.stdout.strip().splitlines()[-1])["pythonpath_kept"]


@pytest.mark.parametrize("name,body", _ENTRIES)
def test_each_entry_point_starts_under_a_broken_dependency_on_pythonpath(tmp_path, name, body):
    """The adversarial case from the brief: a leaked PYTHONPATH holding a broken pydantic_core
    stub, which kills the unfixed import chain. Each entry point re-execs once onto a clean
    environment, so it starts (exit 0) and the leak is gone — a re-exec loop would never return
    and the run would time out, and a killed import would exit non-zero with the stub's message."""
    proc = _run_entry(tmp_path, name, body, _broken_pydantic_core(tmp_path))
    assert proc.returncode == 0, f"exit {proc.returncode}\nstdout: {proc.stdout}\nstderr: {proc.stderr}"
    assert "broken stub" not in proc.stderr
    assert _pythonpath_kept(proc) is False     # the re-exec dropped the leak


@pytest.mark.parametrize("name,body", [e for e in _ENTRIES if e[0] != "plangraph-cli"])
def test_the_opt_out_really_breaks_the_servers(tmp_path, name, body):
    """The contrast that proves the adversarial case is real: with PLANGRAPH_KEEP_PYTHONPATH set
    the re-exec is skipped, the stub shadows the installed pydantic_core, and the import chain
    (mcp / fastapi -> pydantic -> pydantic_core) dies — the exit 0 above is the re-exec's doing,
    not a stub that never got a chance to break anything."""
    proc = _run_entry(tmp_path, name, body, _broken_pydantic_core(tmp_path), PLANGRAPH_KEEP_PYTHONPATH="1")
    assert proc.returncode != 0
    assert "broken stub" in proc.stderr


@pytest.mark.parametrize("name,body", [e for e in _ENTRIES if e[0] != "plangraph-cli"])
def test_a_process_already_re_executed_does_not_re_exec_again(tmp_path, name, body):
    """With the marker set (as the re-exec'd child carries it) the guard never fires again: the
    process keeps its environment — PYTHONPATH is not dropped — and still starts. A wrong second
    re-exec would have removed PYTHONPATH, so `pythonpath_kept` is the proof."""
    proc = _run_entry(tmp_path, name, body, _harmless_pythonpath(tmp_path), PLANGRAPH_CLEAN_ENV="1")
    assert proc.returncode == 0, f"exit {proc.returncode}\nstdout: {proc.stdout}\nstderr: {proc.stderr}"
    assert _pythonpath_kept(proc) is True      # no second re-exec


# --------------------------------------------------------------------- python -m <module> ------
# The other shape the re-exec has to replay: under -m, sys.argv[0] is the module's file path, so
# cli's own argv rule would replay the file and break the package's relative imports. These start
# the real module (no harness) from the fake site-packages folder with the leak in place and wait
# for the server to come up; on the unfixed code each dies on import in about a second, with
# "attempted relative import with no known parent package" and nothing on stdout.


def _free_port() -> int:
    """A port nothing is listening on, so the started server binds instead of clashing."""
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def _popen_module(tmp_path: Path, module: str, pythonpath: Path, **extra) -> subprocess.Popen:
    """Start `python -m <module>` from the fake site-packages folder (its own folder is sys.path[0]
    for -m, so the package is found there once the re-exec has dropped PYTHONPATH), stdin kept
    open so a stdio server blocks instead of reading EOF."""
    sp = _fake_site_packages(tmp_path)
    env = _subprocess_env(tmp_path, str(pythonpath))
    env.update(extra)
    return subprocess.Popen([sys.executable, "-m", module], cwd=sp, env=env,
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)


def _read_until(proc: subprocess.Popen, needle: str, timeout: float) -> str | None:
    """The child's stdout up to and including `needle`, or None when it closes stdout or the
    timeout runs out — a process that died on import never writes it."""
    seen = ""
    stdout = proc.stdout
    assert stdout is not None                  # _popen_module always pipes stdout
    fd = stdout.fileno()
    deadline = time.monotonic() + timeout
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0 or not select.select([fd], [], [], remaining)[0]:
            return None
        chunk = os.read(fd, 4096)
        if not chunk:
            return None
        seen += chunk.decode("utf-8", "replace")
        if needle in seen:
            return seen


def _stop(proc: subprocess.Popen) -> tuple[str, str]:
    """End the started server and return its stdout and stderr."""
    proc.terminate()
    try:
        return proc.communicate(timeout=10)
    except subprocess.TimeoutExpired:
        proc.kill()
        return proc.communicate(timeout=10)


def test_the_mcp_module_starts_under_python_m(tmp_path):
    """`python -m plangraph.mcp_server` under the leak: the unfixed guard replays sys.argv[0] —
    this module's file path — as a plain script, and the process dies on import with "attempted
    relative import with no known parent package" (exit 1). Replaying the module name instead, the
    stdio server comes up and answers an MCP initialize, which is the proof it started."""
    proc = _popen_module(tmp_path, "plangraph.mcp_server", _broken_pydantic_core(tmp_path))
    stdin = proc.stdin
    assert stdin is not None                   # _popen_module always pipes stdin
    try:
        stdin.write(json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize",
                                "params": {"protocolVersion": "2025-06-18", "capabilities": {},
                                           "clientInfo": {"name": "test", "version": "0"}}}) + "\n")
        stdin.flush()
    except (BrokenPipeError, OSError):
        pass    # already gone: the assertions below report what it said
    seen = _read_until(proc, '"serverInfo"', timeout=60)
    out, err = _stop(proc)
    assert seen is not None, (f"python -m plangraph.mcp_server did not come up: exit {proc.returncode}\n"
                              f"stdout: {out}\nstderr: {err}")
    assert "broken stub" not in err


def test_the_serve_module_starts_under_python_m(tmp_path):
    """The same for `python -m plangraph.api`: api.main prints its startup line before uvicorn
    binds, so that line is the proof the process got past its fastapi import."""
    proc = _popen_module(tmp_path, "plangraph.api", _broken_pydantic_core(tmp_path),
                         PLANGRAPH_PORT=str(_free_port()))
    seen = _read_until(proc, "serving on http://", timeout=60)
    out, err = _stop(proc)
    assert seen is not None, (f"python -m plangraph.api did not come up: exit {proc.returncode}\n"
                              f"stdout: {out}\nstderr: {err}")
    assert "broken stub" not in err
