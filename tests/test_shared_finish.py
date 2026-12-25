"""Finishing a task on a shared plan: the done tick is owed while GitHub can't be reached.

Covers the local-notes `owed: [{node, status}]` record, `service.tick_done` / `service.retry_owed`, the view
shown as "Merged. Telling the plan as soon as GitHub answers." (not ready, never sent again), `service.accept`
and the factory's three landing paths (`_lane_land`, `_lane_pr_landed`, `_land`), the factory tick that retries
the owed tick, and the adversarial case where the task was removed from the plan meanwhile.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from plangraph import dispatch, factory, journal, localnotes, model, overlays, people, runner, service, shared
from plangraph.model import sha
from plangraph.ops import OpError

REL = "Shared/app.md"
OWED = "Merged. Telling the plan as soon as GitHub answers."

PLAN_TEXT = """---
type: plan
board: bo-board
assignee: builder
autonomy: {autonomy}
{extra}---
# Demo plan

## First step
id:: first
status:: next
taken:: alice
taken_at:: 2026-12-22T14:05Z
accept:: run: true
{card}
## Second step
id:: second
status:: next
accept:: run: true
"""


def _text(autonomy: str = "auto", extra: str = "", card: str = "") -> str:
    return PLAN_TEXT.format(autonomy=autonomy, extra=extra,
                            card=f"card:: {card}\n" if card else "")


class Lab:
    """One machine with a shared plan; `shared.pull` and `shared.push` are faked and can go offline."""

    def __init__(self, vault: Path, state: Path, clone: Path):
        self.vault, self.clone = vault, clone
        self.offline = False
        self.pulls: list[str] = []
        self.pushes: list[tuple[str, str]] = []
        self.pull_text: str | None = None
        self.calls: list[dict] = []


@pytest.fixture(autouse=True)
def lab(tmp_path, monkeypatch):
    vault = tmp_path / "vault"
    vault.mkdir()
    clone = tmp_path / "clone"
    clone.mkdir()
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("PLANGRAPH_JOURNAL_DIR", str(tmp_path / "journal"))
    monkeypatch.setenv("PLANGRAPH_VAULT", str(vault))
    monkeypatch.setenv("PLANGRAPH_CONFIG", str(tmp_path / "settings.yaml"))
    monkeypatch.setattr(service, "VAULT", vault)
    monkeypatch.setattr(overlays, "kanban_dbs", lambda: [])
    monkeypatch.setattr(overlays, "kanban_lookup", lambda ids: {})
    monkeypatch.setattr(people, "me", lambda: "alice")
    monkeypatch.setattr(service, "_push_wait", lambda: None)
    monkeypatch.setattr(service, "refresh_canvas", lambda rel: None)
    shared._STATE_CACHE.clear()
    journal._ENTRY_CACHE.clear()
    service._VIEW_CACHE.clear()
    L = Lab(vault, tmp_path / "state", clone)

    def fake_pull(rel):
        L.pulls.append(rel)
        if L.offline:
            raise shared.Offline("GitHub can't be reached, so the plan couldn't be synced.")
        if L.pull_text is not None:
            p = vault / rel
            p.write_text(L.pull_text, encoding="utf-8")
            L.pull_text = None
            return True
        return False

    def fake_push(rel, text, message):
        if L.offline:
            raise shared.Offline("GitHub can't be reached, so the plan couldn't be synced.")
        L.pushes.append((text, message))
        return True

    monkeypatch.setattr(shared, "pull", fake_pull)
    monkeypatch.setattr(shared, "push", fake_push)
    yield L
    shared._STATE_CACHE.clear()
    journal._ENTRY_CACHE.clear()
    service._VIEW_CACHE.clear()


def _put(text: str = PLAN_TEXT, rel: str = REL) -> Path:
    p = service.VAULT / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")
    return p


def _share(text: str, lab: Lab, rel: str = REL) -> None:
    from plangraph import paths
    d = paths.state_dir()
    d.mkdir(parents=True, exist_ok=True)
    state = d / shared.STATE_NAME
    data = json.loads(state.read_text(encoding="utf-8")) if state.is_file() else {}
    data[rel] = {"url": "https://example.test/repo", "clone": str(lab.clone), "seen": sha(text)}
    state.write_text(json.dumps(data), encoding="utf-8")
    shared._STATE_CACHE.clear()


def _kinds(rel: str, *want: str) -> list[dict]:
    return [e for e in journal.read_entries(rel) if journal.kind_of(e) in want]


def _by(rel: str = REL) -> dict:
    return {n["id"]: n for n in service.view(rel)["nodes"]}


# ---- local notes ------------------------------------------------------------------------------------------

def test_local_notes_owed_round_trip_and_drop():
    assert localnotes.owed(REL) == [] and "owed" not in localnotes.load(REL)
    assert localnotes.add_owed(REL, "first", "done") is True
    assert localnotes.add_owed(REL, "first", "done") is False          # already recorded
    assert localnotes.owed(REL) == [{"node": "first", "status": "done"}]
    raw = json.loads(localnotes.notes_path(REL).read_text(encoding="utf-8"))
    assert raw["owed"] == [{"node": "first", "status": "done"}]

    # another tick for the same node replaces the status; a second node appends
    assert localnotes.add_owed(REL, "first", "dropped") is True
    assert localnotes.add_owed(REL, "second", "done") is True
    assert localnotes.owed(REL) == [{"node": "first", "status": "dropped"},
                                    {"node": "second", "status": "done"}]
    assert localnotes.drop_owed(REL, "first") is True
    assert localnotes.drop_owed(REL, "first") is False
    assert localnotes.owed(REL) == [{"node": "second", "status": "done"}]
    assert localnotes.drop_owed(REL, "second", "done") is True
    assert localnotes.owed(REL) == []
    assert "owed" not in json.loads(localnotes.notes_path(REL).read_text(encoding="utf-8"))


def test_corrupt_notes_read_as_no_owed_and_a_write_recovers():
    p = localnotes.notes_path(REL)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("{not json", encoding="utf-8")
    assert localnotes.owed(REL) == []
    assert localnotes.add_owed(REL, "first") is True
    assert localnotes.owed(REL) == [{"node": "first", "status": "done"}]


# ---- the tick after merging --------------------------------------------------------------------------------

def test_tick_done_offline_records_an_owed_tick_not_a_failure(lab):
    text = _text()
    p = _put(text)
    _share(text, lab)
    lab.offline = True

    res = service.tick_done(REL, "first", actor="factory")

    assert res["owed"] is True and res["message"] == OWED
    assert localnotes.owed(REL) == [{"node": "first", "status": "done"}]
    assert p.read_text(encoding="utf-8") == text
    events = _kinds(REL, "factory.owed")
    assert len(events) == 1 and events[0]["node"] == "first" and events[0]["status"] == "done"

    # a repeated offline attempt records nothing new
    assert service.tick_done(REL, "first", actor="factory")["owed"] is True
    assert len(_kinds(REL, "factory.owed")) == 1


def test_tick_done_refusal_that_is_not_offline_still_raises_and_owes_nothing(lab, monkeypatch):
    text = _text()
    _put(text)
    _share(text, lab)
    monkeypatch.setattr(shared, "push", lambda rel, t, message: False)   # lost every race

    with pytest.raises(OpError) as exc:
        service.tick_done(REL, "first", actor="factory")

    assert "changed while this edit was being saved" in str(exc.value)
    assert service.is_offline(exc.value) is False
    assert localnotes.owed(REL) == []


def test_an_offline_refusal_is_marked_so_callers_can_tell_it_from_a_refusal(lab, monkeypatch):
    text = _text()
    _put(text)
    _share(text, lab)
    lab.offline = True
    with pytest.raises(OpError) as exc:
        service.apply(REL, [{"op": "status", "node": "first", "value": "active"}])
    assert service.is_offline(exc.value) is True
    assert str(exc.value) == service.OFFLINE_MESSAGE


def test_retry_owed_lands_when_github_answers_and_keeps_taken_as_the_record(lab):
    text = _text()
    p = _put(text)
    _share(text, lab)
    localnotes.add_owed(REL, "first", "done")
    lab.offline = True

    out = service.retry_owed(REL)
    assert [a["did"] for a in out] == ["owed"]
    assert localnotes.owed(REL) == [{"node": "first", "status": "done"}]

    lab.offline = False
    out = service.retry_owed(REL)
    assert [a["did"] for a in out] == ["owed landed"]
    assert localnotes.owed(REL) == []
    plan_text = p.read_text(encoding="utf-8")
    assert "status:: done" in plan_text
    assert "taken:: alice" in plan_text and "taken_at:: 2026-12-22T14:05Z" in plan_text
    assert "status:: done" in lab.pushes[-1][0]
    ev = _kinds(REL, "factory.owed_landed")
    assert len(ev) == 1 and ev[0]["node"] == "first" and ev[0]["status"] == "done"

    # no longer owed: nothing to retry
    assert service.retry_owed(REL) == []


def test_retry_owed_drops_a_task_removed_from_the_plan_and_never_recreates_it(lab):
    text = _text()
    p = _put(text)
    _share(text, lab)
    localnotes.add_owed(REL, "first", "done")
    # the other person removed the task on GitHub while this machine was offline
    without_first = """---
