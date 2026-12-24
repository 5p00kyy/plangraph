"""agent.py: config, a stream-json turn with a fake agent, resume, and the address gate."""
import json
import sys
import time

import pytest

from plangraph import agent

FAKE = r'''
import json, sys
prompt = sys.stdin.read()
resumed = "--resume" in sys.argv
print(json.dumps({"type": "tool_use", "name": "terminal", "input": {"command": "ls plans"}}), flush=True)
print(json.dumps({"type": "tool_result", "name": "terminal", "output": "ok", "is_error": False}), flush=True)
reply = ("again: " if resumed else "first: ") + prompt.strip().splitlines()[-1]
print(json.dumps({"type": "result", "text": reply, "session_id": "s-1"}), flush=True)
'''


@pytest.fixture()
def fake(tmp_path, monkeypatch):
    script = tmp_path / "fake_agent.py"
    script.write_text(FAKE)
    cfg = tmp_path / "agent.yaml"
    cfg.write_text(json.dumps({"name": "Helper", "command": [sys.executable, str(script)], "resume": ["--resume", "{session}"],
                               "format": "stream-json", "timeout": 30}))
    monkeypatch.setenv("PLANGRAPH_AGENT", str(cfg))
    monkeypatch.setenv("PLANGRAPH_JOURNAL_DIR", str(tmp_path / "j"))
    return tmp_path


def wait(plan):
    for _ in range(200):
        t = agent.thread(plan)
        if not t["running"] and t["messages"] and t["messages"][-1]["role"] == "agent":
            return t
        time.sleep(0.05)
    raise AssertionError("no reply")


def test_off_without_config(tmp_path, monkeypatch):
    monkeypatch.setenv("PLANGRAPH_AGENT", str(tmp_path / "missing.yaml"))
    assert agent.public() == {"enabled": False, "name": "Agent"}
    with pytest.raises(ValueError):
        agent.send("P/a.md", "hi")


def test_turn_records_steps_and_resumes(fake):
    agent.send("P/a.md", "plan a game", vault=fake)
    t = wait("P/a.md")
    you, me = t["messages"]
    assert you == {**you, "role": "you", "text": "plan a game"}
    assert me["text"] == "first: plan a game" and me["steps"][0]["tool"] == "terminal" and me["steps"][0]["ok"] is True
    assert t["agent"]["name"] == "Helper"
    agent.send("P/a.md", "and now?", vault=fake)
    assert wait("P/a.md")["messages"][-1]["text"] == "again: and now?"
    assert agent.thread("P/b.md")["messages"] == []  # threads are per plan


def test_first_message_carries_the_preamble(fake, monkeypatch):
    seen = {}
    real = agent._run
    monkeypatch.setattr(agent, "_run", lambda plan, c, prompt, sess: (seen.update(prompt=prompt), real(plan, c, prompt, sess)))
    agent.send("", "start a new plan for a recipe site", vault=fake)
    wait("")
    assert "outside any plan" not in seen["prompt"] and "plangraph-planner" in seen["prompt"]


def test_address_gate(fake):
    assert agent.allowed("127.0.0.1") and not agent.allowed("100.64.1.2")
    assert not agent.allowed("198.51.100.7") and not agent.allowed("8.8.8.8") and not agent.allowed(None)


# ------------------------------------------------------- plan-less thread --
PLANNER_FAKE = r'''
import json, os, sys
prompt = sys.stdin.read()
goal = prompt.strip().splitlines()[-1]
rel = os.environ["REPLY_PATH"]
vault = os.environ["FAKE_VAULT"]
if rel.endswith("/Plan.md") and "MAKE" in os.environ:
    os.makedirs(os.path.dirname(os.path.join(vault, rel)), exist_ok=True)
    open(os.path.join(vault, rel), "w").write(os.environ["MAKE"])
print(json.dumps({"type": "result", "text": "Done.\nPLAN: " + rel, "session_id": "s-2"}), flush=True)
'''
PLAN_MD = "---\ntype: plan\n---\n# Recipes\n\n## Shell\nid:: shell\naccept:: run: true\n"


def planner(tmp_path, monkeypatch, reply, make=None, **cfg):
    script = tmp_path / "planner_agent.py"
    script.write_text(PLANNER_FAKE)
    vault = tmp_path / "vault"
    vault.mkdir(exist_ok=True)
    (tmp_path / "secret.md").write_text(PLAN_MD)
    (vault / "Notes").mkdir(exist_ok=True)
    (vault / "Notes" / "Idea.md").write_text("# Not a plan\n")
    f = tmp_path / "agent.yaml"
    f.write_text(json.dumps({"name": "Helper", "command": [sys.executable, str(script)], "format": "stream-json", "timeout": 30, **cfg}))
    monkeypatch.setenv("PLANGRAPH_AGENT", str(f))
    monkeypatch.setenv("PLANGRAPH_JOURNAL_DIR", str(tmp_path / "j"))
    monkeypatch.setenv("REPLY_PATH", reply)
    monkeypatch.setenv("FAKE_VAULT", str(vault))
    if make:
        monkeypatch.setenv("MAKE", make)
    return vault


