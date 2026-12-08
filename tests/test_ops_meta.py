"""The `meta` op: plan frontmatter (`superseded_by:`, `board:`, `autonomy:`, ...) is written by one op.
`set` on the root writes a body `key::` line instead of the frontmatter `key:` line, so marking a plan
replaced needs this. Like every apply write it is hash-guarded and journaled, and it undoes cleanly."""
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from plangraph import model, ops

FIX = Path(__file__).parent / "fixtures" / "vault"
P = "Projects/Demo/Plan.md"
OTHER = "Projects/Demo/Other.md"
OTHER_TEXT = "---\ntype: plan\n---\n# Other\n\n## Inbox\nstatus:: next\n"
PLAIN = "Plain.md"
PLAIN_TEXT = "# Plain plan\nNo frontmatter here.\n\n## Task\nstatus:: next\n"
DUP = "Projects/Demo/Dup.md"
DUP_TEXT = (
    "---\n"
    "type: plan\n"
    "board: a\n"
    "x: 1\n"
    "board: b\n"
    "y: 2\n"
    "board: c\n"
    "z: 3\n"
    "---\n"
    "# Dup plan\n"
    "Three copies of the same key, interleaved with other keys.\n"
    "\n"
    "## Task\n"
    "status:: next\n"
)


@pytest.fixture()
def env(tmp_path, monkeypatch):
    d = tmp_path / "vault"
    shutil.copytree(FIX, d)
    (d / ".plangraph-scratch").write_text("")
    (d / OTHER).write_text(OTHER_TEXT)
    (d / PLAIN).write_text(PLAIN_TEXT)
    monkeypatch.setenv("PLANGRAPH_JOURNAL_DIR", str(tmp_path / "journal"))
    from plangraph import journal, service
    monkeypatch.setattr(service, "VAULT", d)
    journal.last_error = None
    return service, journal, d


def _apply(svc, op_list, path=P, **kw):
    return svc.apply(path, op_list, base=svc.view(path, overlays=False)["base"], **kw)


def _text(d, path=P):
    return (d / path).read_text(encoding="utf-8")


def test_meta_op_writes_the_frontmatter_line_not_a_body_line(env):
    svc, journal, d = env
    original = _text(d)
    r = _apply(svc, [{"op": "meta", "field": "superseded_by", "value": OTHER}])
    t = _text(d)
    meta, start = model.split_frontmatter(t)
    assert meta["superseded_by"] == OTHER
    assert f"superseded_by: {OTHER}" in t and "superseded_by::" not in t
    def _body(text):  # everything after the frontmatter's closing ---
        _, start = model.split_frontmatter(text)
        return text.split("\n", start)[start]
    assert _body(t) == _body(original)                     # only the frontmatter changed
    plan = svc.load_plan(d, P)
    assert plan.meta["superseded_by"] == OTHER
    assert model.superseded_by(plan.meta, d, P) == OTHER      # resolves, so the plan reads as replaced
    assert r["written"] == [P]


def test_meta_op_replaces_an_existing_key_in_place(env):
    svc, journal, d = env
    _apply(svc, [{"op": "meta", "field": "board", "value": "demo"}])
    _apply(svc, [{"op": "meta", "field": "board", "value": "demo-2"}])
    t = _text(d)
    assert t.count("board:") == 1 and "board: demo-2" in t
    meta, _ = model.split_frontmatter(t)
    assert meta["board"] == "demo-2" and meta["type"] == "plan"


def test_meta_op_replacing_a_key_with_duplicates_keeps_everything_else(env):
    # three copies of the key with other keys between them: the later duplicates are deleted in
    # place, so an ascending deletion would shift the interleaved keys and drop one of them
    svc, journal, d = env
    (d / DUP).write_text(DUP_TEXT, encoding="utf-8")
    r = _apply(svc, [{"op": "meta", "field": "board", "value": "new"}], path=DUP)
    assert r["written"] == [DUP]
    t = _text(d, DUP)
    meta, _ = model.split_frontmatter(t)
    assert meta["board"] == "new"                        # the first occurrence holds the new value
    assert t.count("board:") == 1 and "board: new" in t  # the later duplicates are gone
    assert meta["type"] == "plan" and meta["x"] == "1" and meta["y"] == "2" and meta["z"] == "3"
    for line in ("type: plan", "x: 1", "y: 2", "z: 3"):  # no interleaved key lost
        assert line in t


def test_meta_op_batch_writes_with_the_other_ops(env):
    svc, journal, d = env
    r = _apply(svc, [{"op": "meta", "field": "autonomy", "value": "shadow"},
                     {"op": "set", "node": "api", "field": "size", "value": "L"}])
    assert r["written"] == [P]
    t = _text(d)
    meta, _ = model.split_frontmatter(t)
    assert meta["autonomy"] == "shadow" and "size:: L" in t


def test_meta_op_none_removes_the_key(env):
    svc, journal, d = env
    _apply(svc, [{"op": "meta", "field": "board", "value": "demo"}])
    _apply(svc, [{"op": "meta", "field": "board", "value": None}])
    assert "board:" not in _text(d)
    r = _apply(svc, [{"op": "meta", "field": "board", "value": None}], dry_run=True)
    assert r["would_write"] == []                            # absent key: a no-op, nothing to write


