"""The other person's task is never offered or started on a shared plan.

Covers what `service.view` tells one person about a task the other holds (`taken`, `taken_at`, `suggested`,
`mine`, not ready and in progress), how `dispatch.plan_cards` and `dispatch.dispatch` skip it, the auto
factory rule that only sends tasks this person has taken, a send a person asked for taking the task first
and handing it back if no card is created, the hold limit across a batch, the `stale_base` refusal, a
`repo::` line on a section or task, a skip line or bad accept line arriving on the pull before a send a
person asked for, and the race where bo takes the task between alice's preview and her send. Also that an
unshared plan keeps its old dispatch and ready-count rules.
"""
from __future__ import annotations

import json
import os
import subprocess
import time
from pathlib import Path

import pytest

from plangraph import dispatch, journal, localnotes, model, overlays, people, registry, service, settings, shared
from plangraph.model import sha
from plangraph.ops import OpError

REL = "Shared/app.md"
LOCAL_FOLDER = ("This part of the plan names a folder on someone's computer, "
                "so it can't be built from a shared plan.")

PLAN = """---
type: plan
workspace: worktrees:master
---
# Two people

## First
id:: first
status:: next
accept:: run: true

## Second
id:: second
status:: next
accept:: run: true
"""

PLAIN_PLAN = """---
type: plan
---
# Two people

## First
id:: first
status:: next
accept:: run: true

## Second
id:: second
status:: next
accept:: run: true
"""


def _git(d, *a):
    r = subprocess.run(["git", "-C", str(d), "-c", "user.email=t@t", "-c", "user.name=t", *a],
                       capture_output=True, text=True)
    assert r.returncode == 0, (a, r.stderr, r.stdout)
    return r.stdout.strip()


@pytest.fixture(autouse=True)
def lab(tmp_path, monkeypatch):
    """One machine: alice, her vault and state folder, a local repo and a fake hermes board."""
    old_tz = os.environ.get("TZ")
    os.environ["TZ"] = "Australia/Brisbane"
    time.tzset()
    vault = tmp_path / "vault"
    vault.mkdir()
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "master")
    (repo / "a.py").write_text("A = 1\n")
    _git(repo, "add", "a.py")
    _git(repo, "commit", "-qm", "init")
    home = tmp_path / "hermes"
    for cfg in ("config.yaml", "profiles/builder/config.yaml", "profiles/reviewer/config.yaml"):
        f = home / cfg
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text("model: {default: m, provider: lan}\n")
    (home / "kanban" / "boards" / "plans").mkdir(parents=True)
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("PLANGRAPH_JOURNAL_DIR", str(tmp_path / "journal"))
    monkeypatch.setenv("PLANGRAPH_VAULT", str(vault))
    monkeypatch.setenv("PLANGRAPH_CONFIG", str(tmp_path / "settings.yaml"))
    monkeypatch.setattr(service, "VAULT", vault)
    monkeypatch.setattr(registry, "HERMES", home)
    monkeypatch.setattr(overlays, "HERMES", home)
    monkeypatch.setattr(dispatch, "MAP_REFRESH_ENABLED", False)
    shared._STATE_CACHE.clear()
    journal._ENTRY_CACHE.clear()
    service._VIEW_CACHE.clear()
    people._LOGIN.clear()
    settings.save({"github.name": "alice"})
    lab = type("Lab", (), {})()
    lab.tmp, lab.vault, lab.repo = tmp_path, vault, repo
    lab.calls, lab.pushes, lab.pull = [], [], {"text": None}
    lab.hermes_fail = False

    def fake_hermes(*args, timeout=60, input=None):
        lab.calls.append({"args": list(args), "input": input})
        if lab.hermes_fail:
            return type("R", (), {"returncode": 1, "stdout": "", "stderr": "kanban is down"})()
        return type("R", (), {"returncode": 0, "stdout": json.dumps({"id": f"t_{len(lab.calls):08x}"}),
                              "stderr": ""})()

    def fake_pull(rel):
        if lab.pull["text"] is not None:          # the other person moved the plan on GitHub
            p = vault / rel
            p.write_text(lab.pull["text"], encoding="utf-8")
            lab.pull["text"] = None
            return True
        return False

    def fake_push(rel, text, message):
        lab.pushes.append(text)
        return True

    monkeypatch.setattr(dispatch, "_hermes", fake_hermes)
    monkeypatch.setattr(shared, "pull", fake_pull)
    monkeypatch.setattr(shared, "push", fake_push)
    monkeypatch.setattr(service, "_push_wait", lambda: None)
    monkeypatch.setattr(service, "refresh_canvas", lambda rel: None)
    yield lab
    shared._STATE_CACHE.clear()
    journal._ENTRY_CACHE.clear()
    service._VIEW_CACHE.clear()
    people._LOGIN.clear()
    if old_tz is None:
        os.environ.pop("TZ", None)
    else:
        os.environ["TZ"] = old_tz
    time.tzset()


