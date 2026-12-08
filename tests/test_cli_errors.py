"""CLI failures print one `ERROR: <msg>` / `CONFLICT: <msg>` line and exit 1, never a traceback."""
import json

import pytest

from plangraph import cli, ops, service


@pytest.fixture()
def vault(tmp_path, monkeypatch):
    monkeypatch.setattr(service, "VAULT", tmp_path)
    (tmp_path / "p.md").write_text("---\ntype: plan\n---\n# P\n\n## One\nid:: one\n")
    return tmp_path


def run(capsys, *argv):
    code = cli.main(list(argv))
    cap = capsys.readouterr()
    assert "Traceback" not in cap.out + cap.err
    return code, cap.out.strip()


def test_apply_with_an_unknown_node_prints_error_and_exits_1(vault, capsys):
    ops_json = json.dumps([{"op": "set", "node": "nope", "field": "status", "value": "done"}])
    code, out = run(capsys, "apply", "p.md", ops_json)
    assert code == 1 and out.startswith("ERROR: ") and "\n" not in out


def test_show_on_a_missing_file_prints_error_and_exits_1(vault, capsys):
    code, out = run(capsys, "show", "missing.md")
    assert code == 1 and out.startswith("ERROR: ")


def test_commands_that_skip_the_mcp_wrapper_are_covered_too(vault, capsys):
    for argv in (["json", "missing.md"], ["spec", "missing.md"], ["node", "p.md", "nope"], ["apply", "p.md", "{not json"]):
        code, out = run(capsys, *argv)
        assert code == 1 and out.startswith("ERROR: "), argv


def test_a_changed_file_prints_conflict_and_exits_1(vault, capsys, monkeypatch):
    def boom(*a, **k):
        raise ops.Conflict("file changed on disk")
    monkeypatch.setattr(service, "apply", boom)
    code, out = run(capsys, "apply", "p.md", "[]")
    assert code == 1 and out == "CONFLICT: file changed on disk"


def test_key_errors_lose_their_repr_quotes(capsys, monkeypatch):
    monkeypatch.setattr(service, "view", lambda *a, **k: (_ for _ in ()).throw(KeyError("no such node: x")))
    code, out = run(capsys, "json", "p.md")
    assert (code, out) == (1, "ERROR: no such node: x")


# ---- apply takes a file, '-' (stdin) or inline JSON ----
_SET = [{"op": "set", "node": "one", "field": "size", "value": "S"}]


def test_apply_reads_a_json_file_path(vault, capsys, tmp_path):
    f = tmp_path / "ops.json"
    f.write_text(json.dumps(_SET))
    code, out = run(capsys, "apply", "p.md", str(f), "--write")
    assert code == 0, out
    assert "size:: S" in (vault / "p.md").read_text()


def test_apply_reads_stdin_for_a_dash_and_inline_json_still_works(vault, capsys, monkeypatch):
    import io
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(_SET)))
    code, out = run(capsys, "apply", "p.md", "-", "--write")
    assert code == 0, out
    assert "size:: S" in (vault / "p.md").read_text()
    code, out = run(capsys, "apply", "p.md", json.dumps([{"op": "set", "node": "one", "field": "size", "value": "M"}]), "--write")
    assert code == 0 and "size:: M" in (vault / "p.md").read_text()


def test_apply_errors_say_what_was_expected(vault, capsys, tmp_path):
    bad = tmp_path / "bad.json"
    bad.write_text("not json at all")
    code, out = run(capsys, "apply", "p.md", str(bad))
    assert code == 1 and out.startswith("ERROR: ") and "\n" not in out
    assert "bad.json" in out and "JSON list of ops" in out and "Expecting value" in out
    # a path that is not there: say so, not a bare parse error
    code, out = run(capsys, "apply", "p.md", str(tmp_path / "missing.json"))
    assert code == 1 and "missing.json" in out and "no such file" in out and "JSON list of ops" in out
    # inline text that is not JSON
    code, out = run(capsys, "apply", "p.md", "{oops")
    assert code == 1 and "JSON list of ops" in out and "a file path" in out and "-" in out
    # valid JSON, wrong shape
    code, out = run(capsys, "apply", "p.md", '{"op": "set"}')
    assert code == 1 and "JSON list of ops" in out


def test_apply_empty_stdin_is_explained(vault, capsys, monkeypatch):
    import io
    monkeypatch.setattr("sys.stdin", io.StringIO(""))
    code, out = run(capsys, "apply", "p.md", "-")
    assert code == 1 and "stdin was empty" in out
