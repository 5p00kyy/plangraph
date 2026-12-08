"""The API's intake job: POST /api/new runs intake.draft_plan then intake.review_draft in a
background thread; GET /api/new/{job} polls the state until the draft is ready (or failed).
The intake functions are monkeypatched - no model is ever called."""
import threading
import time

import pytest
from fastapi.testclient import TestClient

from plangraph import api, intake, service

PLAN = "P/Goal.md"
PROPOSAL = {"id": "p1", "ops": [{"op": "add"}], "problems": []}
_STATES = {"drafting", "checking", "critiquing", "ready", "failed"}


class FakeIntake:
    """Stands in for intake.draft_plan and intake.review_draft; each stage blocks on an event so a
    test can observe the job's state between the two calls."""

    def __init__(self, monkeypatch):
        self.draft_calls: list[dict] = []
        self.review_calls: list[dict] = []
        self.draft_release = threading.Event()
        self.review_release = threading.Event()
        self.draft_result = {"ok": True, "proposal": dict(PROPOSAL), "error": ""}
        self.draft_exc: Exception | None = None
        self.review_result = {"ok": True, "proposal": dict(PROPOSAL), "error": ""}
        self.review_exc: Exception | None = None
        monkeypatch.setattr(intake, "draft_plan", self.draft)
        monkeypatch.setattr(intake, "review_draft", self.review)

    def release(self) -> None:
        self.draft_release.set()
        self.review_release.set()

    def draft(self, path, goal, runner=None, **kw):
        self.draft_calls.append({"path": path, "goal": goal, "runner": runner, **kw})
        if self.draft_exc:
            raise self.draft_exc
        self.draft_release.wait(timeout=10)
        return self.draft_result

    def review(self, path, pid, runner=None, **kw):
        self.review_calls.append({"path": path, "pid": pid, "runner": runner, **kw})
        if self.review_exc:
            raise self.review_exc
        self.review_release.wait(timeout=10)
        return self.review_result


@pytest.fixture()
def vault(tmp_path, monkeypatch):
    v = tmp_path / "vault"
    v.mkdir()
    monkeypatch.setattr(service, "VAULT", v)
    monkeypatch.setenv("PLANGRAPH_JOURNAL_DIR", str(tmp_path / "journal"))
    return v


@pytest.fixture()
def client():
    return TestClient(api.app, client=("127.0.0.1", 50000))


@pytest.fixture(autouse=True)
def fresh_jobs():
    with api._JOBS_LOCK:
        api._JOBS.clear()
    yield


def poll(client, jid, timeout=10):
    """Poll the job until it reaches a terminal state and return its final snapshot."""
    deadline = time.time() + timeout
    while True:
        r = client.get(f"/api/new/{jid}")
        assert r.status_code == 200
        s = r.json()
        assert s["state"] in _STATES
        if s["state"] in ("ready", "failed"):
            return s
        if time.time() >= deadline:
            raise AssertionError(f"job {jid} never finished: {s}")
        time.sleep(0.02)


def wait_for_state(client, jid, state, timeout=5):
    s = {}
    deadline = time.time() + timeout
    while time.time() < deadline:
        s = client.get(f"/api/new/{jid}").json()
        if s["state"] == state:
            return s
        time.sleep(0.02)
    raise AssertionError(f"job {jid} never reached {state!r}: {s}")


def test_new_drafts_in_the_background_until_ready(vault, client, monkeypatch):
    fake = FakeIntake(monkeypatch)
    r = client.post("/api/new", json={"path": PLAN, "goal": "make it so",
                                      "repo": "/tmp/repo", "repo_host": "host", "project": "proj"})
    assert r.status_code == 200
    body = r.json()
    assert set(body) == {"plan", "job"} and body["plan"] == PLAN
    # while the draft is still running the job is drafting, with no proposal yet
    s = client.get(f"/api/new/{body['job']}").json()
    assert s["state"] == "drafting" and s["proposal"] is None and s["error"] is None
    assert s["seconds"] >= 0
    fake.draft_release.set()
    s = wait_for_state(client, body["job"], "checking")     # the gate is running
    assert s["proposal"] is None and s["error"] is None
    fake.review_release.set()
    s = poll(client, body["job"])
    assert s["state"] == "ready"
    assert s["proposal"] == PROPOSAL
    assert s["error"] is None
    assert s["seconds"] >= 0
    # the pipeline ran draft then review on the validated path, with the request's fields
    assert [c["path"] for c in fake.draft_calls] == [PLAN]
    assert fake.draft_calls[0]["goal"] == "make it so"
    assert fake.draft_calls[0]["repo"] == "/tmp/repo"
    assert fake.draft_calls[0]["repo_host"] == "host"
    assert fake.draft_calls[0]["project"] == "proj"
    assert fake.review_calls == [{"path": PLAN, "pid": "p1", "runner": None}]


