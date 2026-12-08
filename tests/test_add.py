"""Quick add: CLI `plangraph add` and MCP `plan_add` (quick-add node)."""
import shutil
from pathlib import Path

import pytest

FIX = Path(__file__).parent / "fixtures" / "vault"
P = "Projects/Demo/Plan.md"


@pytest.fixture()
def env(tmp_path, monkeypatch):
    d = tmp_path / "vault"
    shutil.copytree(FIX, d)
    monkeypatch.setenv("PLANGRAPH_JOURNAL_DIR", str(tmp_path / "journal"))
    from plangraph import journal, service
    monkeypatch.setattr(service, "VAULT", d)
    journal.last_error = None
    return service, journal


def test_plan_add_defaults_to_dry_run(env):
    svc, _ = env
    from plangraph import mcp_server
    before = (svc.VAULT / P).read_text()
    out = mcp_server.plan_add(P, "build", "Quick thing", accept=["it works"], size="s")
    assert out.startswith("DRY RUN (nothing written)")
    assert "quick-thing" in out and "Accept: it works" in out and "size=S" in out
    assert (svc.VAULT / P).read_text() == before


def test_plan_add_write_sets_fields_and_journals_mcp_actor(env):
    svc, journal = env
    from plangraph import mcp_server
    out = mcp_server.plan_add(P, "build", "Quick thing", accept=["it works", "fast"],
                              code=["src/quick.py"], needs=["api"], size="m", dry_run=False)
    assert out.startswith("WRITTEN: added")
    text = (svc.VAULT / P).read_text()
    assert "### Quick thing" in text
    assert "needs:: api" in text and "code:: src/quick.py" in text
    assert "size:: M" in text
    assert "accept:: it works" in text and "accept:: fast" in text
    entries = journal.read_entries(P)
    assert len(entries) == 1 and entries[0]["actor"] == "mcp"
    assert entries[0]["ops"][0]["op"] == "add"


def test_cli_add_is_dry_run_unless_write(env, capsys):
    svc, journal = env
    from plangraph import cli
    before = (svc.VAULT / P).read_text()
    rc = cli.main(["add", P, "build", "Quick thing", "--accept", "it works", "--size", "S"])
    assert rc == 0
    assert "DRY RUN (nothing written): would add Quick thing" in capsys.readouterr().out
    assert (svc.VAULT / P).read_text() == before
    assert not journal.plan_file(P).exists()

    rc = cli.main(["add", P, "build", "Quick thing", "--accept", "it works",
                   "--code", "src/quick.py", "--needs", "api", "--size", "S", "--write"])
    assert rc == 0
    assert "WRITTEN: added" in capsys.readouterr().out
    text = (svc.VAULT / P).read_text()
    assert "### Quick thing" in text and "size:: S" in text
    entries = journal.read_entries(P)
    assert len(entries) == 1 and entries[0]["actor"] == "cli"


def test_plan_add_reports_new_checks_on_unfinished_additions(env):
    svc, _ = env
    from plangraph import mcp_server
    out = mcp_server.plan_add(P, "build", "No acceptance here")
    assert "New check" in out and "no-acceptance" in out


def test_mcp_registers_plan_add_and_retro():
    import asyncio
    from plangraph.mcp_server import mcp
    names = {t.name for t in asyncio.run(mcp.list_tools())}
    assert {"plan_add", "plan_retro"} <= names
