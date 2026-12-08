"""Dispatch output must show preflight refusals (dry run and real run), and the CLI must exit non-zero."""
import json
import shutil
from pathlib import Path

import pytest

FIX = Path(__file__).parent / "fixtures" / "vault"
P = "Projects/Demo/Plan.md"


@pytest.fixture()
def env(tmp_path, monkeypatch):
    home = tmp_path / "hermes"
    for d, cfg in ((home, "model: {default: big-model, provider: cloud}\n"),
                   (home / "profiles" / "builder", "model: {default: m, provider: lan}\n")):
        d.mkdir(parents=True, exist_ok=True)
        (d / "config.yaml").write_text(cfg)
    (home / "kanban" / "boards" / "plans").mkdir(parents=True)
    v = tmp_path / "vault"
    shutil.copytree(FIX, v)
    from plangraph import dispatch, overlays, registry, service
    monkeypatch.setattr(registry, "HERMES", home)
    monkeypatch.setattr(overlays, "HERMES", home)
    monkeypatch.setattr(service, "VAULT", v)
    monkeypatch.setenv("PLANGRAPH_JOURNAL_DIR", str(tmp_path / "j"))
    calls = []

    def fake(*args, timeout=60, input=None):
        calls.append(list(args))
        return type("R", (), {"returncode": 0, "stdout": json.dumps({"id": f"t_{len(calls):08x}"}), "stderr": ""})()

    monkeypatch.setattr(dispatch, "_hermes", fake)
    return type("E", (), {"calls": calls})


def test_unknown_board_dry_run_prints_the_error(env):
    from plangraph import mcp_server
    out = mcp_server.plan_dispatch(P, "demo-app", "builder", nodes=["api"])
    assert out.startswith("ERROR: dispatch refused (dry run)")
    assert "- ERROR (preflight): unknown board 'demo-app' (boards: " in out
    assert "would create" not in out and not env.calls


def test_unknown_board_real_run_prints_the_error_and_creates_nothing(env):
    from plangraph import mcp_server
    out = mcp_server.plan_dispatch(P, "demo-app", "builder", nodes=["api"], dry_run=False)
    assert out.startswith("ERROR: dispatch refused:")
    assert "unknown board 'demo-app'" in out and not env.calls


def test_every_preflight_error_is_listed(env):
    from plangraph import mcp_server
    out = mcp_server.plan_dispatch(P, "nope", "ghost", nodes=["api"])
    assert "unknown board 'nope'" in out and "unknown assignee profile 'ghost'" in out
    assert "2 preflight problem(s)" in out


def test_cli_exits_non_zero_on_unknown_board(env, capsys):
    from plangraph import cli
    code = cli.main(["dispatch", P, "--board", "demo-app", "--assignee", "builder", "--node", "api"])
    assert code != 0
    assert "unknown board 'demo-app'" in capsys.readouterr().out


def test_accepted_dry_run_still_lists_cards_and_exits_zero(env, capsys):
    from plangraph import cli, mcp_server
    out = mcp_server.plan_dispatch(P, "plans", "builder", nodes=["api"])
    assert out.startswith("DRY RUN: would create on board 'plans'") and "[api]" in out
    assert cli.main(["dispatch", P, "--board", "plans", "--assignee", "builder", "--node", "api"]) == 0
    assert not env.calls


def test_real_run_lists_created_and_skipped(env):
    from plangraph import mcp_server
    out = mcp_server.plan_dispatch(P, "plans", "builder", wave=1, dry_run=False)
    assert "- created t_" in out and "card:: written back" in out
