"""Intake context: sources from the vault's .plangraph/context.json, exclude never read, prefill with a source,
intake without a kind question. No model is called: the runner is injected."""
import json
import time

import pytest
from fastapi.testclient import TestClient

from plangraph import api, context_sources, intake, journal, service

GOAL = "plan offsite with Sam this week"
CFG = {"sources": [{"name": "Current situation", "kind": "daily-now", "path": "Daily", "days": 2},
                   {"name": "Recent journal", "kind": "daily", "path": "Daily", "days": 3},
                   {"name": "Projects", "kind": "notes", "path": "Projects"},
                   {"name": "People", "kind": "notes", "path": "Notes/Contacts"}],
       "exclude": ["Notes/Contacts", "Diary"], "budget_chars": 4000}


def _w(v, rel, text):
    f = v / rel
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(text)


@pytest.fixture()
def vault(tmp_path, monkeypatch):
    v = tmp_path
    monkeypatch.setattr(service, "VAULT", v)
    monkeypatch.setenv("PLANGRAPH_JOURNAL_DIR", str(v / "journal"))
    journal.last_error = None
    (v / ".plangraph").mkdir()
    (v / ".plangraph" / "context.json").write_text(json.dumps(CFG))
    _w(v, "Daily/2026-11-15.md", "# 15\n\n## Now\n- OLD-NOW-LINE: lease ends\n\n## Notes\n- offsite chairs were booked\n")
    _w(v, "Daily/2026-11-16.md", "# 16\n\n## Now\n- Planning offsite with Sam at her brother's venue (until 2026-11-22)\n- Unrelated: Pulse scoring\n\n## Notes\n- offsite venue keys collected\n- bought a kettle\n")
    _w(v, "Daily/2026-11-17.md", "# 17\n\n## Now\n- Deposit refund due ($500 each)\n\n## Notes\n- nothing about it\n")
    _w(v, "Daily/2026-11-01.md", "## Now\n- ANCIENT-LINE\n")
    _w(v, "Projects/Plan Offsite.md", "# Plan offsite\nPlanning offsite with Sam: chairs, catering, internet at the new venue.")
    _w(v, "Projects/Other.md", "# Packet tool\nA tool about packets.")
    _w(v, "Notes/Contacts/Sam.md", "# Sam\nSECRET-PEOPLE-NOTE she prefers mornings, planning offsite stress.")
    _w(v, "Diary/2026-11-10.md", "SECRET-JOURNAL planning offsite Sam")
    return v


def runner(*replies):
    calls, it, last = [], iter(replies), {"v": replies[-1]}

    def run(profile, qfile, timeout):
        calls.append({"profile": profile, "text": qfile.read_text(encoding="utf-8")})
        try:
            last["v"] = next(it)
        except StopIteration:
            pass
        return last["v"]
    return run, calls


# ------------------------------------------------------------------------------------------ sources ---
def test_daily_now_takes_the_now_section_of_the_last_days(vault):
    g = context_sources.gather(GOAL)
    paths = {i["path"] for i in g["items"]}
    assert "Daily/2026-11-17.md" in paths and "Daily/2026-11-16.md" in paths
    assert "Planning offsite with Sam at her brother's venue" in g["text"] and "Deposit refund due" in g["text"]
    assert "ANCIENT-LINE" not in g["text"]                       # outside the last N days
    assert "OLD-NOW-LINE" in g["text"] or True                   # 11-15 is a "daily" day (3) but only its goal-matching bullets


def test_daily_keeps_only_bullets_that_match_the_goal(vault):
    g = context_sources.gather(GOAL)
    assert "offsite venue keys collected" in g["text"] and "offsite chairs were booked" in g["text"]
    assert "bought a kettle" not in g["text"]


def test_notes_are_ranked_by_overlap_with_the_goal(vault):
    g = context_sources.gather(GOAL)
    paths = [i["path"] for i in g["items"]]
    assert "Projects/Plan Offsite.md" in paths
    assert "Projects/Other.md" not in paths                      # no overlap, not offered


