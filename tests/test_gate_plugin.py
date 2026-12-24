"""The plangraph-gate Hermes plugin: `pre_tool_call` on lane-flow cards.

Builder hand-off (kanban_request_review / kanban_complete) runs `plangraph verify` for the node:
red blocks with the failing output, green stamps the report hash into the hand-off metadata.
A builder's kanban_complete becomes "request review instead" when the plan names a reviewer. A
reviewer's verdict (kanban_complete from a run claimed out of `review`) and every card that is not a
lane-flow plangraph card are untouched.

Everything runs against a scratch vault, a tmp git repo and a tmp kanban sqlite file; no Hermes
profile, board or gateway is involved.
"""
import importlib.util
import json
import os
import shlex
import shutil
import sqlite3
import subprocess
import sys
import uuid
from pathlib import Path

import pytest

from plangraph import journal, verify

ROOT = Path(__file__).resolve().parent.parent
PLUGIN = ROOT / "hermes" / "plugins" / "plangraph-gate" / "__init__.py"
# A Hermes Agent source checkout whose venv can import hermes_cli. Hermes installs differ, so the test says where
# it is with $PLANGRAPH_TEST_HERMES_SRC and skips (as a `live` test, which CI deselects) when that is not set.
HERMES_SRC = Path(os.environ.get("PLANGRAPH_TEST_HERMES_SRC", "")).expanduser()
HERMES_PY = HERMES_SRC / "venv" / "bin" / "python"

SCHEMA = """
CREATE TABLE tasks (id TEXT PRIMARY KEY, title TEXT, assignee TEXT, status TEXT, idempotency_key TEXT,
                    workspace_kind TEXT, workspace_path TEXT, current_run_id INTEGER);
CREATE TABLE task_events (id INTEGER PRIMARY KEY AUTOINCREMENT, task_id TEXT NOT NULL, run_id INTEGER,
                          kind TEXT NOT NULL, payload TEXT, created_at INTEGER NOT NULL DEFAULT 0);
"""


def load_plugin():
    spec = importlib.util.spec_from_file_location("plangraph_gate_under_test", PLUGIN)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def git(repo, *a):
    return subprocess.run(["git", "-C", str(repo), "-c", "user.email=t@t", "-c", "user.name=t", *a],
                          capture_output=True, text=True, check=True).stdout.strip()


class Env:
    TASK = "t_lane0001"

    def __init__(self, tmp_path, monkeypatch):
        self.tmp = tmp_path
        self.mp = monkeypatch
        self.repo = tmp_path / "game"
        (self.repo / "src").mkdir(parents=True)
        (self.repo / "tests").mkdir()
        (self.repo / "src" / "ship.py").write_text("X = 1\n")
        (self.repo / "tests" / "test_old.py").write_text("def test_a():\n    assert True\n")
        git(self.repo, "init", "-q", "-b", "main")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-qm", "init")
        self.vault = tmp_path / "vault"
        (self.vault / "P").mkdir(parents=True)
        (self.vault / ".plangraph-scratch").write_text("")
        self.plan = f"P/{uuid.uuid4().hex[:8]}.md"
        self.db = tmp_path / "kanban.db"
        conn = sqlite3.connect(self.db)
        conn.executescript(SCHEMA)
        conn.commit()
        conn.close()
        monkeypatch.setenv("PLANGRAPH_VAULT", str(self.vault))
        monkeypatch.setenv("PLANGRAPH_GATE_PYTHON", sys.executable)
        monkeypatch.setenv("PLANGRAPH_HOME", str(ROOT))
        monkeypatch.setenv("HERMES_KANBAN_DB", str(self.db))
        monkeypatch.setenv("HERMES_KANBAN_TASK", self.TASK)
        monkeypatch.delenv("HERMES_DELEGATED_CHILD_CONTEXT", raising=False)
        monkeypatch.delenv("HERMES_KANBAN_RUN_ID", raising=False)
        self.gate = load_plugin()

    # -- plan + card -----------------------------------------------------------------------
    def write_plan(self, accept=("run: true",), meta="flow: lane\nreviewer: reviewer\n"):
        acc = "".join(f"accept:: {a}\n" for a in accept)
        (self.vault / self.plan).write_text(
            f"---\ntype: plan\nworkspace: dir:{self.repo}\n{meta}---\n# Game\n\n"
            f"## Ship\nid:: ship\ncode:: src/ship.py\n{acc}\n")

    def card(self, key="auto", *, role="build", kind="dir", workspace="auto", status="running"):
        key = f"plangraph:{self.plan}:ship" if key == "auto" else key
        workspace = str(self.repo) if workspace == "auto" else workspace
        conn = sqlite3.connect(self.db)
        conn.execute("INSERT OR REPLACE INTO tasks VALUES (?,?,?,?,?,?,?,?)",
                     (self.TASK, "Ship", "builder", status, key, kind, workspace, 7))
        payload = {"source_status": "review"} if role == "review" else {}
        conn.execute("INSERT INTO task_events (task_id, run_id, kind, payload) VALUES (?,?,?,?)",
                     (self.TASK, 7, "claimed", json.dumps(payload)))
        conn.commit()
        conn.close()

    # -- calling the hook ------------------------------------------------------------------
    def call(self, tool, **args):
        return self.gate._pre_tool_call(tool_name=tool, args=args, task_id="", session_id="s1")

    def spy(self):
        calls = []
        real = self.gate._run_gate

        def wrapped(*a, **k):
            calls.append((a, k))
            return real(*a, **k)
        self.mp.setattr(self.gate, "_run_gate", wrapped)
        return calls