def _put(text: str, rel: str = REL) -> Path:
    p = service.VAULT / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")
    return p


def _share(text: str, rel: str = REL) -> None:
    """Register `rel` as shared on this machine (the clone folder exists, git is faked in `lab`)."""
    from plangraph import paths
    clone = service.VAULT.parent / "clone"
    clone.mkdir(exist_ok=True)
    d = paths.state_dir()
    d.mkdir(parents=True, exist_ok=True)
    state = d / shared.STATE_NAME
    data = json.loads(state.read_text(encoding="utf-8")) if state.is_file() else {}
    data[rel] = {"url": "https://example.test/repo", "clone": str(clone), "seen": sha(text)}
    state.write_text(json.dumps(data), encoding="utf-8")
    shared._STATE_CACHE.clear()


def _by(v: dict) -> dict:
    return {n["id"]: n for n in v["nodes"]}


def _skipped(r: dict) -> dict:
    return {s["node"]: s["why"] for s in r.get("skipped") or []}


# ---- service.view ---------------------------------------------------------------------------------------

VIEW_TEXT = """---
type: plan
---
# View plan

## Free
id:: free
status:: next
accept:: run: true

## Theirs
id:: theirs
status:: next
taken:: bo
taken_at:: 2026-12-22T14:05Z
suggested:: alice
accept:: run: true

## Mine
id:: mine
status:: next
taken:: alice
taken_at:: 2026-12-22T14:06Z
accept:: run: true
"""


def test_view_gives_taken_taken_at_suggested_and_mine(lab):
    _put(VIEW_TEXT)
    _share(VIEW_TEXT)
    by = _by(service.view(REL))
    assert (by["free"]["taken"], by["free"]["taken_at"], by["free"]["suggested"], by["free"]["mine"]) == \
        ("", "", "", False)
    assert (by["theirs"]["taken"], by["theirs"]["taken_at"], by["theirs"]["suggested"], by["theirs"]["mine"]) == \
        ("bo", "2026-12-22T14:05Z", "alice", False)
    assert (by["mine"]["taken"], by["mine"]["taken_at"], by["mine"]["suggested"], by["mine"]["mine"]) == \
        ("alice", "2026-12-22T14:06Z", "", True)


def test_a_task_someone_else_holds_is_not_ready_and_counts_as_in_progress(lab):
    _put(VIEW_TEXT)
    _share(VIEW_TEXT)
    v = service.view(REL)
    by = _by(v)
    assert by["theirs"]["ready"] is False
    assert by["theirs"]["eff"] == "active"
    assert by["mine"]["ready"] is True and by["mine"]["eff"] == "ready"
    assert by["free"]["ready"] is True
    assert v["summary"]["ready"] == 2              # free and mine; theirs is in progress, not ready
    assert v["summary"]["active"] == 1


def test_a_case_different_name_is_still_the_same_person(lab):
    text = VIEW_TEXT.replace("taken:: alice", "taken:: Alice")
    _put(text)
    _share(text)
    by = _by(service.view(REL))
    assert by["mine"]["mine"] is True and by["mine"]["ready"] is True


