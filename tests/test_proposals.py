"""Proposals: a previewed, all-or-nothing set of ops. Accept is one revision under the base-hash guard; drop keeps
its reason; gates say when an edit must be proposed. Scratch vault, scratch journal, fake planner runner."""
import json
import shutil
from pathlib import Path

import pytest

FIX = Path(__file__).parent / "fixtures" / "vault"
P = "Projects/Demo/Plan.md"
OTHER = "Projects/Demo/Other.md"
OTHER_TEXT = "---\ntype: plan\n---\n# Other\n\n## Inbox\nstatus:: next\n"

ADD = {"op": "add", "parent": "build", "title": "Docs page", "reason": "the demo needs docs",
       "fields": {"id": "docs-page", "kind": "task", "size": "S", "needs": ["api"], "code": ["docs/page.md"],
                  "accept": ["file: docs/page.md"]}, "desc": "Write docs/page.md."}
SIZE = {"op": "set", "node": "api", "field": "size", "value": "L", "reason": "bigger than it looked"}


@pytest.fixture()
def env(tmp_path, monkeypatch):
    d = tmp_path / "vault"
    shutil.copytree(FIX, d)
    (d / ".plangraph-scratch").write_text("")
    (d / OTHER).write_text(OTHER_TEXT)
    monkeypatch.setenv("PLANGRAPH_JOURNAL_DIR", str(tmp_path / "journal"))
    from plangraph import journal, proposals, service
    monkeypatch.setattr(service, "VAULT", d)
    journal.last_error = None
    return proposals, service, journal, d


def _text(d, path=P):
    return (d / path).read_text(encoding="utf-8")


def _external_edit(d):
    """Someone edits the plan outside plangraph (Obsidian, sync)."""
    (d / P).write_text(_text(d).replace("Ship the demo.", "Ship the demo, carefully."), encoding="utf-8")


# ------------------------------------------------------------------------------------- create / preview --
def test_create_stores_the_diff_impact_and_reason_and_writes_nothing(env):
    proposals, svc, journal, d = env
    before = (d / P).read_bytes()
    p = proposals.create(P, [ADD], reason="docs are missing", actor="agent")
    assert (d / P).read_bytes() == before
    assert journal.revisions(P) == []                                     # no revision yet
    assert p["id"] == "p1" and p["status"] == "open" and p["actor"] == "agent"
    assert p["reason"] == "docs are missing"
    assert "+### Docs page" in p["diff"]
    assert any("Adds 1 node" in line and "docs-page" in line for line in p["impact"])
    assert p["base"] == svc.view(P, overlays=False)["base"] and p["problems"] == [] and p["gates"] == []
    f = proposals.proposals_file(P)
    assert f.parent == journal.plan_file(P).parent and f.name.endswith(".proposals.json")
    assert not [x for x in d.rglob("*") if x.is_file() and "proposal" in x.name]  # never in the vault
    kinds = [e["kind"] for e in journal.read_entries(P, kinds=["proposal.created"])]
    assert kinds == ["proposal.created"]


def test_reason_defaults_to_the_ops_reasons(env):
    proposals, *_ = env
    assert proposals.create(P, [ADD, SIZE])["reason"] == "the demo needs docs; bigger than it looked"


def test_create_refuses_empty_and_ops_that_do_not_apply(env):
    proposals, svc, journal, d = env
    for bad in ([], None, ["add"], [{"nope": 1}]):
        with pytest.raises(proposals.ProposalError):
            proposals.create(P, bad)
    with pytest.raises(proposals.ProposalError, match="don't apply"):
        proposals.create(P, [{"op": "set", "node": "ghost", "field": "size", "value": "S"}])
    with pytest.raises(proposals.ProposalError, match="don't apply"):
        proposals.create(P, [{"op": "add", "title": "no parent"}])
    assert proposals.list_proposals(P, "all") == []


