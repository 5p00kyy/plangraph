"""Post-merge acceptance: on wave integration, re-run every node's `run:` accept command in the wave
against the merged tree and flag the specific node that failed.

Adversarial cases from the brief: a node whose command fails is flagged on THAT node only; the wave's
remaining nodes are still re-run (no short-circuit on the first failure); and a node whose accept has no
`run:` line (only `screen:`/`you:`/prose) is skipped, not marked failed.

Self-contained tmp vault — does not touch `tests/fixtures/vault` (other tests own it) or any file outside
the two owned by this brief.
"""
import pytest

from plangraph import dispatch
from plangraph import service

# Three independent, ready nodes: alpha and beta have a `run:` command, gamma has only screen:/you: lines.
# All three land in wave 1 (max_parallel default 4 >= 3 workers).
PLAN = """---
type: plan
project: WaveDemo
---
# Wave demo
Post-merge acceptance.

## Alpha
status:: next
code:: src/alpha.py
accept:: run: pytest tests/test_alpha.py

## Beta
status:: next
code:: src/beta.py
accept:: run: pytest tests/test_beta.py

## Gamma
status:: next
code:: src/gamma.py
accept:: screen: looks right
accept:: you: confirm with the owner
"""

NORUN = """---
type: plan
project: WaveDemo
---
# No run lines

## One
status:: next
code:: src/one.py
accept:: screen: looks right

## Two
status:: next
code:: src/two.py
accept:: you: confirm with the owner
"""

TESTLINE = """---
type: plan
project: WaveDemo
---
# Test line

## Delta
status:: next
code:: src/delta.py
accept:: test: tests/test_delta.py
"""


def _write(vault, body, rel="Projects/WaveDemo/Plan.md"):
    p = vault / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(body, encoding="utf-8")
    return rel


def _runner(calls, failing=()):
    """Record each command; return non-zero for any command containing a `failing` substring."""
    def run(cmd, cwd):
        calls.append(cmd)
        for f in failing:
            if f in cmd:
                return 1, "E 12 errors; FAILED"
        return 0, "ok"
    return run


@pytest.fixture()
def env(tmp_path, monkeypatch):
    vault = tmp_path / "vault"
    vault.mkdir()
    ws = tmp_path / "tree"
    ws.mkdir()
    (tmp_path / "journal").mkdir()
    monkeypatch.setattr(service, "VAULT", vault)
    monkeypatch.setenv("PLANGRAPH_JOURNAL_DIR", str(tmp_path / "journal"))
    return {"vault": vault, "ws": str(ws)}


def test_failed_node_flagged_others_still_run_and_no_run_line_skipped(env):
    rel = _write(env["vault"], PLAN)
    calls = []
    out = dispatch.wave_acceptance(rel, nodes=["alpha", "beta", "gamma"], workspace=env["ws"],
                                   runner=_runner(calls, failing=("test_alpha",)))
    # the flag lands on the failing node only
    assert out["failed"] == ["alpha"]
    assert out["passed"] == ["beta"]
    assert out["skipped"] == ["gamma"]
    assert out["clean"] is False
    # no short-circuit: beta's command was still re-run after alpha failed, and commands ran in the
    # merged tree (the workspace we passed)
    assert calls == ["pytest tests/test_alpha.py", "pytest tests/test_beta.py"]
    # the no-run: node was skipped, not failed, and nothing was run for it
    assert "gamma" not in "".join(calls)
    g = next(n for n in out["nodes"] if n["node"] == "gamma")
    assert g["status"] == "skipped"
    # the failing node carries its failing command and output
    a = next(n for n in out["nodes"] if n["node"] == "alpha")
    assert a["status"] == "failed"
    assert a["failed_command"] == "pytest tests/test_alpha.py"
    assert "FAILED" in a["out_tail"]
    assert a["runs"][0]["exit"] == 1


def test_every_failing_node_is_flagged(env):
    rel = _write(env["vault"], PLAN)
    calls = []
    out = dispatch.wave_acceptance(rel, nodes=["alpha", "beta", "gamma"], workspace=env["ws"],
                                   runner=_runner(calls, failing=("test_alpha", "test_beta")))
    assert out["failed"] == ["alpha", "beta"]
    assert out["passed"] == []
    assert out["skipped"] == ["gamma"]
    assert out["clean"] is False
    # both failing nodes' commands ran — no short-circuit on the first failure
    assert calls == ["pytest tests/test_alpha.py", "pytest tests/test_beta.py"]


def test_all_pass_is_clean(env):
    rel = _write(env["vault"], PLAN)
    calls = []
    out = dispatch.wave_acceptance(rel, nodes=["alpha", "beta", "gamma"], workspace=env["ws"],
                                   runner=_runner(calls))
    assert out["failed"] == []
    assert out["passed"] == ["alpha", "beta"]
    assert out["skipped"] == ["gamma"]
    assert out["clean"] is True
    assert calls == ["pytest tests/test_alpha.py", "pytest tests/test_beta.py"]


def test_wave_with_no_run_lines_is_all_skipped(env):
    rel = _write(env["vault"], NORUN)
    calls = []
    out = dispatch.wave_acceptance(rel, wave=1, workspace=env["ws"], runner=_runner(calls))
    assert out["failed"] == []
    assert out["passed"] == []
    assert out["skipped"] == ["one", "two"]
    assert out["clean"] is True
    assert calls == []  # nothing a shell can re-run


def test_wave_selection_matches_explicit_nodes(env):
    rel = _write(env["vault"], PLAN)
    calls = []
    out = dispatch.wave_acceptance(rel, wave=1, workspace=env["ws"],
                                   runner=_runner(calls, failing=("test_alpha",)))
    assert {n["node"] for n in out["nodes"]} == {"alpha", "beta", "gamma"}
    assert out["failed"] == ["alpha"]
    assert out["passed"] == ["beta"]
    assert out["skipped"] == ["gamma"]
    assert calls == ["pytest tests/test_alpha.py", "pytest tests/test_beta.py"]


def test_test_line_is_re_run(env):
    rel = _write(env["vault"], TESTLINE)
    calls = []
    out = dispatch.wave_acceptance(rel, wave=1, workspace=env["ws"], runner=_runner(calls))
    # a `test:` line is a runnable accept command (verify runs it through the shell as a pytest invocation)
    assert out["passed"] == ["delta"]
    assert out["skipped"] == []
    assert out["clean"] is True
    assert calls == ["python -m pytest tests/test_delta.py"]


def test_unknown_node_raises(env):
    rel = _write(env["vault"], PLAN)
    with pytest.raises(KeyError):
        dispatch.wave_acceptance(rel, nodes=["nope"], workspace=env["ws"], runner=_runner([]))