# ---- plan_cards -----------------------------------------------------------------------------------------

CARDS_TEXT = """---
type: plan
---
# Cards plan

## Free
id:: free
status:: next
accept:: run: true

## Theirs
id:: theirs
status:: next
taken:: bo
taken_at:: 2026-12-22T14:05Z
accept:: run: true

## Mine
id:: mine
status:: next
taken:: alice
taken_at:: 2026-12-22T14:06Z
accept:: run: true
"""


def test_plan_cards_skips_the_other_persons_task_with_bo_has_this_one(lab):
    _put(CARDS_TEXT)
    _share(CARDS_TEXT)
    r = dispatch.plan_cards(REL, nodes=["free", "theirs", "mine"])
    cards = {c["node"]: c for c in r["cards"]}
    assert cards["theirs"]["skip"] == "bo has this one"
    assert cards["mine"]["skip"] is None
    assert cards["free"]["skip"] is None


def test_plan_cards_auto_only_offers_tasks_this_person_has_taken(lab):
    _put(CARDS_TEXT)
    _share(CARDS_TEXT)
    r = dispatch.plan_cards(REL, nodes=["free", "theirs", "mine"], auto=True)
    cards = {c["node"]: c for c in r["cards"]}
    assert cards["free"]["skip"] == "nobody has taken this yet"
    assert cards["theirs"]["skip"] == "bo has this one"
    assert cards["mine"]["skip"] is None


def test_auto_dispatch_only_sends_tasks_this_person_has_taken(lab):
    _put(CARDS_TEXT)
    _share(CARDS_TEXT)
    r = dispatch.dispatch(REL, "plans", "builder", nodes=["free", "theirs", "mine"],
                          dry_run=False, hold=False, auto=True)
    assert [c["node"] for c in r["created"]] == ["mine"]
    why = _skipped(r)
    assert why["free"] == "nobody has taken this yet"
    assert why["theirs"] == "bo has this one"
    assert len(lab.calls) == 1
    local = (service.VAULT / REL).read_text(encoding="utf-8")
    assert local.count("taken:: alice") == 1                      # free is still nobody's
    assert lab.pushes == []


# ---- a send a person asks for ---------------------------------------------------------------------------

def test_a_send_asked_for_takes_the_task_first_and_sends_it(lab):
    text = PLAIN_PLAN.replace("accept:: run: true\n\n## Second",
                              "accept:: run: true\nsuggested:: alice\n\n## Second", 1)
    _put(text)
    _share(text)
    r = dispatch.dispatch(REL, "plans", "builder", nodes=["first"], dry_run=False, hold=True, auto=False)
    assert [c["node"] for c in r["created"]] == ["first"]
    assert len(lab.calls) == 1
    pushed = lab.pushes[-1]
    assert "taken:: alice" in pushed and "taken_at::" in pushed
    assert "suggested::" not in pushed            # taking clears the suggestion
    local = (service.VAULT / REL).read_text(encoding="utf-8")
    assert "taken:: alice" in local and "suggested::" not in local


def test_dry_run_never_takes(lab):
    _put(PLAIN_PLAN)
    _share(PLAIN_PLAN)
    r = dispatch.dispatch(REL, "plans", "builder", nodes=["first"], dry_run=True, auto=False)
    assert r["dry_run"] is True
    cards = {c["node"]: c for c in r["cards"]}
    assert cards["first"]["skip"] is None
    assert lab.pushes == []
    assert "taken::" not in (service.VAULT / REL).read_text(encoding="utf-8")


def test_tasks_over_the_hold_limit_are_skipped_with_the_notfree_sentence(lab):
    parts = ["---", "type: plan", "---", "# Hold plan", ""]
    for i in range(1, 5):
        parts += [f"## Task {i}", f"id:: t{i}", "status:: next", "accept:: run: true", ""]
    text = "\n".join(parts)
    _put(text)
    _share(text)
    r = dispatch.dispatch(REL, "plans", "builder", nodes=["t1", "t2", "t3", "t4"],
                          dry_run=False, hold=False, auto=False)
    assert sorted(c["node"] for c in r["created"]) == ["t1", "t2", "t3"]
    assert _skipped(r)["t4"] == "You already have 3 tasks: finish or hand one back first"
    assert lab.pushes[-1].count("taken:: alice") == 3
    assert len(lab.calls) == 3