def test_preview_reruns_against_the_plan_as_it_is_now(env):
    proposals, svc, journal, d = env
    p = proposals.create(P, [ADD])
    pv = proposals.preview(P, p["id"])
    assert pv["stale"] is False and pv["can_accept"] is True and "+### Docs page" in pv["diff"]
    assert pv["now"]["impact"] and pv["proposal"]["id"] == "p1"
    _external_edit(d)
    pv = proposals.preview(P, p["id"])
    assert pv["stale"] is True and pv["can_accept"] is False
    assert "+### Docs page" in pv["diff"]                                  # still shows what it would do now


def test_list_get_counts_and_ids_are_never_reused(env):
    proposals, *_ = env
    a, b = proposals.create(P, [ADD]), proposals.create(P, [SIZE])
    assert (a["id"], b["id"]) == ("p1", "p2")
    proposals.drop(P, "p2", "not now")
    assert [x["id"] for x in proposals.list_proposals(P)] == ["p1"]
    assert [x["id"] for x in proposals.list_proposals(P, "all")] == ["p1", "p2"]
    assert [x["id"] for x in proposals.list_proposals(P, "dropped")] == ["p2"]
    assert proposals.counts(P) == {"open": 1, "accepted": 0, "dropped": 1}
    assert proposals.create(P, [SIZE])["id"] == "p3"
    with pytest.raises(KeyError):
        proposals.get(P, "p9")
    with pytest.raises(ValueError):
        proposals.list_proposals(P, "weird")


# ------------------------------------------------------------------------------------------------ accept --
def test_accept_applies_all_ops_as_one_revision_with_the_reason(env):
    proposals, svc, journal, d = env
    p = proposals.create(P, [ADD, SIZE], reason="docs and a bigger API", actor="agent")
    out = proposals.accept(P, p["id"], actor="owner")
    assert out["proposal"]["status"] == "accepted" and out["proposal"]["rev"] == out["result"]["revision"]
    t = _text(d)
    assert "### Docs page" in t and "size:: L" in t
    (rev,) = journal.revisions(P)                                         # ONE revision for both ops
    assert rev["rev"] == out["result"]["revision"] and rev["actor"] == "owner"
    assert len(rev["ops"]) == 2
    assert rev["reason"] == "the demo needs docs; bigger than it looked"  # the ops' own reasons win
    assert journal.read_entries(P, kinds=["proposal.accepted"])[0]["rev"] == rev["rev"]
    with pytest.raises(proposals.ProposalError, match="already accepted"):
        proposals.accept(P, p["id"])
    assert proposals.list_proposals(P) == []


def test_accept_uses_the_proposal_reason_when_ops_carry_none(env):
    proposals, svc, journal, d = env
    op = {k: v for k, v in SIZE.items() if k != "reason"}
    p = proposals.create(P, [op], reason="API is larger than sized")
    proposals.accept(P, p["id"])
    assert journal.revisions(P)[0]["reason"] == "API is larger than sized"


def test_accepted_proposal_can_be_undone_like_any_revision(env):
    proposals, svc, journal, d = env
    orig = _text(d)
    p = proposals.create(P, [ADD, SIZE])
    out = proposals.accept(P, p["id"])
    journal.undo(P, out["result"]["revision"])
    assert _text(d).strip() == orig.strip()


def test_stale_base_is_refused_in_plain_words_and_stays_open(env):
    proposals, svc, journal, d = env
    p = proposals.create(P, [ADD])
    _external_edit(d)
    after_edit = _text(d)
    with pytest.raises(proposals.StaleProposal, match="the plan changed since this was drafted") as ei:
        proposals.accept(P, p["id"])
    assert ei.value.can_redraft is False                                 # made by hand: no request to ask again
    assert _text(d) == after_edit and journal.revisions(P) == []
    assert proposals.get(P, p["id"])["status"] == "open" and proposals.get(P, p["id"])["stale"] is True


