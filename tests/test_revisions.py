"""Revisions: every written op batch is a journal revision (actor, reason, before/after text of the
touched sections), and `undo` restores it as a new revision under the base-hash guard."""
import shutil
from pathlib import Path

import pytest

FIX = Path(__file__).parent / "fixtures" / "vault"
P = "Projects/Demo/Plan.md"
OTHER = "Projects/Demo/Other.md"
OTHER_TEXT = "---\ntype: plan\n---\n# Other\n\n## Inbox\nstatus:: next\n"


@pytest.fixture()
def env(tmp_path, monkeypatch):
    d = tmp_path / "vault"
    shutil.copytree(FIX, d)
    (d / ".plangraph-scratch").write_text("")
    (d / OTHER).write_text(OTHER_TEXT)
    monkeypatch.setenv("PLANGRAPH_JOURNAL_DIR", str(tmp_path / "journal"))
    from plangraph import journal, service
    monkeypatch.setattr(service, "VAULT", d)
    journal.last_error = None
    return service, journal, d


def _apply(svc, ops, actor="cli", path=P, **kw):
    return svc.apply(path, ops, base=svc.view(path, overlays=False)["base"], actor=actor, **kw)


def _undo(svc, journal, rev, **kw):
    return journal.undo(P, rev, **kw)


def _text(d, path=P):
    return (d / path).read_text(encoding="utf-8")


def test_apply_is_a_revision_with_actor_reason_and_section_text(env):
    svc, journal, d = env
    r = _apply(svc, [{"op": "set", "node": "api", "field": "size", "value": "L", "reason": "bigger than it looked"}],
               actor="worker")
    assert r["revision"].startswith("r_")
    (rev,) = journal.revisions(P)
    assert rev["rev"] == r["revision"]
    assert rev["actor"] == "worker"
    assert rev["reason"] == "bigger than it looked"
    (sec,) = journal.sections(rev)
    assert (sec["file"], sec["node"], sec["title"]) == (P, "api", "API")
    assert "size:: M" in sec["before"] and "size:: L" not in sec["before"]
    assert "size:: L" in sec["after"] and "size:: M" not in sec["after"]
    assert rev["files"][0]["before_hash"] != rev["files"][0]["after_hash"]
    assert rev["effects"] is not None and rev["statuses"] is not None   # the old plan.apply fields are kept


def test_reasons_of_a_batch_are_joined_and_missing_reason_is_empty(env):
    svc, journal, d = env
    _apply(svc, [{"op": "status", "node": "api", "value": "active", "reason": "starting"},
                 {"op": "set", "node": "ui", "field": "size", "value": "M", "reason": "starting"},
                 {"op": "set", "node": "shared-model", "field": "size", "value": "M", "reason": "same shape"}])
    _apply(svc, [{"op": "set", "node": "api", "field": "size", "value": "S"}])
    a, b = journal.revisions(P)
    assert a["reason"] == "starting; same shape"
    assert b["reason"] == ""


def test_added_and_removed_sections_show_one_sided_text(env):
    svc, journal, d = env
    _apply(svc, [{"op": "add", "parent": "build", "title": "Docs", "fields": {"size": "S"}, "desc": "Write them."}])
    _apply(svc, [{"op": "remove", "node": "docs"}])
    added, removed = journal.revisions(P)
    (s1,) = [s for s in journal.sections(added) if s["node"] == "docs"]
    assert s1["before"] is None and "Write them." in s1["after"]
    (s2,) = [s for s in journal.sections(removed) if s["node"] == "docs"]
    assert s2["after"] is None and "Write them." in s2["before"]


def test_dry_run_records_nothing_but_previews_the_changes(env):
    svc, journal, d = env
    r = _apply(svc, [{"op": "status", "node": "api", "value": "active", "reason": "try"}], dry_run=True)
    assert r["dry_run"] and r["changes"] and r["reason"] == "try"
    assert journal.revisions(P) == [] and journal.read_entries(P) == []
    assert "status:: active" not in _text(d)


def test_undo_restores_the_text_as_a_new_revision(env):
    svc, journal, d = env
    original = _text(d)
    r = _apply(svc, [{"op": "set", "node": "api", "field": "size", "value": "L", "reason": "oops"}])
    assert _text(d) != original
    u = _undo(svc, journal, r["revision"], reason="that was wrong", actor="web")
    assert _text(d) == original
    assert u["revision"] != r["revision"] and u["undoes"] == r["revision"]
    first, second = journal.revisions(P)
    assert second["rev"] == u["revision"] and second["undoes"] == first["rev"]
    assert second["reason"] == "that was wrong" and second["actor"] == "web"
    (sec,) = journal.sections(second)       # the undo carries its own before/after, the reverse of the original
    assert sec["node"] == "api" and "size:: L" in sec["before"] and "size:: M" in sec["after"]
    assert journal.undone_by(P, first["rev"]) == second["rev"]


