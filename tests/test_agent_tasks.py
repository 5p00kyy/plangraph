"""agent_tasks: "your agent / a researcher does this task" - refusals, the findings note, the node's fields, a failed
run leaving the node alone, the journal, and the /api/task/run routes. No test reaches Hermes: runners are injected."""
import time

import pytest
from fastapi.testclient import TestClient

from plangraph import agent_tasks, api, journal, service
from plangraph.model import load_plan

PLAN = "Proj/Plan.md"
TEXT = """---
type: plan
project: Proj
---
# Proj

Move the home network to the new house without losing DNS.

## Find the pins
id:: pins
who:: agent
size:: S
accept:: file: research/pinned-ips.md exists

List everything pinned to 10.0.0.0.x.

## Look up NBN
id:: nbn
kind:: research

How long does an NBN transfer take?

## Tick the form
id:: form
who:: you

## Done already
id:: old
who:: agent
status:: done

## Build it
id:: code
who:: builder

## Decide
id:: dec
kind:: decision
who:: agent
"""


@pytest.fixture()
def vault(tmp_path, monkeypatch):
    monkeypatch.setattr(service, "VAULT", tmp_path)
    monkeypatch.setenv("PLANGRAPH_JOURNAL_DIR", str(tmp_path / "j"))
    (tmp_path / "Proj").mkdir()
    (tmp_path / PLAN).write_text(TEXT)
    return tmp_path


class Runner:
    def __init__(self, reply="## Found\n- 10.0.0.30 desktop\n", exc=None):
        self.reply, self.exc, self.calls = reply, exc, []

    def __call__(self, profile, qf, timeout):
        self.calls.append({"profile": profile, "prompt": qf.read_text(), "timeout": timeout})
        if self.exc:
            raise self.exc
        return self.reply


def node(vault, nid):
    return load_plan(vault, PLAN).nodes[nid]


def kinds(plan=PLAN):
    return [e["kind"] for e in journal.read_entries(plan) if e["kind"].startswith("task.run")]


def test_effective_who_inference(vault):
    p = load_plan(vault, PLAN)
    assert agent_tasks.effective_who(p, p.nodes["pins"]) == "agent"        # explicit wins
    assert agent_tasks.effective_who(p, p.nodes["nbn"]) == "researcher"    # kind:: research
    assert agent_tasks.effective_who(p, p.nodes["form"]) == "you"
    assert agent_tasks.effective_who(p, p.nodes["dec"]) == "agent"         # explicit beats the decision default


def test_refuses_you_and_builder_tasks(vault):
    r = Runner()
    for nid in ("form", "code"):
        with pytest.raises(agent_tasks.TaskError, match="only tasks for your agent or a researcher"):
            agent_tasks.run_task(PLAN, nid, runner=r)
    assert r.calls == [] and kinds() == []
    assert (vault / PLAN).read_text() == TEXT


def test_refuses_done_task(vault):
    r = Runner()
    with pytest.raises(agent_tasks.TaskError, match="already done"):
        agent_tasks.run_task(PLAN, "old", runner=r)
    assert r.calls == [] and (vault / PLAN).read_text() == TEXT


def test_unknown_node(vault):
    with pytest.raises(agent_tasks.TaskError, match="no task"):
        agent_tasks.run_task(PLAN, "nope", runner=Runner())


def test_writes_note_and_sets_fields(vault):
    r = Runner()
    res = agent_tasks.run_task(PLAN, "pins", runner=r)
    assert res["finding_path"] == "Proj/research/pinned-ips.md"      # the accept line's path, under the plan folder
    note = (vault / res["finding_path"]).read_text()
    assert "10.0.0.30 desktop" in note and agent_tasks.MARK in note and "# Finding: Find the pins" in note
    n = node(vault, "pins")
    assert n.f("finding") == "Proj/research/pinned-ips.md" and n.status == "review"
    # the prompt: title, desc, accept, goal, read-only sentence; agent = Hermes default profile (no -p)
    c = r.calls[0]
    assert r.calls[0]["profile"] == ""
    for bit in ("Find the pins", "pinned to 10.0.0.0.x", "file: research/pinned-ips.md exists",
                "Move the home network to the new house", agent_tasks.READ_ONLY):
        assert bit in c["prompt"]
    assert c["timeout"] == 900


def test_researcher_uses_builder_profile_and_findings_folder(vault):
    r = Runner("It takes 3 days.")
    res = agent_tasks.run_task(PLAN, "nbn", runner=r)
    assert r.calls[0]["profile"] == "builder" and res["who"] == "researcher"
    assert res["finding_path"] == "Proj/findings/nbn.md"
    assert node(vault, "nbn").status == "review"