def test_a_task_taken_for_a_send_is_handed_back_when_no_card_is_created(lab):
    _put(PLAIN_PLAN)
    _share(PLAIN_PLAN)
    lab.hermes_fail = True
    r = dispatch.dispatch(REL, "plans", "builder", nodes=["first"], dry_run=False, hold=False, auto=False)
    assert r["created"] == []
    assert any(e["node"] == "first" for e in r["errors"])
    assert "taken::" in lab.pushes[0]              # it was taken for the send ...
    assert "taken::" not in lab.pushes[-1]         # ... and handed back after the card failed
    assert "taken::" not in (service.VAULT / REL).read_text(encoding="utf-8")


def test_a_task_taken_for_a_send_is_handed_back_when_creating_the_card_raises(lab, monkeypatch):
    _put(PLAIN_PLAN)
    _share(PLAIN_PLAN)

    def boom(*a, **k):
        raise FileNotFoundError("no hermes on this machine")

    monkeypatch.setattr(dispatch, "_hermes", boom)
    with pytest.raises(FileNotFoundError):
        dispatch.dispatch(REL, "plans", "builder", nodes=["first"], dry_run=False, hold=False, auto=False)
    assert "taken::" in lab.pushes[0]              # it was taken for the send ...
    assert "taken::" not in lab.pushes[-1]         # ... and handed back when the card call raised
    assert "taken::" not in (service.VAULT / REL).read_text(encoding="utf-8")


def test_earlier_tasks_taken_for_a_send_are_handed_back_when_a_later_take_fails(lab, monkeypatch):
    _put(PLAIN_PLAN)
    _share(PLAIN_PLAN)
    real_pull = shared.pull
    calls = {"n": 0}

    def fail_on_second_task(rel):
        calls["n"] += 1
        if calls["n"] == 3:                        # the second task's pull, after the first was taken
            raise shared.Offline("GitHub can't be reached")
        return real_pull(rel)

    monkeypatch.setattr(shared, "pull", fail_on_second_task)
    with pytest.raises(OpError):
        dispatch.dispatch(REL, "plans", "builder", nodes=["first", "second"],
                          dry_run=False, hold=False, auto=False)
    assert lab.calls == []
    assert "taken::" in lab.pushes[0]              # the first was taken for the send ...
    assert "taken::" not in lab.pushes[-1]         # ... and handed back when the second take failed
    assert "taken::" not in (service.VAULT / REL).read_text(encoding="utf-8")


def test_a_task_that_cannot_be_handed_back_is_named_in_the_error(lab, monkeypatch):
    _put(PLAIN_PLAN)
    _share(PLAIN_PLAN)
    real_pull = shared.pull
    calls = {"n": 0}

    def offline_from_the_second_task(rel):
        calls["n"] += 1
        if calls["n"] >= 3:                        # the second take and the hand-back both fail
            raise shared.Offline("GitHub can't be reached")
        return real_pull(rel)

    monkeypatch.setattr(shared, "pull", offline_from_the_second_task)
    with pytest.raises(OpError) as ei:
        dispatch.dispatch(REL, "plans", "builder", nodes=["first", "second"],
                          dry_run=False, hold=False, auto=False)
    assert "'first'" in str(ei.value) and "still held" in str(ei.value)
    assert "taken:: alice" in (service.VAULT / REL).read_text(encoding="utf-8")