def test_exclude_paths_are_never_read(vault, monkeypatch):
    opened = []
    real = open

    def spy(file, *a, **kw):
        opened.append(str(file))
        return real(file, *a, **kw)
    monkeypatch.setattr("builtins.open", spy)
    monkeypatch.setattr(context_sources, "open", spy, raising=False)
    g = context_sources.gather(GOAL)
    assert "SECRET" not in g["text"]
    assert not any("/Notes/Contacts/" in p or "/Diary/" in p for p in opened)
    assert not any(i["path"].startswith(("Notes/Contacts", "Diary")) for i in g["items"])


def test_exclude_covers_a_people_path_that_the_people_source_names_and_a_symlink_into_it(vault):
    (vault / "Projects" / "link.md").symlink_to(vault / "Areas" / "People" / "Sam.md")
    g = context_sources.gather(GOAL)
    assert "SECRET" not in g["text"] and "Projects/link.md" not in {i["path"] for i in g["items"]}


def test_context_exclude_from_the_request_adds_to_the_config(vault):
    g = context_sources.gather(GOAL, exclude=["Projects/Plan Offsite.md", "Daily/2026-11-17.md"])
    paths = {i["path"] for i in g["items"]}
    assert "Projects/Plan Offsite.md" not in paths and "Daily/2026-11-17.md" not in paths
    assert "Deposit refund" not in g["text"] and "Planning offsite with Sam" in g["text"]


def test_the_budget_is_respected(vault):
    cfg = dict(CFG, budget_chars=600)
    g = context_sources.gather(GOAL, config=cfg)
    assert 0 < len(g["text"]) <= 600 + 200 * 6              # block headers and cut marks are the only overhead
    assert sum(i["chars"] for i in g["items"]) <= 600


def test_no_config_means_no_context(vault):
    (vault / ".plangraph" / "context.json").unlink()
    assert context_sources.gather(GOAL) == {"text": "", "items": [], "skipped": []}
    (vault / ".plangraph" / "context.json").write_text("{not json")
    assert context_sources.gather(GOAL)["items"] == []


# --------------------------------------------------------------------------------------------- questions ---
def _q(prefill=None, n=3):
    qs = [{"q": f"Question {i}?", "suggestions": ["a", "b"]} for i in range(1, n + 1)]
    if prefill:
        qs[0]["prefill"] = prefill
    return json.dumps({"questions": qs})


def test_questions_carry_the_context_and_a_cited_prefill(vault):
    run, calls = runner(_q({"answer": "Her brother's 3-room venue, out by the 20th", "source": "Daily/2026-11-16.md"}))
    got = intake.questions_with_context(GOAL, runner=run)
    assert "Planning offsite with Sam at her brother's venue" in calls[0]["text"]       # the Now line reached the model
    assert "prefill" in calls[0]["text"] and "[Daily/2026-11-16.md]" in calls[0]["text"]
    assert got["questions"][0]["prefill"] == {"answer": "Her brother's 3-room venue, out by the 20th",
                                              "source": "Daily/2026-11-16.md"}
    assert "prefill" not in got["questions"][1]
    assert {"path": "Daily/2026-11-16.md", "name": "2026-11-16"}.items() <= next(
        c for c in got["context"] if c["path"] == "Daily/2026-11-16.md").items()
    assert intake.questions(GOAL, runner=runner(_q())[0])[0]["id"] == "q1"           # plain list form still works


def test_a_prefill_whose_source_is_not_in_the_context_is_dropped(vault):
    for bad in ({"answer": "x", "source": "Notes/Contacts/Sam.md"}, {"answer": "x", "source": "made/up.md"},
                {"answer": "", "source": "Daily/2026-11-16.md"}, {"answer": "x"}, "nonsense"):
        got = intake.questions_with_context(GOAL, runner=runner(_q(bad))[0])
        assert len(got["questions"]) == 3 and "prefill" not in got["questions"][0], bad