def test_a_failed_op_in_the_batch_writes_nothing(env):
    proposals, svc, journal, d = env
    p = proposals.create(P, [ADD, SIZE])
    # the node the second op edits disappears (edited outside, but keeping the file hash path honest: patch the base)
    text = _text(d).replace("### API", "### Interface").replace("needs:: api", "needs:: interface")
    (d / P).write_text(text, encoding="utf-8")
    proposals_file = proposals.proposals_file(P)
    data = json.loads(proposals_file.read_text())
    data["items"][0]["base"] = svc.view(P, overlays=False)["base"]        # pretend the hash guard passed
    proposals_file.write_text(json.dumps(data))
    before = _text(d)
    with pytest.raises(proposals.ProposalError, match="nothing was written"):
        proposals.accept(P, p["id"])
    assert _text(d) == before and journal.revisions(P) == []


# --------------------------------------------------------------------------------- problems and override --
def test_problems_block_accept_unless_overridden(env):
    proposals, svc, journal, d = env
    p = proposals.create(P, [ADD], problems=["'docs-page' shares a file with an open task"], source="draft")
    pv = proposals.preview(P, p["id"])
    assert pv["can_accept"] is False and pv["needs_override"] is True
    before = _text(d)
    with pytest.raises(proposals.ProposalError, match="unresolved problem"):
        proposals.accept(P, p["id"])
    with pytest.raises(proposals.ProposalError, match="override"):
        proposals.accept(P, p["id"], override=False)
    assert _text(d) == before and proposals.get(P, p["id"])["status"] == "open"
    out = proposals.accept(P, p["id"], override=True, actor="owner")
    assert out["proposal"]["overridden"] is True and "### Docs page" in _text(d)
    assert journal.read_entries(P, kinds=["proposal.accepted"])[0]["overridden"] is True


def test_override_on_a_clean_proposal_is_not_recorded_as_one(env):
    proposals, *_ = env
    p = proposals.create(P, [ADD])
    assert proposals.accept(P, p["id"], override=True)["proposal"]["overridden"] is False


# -------------------------------------------------------------------------------------------------- drop --
def test_drop_needs_a_reason_and_keeps_it(env):
    proposals, svc, journal, d = env
    before = _text(d)
    p = proposals.create(P, [ADD])
    for bad in ("", "  ", None):
        with pytest.raises(proposals.ProposalError, match="reason"):
            proposals.drop(P, p["id"], bad)
    assert proposals.get(P, p["id"])["status"] == "open"
    out = proposals.drop(P, p["id"], "  we have docs elsewhere ", actor="owner")
    assert out["status"] == "dropped" and out["drop_reason"] == "we have docs elsewhere"
    assert proposals.get(P, p["id"])["drop_reason"] == "we have docs elsewhere"
    assert journal.read_entries(P, kinds=["proposal.dropped"])[0]["reason"] == "we have docs elsewhere"
    assert _text(d) == before
    with pytest.raises(proposals.ProposalError, match="already dropped"):
        proposals.drop(P, p["id"], "again")
    with pytest.raises(proposals.ProposalError, match="already dropped"):
        proposals.accept(P, p["id"])


# ----------------------------------------------------------------------------------------------- the gate --
def test_gate_lets_a_plain_edit_through(env):
    proposals, svc, *_ = env
    assert proposals.needs_proposal(P, [ADD, SIZE]) == []
    assert svc.needs_proposal(P, [SIZE], source="", actor="web") == []


def test_gate_catches_edits_that_reopen_finished_work(env):
    proposals, svc, journal, d = env
    reopen = proposals.needs_proposal(P, [{"op": "status", "node": "design", "value": "active"}])
    assert reopen and "reopens finished work" in reopen[0] and "design" in reopen[0]
    edit = proposals.needs_proposal(P, [{"op": "desc", "node": "design", "text": "changed"}])
    assert edit and "edits finished work" in edit[0]
    child = proposals.needs_proposal(P, [{"op": "add", "parent": "design", "title": "More", "fields": {"id": "more"}}])
    assert child and "design" in child[0]
    # finishing something is not reopening; done -> dropped is still finished
    assert proposals.needs_proposal(P, [{"op": "status", "node": "api", "value": "done"}]) == []
    assert proposals.needs_proposal(P, [{"op": "status", "node": "design", "value": "dropped"}]) == []