def test_a_hold_made_before_the_send_survives_a_failed_card(lab):
    # alice already took it on her other machine; the copy on this machine was still free
    _put(PLAIN_PLAN)
    _share(PLAIN_PLAN)
    held = PLAIN_PLAN.replace("id:: first\nstatus:: next",
                              "id:: first\nstatus:: next\ntaken:: alice\ntaken_at:: 2026-12-22T14:05Z")
    lab.pull["text"] = held
    lab.hermes_fail = True
    r = dispatch.dispatch(REL, "plans", "builder", nodes=["first"], dry_run=False, hold=False, auto=False)
    assert r["created"] == [] and any(e["node"] == "first" for e in r["errors"])
    local = (service.VAULT / REL).read_text(encoding="utf-8")
    assert "taken:: alice" in local and "taken_at:: 2026-12-22T14:05Z" in local
    assert not any("taken::" not in p for p in lab.pushes)   # nothing handed back her earlier hold


# ---- the race between preview and send ------------------------------------------------------------------

def test_bo_takes_between_preview_and_send_so_alice_gets_the_refusal_with_no_card_or_worktree(lab):
    _put(PLAN)
    _share(PLAN)
    localnotes.set_meta(REL, "repo", str(lab.repo))
    before = dispatch.dispatch(REL, "plans", "builder", nodes=["first"], dry_run=True, auto=False)
    assert {c["node"]: c["skip"] for c in before["cards"]}["first"] is None
    assert lab.calls == [] and lab.pushes == []
    bo_text = PLAN.replace("id:: first\nstatus:: next",
                           "id:: first\nstatus:: next\ntaken:: bo\ntaken_at:: 2026-12-22T14:05Z")
    lab.pull["text"] = bo_text                     # bo pushed his take while alice looked at the preview

    r = dispatch.dispatch(REL, "plans", "builder", nodes=["first"], dry_run=False, hold=False, auto=False)
    assert r["created"] == []
    why = _skipped(r)["first"]
    assert why.startswith("bo has had this since ")
    assert lab.calls == []                          # no Kanban card was created
    assert lab.pushes == []                         # nothing was written to the shared plan
    assert not (lab.repo / dispatch.WORKTREE_DIR).exists()   # no working copy was cut
    assert (service.VAULT / REL).read_text(encoding="utf-8") == bo_text


# ---- stale_base is a refusal on a shared plan -----------------------------------------------------------

def test_stale_base_refuses_a_shared_plan_before_taking_and_before_cutting_a_worktree(lab):
    _put(PLAN)
    _share(PLAN)
    localnotes.set_meta(REL, "repo", str(lab.repo))
    _git(lab.repo, "remote", "add", "origin", str(lab.tmp / "gone.git"))
    r = dispatch.dispatch(REL, "plans", "builder", nodes=["first"], dry_run=False, hold=False, auto=False)
    assert r.get("refused") is True
    assert r["created"] == []
    assert "Couldn't reach GitHub" in r["stale_base"]
    assert "Couldn't reach GitHub" in r["errors"][0]["error"]
    assert "started" not in r["stale_base"]                   # nothing started, and the refusal says so
    assert "started" not in r["errors"][0]["error"]
    assert lab.pushes == []                                   # not taken
    assert "taken::" not in (service.VAULT / REL).read_text(encoding="utf-8")
    assert not (lab.repo / dispatch.WORKTREE_DIR).exists()   # no working copy
    assert lab.calls == []


def _split_origin(lab):
    """Give `lab.repo` an origin whose master split from the local master: both have commits the other lacks."""
    remote = lab.tmp / "remote.git"
    _git(lab.tmp, "init", "-q", "--bare", "-b", "master", str(remote))
    other = lab.tmp / "other"
    _git(lab.tmp, "clone", "-q", str(remote), str(other))
    (other / "b.py").write_text("B = 1\n")
    _git(other, "add", "b.py")
    _git(other, "commit", "-qm", "remote work")
    _git(other, "push", "-q", "origin", "master")
    _git(lab.repo, "commit", "-q", "--allow-empty", "-m", "local work")
    _git(lab.repo, "remote", "add", "origin", str(remote))