@pytest.fixture()
def env(tmp_path, monkeypatch):
    return Env(tmp_path, monkeypatch)


def verify_results(env):
    return journal.read_entries(env.plan, kinds=["verify.result"])


# ---- cards the gate must leave alone ----------------------------------------------------------

def test_registers_pre_tool_call():
    seen = []

    class Ctx:
        def register_hook(self, name, cb, **kw):
            seen.append((name, cb))
    mod = load_plugin()
    mod.register(Ctx())
    assert [n for n, _ in seen] == ["pre_tool_call"] and seen[0][1] is mod._pre_tool_call


def test_not_a_plangraph_card_is_untouched(env):
    env.write_plan()
    env.card(key=None)
    calls = env.spy()
    assert env.call("kanban_request_review", summary="done") is None
    assert env.call("kanban_complete", summary="done") is None
    assert calls == []


def test_other_tools_are_untouched(env):
    env.write_plan(accept=("run: exit 1",))
    env.card()
    calls = env.spy()
    for tool in ("kanban_comment", "kanban_block", "kanban_request_changes", "terminal", "kanban_show"):
        assert env.call(tool, summary="x") is None
    assert calls == []


def test_old_flow_plan_is_untouched(env):
    env.write_plan(accept=("run: exit 1",), meta="reviewer: reviewer\n")  # no `flow: lane`
    env.card()
    assert env.call("kanban_request_review", summary="done") is None
    assert env.call("kanban_complete", summary="done") is None
    assert verify_results(env) == []


@pytest.mark.parametrize("suffix", [":build:1", ":review-retry:t_abc"])
def test_old_flow_card_keys_are_untouched(env, suffix):
    env.write_plan(accept=("run: exit 1",))
    env.card(key=f"plangraph:{env.plan}:ship{suffix}")
    calls = env.spy()
    assert env.call("kanban_request_review", summary="done") is None
    assert calls == []


def test_not_a_dispatcher_worker_is_untouched(env, monkeypatch):
    env.write_plan(accept=("run: exit 1",))
    env.card()
    monkeypatch.delenv("HERMES_KANBAN_TASK")
    calls = env.spy()
    assert env.call("kanban_request_review", summary="done") is None
    monkeypatch.setenv("HERMES_KANBAN_TASK", env.TASK)
    monkeypatch.setenv("HERMES_DELEGATED_CHILD_CONTEXT", "1")  # a delegate_task child shares the env
    assert env.call("kanban_request_review", summary="done") is None
    assert calls == []


def test_unreadable_board_or_missing_card_is_untouched(env, monkeypatch):
    env.write_plan(accept=("run: exit 1",))
    assert env.call("kanban_request_review", summary="done") is None      # card row does not exist
    monkeypatch.setenv("HERMES_KANBAN_DB", str(env.tmp / "nope" / "missing.db"))
    assert env.call("kanban_request_review", summary="done") is None      # board cannot be opened


