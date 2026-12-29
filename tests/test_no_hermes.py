"""With no `hermes` command installed: planning, check, next, view and brief work; sending work to builders
and the chat agent say what they need in one plain line, never a traceback."""
import json
import shutil
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

FIX = Path(__file__).parent / "fixtures" / "vault"
P = "Projects/Demo/Plan.md"
WHY = "needs Hermes Agent (https://hermes-agent.nousresearch.com)"


@pytest.fixture()
def nohermes(tmp_path, monkeypatch):
    from plangraph import agent, api, overlays, registry, service
    real = shutil.which
    empty = tmp_path / "bin"
    empty.mkdir()
    monkeypatch.setenv("PATH", str(empty))  # nothing on PATH, so nothing named hermes
    monkeypatch.setattr(shutil, "which", lambda cmd, *a, **k: None if cmd == "hermes" else real(cmd, *a, **k))
    home = tmp_path / "no-hermes-home"      # no ~/.hermes either: no profiles, no boards, no kanban.db
    v = tmp_path / "vault"
    shutil.copytree(FIX, v)
    monkeypatch.setattr(registry, "HERMES", home)
    monkeypatch.setattr(overlays, "HERMES", home)
    monkeypatch.setattr(service, "VAULT", v)
    monkeypatch.setenv("PLANGRAPH_JOURNAL_DIR", str(tmp_path / "j"))
    cfg = tmp_path / "agent.yaml"
    cfg.write_text(json.dumps({"name": "Agent", "command": ["hermes", "chat"], "format": "text"}))
    monkeypatch.setenv("PLANGRAPH_AGENT", str(cfg))
    return tmp_path


def test_hermes_in_local_bin_is_found_without_it_on_path(tmp_path, monkeypatch):
    """The Hermes installer adds ~/.local/bin to PATH only in the shell rc file; plangraph started by systemd or a
    launcher must still find it (new-user test, the checklist said Hermes was not installed)."""
    import os
    from plangraph import registry
    def which(cmd, *a, **k):  # a plain PATH search: conftest's _hermes_on_path pretends hermes is always there
        for d in os.environ.get("PATH", "").split(os.pathsep):
            p = os.path.join(d, cmd)
            if os.path.isfile(p) and os.access(p, os.X_OK):
                return p
        return None
    monkeypatch.setattr(shutil, "which", which)
    home = tmp_path / "home"
    (home / ".local" / "bin").mkdir(parents=True)
    h = home / ".local" / "bin" / "hermes"
    h.write_text("#!/bin/sh\n")
    h.chmod(0o755)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("PATH", str(tmp_path / "empty"))
    assert registry.hermes_available() is True
    assert os.environ["PATH"].split(os.pathsep)[0] == str(home / ".local" / "bin")


def test_hermes_available_is_false(nohermes):
    from plangraph import registry
    assert registry.hermes_available() is False
    with pytest.raises(registry.HermesMissing, match="Planning, checks and the web view work without it"):
        registry.require_hermes()


def test_planning_surfaces_work_without_hermes(nohermes, capsys):
    from plangraph import cli, service
    for cmd in (["list"], ["check", P], ["next", P], ["show", P], ["brief", P, "api"], ["node", P, "api"], ["json", P]):
        assert cli.main(cmd) == 0, cmd
        out = capsys.readouterr().out
        assert out.strip() and "Traceback" not in out and "hermes" not in out.lower().replace("hermes agent", ""), cmd
    v = service.view(P)
    assert v["nodes"]
    assert "API" in service.brief(P, "api")


def test_overlays_show_nothing_without_hermes(nohermes):
    from plangraph import overlays
    assert overlays.kanban_dbs() == []
    assert overlays.kanban_lookup(["t_deadbeef"]) == {}
    assert overlays.kanban_runs(["t_deadbeef"]) == {}
    assert overlays.kanban_card_detail("t_deadbeef") is None
    assert overlays.worker_activity(["t_deadbeef"]) == {}


def test_cli_dispatch_says_what_it_needs(nohermes, capsys):
    from plangraph import cli
    for go in ([], ["--go"]):
        code = cli.main(["dispatch", P, "--board", "plans", "--assignee", "builder", "--node", "api", *go])
        out = capsys.readouterr().out
        assert code == 1 and out.startswith("ERROR: ") and WHY in out and "Traceback" not in out
        assert out.count("\n") == 1


def test_mcp_dispatch_says_what_it_needs(nohermes):
    from plangraph import mcp_server
    out = mcp_server.plan_dispatch(P, "plans", "builder", nodes=["api"], dry_run=False)
    assert out.startswith("ERROR: ") and WHY in out and "\n" not in out


def test_api_dispatch_start_chat_and_kanban(nohermes):
    from plangraph import api
    c = TestClient(api.app, client=("127.0.0.1", 50000))
    info = c.get("/api/kanban").json()
    assert info["hermes"] is False and WHY in info["hermes_note"] and info["boards"] == []
    r = c.post("/api/dispatch", json={"path": P, "board": "plans", "nodes": ["api"], "dry_run": False})
    assert r.status_code == 503 and WHY in r.json()["detail"]
    r = c.post("/api/start", json={"cards": ["t_deadbeef"]})
    assert r.status_code == 503 and WHY in r.json()["detail"]
    r = c.post("/api/chat", json={"path": P, "text": "hello"})
    assert r.status_code == 503 and WHY in r.json()["detail"]
    assert c.get("/api/chat", params={"path": P}).json()["messages"] == []   # nothing was recorded
    for ok in ("/api/plans", "/api/needs", "/api/agent"):
        assert c.get(ok).status_code == 200, ok
    assert c.get("/api/plan", params={"path": P}).status_code == 200


def test_chat_agent_says_what_it_needs(nohermes):
    from plangraph import agent, registry
    with pytest.raises(registry.HermesMissing, match="Planning, checks and the web view work without it"):
        agent.send(P, "hello")


def test_other_missing_agent_program_is_a_plain_error_too(nohermes, tmp_path, monkeypatch):
    from plangraph import agent
    cfg = tmp_path / "other.yaml"
    cfg.write_text(json.dumps({"command": ["no-such-agent-xyz"], "format": "text"}))
    monkeypatch.setenv("PLANGRAPH_AGENT", str(cfg))
    with pytest.raises(ValueError, match="no-such-agent-xyz"):
        agent.send(P, "hello")


def test_cli_new_without_hermes_names_hermes_and_the_example(nohermes, capsys):
    from plangraph import cli, service
    for _ in range(2):  # a second run must say the same, and still write nothing
        code = cli.main(["new", "hello.md", "--goal", "A hello CLI that prints hello"])
        out = capsys.readouterr().out
        assert code == 1
        first = out.splitlines()[0]
        assert "drafting a plan needs Hermes Agent" in first
        assert "copy the example plan (first-plan.md in your plans folder, or examples/first-plan.md in the source)" in first
        assert "run the command again" not in out
        assert not (service.VAULT / "hello.md").exists()


def test_factory_calls_stop_cleanly(nohermes):
    from plangraph import dispatch, registry
    with pytest.raises(registry.HermesMissing):
        dispatch._hermes("--board", "plans", "list")
    assert sys.version  # (rework/start both go through dispatch._hermes)
