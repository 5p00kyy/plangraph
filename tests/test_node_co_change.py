"""`plan node` on a task with a co-change clash.

Co-change clashes list their files as [file_a, file_b] pairs, the other clash kinds as plain
paths. `plan_node` joined them as strings, so any node with a co-change clash raised
TypeError instead of printing (found pruning a real plan, 9 Dec 2026).
"""
import subprocess

import pytest

PLAN_REL = "Projects/Demo/CoChange.md"

PLAN_TEXT = """---
type: plan
repo: <REPO>
---
# Co-change in node detail

## First task
id:: alpha
status:: active
code:: a.py
accept:: it reads cleanly

## Second task
id:: beta
status:: active
code:: b.py
accept:: it reads cleanly
"""


def git(cwd, *args):
    r = subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True)
    assert r.returncode == 0, f"git {' '.join(args)} failed: {r.stderr.strip()}"


@pytest.fixture()
def mcp(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    git(repo, "config", "user.email", "tester@example.com")
    git(repo, "config", "user.name", "Tester")
    for n in (1, 2):
        (repo / "a.py").write_text(f"a = {n}\n")
        (repo / "b.py").write_text(f"b = {n}\n")
        git(repo, "add", "-A")
        git(repo, "commit", "-q", "-m", f"change both files together {n}")
    vault = tmp_path / "vault"
    d = vault / "Projects" / "Demo"
    d.mkdir(parents=True)
    (vault / ".plangraph-scratch").write_text("")
    (d / "CoChange.md").write_text(PLAN_TEXT.replace("<REPO>", str(repo)))
    from plangraph import mcp_server, service
    monkeypatch.setattr(service, "VAULT", vault)
    return mcp_server


def test_node_with_a_co_change_clash_prints_the_pair(mcp):
    detail = mcp.svc.node_detail(PLAN_REL, "alpha")
    co = [c for c in detail["conflicts"] if c.get("signal") == "co-change"]
    assert co and ["a.py", "b.py"] in co[0]["files"]  # the shape that used to crash
    out = mcp.plan_node(PLAN_REL, "alpha")
    assert "Clash (soft): alpha x beta on a.py + b.py" in out


def test_plain_paths_still_read_as_paths(mcp):
    assert mcp._clash_files({"files": ["x.py", ["a.py", "b.py"]]}) == ["x.py", "a.py + b.py"]
    assert mcp._clash_files({"files": []}) == []
