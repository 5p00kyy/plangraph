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


def test_cli_add_help_names_the_parent_and_root(capsys):
    from plangraph import cli
    with pytest.raises(SystemExit):
        cli.main(["add", "--help"])
    out = capsys.readouterr().out
    assert "parent" in out
    assert "node id to add under" in out
    assert "root for a top-level task" in out


@pytest.mark.parametrize("parent", ["", "   "])
def test_cli_add_empty_parent_says_use_root(env, capsys, parent):
    from plangraph import cli
    rc = cli.main(["add", P, parent, "Second task"])
    assert rc == 1
    out = capsys.readouterr().out
    assert out.startswith("ERROR: ")
    assert "use root for a top-level task" in out
    assert (env[0].VAULT / P).read_text()


def test_cli_add_unknown_parent_still_says_no_node_without_root_hint(env, capsys):
    from plangraph import cli
    rc = cli.main(["add", P, "no-such-node", "Second task"])
    assert rc == 1
    out = capsys.readouterr().out
    assert "No node 'no-such-node'" in out
    assert "use root" not in out


def test_cli_add_root_still_dry_runs(env, capsys):
    from plangraph import cli
    before = (env[0].VAULT / P).read_text()
    rc = cli.main(["add", P, "root", "Second task"])
    assert rc == 0
    assert "DRY RUN (nothing written): would add Second task" in capsys.readouterr().out
    assert (env[0].VAULT / P).read_text() == before


def test_apply_add_empty_parent_says_use_root(env):
    from plangraph.ops import OpError
    with pytest.raises(OpError, match="use root for a top-level task"):
        env[0].apply(P, [{"op": "add", "parent": "", "title": "Second task"}])


def test_readme_add_row_names_root():
    root = Path(__file__).parent.parent
    rows = [line for line in (root / "README.md").read_text(encoding="utf-8").splitlines()
            if line.startswith("| `plangraph add")]
    assert rows and "`root`" in rows[0] and "top-level" in rows[0]

