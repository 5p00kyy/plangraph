"""Handoff notes and repo cards (memory node): the engine's working memory for a plan.

Notes are written by the engine from the worker's report at landing, drop when their files
change, and feed later briefs; repo-card lessons are proposals the owner approves before
anything is written to the repo card. All state, the card included, lives under the journal dir:
never the vault, never the repo.
"""
import json
from pathlib import Path

import pytest

PLAN = "Projects/Mem/Plan.md"
T0 = 1_800_000_000.0

PLAN_TEXT = """---
type: plan
project: Mem
repo: {repo}
---
# Memory plan
Handoff notes and repo cards.

## Upstream
code:: src/up.py
size:: S
status:: done
accept:: done

## Downstream
code:: src/down.py
needs:: upstream
size:: S
"""


@pytest.fixture()
def env(tmp_path, monkeypatch):
    vault = tmp_path / "vault"
    (vault / "Projects/Mem").mkdir(parents=True)
    (vault / ".plangraph-scratch").touch()
    repo = tmp_path / "repo"
    (repo / "src").mkdir(parents=True)
    (repo / "src" / "up.py").write_text("UP = 1\n")
    (repo / "src" / "down.py").write_text("DOWN = 1\n")
    (vault / "Projects/Mem/Plan.md").write_text(PLAN_TEXT.format(repo=repo))
    jd = tmp_path / "journal"
    jd.mkdir()
    monkeypatch.setenv("PLANGRAPH_JOURNAL_DIR", str(jd))
    from plangraph import service
    monkeypatch.setattr(service, "VAULT", vault)
    from plangraph import model
    card = jd / "repo-cards" / f"{model.slugify(PLAN)}.md"
    return {"vault": vault, "repo": repo, "journal_dir": jd, "card": card}


def _land(env, report, nid="upstream", card="t_build_1", commit="abc1234"):
    """Landing as the engine sees it: the `factory.landed` journal entry, then the engine hook
    writes the note from the worker's report."""
    from plangraph import journal, memory
    e = journal.envelope("factory.landed", PLAN, "factory", nid, ts=T0 + 600,
                         card=card, commit=commit, tier="T0")
    journal.append(e)
    return memory.on_landed(e, report)


# ------------------------------------------------------------------- handoff notes ---
def test_landing_writes_handoff_note_from_the_report(env):
    from plangraph import memory
    report = "Moved the parser into its own module; the smoke test is the gate."
    note = _land(env, report)
    assert note is not None
    p = memory.note_path(PLAN, "upstream")
    assert p.is_file()
    saved = json.loads(p.read_text())
    assert saved["node"] == "upstream" and saved["plan"] == PLAN
    assert saved["title"] == "Upstream"
    assert saved["files"] == ["src/up.py"]
    assert len(saved["digest"]["src/up.py"]) == 64      # a real hash of the file as written
    assert saved["report"] == report
    assert saved["source"] == {"kind": "factory.landed", "card": "t_build_1",
                               "commit": "abc1234", "tier": "T0"}
    assert saved["actor"] == "factory"                  # the landing's journal actor
    assert saved["ts"] == T0 + 600
    assert memory.read_note(PLAN, "upstream") == saved


def test_on_landed_skips_non_landings_and_empty_reports(env):
    from plangraph import journal, memory
    assert memory.on_landed(journal.envelope("factory.rework", PLAN, "factory", "upstream", ts=T0),
                            "a report") is None
    e = journal.envelope("factory.landed", PLAN, "factory", "upstream", ts=T0, card="t_b")
    assert memory.on_landed(e, "   \n") is None
    assert memory.read_note(PLAN, "upstream") is None


def test_downstream_brief_carries_fresh_upstream_note(env):
    from plangraph import memory
    _land(env, "Wrote the note writer; tests green.")
    notes = memory.upstream_notes(PLAN, "downstream")
    assert [n["node"] for n in notes] == ["upstream"]
    section = memory.brief_section(PLAN, "downstream")
    assert section is not None
    assert section.startswith("## Upstream notes")
    assert "- Upstream [upstream]: card t_build_1, commit abc1234" in section
    assert "Wrote the note writer; tests green." in section
    # the upstream node itself has no upstream: no notes for it
    assert memory.brief_section(PLAN, "upstream") is None