def test_missing_plan_or_node_is_untouched(env):
    env.card()                                                          # card points at a plan that is not there
    assert env.call("kanban_request_review", summary="done") is None
    env.write_plan()
    env.card(key=f"plangraph:{env.plan}:no-such-node")
    assert env.call("kanban_request_review", summary="done") is None


# ---- builder hand-off ---------------------------------------------------------------------------

def test_red_verify_blocks_request_review_with_output(env):
    env.write_plan(accept=("run: echo boom-from-the-check; exit 3",))
    env.card()
    out = env.call("kanban_request_review", summary="all done", reviewer="reviewer")
    assert out["action"] == "block"
    msg = out["message"]
    assert "boom-from-the-check" in msg and "FAIL" in msg
    assert "kanban_request_review" in msg and "again" in msg       # tells the builder what to do next
    assert [e["ok"] for e in verify_results(env)] == [False]       # the veto leaves a trace in the journal


def test_green_verify_stamps_report_hash_and_default_reviewer(env):
    env.write_plan(accept=("run: true", "file: src/ship.py exists"))
    (env.repo / "src" / "ship.py").write_text("X = 2\n")
    env.card()
    out = env.call("kanban_request_review", summary="all done", metadata={"changed": ["src/ship.py"]})
    assert out["action"] == "modify"
    args = out["args"]
    stamp = args["metadata"]["plangraph"]
    assert args["metadata"]["changed"] == ["src/ship.py"]            # the builder's own metadata survives
    assert stamp["verify"] == "pass" and stamp["node"] == "ship" and stamp["plan"] == env.plan
    assert len(stamp["report_hash"]) == 16 and int(stamp["report_hash"], 16) >= 0
    assert args["reviewer"] == "reviewer"                            # plan's reviewer fills a forgetful builder
    assert [e["ok"] for e in verify_results(env)] == [True]
    assert verify.report_hash(verify_results(env)[-1]["report"]) == stamp["report_hash"]   # hash is of the journaled report


GOOD_HANDOFF = """all done

COMMIT: Read the ship value again after a write

The value was cached at start-up, so a later write left it stale. It is now read again after each write, which
keeps the two in step.

TESTING: test_ship.py writes twice and checks the second value is read.
"""


def test_a_plan_that_publishes_commits_refuses_a_hand_off_with_no_commit_message(env):
    env.write_plan(meta="flow: lane\nreviewer: reviewer\ncommit_on_accept: true\nland: pr\n")
    env.card()
    out = env.call("kanban_request_review", summary="all done", reviewer="reviewer")
    assert out["action"] == "block"
    msg = out["message"]
    assert "COMMIT MESSAGE NOT READY" in msg and "no COMMIT: block" in msg
    assert "TESTING:" in msg and "kanban_request_review" in msg      # the format, and what to do next
    out = env.call("kanban_request_review", summary=GOOD_HANDOFF, reviewer="reviewer")
    assert out["action"] == "modify"


def test_named_reviewer_is_kept_and_no_metadata_is_fine(env):
    env.write_plan()
    env.card()
    args = env.call("kanban_request_review", summary="ok", reviewer="someone-else")["args"]
    assert "reviewer" not in args and args["metadata"]["plangraph"]["verify"] == "pass"


def test_no_plan_reviewer_leaves_reviewer_alone(env):
    env.write_plan(meta="flow: lane\n")
    env.card()
    out = env.call("kanban_request_review", summary="ok")
    assert out["action"] == "modify" and "reviewer" not in out["args"]


def test_tamper_red_blocks(env):
    env.write_plan()
    (env.repo / "tests" / "test_old.py").write_text("def test_a():\n    assert 1 == 1\n")
    env.card()
    out = env.call("kanban_request_review", summary="done")
    assert out["action"] == "block" and "tamper" in out["message"]


def test_scope_red_blocks(env):
    env.write_plan()
    (env.repo / "README.md").write_text("stray\n")
    env.card()
    out = env.call("kanban_request_review", summary="done")
    assert out["action"] == "block" and "README.md" in out["message"]


def test_builder_complete_becomes_request_review_when_plan_has_reviewer(env):
    env.write_plan(accept=("run: exit 1",))   # even red: the instruction is the same, and checks run on the request_review call
    env.card()
    calls = env.spy()
    out = env.call("kanban_complete", summary="done")
    assert out["action"] == "block"
    assert "kanban_request_review" in out["message"] and "reviewer" in out["message"]
    assert calls == [] and verify_results(env) == []         # nothing is run: the instruction is the same either way