def test_gate_catches_edits_that_cross_plans(env):
    proposals, *_ = env
    g = proposals.needs_proposal(P, [{"op": "move", "node": "ui", "parent": "inbox", "into": OTHER}])
    assert g and "another plan" in g[0] and OTHER in g[0]
    assert proposals.needs_proposal(P, [{"op": "move", "node": "ui", "parent": "launch"}]) == []


def test_gate_catches_model_drafts(env):
    proposals, svc, *_ = env
    for kw in ({"source": "draft"}, {"source": "model"}, {"actor": "planner-draft"}):
        g = proposals.needs_proposal(P, [SIZE], **kw)
        assert g and "model draft" in g[0]


def test_apply_or_propose_applies_a_plain_edit_and_proposes_a_gated_one(env):
    proposals, svc, journal, d = env
    r = svc.apply_or_propose(P, [SIZE], actor="web")
    assert r["applied"] is True and "size:: L" in _text(d)
    assert proposals.list_proposals(P) == []
    before = _text(d)
    g = svc.apply_or_propose(P, [{"op": "set", "node": "design", "field": "accept", "value": "redone"}], actor="web")
    assert g["applied"] is False and g["gates"] and g["proposal"]["gates"] == g["gates"]
    assert _text(d) == before and len(journal.revisions(P)) == 1
    assert any("Needs your say" in line for line in g["proposal"]["impact"])
    m = svc.apply_or_propose(P, [ADD], actor="planner-draft", source="draft")
    assert m["applied"] is False and _text(d) == before


def test_a_gated_proposal_is_accepted_once_the_owner_says_so(env):
    proposals, svc, journal, d = env
    p = proposals.create(P, [{"op": "desc", "node": "design", "text": "Agreed, again."}], reason="design was revisited")
    assert p["gates"] and "finished work" in p["gates"][0]
    proposals.accept(P, p["id"], actor="owner")
    assert "Agreed, again." in _text(d) and journal.revisions(P)[0]["reason"] == "design was revisited"


def test_a_cross_plan_proposal_is_one_revision_guarded_on_both_plans(env):
    proposals, svc, journal, d = env
    p = proposals.create(P, [{"op": "move", "node": "ui", "parent": "inbox", "into": OTHER, "reason": "belongs there"}])
    assert OTHER in p["base"] and P in p["base"] and p["gates"]
    (d / OTHER).write_text(_text(d, OTHER) + "\n## Later\n", encoding="utf-8")   # the OTHER plan changes under it
    with pytest.raises(proposals.StaleProposal):
        proposals.accept(P, p["id"])
    assert "### UI" in _text(d)                                                  # nothing moved


# ------------------------------------------------------------------------------------------- from a draft --
class Fake:
    def __init__(self, *replies):
        self.replies, self.prompts = list(replies), []

    def __call__(self, profile, query_file, timeout):
        self.prompts.append(Path(query_file).read_text())
        r = self.replies.pop(0)
        return r if isinstance(r, str) else json.dumps(r)


@pytest.fixture()
def planner(env, tmp_path, monkeypatch):
    home = tmp_path / "hermes"
    (home / "profiles" / "planner").mkdir(parents=True)
    (home / "profiles" / "planner" / "config.yaml").write_text("model: {default: m, provider: cloud}\n")
    from plangraph import overlays, registry, suggest
    monkeypatch.setattr(registry, "HERMES", home)
    monkeypatch.setattr(overlays, "HERMES", home)
    monkeypatch.setattr(suggest, "_run_hermes", lambda *a, **k: pytest.fail("the real hermes runner was called"))
    return suggest