type: plan
board: bo-board
assignee: builder
autonomy: auto
---
# Demo plan

## Second step
id:: second
status:: next
accept:: run: true
"""
    lab.pull_text = without_first

    out = service.retry_owed(REL)

    assert [a["did"] for a in out] == ["owed dropped"]
    assert out[0]["node"] == "first" and "no longer in the plan" in out[0]["reason"]
    assert localnotes.owed(REL) == []
    final = p.read_text(encoding="utf-8")
    assert "id:: first" not in final and "First step" not in final
    assert lab.pushes == []                               # nothing was pushed, nothing recreated
    ev = _kinds(REL, "factory.owed_dropped")
    assert len(ev) == 1 and ev[0]["node"] == "first" and "no longer in the plan" in ev[0]["reason"]
    # dropped for good: no retry on the next tick
    assert service.retry_owed(REL) == []
    assert len(_kinds(REL, "factory.owed_dropped")) == 1


def test_retry_owed_failure_that_is_not_offline_is_journaled_once_and_kept(lab, monkeypatch):
    text = _text()
    _put(text)
    _share(text, lab)
    localnotes.add_owed(REL, "first", "done")
    monkeypatch.setattr(shared, "push", lambda rel, t, message: False)   # every push loses the race

    out = service.retry_owed(REL)
    assert [a["did"] for a in out] == ["owed failed"]
    assert localnotes.owed(REL) == [{"node": "first", "status": "done"}]
    assert len(_kinds(REL, "factory.owed_failed")) == 1

    service.retry_owed(REL)
    assert len(_kinds(REL, "factory.owed_failed")) == 1      # same error: not journaled again
    assert localnotes.owed(REL) == [{"node": "first", "status": "done"}]


# ---- the view and sending ----------------------------------------------------------------------------------

def test_view_shows_an_owed_task_as_merged_and_not_ready(lab):
    text = _text()
    _put(text)
    _share(text, lab)
    localnotes.add_owed(REL, "first", "done")

    by = _by()
    first = by["first"]
    assert first["owed"] == "done"
    assert first["eff"] == "done" and first["ready"] is False
    assert first["pipeline"]["stage"] == "landed"
    assert first["pipeline"]["reasons"] == [OWED]
    assert "owed" not in by["second"]


def test_lane_view_shows_an_owed_task_as_merged(lab):
    text = _text()
    _put(text)
    _share(text, lab)
    localnotes.set_meta(REL, "flow", "lane")
    localnotes.add_owed(REL, "first", "done")

    first = _by()["first"]
    assert first["owed"] == "done" and first["eff"] == "done" and first["ready"] is False
    assert first["pipeline"]["stage"] == "landed"
    assert first["pipeline"]["lane_stage"] == "landed"
    assert first["pipeline"]["reasons"] == [OWED]


def test_an_owed_task_is_never_sent_again(lab, monkeypatch):
    text = _text()
    _put(text)
    _share(text, lab)
    localnotes.add_owed(REL, "first", "done")
    calls = []
    monkeypatch.setattr(dispatch, "_hermes", lambda *a, **k: calls.append(a) or (_ for _ in ()).throw(AssertionError("no send")))

    cards = {c["node"]: c for c in dispatch.plan_cards(REL, nodes=["first"], auto=True)["cards"]}
    assert cards["first"]["skip"] == "is done"

    r = dispatch.dispatch(REL, "bo-board", "builder", nodes=["first"], dry_run=False, hold=False, auto=True)
    assert r["created"] == [] and calls == []

    assert factory._lane_send(REL) == [] and calls == []
    assert factory._send_next(REL, model.load_plan(service.VAULT, REL), {}) == [] and calls == []


# ---- owner accept ------------------------------------------------------------------------------------------

def test_accept_offline_records_owed_and_returns_owed(lab):
    text = _text()
    p = _put(text)
    _share(text, lab)
    lab.offline = True

    res = service.accept(REL, "first", actor="web")

    assert res["owed"] is True and res["message"] == OWED
    assert res["commit"] is None
    assert localnotes.owed(REL) == [{"node": "first", "status": "done"}]
    assert p.read_text(encoding="utf-8") == text            # the plan is untouched for now
    assert _kinds(REL, "owner.action")[-1]["action"] == "accept"
    assert len(_kinds(REL, "factory.owed")) == 1

    # the next factory tick lands the owed tick, and taken:: stays
    lab.offline = False
    r = factory.tick(REL)
    assert any(a["did"] == "owed landed" for a in r["actions"])
    after = p.read_text(encoding="utf-8")
    assert "status:: done" in after and "taken:: alice" in after
    assert localnotes.owed(REL) == []


# ---- the factory tick retries the owed tick ----------------------------------------------------------------

def test_rejected_owed_push_does_not_block_stop_now(lab, monkeypatch):
    _lane_plan(lab, card="")
    localnotes.add_owed(REL, "first", "done")
    factory.set_paused(REL, "now")
    error = "git push failed: [remote rejected] protected branch"

    def reject(rel, text, message):
        raise RuntimeError(error)

    monkeypatch.setattr(shared, "push", reject)
    for _ in range(2):
        result = factory.tick(REL)
        assert result["paused"] and result["pause"] == "now"
        assert any(a["did"] == "owed failed" for a in result["actions"])
        assert localnotes.owed(REL) == [{"node": "first", "status": "done"}]
    failures = _kinds(REL, "factory.owed_failed")
    assert len(failures) == 1 and failures[0]["error"] == error


def test_factory_tick_retries_an_owed_tick_until_it_lands(lab):
    text = _text(autonomy="off")
    p = _put(text)
    _share(text, lab)
    localnotes.add_owed(REL, "first", "done")
    lab.offline = True

    r = factory.tick(REL)
    assert [a["did"] for a in r["actions"]] == ["owed"]
    assert localnotes.owed(REL) == [{"node": "first", "status": "done"}]
    assert "status:: done" not in p.read_text(encoding="utf-8")

    lab.offline = False
    r = factory.tick(REL)
    assert [a["did"] for a in r["actions"]] == ["owed landed"]
    assert localnotes.owed(REL) == []
    assert "status:: done" in p.read_text(encoding="utf-8")


# ---- the factory's landing paths ---------------------------------------------------------------------------

def _lane_plan(lab, *, card: str = "t_c1") -> model.Plan:
    text = _text(card=card)
    _put(text)
    _share(text, lab)
    localnotes.set_meta(REL, "flow", "lane")      # flow is a per-machine setting of a shared plan
    return model.load_plan(service.VAULT, REL)


def _patch_landing(monkeypatch):
    monkeypatch.setattr(factory, "_end_leftover", lambda *a, **k: {"ended": 0, "left": []})
    monkeypatch.setattr(factory, "_refresh_after_landing", lambda rel: None)

    class Mem:
        notes = []

        def note_landing(self, ev, card):
            self.notes.append((ev, card))

    mem = Mem()
    monkeypatch.setattr(factory, "_memory", lambda: mem)
    return mem


def test_lane_land_offline_is_an_owed_tick_not_a_failed_landing(lab, monkeypatch):
    plan = _lane_plan(lab)
    n = plan.nodes["first"]
    _patch_landing(monkeypatch)
    monkeypatch.setattr(factory, "_commit_owned_retry", lambda *a, **k: "abc1234")
    lab.offline = True

    out = factory._lane_land(REL, n, "t_c1", {"tier": "T0", "action": "land", "reasons": []},
                             {"summary": "ok"}, 7, "", None)

    assert out["did"] == "landed" and out["owed"] is True and out["message"] == OWED
    assert localnotes.owed(REL) == [{"node": "first", "status": "done"}]
    assert _kinds(REL, "factory.land_failed") == [] and _kinds(REL, "factory.raised") == []
    landed = _kinds(REL, "factory.landed")
    assert len(landed) == 1 and landed[0].get("owed") is True and landed[0]["commit"] == "abc1234"
    # the view shows the merged work while the tick is owed
    first = _by()["first"]
    assert first["owed"] == "done" and first["ready"] is False
    assert first["pipeline"]["reasons"] == [OWED]
    assert "status:: next" in (service.VAULT / REL).read_text(encoding="utf-8")


def test_lane_land_other_refusal_is_still_a_failed_landing(lab, monkeypatch):
    plan = _lane_plan(lab)
    n = plan.nodes["first"]
    _patch_landing(monkeypatch)
    monkeypatch.setattr(factory, "_commit_owned_retry", lambda *a, **k: "abc1234")
    monkeypatch.setattr(shared, "push", lambda rel, t, message: False)    # lost every race

    out = factory._lane_land(REL, n, "t_c1", {"tier": "T0", "action": "land", "reasons": []},
                             {"summary": "ok"}, 7, "", None)

    assert out["did"] == "land failed"
    assert localnotes.owed(REL) == []
    assert len(_kinds(REL, "factory.land_failed")) == 1
    assert _kinds(REL, "factory.landed") == []


def test_lane_pr_landed_offline_is_an_owed_tick_not_a_failed_landing(lab, monkeypatch):
    from plangraph import prland
    plan = _lane_plan(lab)
    n = plan.nodes["first"]
    _patch_landing(monkeypatch)
    monkeypatch.setattr(prland, "sync_base", lambda repo, base: "")
    lab.offline = True

    out = factory._lane_pr_landed(REL, plan, n, "t_c1", {"pr": 7, "tier": "T1", "why": "checked", "url": "u"},
                                  9, {"merge_commit": "deadbeef1234"}, "")

    assert out["did"] == "landed" and out["owed"] is True and out["message"] == OWED
    assert localnotes.owed(REL) == [{"node": "first", "status": "done"}]
    assert _kinds(REL, "factory.land_failed") == []
    landed = _kinds(REL, "factory.landed")
    assert len(landed) == 1 and landed[0].get("owed") is True
    assert "status:: next" in (service.VAULT / REL).read_text(encoding="utf-8")


def test_old_flow_land_offline_is_an_owed_tick_and_the_next_tick_lands_it(lab, monkeypatch):
    plan = _lane_plan(lab, card="t_c1")
    n = plan.nodes["first"]
    _put(_text(autonomy="auto", card="t_c1"))
    _share(_text(autonomy="auto", card="t_c1"), lab)
    _patch_landing(monkeypatch)
    monkeypatch.setattr(factory, "_commit_owned_retry", lambda *a, **k: "abc1234")
    lab.offline = True

    out = factory._land(REL, n.id, "t_c1", {"tier": "T0"}, {"summary": "ok"}, {"verdict": "approve"})

    assert out["did"] == "landed" and out["owed"] is True and out["message"] == OWED
    assert localnotes.owed(REL) == [{"node": "first", "status": "done"}]
    assert _kinds(REL, "factory.land_failed") == []
    assert _kinds(REL, "factory.landed")[0].get("owed") is True

    lab.offline = False
    r = factory.tick(REL)
    assert any(a["did"] == "owed landed" for a in r["actions"])
    assert service.load_plan(service.VAULT, REL).nodes["first"].status == "done"
    assert localnotes.owed(REL) == []


def test_a_tick_with_an_owed_tick_does_not_land_or_send_that_task_again(lab, monkeypatch):
    plan = _lane_plan(lab)
    localnotes.add_owed(REL, "first", "done")
    lab.offline = True
    called = []
    monkeypatch.setattr(factory, "_lane_done", lambda *a, **k: called.append("lane_done") or [])
    monkeypatch.setattr(factory, "_lane_send", lambda rel: called.append("lane_send") or [])

    out = factory._tick_lane(REL, plan, "off")

    assert called == []
    assert [a["did"] for a in out["actions"]] == ["owed"]
    assert localnotes.owed(REL) == [{"node": "first", "status": "done"}]


# ---- the view of an autonomy-off plan ----------------------------------------------------------------------

def test_autonomy_off_view_shows_a_pipeline_only_for_the_owed_task(lab):
    text = _text(autonomy="off")
    _put(text)
    _share(text, lab)
    localnotes.add_owed(REL, "first", "done")

    by = _by()
    assert by["first"]["pipeline"]["stage"] == "landed"
    assert by["first"]["pipeline"]["reasons"] == [OWED]
    assert "pipeline" not in by["second"]


# ---- the automatic loop retries owed ticks on plans it does not tick ---------------------------------------

def test_runner_retries_an_owed_tick_on_an_autonomy_off_plan(lab, monkeypatch):
    text = _text(autonomy="off")
    p = _put(text)
    _share(text, lab)
    localnotes.add_owed(REL, "first", "done")
    ticked: list[str] = []
    monkeypatch.setattr(factory, "tick", lambda rel: ticked.append(rel) or {"actions": []})
    lab.offline = True

    r = {x["plan"]: x for x in runner.run_pass()}[REL]
    assert r["skipped"] == "autonomy is off" and ticked == []        # nothing else is done for the plan
    assert [a["did"] for a in r["actions"]] == ["owed"]
    assert localnotes.owed(REL) == [{"node": "first", "status": "done"}]
    assert "status:: done" not in p.read_text(encoding="utf-8")

    lab.offline = False
    r = {x["plan"]: x for x in runner.run_pass()}[REL]
    assert r["skipped"] == "autonomy is off" and ticked == []
    assert [a["did"] for a in r["actions"]] == ["owed landed"]
    assert localnotes.owed(REL) == []
    after = p.read_text(encoding="utf-8")
    assert "status:: done" in after and "taken:: alice" in after

    # nothing left owed: a quiet skip stays exactly a skip
    assert {x["plan"]: x for x in runner.run_pass()}[REL] == {"plan": REL, "skipped": "autonomy is off"}


def test_runner_retries_an_owed_tick_on_a_paused_plan(lab, monkeypatch):
    text = _text(autonomy="auto")
    p = _put(text)
    _share(text, lab)
    localnotes.add_owed(REL, "first", "done")
    localnotes.set_meta(REL, "autonomy", "auto")      # autonomy is a per-machine setting of a shared plan
    factory.set_paused(REL, True)
    ticked: list[str] = []
    monkeypatch.setattr(factory, "tick", lambda rel: ticked.append(rel) or {"actions": []})

    r = {x["plan"]: x for x in runner.run_pass()}[REL]
    assert r["skipped"] == "paused" and ticked == []
    assert [a["did"] for a in r["actions"]] == ["owed landed"]
    assert localnotes.owed(REL) == []
    assert "status:: done" in p.read_text(encoding="utf-8")
    assert {x["plan"]: x for x in runner.run_pass()}[REL] == {"plan": REL, "skipped": "paused"}