def test_a_split_branch_refusal_does_not_say_work_started(lab):
    _put(PLAN)
    _share(PLAN)
    localnotes.set_meta(REL, "repo", str(lab.repo))
    _split_origin(lab)
    r = dispatch.dispatch(REL, "plans", "builder", nodes=["first"], dry_run=False, hold=False, auto=False)
    assert r.get("refused") is True and r["created"] == []
    assert "have split" in r["stale_base"]
    assert "started" not in r["stale_base"]
    assert "have split" in r["errors"][0]["error"]
    assert "started" not in r["errors"][0]["error"]
    assert lab.pushes == [] and lab.calls == []
    assert "taken::" not in (service.VAULT / REL).read_text(encoding="utf-8")
    assert not (lab.repo / dispatch.WORKTREE_DIR).exists()


def test_an_unshared_plan_still_starts_from_the_local_tip_and_says_why(lab):
    # the old behaviour is kept for a plan that is not shared
    _put(PLAN.replace("type: plan\n", f"type: plan\nrepo: {lab.repo}\n"))
    _git(lab.repo, "remote", "add", "origin", str(lab.tmp / "gone.git"))
    r = dispatch.dispatch(REL, "plans", "builder", nodes=["first"], dry_run=False, hold=False, auto=False)
    assert "refused" not in r, (r.get("errors"), r.get("created"), r.get("skipped"))
    assert [c["node"] for c in r["created"]] == ["first"]
    assert "Couldn't reach GitHub" in r["stale_base"]


# ---- a repo:: line on a section or task ----------------------------------------------------------------

FOLDER_TEXT = """---
type: plan
---
# Folder plan

## Plain task
id:: plain
status:: next
accept:: run: true

## Other lane
id:: lane
repo:: /srv/bo/other
status:: next

### In the lane
id:: inlane
status:: next
accept:: run: true

## Own folder
id:: own
status:: next
repo:: /srv/bo/third
accept:: run: true
"""


def test_a_repo_line_on_a_section_or_task_is_not_sent_from_a_shared_plan(lab):
    _put(FOLDER_TEXT)
    _share(FOLDER_TEXT)
    localnotes.set_meta(REL, "repo", str(lab.repo))
    cards = {c["node"]: c for c in dispatch.plan_cards(REL, nodes=["plain", "inlane", "own"])["cards"]}
    assert cards["inlane"]["skip"] == LOCAL_FOLDER
    assert cards["own"]["skip"] == LOCAL_FOLDER
    assert cards["plain"]["skip"] is None          # the plan-level repo: from local notes is fine

    r = dispatch.dispatch(REL, "plans", "builder", nodes=["inlane", "own"], dry_run=False, hold=False, auto=False)
    assert r["created"] == [] and lab.calls == [] and lab.pushes == []
    assert _skipped(r) == {"inlane": LOCAL_FOLDER, "own": LOCAL_FOLDER}


def test_a_repo_line_added_after_sharing_is_caught_too(lab):
    # someone shared the plan, then a task with repo:: arrived on the remote
    _put(FOLDER_TEXT)
    _share(FOLDER_TEXT)
    localnotes.set_meta(REL, "repo", str(lab.repo))
    r = dispatch.plan_cards(REL, nodes=["own"])
    assert r["cards"][0]["skip"] == LOCAL_FOLDER


# ---- on a plan that is not shared nothing changes ------------------------------------------------

def test_an_unshared_plan_is_not_held_to_the_shared_plan_rules(lab):
    text = PLAIN_PLAN.replace("id:: first\nstatus:: next",
                              "id:: first\nstatus:: next\ntaken:: bo")
    _put(text)
    r = dispatch.plan_cards(REL, nodes=["first", "second"], auto=True)
    cards = {c["node"]: c for c in r["cards"]}
    assert cards["first"]["skip"] is None          # no "bo has this one" on a local plan
    assert cards["second"]["skip"] is None         # no "nobody has taken this yet" on a local plan


def test_summary_ready_on_an_unshared_plan_counts_ready_nodes_with_an_open_card(lab, monkeypatch):
    # an open card turns a node's own `ready` false on the screen, but a local plan's summary.ready is
    # still the analysis's count: the shared-plan rule must not change it
    _put(PLAIN_PLAN.replace("id:: first\nstatus:: next", "id:: first\nstatus:: next\ncard:: t_abc"))
    monkeypatch.setattr(overlays, "kanban_lookup",
                        lambda ids: {"t_abc": {"status": "running", "board": "plans"}})
    v = service.view(REL)
    by = _by(v)
    assert by["first"]["ready"] is False and by["second"]["ready"] is True
    assert v["summary"]["ready"] == 2