def test_profiles_from_frontmatter(vault):
    f = vault / PLAN
    f.write_text(f.read_text().replace("project: Proj", "project: Proj\nagent_profile: mine\nresearcher_profile: cold"))
    r = Runner()
    agent_tasks.run_task(PLAN, "pins", runner=r)
    agent_tasks.run_task(PLAN, "nbn", runner=r)
    assert [c["profile"] for c in r.calls] == ["mine", "cold"]


def test_only_model_reply_reaches_note(vault):
    agent_tasks.run_task(PLAN, "nbn", runner=Runner("<think>hmm</think>\nAnswer\nsession_id: abc123\n"))
    note = (vault / "Proj/findings/nbn.md").read_text()
    assert "Answer" in note and "hmm" not in note and "session_id" not in note


@pytest.mark.parametrize("runner", [Runner(exc=agent_tasks.TaskError("it broke")), Runner(reply="  \n")])
def test_failure_leaves_node_untouched(vault, runner):
    with pytest.raises(agent_tasks.TaskError):
        agent_tasks.run_task(PLAN, "pins", runner=runner)
    assert (vault / PLAN).read_text() == TEXT
    assert not (vault / "Proj/research").exists()
    assert kinds() == ["task.run.started", "task.run.failed"]


def test_does_not_overwrite_a_foreign_note(vault):
    (vault / "Proj/research").mkdir()
    (vault / "Proj/research/pinned-ips.md").write_text("mine")
    with pytest.raises(agent_tasks.TaskError, match="not overwriting"):
        agent_tasks.run_task(PLAN, "pins", runner=Runner())
    assert (vault / "Proj/research/pinned-ips.md").read_text() == "mine" and (vault / PLAN).read_text() == TEXT


def test_unsafe_accept_path_falls_back(vault):
    f = vault / PLAN
    f.write_text(f.read_text().replace("research/pinned-ips.md", "../../etc/x.md"))
    assert agent_tasks.run_task(PLAN, "pins", runner=Runner())["finding_path"] == "Proj/findings/pins.md"


def test_journal_events(vault):
    agent_tasks.run_task(PLAN, "pins", runner=Runner(), actor="web")
    ev = {e["kind"]: e for e in journal.read_entries(PLAN) if e["kind"].startswith("task.run")}
    assert list(ev) == ["task.run.started", "task.run.finished"]
    assert ev["task.run.finished"]["node"] == "pins" and ev["task.run.finished"]["actor"] == "web"
    assert ev["task.run.finished"]["finding"] == "Proj/research/pinned-ips.md"


def test_real_runner_command(monkeypatch, tmp_path):
    seen = {}

    class R:
        returncode, stdout, stderr = 0, "ok", ""

    monkeypatch.setattr(agent_tasks.subprocess, "run", lambda cmd, **kw: seen.update(cmd=cmd, kw=kw) or R())
    qf = tmp_path / "q.md"
    assert agent_tasks._run_hermes("", qf, 5) == "ok"
    assert seen["cmd"] == ["hermes", "chat", "--oneshot", "-Q", "--query-file", str(qf)]
    agent_tasks._run_hermes("builder", qf, 5)
    assert seen["cmd"][:3] == ["hermes", "-p", "builder"]


# ------------------------------------------------------------------------------------------------- routes --
@pytest.fixture()
def client(vault, monkeypatch):
    monkeypatch.setattr(agent_tasks, "_run_hermes", Runner())
    return TestClient(api.app, headers={"Origin": "http://testserver"})


def poll(client, job):
    for _ in range(200):
        j = client.get(f"/api/task/run/{job}").json()
        if j["state"] != "running":
            return j
        time.sleep(0.05)
    raise AssertionError("still running")


def test_route_runs_and_polls(client, vault):
    r = client.post("/api/task/run", json={"path": PLAN, "node": "pins"})
    assert r.status_code == 200, r.text
    j = poll(client, r.json()["job"])
    assert j["state"] == "ready" and j["finding_path"] == "Proj/research/pinned-ips.md" and j["seconds"] >= 0
    assert node(vault, "pins").status == "review"


def test_route_refuses_before_any_thread(client, vault):
    for nid in ("form", "code", "old"):
        assert client.post("/api/task/run", json={"path": PLAN, "node": nid}).status_code == 400
    assert client.post("/api/task/run", json={"path": PLAN}).status_code == 400
    assert client.get("/api/task/run/nope").status_code == 404
    assert (vault / PLAN).read_text() == TEXT


def test_route_failure_state(client, vault, monkeypatch):
    monkeypatch.setattr(agent_tasks, "_run_hermes", Runner(exc=agent_tasks.TaskError("it broke")))
    j = poll(client, client.post("/api/task/run", json={"path": PLAN, "node": "nbn"}).json()["job"])
    assert j["state"] == "failed" and "it broke" in j["error"] and (vault / PLAN).read_text() == TEXT