def test_undo_default_reason_names_the_revision(env):
    svc, journal, d = env
    r = _apply(svc, [{"op": "status", "node": "api", "value": "active"}])
    _undo(svc, journal, r["revision"])
    assert r["revision"] in journal.revisions(P)[-1]["reason"]


def test_undo_an_older_revision_keeps_later_edits_elsewhere(env):
    svc, journal, d = env
    r1 = _apply(svc, [{"op": "set", "node": "api", "field": "size", "value": "L"}])
    _apply(svc, [{"op": "add", "parent": "build", "title": "Docs", "fields": {"size": "S"}}])
    _apply(svc, [{"op": "set", "node": "launch", "field": "size", "value": "S"}])
    _undo(svc, journal, r1["revision"])
    t = _text(d)
    plan = svc.load_plan(d, P)
    assert plan.nodes["api"].f("size") == "M"
    assert "docs" in plan.nodes and plan.nodes["launch"].f("size") == "S"
    assert t.count("size:: L") == 1 and "## Launch" in t   # only UI's own L is left


def test_undo_reaches_a_section_that_moved_down_the_file(env):
    svc, journal, d = env
    r1 = _apply(svc, [{"op": "set", "node": "ui", "field": "size", "value": "XL"}])
    _apply(svc, [{"op": "desc", "node": "design", "text": "A long\nnote\nabove the UI."}])   # shifts lines
    _undo(svc, journal, r1["revision"])
    plan = svc.load_plan(d, P)
    assert plan.nodes["ui"].f("size") == "L" and "above the UI" in plan.nodes["design"].desc


def test_undo_of_undo_redoes_it_and_a_double_undo_is_refused(env):
    svc, journal, d = env
    from plangraph.ops import OpError
    r = _apply(svc, [{"op": "set", "node": "api", "field": "size", "value": "L"}])
    after_edit = _text(d)
    u = _undo(svc, journal, r["revision"])
    with pytest.raises(OpError, match="already undone"):
        _undo(svc, journal, r["revision"])
    _undo(svc, journal, u["revision"])           # redo
    assert _text(d) == after_edit
    assert journal.undone_by(P, r["revision"]) is None   # standing again


def test_undo_last_and_prefix(env):
    svc, journal, d = env
    original = _text(d)
    r = _apply(svc, [{"op": "status", "node": "api", "value": "active"}])
    _undo(svc, journal, r["revision"][:5])
    assert _text(d) == original
    r2 = _apply(svc, [{"op": "status", "node": "ui", "value": "active"}])
    u = _undo(svc, journal, "last")
    assert u["undoes"] == r2["revision"] and _text(d) == original


def test_undo_conflicts_when_a_later_edit_changed_the_same_lines(env):
    svc, journal, d = env
    from plangraph.ops import Conflict
    r = _apply(svc, [{"op": "set", "node": "api", "field": "size", "value": "L"}])
    _apply(svc, [{"op": "set", "node": "api", "field": "size", "value": "XL"}])
    before = _text(d)
    with pytest.raises(Conflict, match="Can't undo"):
        _undo(svc, journal, r["revision"])
    assert _text(d) == before                      # nothing written
    assert len(journal.revisions(P)) == 2          # and nothing journaled


def test_undo_runs_under_the_base_hash_guard(env):
    svc, journal, d = env
    from plangraph.ops import Conflict
    r = _apply(svc, [{"op": "set", "node": "api", "field": "size", "value": "L"}])
    stale = dict(svc.view(P, overlays=False)["base"])
    (d / P).write_text(_text(d) + "\nA line from Obsidian.\n")    # edited elsewhere after we read
    edited = _text(d)
    with pytest.raises(Conflict, match="Changed on disk"):
        _undo(svc, journal, r["revision"], base=stale)
    assert _text(d) == edited
    _undo(svc, journal, r["revision"])                            # re-read, retry: works, keeps their line
    assert "A line from Obsidian." in _text(d) and svc.load_plan(d, P).nodes["api"].f("size") == "M"


def test_undo_dry_run_previews_and_writes_nothing(env):
    svc, journal, d = env
    r = _apply(svc, [{"op": "set", "node": "api", "field": "size", "value": "L"}])
    edited = _text(d)
    u = _undo(svc, journal, r["revision"], dry_run=True)
    assert u["dry_run"] and "-size:: L" in u["diff"] and "+size:: M" in u["diff"]
    assert _text(d) == edited and len(journal.revisions(P)) == 1