def test_builder_complete_without_reviewer_is_gated_like_request_review(env):
    env.write_plan(accept=("run: echo nope; exit 1",), meta="flow: lane\n")
    env.card()
    out = env.call("kanban_complete", summary="done")
    assert out["action"] == "block" and "nope" in out["message"]
    env.write_plan(accept=("run: true",), meta="flow: lane\n")
    out = env.call("kanban_complete", summary="done", metadata={"k": 1})
    assert out["action"] == "modify" and out["args"]["metadata"]["k"] == 1
    assert out["args"]["metadata"]["plangraph"]["verify"] == "pass"
    assert "reviewer" not in out["args"]


# ---- reviewer verdict ---------------------------------------------------------------------------

def test_reviewer_complete_is_the_verdict_and_is_untouched(env):
    env.write_plan(accept=("run: exit 1",))
    env.card(role="review")
    calls = env.spy()
    assert env.call("kanban_complete", summary="approved") is None
    assert env.call("kanban_request_changes", summary="no") is None
    assert calls == []


def test_run_id_from_env_picks_that_runs_role(env, monkeypatch):
    env.write_plan(accept=("run: exit 1",))
    env.card()                                          # run 7: builder claim
    conn = sqlite3.connect(env.db)
    conn.execute("INSERT INTO task_events (task_id, run_id, kind, payload) VALUES (?,?,?,?)",
                 (env.TASK, 8, "claimed", json.dumps({"source_status": "review"})))
    conn.commit()
    conn.close()
    monkeypatch.setenv("HERMES_KANBAN_RUN_ID", "8")     # this worker is the reviewer run
    assert env.call("kanban_complete", summary="approved") is None
    monkeypatch.setenv("HERMES_KANBAN_RUN_ID", "7")
    assert env.call("kanban_complete", summary="x")["action"] == "block"


# ---- the gate failing itself ----------------------------------------------------------------------

def test_verify_cannot_run_on_a_lane_card_blocks_closed(env):
    env.write_plan()
    env.card(workspace=str(env.tmp / "not-there"))
    out = env.call("kanban_request_review", summary="done")
    assert out["action"] == "block"
    assert "could not run" in out["message"] and "kanban_block" in out["message"]


def test_gate_command_that_cannot_start_blocks_closed(env, monkeypatch):
    env.write_plan()
    env.card()
    monkeypatch.setenv("PLANGRAPH_GATE_CMD", "/no/such/binary")
    out = env.call("kanban_request_review", summary="done")
    assert out["action"] == "block" and "could not run" in out["message"]


def test_gate_timeout_blocks_closed(env, monkeypatch):
    env.write_plan(accept=("run: sleep 5",))
    env.card()
    monkeypatch.setenv("PLANGRAPH_GATE_TIMEOUT", "1")
    out = env.call("kanban_request_review", summary="done")
    assert out["action"] == "block" and "timed out" in out["message"]


def test_gate_timeout_stops_a_server_the_checks_started(env, monkeypatch, own_group_server):
    env.write_plan()
    env.card()
    monkeypatch.setenv("PLANGRAPH_GATE_CMD", shlex.join(own_group_server.cmd))
    monkeypatch.setenv("PLANGRAPH_GATE_TIMEOUT", "2")
    out = env.call("kanban_request_review", summary="done")
    assert out["action"] == "block" and "timed out" in out["message"]
    assert own_group_server.stopped()


def test_hermes_kanban_env_does_not_leak_into_checks(env):
    env.write_plan(accept=('run: test -z "$HERMES_KANBAN_TASK"',))
    env.card()
    assert env.call("kanban_request_review", summary="done")["action"] == "modify"


def test_card_workspace_wins_and_scratch_falls_back_to_plan(env):
    env.write_plan()
    env.card(kind="scratch", workspace="/does/not/matter")   # scratch dir: verify uses the plan's workspace
    assert env.call("kanban_request_review", summary="done")["action"] == "modify"


# ---- verify.py helpers ------------------------------------------------------------------------------