def test_note_dropped_when_its_file_changes(env):
    from plangraph import memory
    _land(env, "First landing.")
    assert memory.fresh_note(PLAN, "upstream") is not None
    (env["repo"] / "src" / "up.py").write_text("UP = 2\n")
    assert memory.fresh_note(PLAN, "upstream") is None      # superseded
    assert not memory.note_path(PLAN, "upstream").exists()  # dropped, not kept stale
    assert memory.upstream_notes(PLAN, "downstream") == []
    assert memory.brief_section(PLAN, "downstream") is None
    # a note does not come back on its own; the next landing rewrites it
    (env["repo"] / "src" / "up.py").write_text("UP = 1\n")
    assert memory.read_note(PLAN, "upstream") is None
    _land(env, "Re-landed after the drift.", card="t_build_2", commit="def5678")
    saved = memory.read_note(PLAN, "upstream")
    assert saved is not None
    assert saved["source"]["card"] == "t_build_2"


def test_relanding_replaces_the_note(env):
    from plangraph import memory
    _land(env, "Round one.", card="t_1", commit="aaa")
    _land(env, "Round two, fixed the flake.", card="t_2", commit="bbb")
    saved = memory.read_note(PLAN, "upstream")
    assert saved is not None
    assert saved["report"] == "Round two, fixed the flake."
    assert saved["source"]["commit"] == "bbb"
    assert len([f for f in memory.notes_dir(PLAN).iterdir() if f.suffix == ".json"]) == 1


def test_absent_anchor_is_fresh_until_the_file_appears(env):
    from plangraph import memory
    note = memory.record_handoff(PLAN, "upstream", "made it", files=["src/future.py"], ts=T0 + 1)
    assert note["digest"]["src/future.py"] is None
    assert memory.fresh_note(PLAN, "upstream") is not None
    (env["repo"] / "src" / "future.py").write_text("FUTURE = 1\n")
    assert memory.stale_files(note, str(env["repo"])) == ["src/future.py"]
    assert memory.fresh_note(PLAN, "upstream") is None


# ------------------------------------------------------------------- repo cards ---
def test_proposed_lesson_approved_lands_in_the_repo_card(env):
    from plangraph import journal, memory
    lesson = "Always run the parser tests before touching the grammar"
    journal.append(journal.envelope("lesson.proposed", PLAN, "reviewer", "upstream", ts=T0 + 700,
                                    lesson=lesson, card="t_rev_1"))
    pending = memory.proposed_lessons(PLAN)
    assert len(pending) == 1
    x = pending[0]
    assert x["ref"].startswith("lc-")
    assert x["node"] == "upstream" and x["card"] == "t_rev_1"
    out = memory.approve_lesson(PLAN, x["ref"], actor="owner")
    card = env["card"]
    assert out["written"] is True and out["path"] == str(card)
    text = card.read_text()
    assert "## Known pitfalls" in text
    assert lesson in text
    assert "card t_rev_1" in text
    assert memory.proposed_lessons(PLAN) == []          # decided: no longer pending
    with pytest.raises(ValueError):
        memory.approve_lesson(PLAN, x["ref"])            # approving twice is not a pending lesson


def test_lesson_already_in_the_card_writes_nothing_new(env):
    from plangraph import journal, memory
    lesson = "Scratch vaults need a journal dir too"
    journal.append(journal.envelope("lesson.proposed", PLAN, "reviewer", "upstream", ts=T0,
                                    lesson=lesson, card="t_r"))
    env["card"].parent.mkdir(parents=True, exist_ok=True)
    (env["card"]).write_text("# Repo card\n\n## Known pitfalls\n\n"
                                         f"- {lesson} (owner's own note)\n")
    out = memory.approve_lesson(PLAN, memory.proposed_lessons(PLAN)[0]["ref"])
    assert out["written"] is False
    assert (env["card"]).read_text().count(lesson) == 1   # still exactly once
    assert memory.proposed_lessons(PLAN) == []


def test_declined_lesson_writes_nothing(env):
    from plangraph import journal, memory
    journal.append(journal.envelope("lesson.proposed", PLAN, "reviewer", "upstream", ts=T0,
                                    lesson="Skip the slow tests", card="t_r"))
    x = memory.proposed_lessons(PLAN)[0]
    assert memory.decline_lesson(PLAN, x["ref"])["declined"] is True
    assert memory.proposed_lessons(PLAN) == []
    assert not (env["card"]).exists()