def test_the_draft_skips_its_internal_critic_so_the_job_critic_runs_once(vault, client, monkeypatch):
    # draft_plan's own gate would run the critic, and the job's review_draft would run it a
    # second time - two identical critic proposals in the owner's inbox. The draft must ask for
    # critic=False so the job's gate pass is the only critic run.
    fake = FakeIntake(monkeypatch)
    r = client.post("/api/new", json={"path": PLAN, "goal": "g"})
    fake.release()
    s = poll(client, r.json()["job"])
    assert s["state"] == "ready"
    assert fake.draft_calls == [{"path": PLAN, "goal": "g", "runner": None, "repo": "",
                                 "repo_host": "", "project": "", "critic": False,
                                 "kind": "", "notes": [], "answers": [], "profile": "", "title": "",
                                 "context_exclude": [], "include_projects": False, "new_repo": False}]
    assert fake.review_calls == [{"path": PLAN, "pid": "p1", "runner": None}]


def test_second_post_for_the_same_path_returns_the_running_job(vault, client, monkeypatch):
    fake = FakeIntake(monkeypatch)
    r1 = client.post("/api/new", json={"path": PLAN, "goal": "first"})
    assert r1.status_code == 200
    j1 = r1.json()["job"]
    r2 = client.post("/api/new", json={"path": PLAN, "goal": "second"})
    assert r2.status_code == 200
    assert r2.json() == {"plan": PLAN, "job": j1}
    fake.release()
    s = poll(client, j1)
    assert s["state"] == "ready"
    assert len(fake.draft_calls) == 1 and fake.draft_calls[0]["goal"] == "first"   # no second draft
    assert len(fake.review_calls) == 1


def test_a_job_finished_earlier_allows_a_new_job_for_the_same_path(vault, client, monkeypatch):
    fake = FakeIntake(monkeypatch)
    r1 = client.post("/api/new", json={"path": PLAN, "goal": "first"})
    fake.release()
    poll(client, r1.json()["job"])
    r2 = client.post("/api/new", json={"path": PLAN, "goal": "again"})
    assert r2.status_code == 200
    assert r2.json()["job"] != r1.json()["job"]
    fake.release()
    assert poll(client, r2.json()["job"])["state"] in _STATES


def test_a_path_outside_the_vault_is_refused_before_any_thread_starts(vault, client, monkeypatch):
    fake = FakeIntake(monkeypatch)
    for bad in ("../outside.md", "/etc/passwd", "P/notamarkdown.txt"):
        r = client.post("/api/new", json={"path": bad, "goal": "g"})
        assert r.status_code == 400, bad
        assert "vault" in r.json()["detail"], bad
    assert fake.draft_calls == [] and fake.review_calls == []
    with api._JOBS_LOCK:
        assert api._JOBS == {}     # no job was recorded, so no thread could have started


def test_missing_goal_is_refused_before_any_thread_starts(vault, client, monkeypatch):
    fake = FakeIntake(monkeypatch)
    assert client.post("/api/new", json={"path": PLAN}).status_code == 400
    assert client.post("/api/new", json={"goal": "g"}).status_code == 400
    assert client.post("/api/new", json={}).status_code == 400
    assert fake.draft_calls == []


def test_a_draft_with_no_proposal_fails_the_job(vault, client, monkeypatch):
    fake = FakeIntake(monkeypatch)
    fake.draft_result = {"ok": False, "proposal": None,
                         "error": "the spec writer did not give ops that apply: x"}
    r = client.post("/api/new", json={"path": PLAN, "goal": "g"})
    fake.release()
    s = poll(client, r.json()["job"])
    assert s["state"] == "failed"
    assert s["error"].startswith("the spec writer did not give ops")
    assert fake.review_calls == []     # the gate never runs when there is no proposal


