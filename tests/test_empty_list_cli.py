"""An empty `plangraph list` must tell a terminal user a command they can type.

The MCP wording names plan_create, which is an MCP action, not a command.
The CLI and the MCP tool share plan_list(), so the terminal form is separate
and the MCP form keeps its own words.
"""
from pathlib import Path

import pytest

import plangraph
from plangraph import cli, mcp_server as m, service


def _empty_vault(tmp_path, monkeypatch):
    vault = tmp_path / "empty-vault"
    vault.mkdir()
    monkeypatch.setattr(service, "VAULT", str(vault))
    return vault


def _example_path(out):
    """The path the empty-list line names for the example plan, as a Path."""
    return Path(out.split("example plan", 1)[1].split()[0].strip("()"))


def _assert_example_path_exists(out):
    named = _example_path(out)
    assert named == Path(plangraph.__file__).parent / "examples" / "first-plan.md"
    assert named.is_file()


def test_cli_empty_list_names_a_terminal_command(tmp_path, monkeypatch, capsys):
    _empty_vault(tmp_path, monkeypatch)
    assert cli.main(["list"]) == 0
    out = capsys.readouterr().out
    assert "No plans yet." in out
    assert "plangraph new <path.md> --goal" in out
    assert "plan_create" not in out
    _assert_example_path_exists(out)


def test_cli_empty_list_names_example_that_exists_in_folder_with_other_files(tmp_path, monkeypatch, capsys):
    vault = _empty_vault(tmp_path, monkeypatch)
    (vault / "notes.txt").write_text("not a plan\n", encoding="utf-8")
    assert cli.main(["list"]) == 0
    out = capsys.readouterr().out
    assert "No plans yet." in out
    _assert_example_path_exists(out)
    assert "first-plan.md in your plans folder" not in out
    assert "does not exist" not in out  # the folder is there; only the example path was wrong


def test_cli_empty_list_missing_folder_says_so_first_and_names_existing_example(tmp_path, monkeypatch, capsys):
    vault = tmp_path / "no-such-vault"
    monkeypatch.setattr(service, "VAULT", str(vault))
    assert not vault.exists()
    assert cli.main(["list"]) == 0
    out = capsys.readouterr().out
    assert out.startswith(f"The plans folder {vault} does not exist. No plans yet.")
    assert out.index(str(vault)) < out.index("No plans yet.") < out.index("plangraph new")
    _assert_example_path_exists(out)
    assert not vault.exists()  # reporting it missing must not create it


def test_cli_empty_list_command_it_names_exists(tmp_path, monkeypatch, capsys):
    _empty_vault(tmp_path, monkeypatch)
    cli.main(["list"])
    named = capsys.readouterr().out.split("with ", 1)[1].split()[0:2]
    assert named == ["plangraph", "new"]
    with pytest.raises(SystemExit) as exc:  # --help exits 0 only if `new` is a real subparser
        cli.main(["new", "--help"])
    assert exc.value.code == 0


def test_changelog_entry_is_one_plain_line():
    changelog = Path(__file__).parent.parent / "CHANGELOG.md"
    entries = [line for line in changelog.read_text(encoding="utf-8").splitlines()
               if line.startswith("- ") and "`plangraph list`" in line and "empty" in line]
    assert len(entries) == 1
    assert entries[0] == ("- `plangraph list` on an empty plans folder now names `plangraph new` "
                          "and the bundled example plan, not `plan_create`.")


def test_mcp_empty_list_keeps_mcp_wording(tmp_path, monkeypatch):
    _empty_vault(tmp_path, monkeypatch)
    assert m.plan_list() == "No plans. Create one with plan_create."
    assert m.plan("list") == "No plans. Create one with plan_create."


def test_cli_non_empty_list_unchanged(tmp_path, monkeypatch, capsys):
    vault = _empty_vault(tmp_path, monkeypatch)
    src = Path(__file__).parent / "fixtures" / "vault" / "Projects" / "Demo" / "Plan.md"
    dest = vault / "Projects" / "Demo"
    dest.mkdir(parents=True)
    (dest / "Plan.md").write_text(src.read_text(), encoding="utf-8")
    assert cli.main(["list"]) == 0
    out = capsys.readouterr().out
    assert "No plans" not in out
    assert "Plan.md" in out