def test_meta_op_creates_a_frontmatter_block_when_absent(env):
    svc, journal, d = env
    _apply(svc, [{"op": "meta", "field": "board", "value": "demo"}], path=PLAIN)
    t = _text(d, PLAIN)
    assert t.startswith(f"---\nboard: demo\n---\n# Plain plan")
    meta, _ = model.split_frontmatter(t)
    assert meta["board"] == "demo"


def test_meta_op_list_value_uses_the_bracket_form(env):
    svc, journal, d = env
    _apply(svc, [{"op": "meta", "field": "skills", "value": ["obsidian", "github"]}])
    assert "skills: [obsidian, github]" in _text(d)
    meta, _ = model.split_frontmatter(_text(d))
    assert meta["skills"] == "[obsidian, github]"


def test_meta_op_rejects_keys_the_reader_could_not_parse(env):
    svc, journal, d = env
    original = _text(d)
    for bad in ("no space", "9lives", "has.dot", ""):
        with pytest.raises(ops.OpError, match="Frontmatter key"):
            _apply(svc, [{"op": "meta", "field": bad, "value": "x"}])
    assert _text(d) == original


def test_meta_op_rejects_values_with_newlines_or_carriage_returns(env):
    # a raw newline would close the frontmatter early and put arbitrary lines into the plan body
    svc, journal, d = env
    original = _text(d)
    bad = (
        "off\n---\ninjected",           # the early `---` ends the block; `injected` lands in the body
        "carriage\rreturn",
        "crlf\r\npair",
        ["plain", "evil\nbody line"],   # list items as well
    )
    for value in bad:
        with pytest.raises(ops.OpError, match="newlines or carriage returns"):
            _apply(svc, [{"op": "meta", "field": "autonomy", "value": value}])
    assert _text(d) == original


def test_meta_op_is_hash_guarded(env):
    svc, journal, d = env
    base = svc.view(P, overlays=False)["base"]
    (d / P).write_text(_text(d) + "\n## Late\nstatus:: next\n")      # edited out of band
    with pytest.raises(ops.Conflict, match="Changed on disk"):
        svc.apply(P, [{"op": "meta", "field": "board", "value": "demo"}], base=base)
    assert "board:" not in _text(d)


def test_meta_op_is_journaled_and_undoes(env):
    svc, journal, d = env
    original = _text(d)
    r = _apply(svc, [{"op": "meta", "field": "superseded_by", "value": OTHER, "reason": "v1 is replaced"}])
    (rev,) = journal.revisions(P)
    assert rev["rev"] == r["revision"] and rev["ops"][0]["op"] == "meta"
    (f,) = rev["files"]
    assert f["file"] == P and "superseded_by" in str(f["hunks"])
    u = journal.undo(P, r["revision"], reason="reconsidered", actor="web")
    assert _text(d) == original and u["undoes"] == r["revision"]


def test_meta_op_dry_run_previews_without_writing(env):
    svc, journal, d = env
    before = _text(d)
    r = _apply(svc, [{"op": "meta", "field": "autonomy", "value": "auto"}], dry_run=True)
    assert r["dry_run"] and r["would_write"] == [P]
    assert "+autonomy: auto" in r["diff"]
    assert _text(d) == before and journal.revisions(P) == []


def test_meta_op_goes_through_the_web_api(env):
    svc, journal, d = env
    # Run through a subprocess with a minimal env: acceptance commands may be
    # run where PYTHONPATH points at a *different* interpreter's site-packages
    # (the gate runs from the agent process), and `import fastapi` in-process
    # would then resolve to an incompatible build. A clean env guarantees the
    # venv's own fastapi; the scratch vault and journal come from the env.
    repo = Path(__file__).parent.parent
    script = d / "web_api_check.py"
    template = (
        "from fastapi.testclient import TestClient\n"
        "from plangraph import api\n"
        "c = TestClient(api.app, client=('127.0.0.1', 50000))\n"
        "view = c.get('/api/plan', params={'path': __P__}).json()\n"
        "r = c.post('/api/apply', headers={'Origin': 'http://testserver'},\n"
        "           json={'path': __P__, 'base': view['base'],\n"
        "                   'ops': [{'op': 'meta', 'field': 'board', 'value': 'demo'}]})\n"
        "assert r.status_code == 200, r.text\n"
        "print('ok')\n"
    )
    script.write_text(template.replace("__P__", repr(P)), encoding="utf-8")
    clean_env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": os.environ.get("HOME", str(Path.home())),
        "PYTHONPATH": str(repo),                      # `import plangraph` = this worktree, not any other venv
        "PLANGRAPH_VAULT": str(d),
        "PLANGRAPH_JOURNAL_DIR": str(d / ".journal"), # scratch journal, never the live one
    }
    p = subprocess.run([sys.executable, str(script)], cwd=str(repo), env=clean_env,
                       capture_output=True, text=True, timeout=120)
    assert p.returncode == 0, f"web api check failed:\n{p.stdout}\n{p.stderr}"
    assert p.stdout.strip() == "ok"
    assert "board: demo" in _text(d)