def test_create_from_a_draft_carries_ops_problems_and_base(env, planner):
    proposals, svc, journal, d = env
    dr = planner.draft(P, "add docs", runner=Fake([ADD]))
    assert dr["ok"] and not dr["problems"]
    p = proposals.create_from_draft(P, dr, request="add docs", node="build")
    assert p["source"] == "draft" and p["ops"] == dr["ops"] and p["base"] == dr["base"]
    assert p["request"] == "add docs" and p["profile"] == "planner" and p["raw"]
    assert p["gates"] and "model draft" in p["gates"][0]                 # model drafts are always gated
    out = proposals.accept(P, p["id"], actor="owner")
    assert out["proposal"]["status"] == "accepted" and "### Docs page" in _text(d)


def test_a_draft_with_problems_keeps_them_and_needs_the_override(env, planner):
    proposals, svc, journal, d = env
    bad = {**ADD, "fields": {**ADD["fields"], "needs": [], "code": ["src/api.py"]}}   # shares src/api.py with an open task
    dr = planner.draft(P, "add docs", runner=Fake([bad], [bad]))
    assert dr["ok"] and dr["problems"]
    p = proposals.create_from_draft(P, dr, request="add docs")
    assert p["problems"] == dr["problems"]
    with pytest.raises(proposals.ProposalError, match="override"):
        proposals.accept(P, p["id"])
    proposals.accept(P, p["id"], override=True)
    assert "### Docs page" in _text(d)


def test_an_unusable_or_empty_draft_makes_no_proposal(env, planner):
    proposals, *_ = env
    with pytest.raises(proposals.ProposalError, match="empty"):
        proposals.create_from_draft(P, planner.draft(P, "x", runner=Fake("[]")))
    with pytest.raises(proposals.ProposalError):
        proposals.create_from_draft(P, {"ok": False, "ops": [], "error": "The planner did not answer"})
    assert proposals.list_proposals(P, "all") == []


def test_stale_draft_offers_a_redraft_that_replaces_it(env, planner):
    proposals, svc, journal, d = env
    p = proposals.create_from_draft(P, planner.draft(P, "add docs", runner=Fake([ADD])), request="add docs")
    _external_edit(d)
    with pytest.raises(proposals.StaleProposal) as ei:
        proposals.accept(P, p["id"])
    assert ei.value.can_redraft is True and "changed since this was drafted" in str(ei.value)
    fake = Fake([ADD])
    new = proposals.redraft(P, p["id"], runner=fake)
    assert "Ship the demo, carefully." in fake.prompts[0]                  # drafted against the plan as it is now
    assert new["id"] == "p2" and new["supersedes"] == "p1" and new["stale"] is False
    old = proposals.get(P, "p1")
    assert old["status"] == "dropped" and "p2" in old["drop_reason"]
    proposals.accept(P, "p2")
    assert "### Docs page" in _text(d) and "carefully" in _text(d)


def test_redraft_needs_a_kept_request(env):
    proposals, *_ = env
    p = proposals.create(P, [ADD])
    with pytest.raises(proposals.ProposalError, match="no request"):
        proposals.redraft(P, p["id"], runner=Fake([ADD]))


def test_accepting_marks_the_inbox_item_it_came_from(env):
    proposals, svc, journal, d = env
    from plangraph import inbox
    it = inbox.add(P, "Add docs")
    p = proposals.create(P, [ADD], inbox_item=it["id"])
    out = proposals.accept(P, p["id"], actor="owner")
    got = inbox.get(P, it["id"])
    assert got["status"] == "accepted" and out["result"]["revision"] in got["decision_note"]


def test_service_wrappers(env):
    proposals, svc, journal, d = env
    p = svc.propose(P, [ADD], reason="docs", actor="agent")
    assert svc.proposals_list(P)["counts"]["open"] == 1 and svc.proposal_get(P, p["id"])["id"] == p["id"]
    assert svc.proposal_preview(P, p["id"])["can_accept"] is True
    svc.proposal_drop(P, p["id"], "later")
    assert svc.proposals_list(P, "dropped")["items"][0]["drop_reason"] == "later"
    q = svc.propose(P, [SIZE])
    assert svc.proposal_accept(P, q["id"])["proposal"]["status"] == "accepted"