def test_a_refused_draft_hands_the_ui_the_whole_reason(vault, client, monkeypatch):
    why = ("the spec writer did not give ops that apply: 'shell' and the open task 'info' both edit index.html, "
           "styles.css and neither needs the other; New check [warn] too-big on order-form: This task touches 4 files")
    fake = FakeIntake(monkeypatch)
    fake.draft_result = {"ok": False, "proposal": None, "error": why}
    r = client.post("/api/new", json={"path": PLAN, "goal": "g"})
    fake.release()
    s = poll(client, r.json()["job"])
    assert s["state"] == "failed" and s["error"] == why


def test_a_gate_error_fails_the_job_but_keeps_the_proposal(vault, client, monkeypatch):
    fake = FakeIntake(monkeypatch)
    fake.review_result = {"ok": False, "proposal": dict(PROPOSAL),
                          "error": "the draft's ops no longer apply to the plan"}
    r = client.post("/api/new", json={"path": PLAN, "goal": "g"})
    fake.release()
    s = poll(client, r.json()["job"])
    assert s["state"] == "failed"
    assert s["error"].startswith("the draft's ops no longer apply")
    assert s["proposal"] == PROPOSAL


def test_an_exception_in_the_pipeline_fails_the_job(vault, client, monkeypatch):
    fake = FakeIntake(monkeypatch)
    fake.draft_exc = FileExistsError("the plan already exists: P/Goal.md")
    r = client.post("/api/new", json={"path": PLAN, "goal": "g"})
    s = poll(client, r.json()["job"])
    assert s["state"] == "failed"
    assert s["error"] == "FileExistsError: the plan already exists: P/Goal.md"
    assert fake.review_calls == []


def test_unknown_job_is_a_404(client):
    assert client.get("/api/new/nope").status_code == 404


def test_new_with_new_repo_passes_it_on_and_a_clash_is_a_400(vault, client, monkeypatch, tmp_path):
    root = tmp_path / "projects"
    (root / "taken").mkdir(parents=True)
    monkeypatch.setenv("PLANGRAPH_REPOS_ROOT", str(root))
    fake = FakeIntake(monkeypatch)
    r = client.post("/api/new", json={"path": PLAN, "goal": "g", "repo": "taken", "new_repo": True})
    assert r.status_code == 400 and "already exists" in r.json()["detail"] and not fake.draft_calls
    assert client.post("/api/new", json={"path": PLAN, "goal": "g", "repo": "bad name", "new_repo": True}).status_code == 400
    r = client.post("/api/new", json={"path": PLAN, "goal": "g", "repo": "fresh", "new_repo": True, "include_projects": True})
    assert r.status_code == 200
    fake.release()
    poll(client, r.json()["job"])
    assert fake.draft_calls[0]["new_repo"] is True and fake.draft_calls[0]["include_projects"] is True


def test_repo_check_says_whether_a_typed_path_exists_or_can_be_created(client, monkeypatch, tmp_path):
    root = tmp_path / "projects"
    (root / "there").mkdir(parents=True)
    monkeypatch.setenv("PLANGRAPH_REPOS_ROOT", str(root))
    a = client.get("/api/new/repo-check", params={"name": str(root / "there")}).json()
    assert a["exists"] and not a["creatable"]
    b = client.get("/api/new/repo-check", params={"name": "fresh"}).json()
    assert b["creatable"] and not b["exists"] and b["path"].endswith("/projects/fresh")
    c = client.get("/api/new/repo-check", params={"name": "/etc/nope"}).json()
    assert not c["creatable"] and c["why"]


def test_new_title_changes_the_h1_only(vault, client):
    f = vault / PLAN
    f.parent.mkdir(parents=True)
    f.write_text("---\ntype: plan\n---\n# A tiny CLI that tracks my\n\nGoal text.\n")
    r = client.post("/api/new/title", json={"path": PLAN, "title": "Plant watering CLI"})
    assert r.status_code == 200 and r.json()["title"] == "Plant watering CLI"
    assert f.read_text() == "---\ntype: plan\n---\n# Plant watering CLI\n\nGoal text.\n"
    assert client.post("/api/new/title", json={"path": PLAN, "title": " "}).status_code in (400, 422)
    assert client.post("/api/new/title", json={"path": "P/Nope.md", "title": "x"}).status_code in (400, 404)