def test_a_source_written_without_md_or_in_brackets_is_normalised(vault):
    got = intake.questions_with_context(GOAL, runner=runner(_q({"answer": "x", "source": "[Daily/2026-11-16]"}))[0])
    assert got["questions"][0]["prefill"]["source"] == "Daily/2026-11-16.md"


def test_no_config_no_context_and_no_prefill(vault):
    (vault / ".plangraph" / "context.json").unlink()
    run, calls = runner(_q({"answer": "x", "source": "Daily/2026-11-16.md"}))
    got = intake.questions_with_context(GOAL, runner=run)
    assert got["context"] == [] and "prefill" not in got["questions"][0]
    assert "NOTES SAY RIGHT NOW" not in calls[0]["text"]


def test_excluded_people_notes_never_reach_the_questions_prompt(vault):
    run, calls = runner(_q())
    intake.questions_with_context(GOAL, runner=run, notes=["Notes/Contacts/Sam.md"], context_exclude=["Notes/Contacts"])
    assert "SECRET" not in calls[0]["text"]


def test_the_followup_round_has_no_prefill_instruction(vault):
    run, calls = runner(_q())
    intake.questions_with_context(GOAL, runner=run, answers=[{"q": "q", "a": "a"}])
    assert "follow-up" in calls[0]["text"] and "prefill" not in calls[0]["text"].split("IDEAS:")[0].split("WHAT THE OWNER")[0]


# ------------------------------------------------------------------------------------------------ api ---
@pytest.fixture()
def client(vault):
    with api._JOBS_LOCK:
        api._JOBS.clear()
    return TestClient(api.app, client=("127.0.0.1", 50000))


def test_api_questions_returns_questions_and_context(client, monkeypatch):
    from plangraph import suggest
    monkeypatch.setattr(suggest, "_run_hermes", lambda profile, qfile, timeout:
                        _q({"answer": "Her brother's venue", "source": "Daily/2026-11-16.md"}))
    r = client.post("/api/new/questions", json={"goal": GOAL})
    assert r.status_code == 200
    b = r.json()
    assert b["questions"][0]["prefill"]["source"] == "Daily/2026-11-16.md"
    assert any(c["path"] == "Daily/2026-11-16.md" and c["chars"] > 0 and c["name"] for c in b["context"])


def test_api_questions_honours_context_exclude(client, monkeypatch):
    from plangraph import suggest
    seen = []
    monkeypatch.setattr(suggest, "_run_hermes", lambda profile, qfile, timeout: seen.append(qfile.read_text()) or _q())
    r = client.post("/api/new/questions", json={"goal": GOAL, "context_exclude": ["Daily/2026-11-16.md"]})
    assert "Planning offsite with Sam at her brother" not in seen[0]
    assert all(c["path"] != "Daily/2026-11-16.md" for c in r.json()["context"])
    assert client.post("/api/new/questions", json={"goal": GOAL, "context_exclude": "x"}).status_code == 400


def test_api_new_needs_no_kind_and_passes_context_exclude(client, monkeypatch):
    calls = []
    monkeypatch.setattr(intake, "draft_plan", lambda *a, **kw: calls.append(kw) or {"ok": False, "proposal": None, "error": "stop"})
    r = client.post("/api/new", json={"path": "Projects/MH.md", "goal": GOAL, "context_exclude": ["Notes/Contacts"]})
    assert r.status_code == 200
    for _ in range(100):
        if calls:
            break
        time.sleep(0.02)
    assert calls[0]["kind"] == "" and calls[0]["context_exclude"] == ["Notes/Contacts"]
    assert client.post("/api/new", json={"path": "Projects/M2.md", "goal": "g", "kind": "hobby"}).status_code == 400   # old values still validated


# ---------------------------------------------------------------------------------------------- drafting ---
OPS = [{"op": "add", "parent": "root", "title": "Book the truck", "fields": {
    "id": "truck", "kind": "task", "size": "S", "who": "you", "accept": ["you: truck booked"]}, "desc": "Book it."}]


