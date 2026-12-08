"""Intake asks a profile that exists: Settings > Plan writer, else the first of planner, reviewer."""
import json

import pytest
from fastapi.testclient import TestClient

from plangraph import api, intake, journal, registry, service, settings, suggest


@pytest.fixture()
def home(tmp_path, monkeypatch):
    h = tmp_path / "hermes"
    h.mkdir()
    monkeypatch.setattr(registry, "HERMES", h)
    monkeypatch.setattr(service, "VAULT", tmp_path / "vault")
    (tmp_path / "vault").mkdir()
    monkeypatch.setenv("PLANGRAPH_JOURNAL_DIR", str(tmp_path / "journal"))
    monkeypatch.setenv("PLANGRAPH_CONFIG", str(tmp_path / "config.yaml"))
    journal.last_error = None
    return h


def add(home, name):
    (home / "profiles" / name).mkdir(parents=True)
    (home / "profiles" / name / "config.yaml").write_text("model:\n  default: m\n")


def test_local_only_install_uses_the_planner_profile(home):
    add(home, "builder"); add(home, "planner")
    assert intake.available_profiles() == ["planner"]
    assert intake.default_profile() == "planner"


def test_planner_comes_first_when_both_exist(home):
    add(home, "planner"); add(home, "reviewer")
    assert intake.available_profiles() == ["planner", "reviewer"]
    assert intake.default_profile() == "planner"


def test_settings_plan_writer_wins_when_it_exists(home):
    add(home, "planner"); add(home, "reviewer")
    settings.save({"roles.spec_writer": "planner"})
    assert intake.default_profile() == "planner"


def test_a_plan_writer_that_does_not_exist_is_skipped(home):
    add(home, "reviewer")
    settings.save({"roles.spec_writer": "ghost"})
    assert intake.default_profile() == "reviewer"


def test_draft_and_questions_and_critic_ask_the_resolved_profile(home):
    add(home, "planner")
    seen = []

    def run(profile, qfile, timeout):
        seen.append(profile)
        return json.dumps([{"op": "add", "parent": "root", "title": "A thing", "fields": {"id": "a-thing", "kind": "task", "size": "S",
                                                                                              "code": ["a.py"], "accept": ["run: true"]}}])

    intake.questions("a goal", runner=run)
    d = intake.draft_plan("P/X.md", "a goal", run)
    assert d["profile"] == "planner"
    assert seen and set(seen) == {"planner"}


def test_no_profile_at_all_is_a_plain_error_naming_the_fix(home, monkeypatch):
    with pytest.raises(suggest.PlannerError, match="plangraph hermes setup"):
        suggest._run_hermes("reviewer", __import__("pathlib").Path("/nonexistent"), 5)


def test_api_profiles_lists_only_what_exists(home):
    add(home, "planner")
    c = TestClient(api.app, client=("127.0.0.1", 50000))
    assert c.get("/api/new/profiles").json() == {"profiles": ["planner"], "default": "planner"}
    r = c.post("/api/new", json={"path": "P/X.md", "goal": "g", "planner": "reviewer"})
    assert r.status_code == 400 and "planner" in r.text