# ---- the plan moves on the pull before a send a person asked for ---------------------------------------

def _send_after_pull_moves_first(lab, extra: str) -> dict:
    """Preview `first` on this machine's copy, let the pull before the send add a line to it, then send."""
    _put(PLAN)
    _share(PLAN)
    localnotes.set_meta(REL, "repo", str(lab.repo))
    before = dispatch.dispatch(REL, "plans", "builder", nodes=["first"], dry_run=True, auto=False)
    assert {c["node"]: c["skip"] for c in before["cards"]}["first"] is None
    lab.pull["text"] = PLAN.replace("id:: first\nstatus:: next", "id:: first\nstatus:: next\n" + extra)
    return dispatch.dispatch(REL, "plans", "builder", nodes=["first"], dry_run=False, hold=False, auto=False)


def test_a_repo_line_arriving_on_the_pull_stops_the_send_and_hands_the_task_back(lab):
    r = _send_after_pull_moves_first(lab, "repo:: /srv/bo/other")
    assert r["created"] == [] and lab.calls == [] and r["errors"] == []
    assert _skipped(r)["first"] == LOCAL_FOLDER
    assert not (lab.repo / dispatch.WORKTREE_DIR).exists()     # no working copy was cut
    local = (service.VAULT / REL).read_text(encoding="utf-8")
    assert "repo:: /srv/bo/other" in local
    assert "taken::" not in local and "taken_at::" not in local   # the hold taken for the send went back
    assert "taken::" not in lab.pushes[-1] and "taken_at::" not in lab.pushes[-1]


@pytest.mark.parametrize("extra,why", [
    ("owner:: you", "is owner:: you: the owner does this one, not a worker"),
    ("who:: you", "is who:: you: it is not a builder's task, so it is not sent to a worker"),
])
def test_a_skip_line_arriving_on_the_pull_stops_the_send_and_hands_the_task_back(lab, extra, why):
    r = _send_after_pull_moves_first(lab, extra)
    assert r["created"] == [] and lab.calls == [] and r["errors"] == []
    assert _skipped(r)["first"] == why
    assert not (lab.repo / dispatch.WORKTREE_DIR).exists()     # no working copy was cut
    local = (service.VAULT / REL).read_text(encoding="utf-8")
    assert "taken::" not in local and "taken_at::" not in local
    assert "taken::" not in lab.pushes[-1] and "taken_at::" not in lab.pushes[-1]


def test_a_bad_accept_line_arriving_on_the_pull_stops_the_send_and_hands_the_task_back(lab):
    r = _send_after_pull_moves_first(lab, "accept:: run: python -m unittest tests/test_x")
    assert r["created"] == [] and lab.calls == [] and _skipped(r) == {}
    assert [e["node"] for e in r["errors"]] == ["first"]
    assert "tests/test_x" in r["errors"][0]["error"]
    assert not (lab.repo / dispatch.WORKTREE_DIR).exists()     # no working copy was cut
    local = (service.VAULT / REL).read_text(encoding="utf-8")
    assert "taken::" not in local and "taken_at::" not in local
    assert "taken::" not in lab.pushes[-1] and "taken_at::" not in lab.pushes[-1]


@pytest.mark.parametrize("extra", ["needs:: [[#nobody-made-this]]", "needs:: [[#first]]"])
def test_a_broken_needs_line_arriving_on_the_pull_stops_the_send(lab, extra):
    r = _send_after_pull_moves_first(lab, extra)
    assert r["created"] == [] and lab.calls == []
    assert _skipped(r)["first"]
    assert not (lab.repo / dispatch.WORKTREE_DIR).exists()     # no working copy was cut
    assert "taken::" not in (service.VAULT / REL).read_text(encoding="utf-8")