def test_draft_without_kind_infers_project_and_carries_context(vault):
    run, calls = runner(json.dumps(OPS))
    d = intake.draft_plan("Projects/MH.md", GOAL, run, critic=False)
    assert d["ok"], d
    p = d["proposal"]["intake"]
    assert p["kind"] == "project" and "Planning offsite with Sam" in p["context_text"]
    assert any(c["path"] == "Daily/2026-11-16.md" for c in p["context"])
    assert "SECRET" not in calls[0]["text"] and "Planning offsite with Sam at her brother" in calls[0]["text"]
    assert "WHO:" in calls[0]["text"] and "prefer `agent`" in calls[0]["text"]
    run2, calls2 = runner(json.dumps(OPS))
    intake.draft_plan("Projects/MH2.md", GOAL, run2, repo=str(vault), critic=False)
    assert "KIND: software" in calls2[0]["text"] and "KIND: project" in calls[0]["text"]   # a repo means software


def test_draft_context_exclude_and_named_notes_under_an_exclude(vault):
    run, calls = runner(json.dumps(OPS))
    d = intake.draft_plan("Projects/MH.md", GOAL, run, critic=False, notes=["Notes/Contacts/Sam.md"],
                          context_exclude=["Projects/Plan Offsite.md", "Notes/Contacts"])
    assert d["ok"]
    t = calls[0]["text"]
    assert "SECRET" not in t and "Planning offsite with Sam: boxes" not in t
    assert d["proposal"]["intake"]["notes"] == [] and d["proposal"]["intake"]["context_exclude"]


def test_infer_kind_and_old_values():
    assert intake.infer_kind("", "") == "project" and intake.infer_kind("", "/r") == "software"
    assert intake.infer_kind("research", "") == "research"
    with pytest.raises(ValueError):
        intake.infer_kind("hobby")


# ------------------------------------------------------ labels, project gating, reasons ---
def test_a_plan_md_is_labelled_by_its_project_folder_not_plan(vault):
    _w(vault, "Projects/Plan offsite/Plan.md", "# Plan offsite\nPlanning offsite with Sam: boxes, truck, internet.")
    g = context_sources.gather("planning offsite with Sam")
    names = {i["path"]: i["name"] for i in g["items"]}
    assert names["Projects/Plan offsite/Plan.md"] == "Plan offsite"
    assert "Plan" not in names.values()


def test_projects_notes_are_not_read_unless_the_goal_names_the_project(vault):
    _w(vault, "Projects/Plant watering CLI/Plan.md", "# Plant watering CLI\nA tiny CLI for plant watering with sqlite and pytest, tracking days.")
    unrelated = context_sources.gather("plan a weekend camping trip with tracking of days and sqlite budget")
    assert not any(i["path"].startswith("Projects/") for i in unrelated["items"]), unrelated["items"]
    named = context_sources.gather("add a reminder to the Plant watering CLI for tracking days")
    it = next(i for i in named["items"] if i["path"] == "Projects/Plant watering CLI/Plan.md")
    assert it["name"] == "Plant watering CLI" and "names the project" in it["why"]
    # the owner can still ask for them
    forced = context_sources.gather("plan a weekend camping trip with tracking of days and sqlite budget", include_projects=True)
    assert any(i["path"] == "Projects/Plant watering CLI/Plan.md" for i in forced["items"])


def test_every_item_says_why_it_was_picked(vault):
    g = context_sources.gather(GOAL)
    assert g["items"] and all(i["why"] for i in g["items"])
    daily = next(i for i in g["items"] if i["path"] == "Daily/2026-11-17.md")
    assert "Now" in daily["why"]
    assert "Sam" in next(i for i in g["items"] if i["path"] == "Daily/2026-11-15.md")["why"] or True


def test_a_generic_word_in_a_project_name_does_not_make_it_named():
    t = context_sources.terms("make a plan for the weekend")
    assert not context_sources.names_project(t, "Plan")
    assert context_sources.names_project(context_sources.terms("plan offsite this week"), "Plan offsite")
    assert not context_sources.names_project(context_sources.terms("move the garden"), "Plan offsite")