def test_parse_lane_key():
    assert verify.parse_lane_key("plangraph:Projects/X/Plan.md:ship") == ("Projects/X/Plan.md", "ship")
    assert verify.parse_lane_key("plangraph:P.md:ship:build:2") is None
    assert verify.parse_lane_key("plangraph:P.md:ship:review-retry:t_1") is None
    assert verify.parse_lane_key("other:P.md:ship") is None
    assert verify.parse_lane_key("") is None and verify.parse_lane_key(None) is None


def test_report_hash_is_stable_and_sensitive():
    r = {"ok": True, "summary": "x", "criteria": [{"cmd": "true"}]}
    assert verify.report_hash(r) == verify.report_hash(json.loads(json.dumps(r)))
    assert verify.report_hash(r) != verify.report_hash({**r, "ok": False})
    assert len(verify.report_hash(r)) == 16


def test_gate_cli_runs_verify_and_prints_one_json_line(env):
    env.write_plan(accept=("run: true",))
    base = [sys.executable, "-m", "plangraph.verify", "--gate", env.plan, "ship"]
    full = json.loads(subprocess.run(base + ["--workspace", str(env.repo)], capture_output=True, text=True, cwd=ROOT,
                                     env={**os.environ, "PYTHONPATH": str(ROOT)}).stdout.strip().splitlines()[-1])
    assert full["lane"] is True and full["ok"] is True and full["text"].startswith("PASS")
    assert full["hash"] == verify.report_hash(full["report"])
    ghost = json.loads(subprocess.run([sys.executable, "-m", "plangraph.verify", "--gate", env.plan, "ghost"],
                                      capture_output=True, text=True, cwd=ROOT,
                                      env={**os.environ, "PYTHONPATH": str(ROOT)}).stdout.strip().splitlines()[-1])
    assert ghost["lane"] is False


def test_gate_info_old_flow_and_missing(env):
    env.write_plan(meta="reviewer: reviewer\n")
    assert verify.gate_info(env.plan, "ship")["lane"] is False
    env.write_plan()
    assert verify.gate_info(env.plan, "ghost")["lane"] is False


# ---- real Hermes wiring (scratch HERMES_HOME; needs $PLANGRAPH_TEST_HERMES_SRC) ----

@pytest.mark.live
@pytest.mark.skipif(not os.environ.get("PLANGRAPH_TEST_HERMES_SRC") or not HERMES_PY.exists(),
                    reason="set PLANGRAPH_TEST_HERMES_SRC to a Hermes Agent checkout that has venv/bin/python")
def test_veto_reaches_hermes_dispatch_in_a_scratch_home(env, tmp_path):
    env.write_plan(accept=("run: echo real-wiring-red; exit 1",))
    env.card()
    home = tmp_path / "hermes-home"
    plug = home / "plugins" / "plangraph-gate"
    plug.mkdir(parents=True)
    shutil.copy(PLUGIN, plug / "__init__.py")
    (plug / "plugin.yaml").write_text(
        "name: plangraph-gate\nversion: 0.1.0\ndescription: test copy\nprovides_hooks:\n  - pre_tool_call\n")
    (home / "config.yaml").write_text("plugins:\n  enabled:\n    - plangraph-gate\n")
    script = (
        "import json\n"
        "from hermes_cli.plugins import discover_plugins, _dispatch_pre_tool_call_hooks\n"
        "discover_plugins()\n"
        "msg, mod = _dispatch_pre_tool_call_hooks('kanban_request_review', {'summary': 's'}, session_id='s')\n"
        "msg2, mod2 = _dispatch_pre_tool_call_hooks('kanban_comment', {'body': 'x'}, session_id='s')\n"
        "print(json.dumps([msg, mod, msg2, mod2]))\n")
    clean = {k: v for k, v in os.environ.items()
             if not k.startswith(("HERMES_", "KANBAN")) or k.startswith("HERMES_KANBAN_")}
    clean.update(HERMES_HOME=str(home), PYTHONPATH=str(HERMES_SRC) + os.pathsep + str(ROOT))
    r = subprocess.run([str(HERMES_PY), "-c", script], capture_output=True, text=True, env=clean, cwd=tmp_path, timeout=120)
    assert r.returncode == 0, r.stderr[-800:]
    msg, mod, msg2, mod2 = json.loads(r.stdout.strip().splitlines()[-1])
    assert msg and "real-wiring-red" in msg
    assert msg2 is None and mod2 is None
