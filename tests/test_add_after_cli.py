"""CLI check on a fresh copy: apply --write with a cross-file after exits nonzero,
names the node and both files, and leaves both files byte-identical."""
import json, os, subprocess, sys
from pathlib import Path
import pytest
from plangraph import cli, service, journal

@pytest.fixture()
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(service, "VAULT", tmp_path)
    monkeypatch.setenv("PLANGRAPH_JOURNAL_DIR", str(tmp_path / "journal"))
    (tmp_path / "a.md").write_text("---\ntype: plan\n---\n# A\n\n## Group\nid:: group\nplan:: [[b]]\n\n## Only in A\nid:: only-in-a\n")
    (tmp_path / "b.md").write_text("# B sub-plan\n\n## First\nid:: first\n")
    return tmp_path

def test_cli_apply_cross_file_after_exits_nonzero_and_writes_nothing(env, capsys):
    before = ((env / "a.md").read_text(), (env / "b.md").read_text())
    ops = json.dumps([{"op": "add", "parent": "group", "title": "New child", "after": "only-in-a"}])
    code = cli.main(["apply", "a.md", ops, "--write"])
    out = capsys.readouterr().out
    assert code != 0
    assert "only-in-a" in out and "a.md" in out and "b.md" in out
    assert ((env / "a.md").read_text(), (env / "b.md").read_text()) == before