def test_old_entries_and_unknown_revisions_are_refused_plainly(env):
    svc, journal, d = env
    from plangraph.ops import OpError
    journal.append(journal.envelope("plan.apply", P, "old", ops=[], statuses=[], effects={}))   # no rev, no text
    assert journal.revisions(P) == []
    with pytest.raises(journal.RevisionError, match="No revision"):
        journal.find_revision(P, "r_nope")
    with pytest.raises(OpError, match="No revision"):
        svc.apply(P, [{"op": "undo", "rev": "r_nope"}])


def test_undo_must_be_a_batch_of_its_own(env):
    svc, journal, d = env
    from plangraph.ops import OpError
    r = _apply(svc, [{"op": "status", "node": "api", "value": "active"}])
    with pytest.raises(OpError, match="batch of its own"):
        svc.apply(P, [{"op": "undo", "rev": r["revision"]}, {"op": "status", "node": "ui", "value": "active"}])


def test_history_lists_newest_first_and_filters_by_node(env):
    svc, journal, d = env
    r1 = _apply(svc, [{"op": "set", "node": "api", "field": "size", "value": "L", "reason": "a"}])
    r2 = _apply(svc, [{"op": "set", "node": "launch", "field": "size", "value": "S", "reason": "b"}])
    h = journal.history(P)
    assert [x["rev"] for x in h] == [r2["revision"], r1["revision"]]
    assert [x["reason"] for x in h] == ["b", "a"]
    assert [x["rev"] for x in journal.history(P, node="api")] == [r1["revision"]]
    _undo(svc, journal, r1["revision"])
    h = journal.history(P)
    assert h[0]["undoes"] == r1["revision"]
    assert [x for x in h if x["rev"] == r1["revision"]][0]["undone_by"] == h[0]["rev"]


def test_each_revision_in_a_chain_undoes_back_to_the_start(env):
    svc, journal, d = env
    revs = [_apply(svc, [op])["revision"] for op in (
        {"op": "status", "node": "api", "value": "active"},
        {"op": "add", "parent": "build", "title": "Docs", "desc": "text"},
        {"op": "rename", "node": "ui", "title": "Interface"},
        {"op": "link", "from": "launch", "to": "docs"},
        {"op": "remove", "node": "ship-decision"},
    )]
    for rev in reversed(revs):
        _undo(svc, journal, rev)
    a = svc.load_plan(d, P)
    assert [(n.id, n.title, n.status, n.fl("needs")) for n in a.walk()] == [
        (n.id, n.title, n.status, n.fl("needs")) for n in svc.load_plan(FIX, P).walk()]
    assert len(journal.revisions(P)) == 10


def test_cross_plan_move_is_one_revision_and_undoes_in_both_files(env):
    svc, journal, d = env
    a0, b0 = _text(d), _text(d, OTHER)
    base = svc.view(P, overlays=False)["base"] | svc.view(OTHER, overlays=False)["base"]
    r = svc.apply(P, [{"op": "move", "node": "launch", "parent": "inbox", "into": OTHER, "reason": "wrong plan"}],
                  base=base)
    assert _text(d) != a0 and _text(d, OTHER) != b0
    rev = journal.revisions(P)[0]
    assert {g["file"] for g in rev["files"]} == {P, OTHER}
    base = svc.view(P, overlays=False)["base"] | svc.view(OTHER, overlays=False)["base"]
    journal.undo(P, r["revision"], base=base)
    assert svc.load_plan(d, P).nodes["launch"].f("accept") == "live"
    assert "launch" not in svc.load_plan(d, OTHER).nodes


def test_cli_history_and_undo(env, capsys):
    svc, journal, d = env
    r = _apply(svc, [{"op": "set", "node": "api", "field": "size", "value": "L", "reason": "because"}])
    assert journal.main(["history", P]) == 0
    out = capsys.readouterr().out
    assert r["revision"] in out and "because" in out and "api" in out
    assert journal.main(["undo", P, r["revision"]]) == 0                 # dry run by default
    assert "size:: L" in _text(d) and "DRY RUN" in capsys.readouterr().out
    assert journal.main(["undo", P, r["revision"], "--write", "--reason", "nope"]) == 0
    assert svc.load_plan(d, P).nodes["api"].f("size") == "M"
    assert journal.main(["undo", P, r["revision"], "--write"]) == 1      # already undone: one plain line
    assert capsys.readouterr().out.strip().splitlines()[-1].startswith("ERROR:")


def test_hunks_roundtrip_properties():
    from plangraph import journal
    cases = [("a\nb\nc", "a\nB\nc"), ("a\nb", "a\nb\nc\nd"), ("a\nb\nc\nd", "a\nd"), ("", "x\ny"), ("x\ny", ""),
             ("a\nb\nb\nc", "a\nb\nc"), ("1\n2\n3\n4\n5\n6", "1\nX\n3\n4\nY\n6")]
    for before, after in cases:
        h = journal.hunks_between(before, after)
        assert journal.unapply(after, h, exact=True) == before
        assert journal.unapply(after, h, exact=False) == before