def test_two_lessons_each_landed_once(env):
    from plangraph import journal, memory
    for i, lesson in enumerate(["lesson one", "lesson two"]):
        journal.append(journal.envelope("lesson.proposed", PLAN, "reviewer", "upstream",
                                        ts=T0 + i, lesson=lesson, card=f"t_{i}"))
    refs = [x["ref"] for x in memory.proposed_lessons(PLAN)]
    assert len(refs) == 2
    assert memory.approve_lesson(PLAN, refs[0])["written"] is True
    assert memory.approve_lesson(PLAN, refs[1])["written"] is True
    text = (env["card"]).read_text()
    assert text.count("lesson one") == 1 and text.count("lesson two") == 1
    assert text.index("lesson one") < text.index("lesson two")      # journal order kept
    assert text.count("## Known pitfalls") == 1


# ------------------------------------------------------------------- retro ---
def test_retro_proposes_and_reports_lessons(env):
    from plangraph import journal, memory, retro
    text = retro.report(PLAN)
    assert "Repo-card lessons" in text
    assert "nothing proposed yet" in text
    assert f"repo card: {env['card']}" in text
    lesson = "Retro proposes repo-card lessons"
    journal.append(journal.envelope("lesson.proposed", PLAN, "reviewer", "upstream", ts=T0,
                                    lesson=lesson, card="t_r"))
    d = retro.lessons(PLAN)
    assert [x["lesson"] for x in d["proposed"]] == [lesson]
    assert d["card"] == str(env["card"])
    assert f"- PROPOSED: {lesson} (task upstream, t_r)" in retro.report(PLAN)
    memory.approve_lesson(PLAN, d["proposed"][0]["ref"], actor="owner")
    text = retro.report(PLAN)
    assert "PROPOSED" not in text
    assert f"- approved: {lesson} (by owner)" in text
    assert f"repo card: {env['card']}" in text


# ------------------------------------------------------------------- engine wiring ---
def test_landing_writes_a_note_and_the_downstream_brief_carries_it(env, monkeypatch):
    """The engine's landing path (not the hook called by hand): a factory.landed journal entry
    makes memory write the note from the card's report, and the next task's brief has it."""
    from plangraph import factory, journal, memory, service
    report = "Split the parser out of up.py; run tests/test_parser.py first."
    monkeypatch.setattr(factory, "card_text", lambda card: report if card == "t_build_1" else "")
    ev = journal.emit("factory.landed", PLAN, "factory", "upstream", card="t_build_1", commit="abc1234", tier="T0")
    assert ev is not None
    note = memory.note_landing(ev, "t_build_1")
    assert note is not None and memory.note_path(PLAN, "upstream").is_file()
    text = service.brief(PLAN, "downstream")
    assert "## Upstream notes" in text
    assert report in text
    assert "card t_build_1" in text and "commit abc1234" in text
    # a note whose files changed is dropped: the brief no longer carries it
    (env["repo"] / "src" / "up.py").write_text("UP = 2\n")
    assert "## Upstream notes" not in service.brief(PLAN, "downstream")


def test_a_failing_note_never_blocks_a_landing(env, monkeypatch):
    from plangraph import factory, memory
    def boom(card):
        raise RuntimeError("kanban down")
    monkeypatch.setattr(factory, "card_text", boom)
    ev = {"kind": "factory.landed", "plan": PLAN, "node": "upstream", "card": "t_x", "ts": T0}
    assert memory.note_landing(ev, "t_x") is None          # swallowed, not raised
    assert memory.note_landing(None, "t_x") is None
    assert not memory.note_path(PLAN, "upstream").exists()


def test_the_lane_landing_calls_the_note_hook(env, monkeypatch):
    """factory._lane_land and _land hand their factory.landed entry to memory after journaling."""
    import inspect
    from plangraph import factory
    for fn in (factory._lane_land, factory._land):
        src = inspect.getsource(fn)
        assert src.index('"factory.landed"') < src.index("note_landing"), fn.__name__


def test_the_repo_card_is_not_written_into_the_repo(env):
    from plangraph import journal, memory
    journal.append(journal.envelope("lesson.proposed", PLAN, "reviewer", "upstream", ts=T0,
                                    lesson="Keep REPO out of the git tree", card="t_r"))
    out = memory.approve_lesson(PLAN, memory.proposed_lessons(PLAN)[0]["ref"])
    assert Path(out["path"]).is_relative_to(env["journal_dir"] / "repo-cards")
    assert not (env["repo"] / "REPO.md").exists()