def test_planless_thread_carries_planner_instructions_and_is_separate(fake, monkeypatch):
    seen = []
    real = agent._run
    monkeypatch.setattr(agent, "_run", lambda plan, c, prompt, sess: (seen.append(prompt), real(plan, c, prompt, sess)))
    for p in ("", "new:abc-1"):
        agent.send(p, "a recipe site", vault=fake)
        wait(p)
    for prompt in seen:
        assert "plangraph-planner" in prompt and "plangraph check" in prompt and "at most 5" in prompt
        assert "PLAN: <path" in prompt and f"{fake}" in prompt and "Projects/<project name>/" in prompt
        assert prompt.rstrip().endswith("a recipe site")
    assert agent.thread("new:abc-1")["messages"][0]["text"] == "a recipe site"
    assert agent.thread("new:other")["messages"] == [] and agent.thread("P/a.md")["messages"] == []


def test_planner_instructions_and_folder_are_configurable(fake, tmp_path, monkeypatch):
    cfg = json.loads((tmp_path / "agent.yaml").read_text())
    cfg.update(planner_folder="Work/", planner_instructions="Plan it under {folder} in {vault}.")
    (tmp_path / "agent.yaml").write_text(json.dumps(cfg))
    seen = []
    real = agent._run
    monkeypatch.setattr(agent, "_run", lambda plan, c, prompt, sess: (seen.append(prompt), real(plan, c, prompt, sess)))
    agent.send("new:x", "a game", vault=fake)
    wait("new:x")
    assert seen[0].startswith(f"Plan it under Work in {fake}.") and "plangraph-planner" not in seen[0]


def test_plan_line_in_reply_hands_the_thread_to_the_plan(tmp_path, monkeypatch):
    vault = planner(tmp_path, monkeypatch, "Projects/Recipes/Plan.md", make=PLAN_MD)
    agent.send("new:t1", "a recipe site", vault=vault)
    t = wait("new:t1")
    assert t["plan"] == "Projects/Recipes/Plan.md" and t["messages"][-1]["plan"] == "Projects/Recipes/Plan.md"
    # the plan's own thread starts with the conversation so far
    mine = agent.thread("Projects/Recipes/Plan.md")["messages"]
    assert [m["role"] for m in mine] == ["you", "agent"] and mine[0]["text"] == "a recipe site" and "plan" not in mine[1]
    assert agent.written_plan("PLAN: Projects/Recipes/Plan.md", vault) == "Projects/Recipes/Plan.md"
    assert agent.written_plan("done\n**PLAN:** x\n`PLAN: Projects/Recipes/Plan.md`", vault) == "Projects/Recipes/Plan.md"


@pytest.mark.parametrize("reply", ["Projects/Missing/Plan.md", "Notes/Idea.md", "../secret.md", "/etc/passwd", "Notes", ""])
def test_plan_line_is_validated(tmp_path, monkeypatch, reply):
    vault = planner(tmp_path, monkeypatch, reply)
    agent.send("new:t2", "a recipe site", vault=vault)
    t = wait("new:t2")
    assert t["plan"] is None and "plan" not in t["messages"][-1]


def test_plan_line_is_only_read_in_a_new_plan_thread(tmp_path, monkeypatch):
    vault = planner(tmp_path, monkeypatch, "Projects/Recipes/Plan.md", make=PLAN_MD)
    agent.send("Projects/Recipes/Plan.md", "go over it", vault=vault)
    t = wait("Projects/Recipes/Plan.md")
    assert "plan" not in t and "plan" not in t["messages"][-1]


def test_chat_api_takes_new_thread_ids_and_returns_the_plan(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from plangraph import api, service
    vault = planner(tmp_path, monkeypatch, "Projects/Recipes/Plan.md", make=PLAN_MD)
    monkeypatch.setattr(service, "VAULT", vault)
    c = TestClient(api.app, client=("127.0.0.1", 50000))
    assert c.post("/api/chat", json={"path": "new:../x", "text": "hi"}).status_code == 400
    assert c.post("/api/chat", json={"path": "../x.md", "text": "hi"}).status_code == 400
    assert c.post("/api/chat", json={"path": "new:api1", "text": "a recipe site"}).status_code == 200
    t = wait("new:api1")
    assert c.get("/api/chat", params={"path": "new:api1"}).json()["plan"] == t["plan"] == "Projects/Recipes/Plan.md"


@pytest.mark.parametrize("how", ["time limit", "stop button"])
def test_an_agent_that_is_stopped_takes_its_server_with_it(tmp_path, monkeypatch, own_group_server, how):
    f = tmp_path / "agent.yaml"
    f.write_text(json.dumps({"name": "Helper", "command": own_group_server.cmd, "format": "text",
                             "timeout": 2 if how == "time limit" else 60}))
    monkeypatch.setenv("PLANGRAPH_AGENT", str(f))
    monkeypatch.setenv("PLANGRAPH_JOURNAL_DIR", str(tmp_path / "j"))
    agent.send("P/a.md", "start the site", vault=tmp_path)
    if how == "stop button":
        for _ in range(100):
            if own_group_server.pidfile.exists() and own_group_server.pidfile.read_text():
                break
            time.sleep(0.05)
        agent.stop("P/a.md")
    wait("P/a.md")
    assert own_group_server.stopped()
