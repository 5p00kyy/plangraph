"""Hidden checks (holdouts): the anti-gaming fix.

Agents game the tests they can see. A holdout check therefore lives in a
directory outside the vault and the repo (the store), is drafted by a local
model from the node's acceptance lines and interface only (never the body,
other nodes, or the plan title), and arrives as a dry-run proposal: draft()
writes nothing, accept() stores, run() executes the stored checks against a
workspace (pure read, like verify.run) and journals holdout.result.
"""
import json
import subprocess

import pytest

from plangraph import holdout, journal, model, paths, service

VAULT = "Projects/Demo Plan/Plan.md"
NID = "holdout-node"

PLAN = """---
type: plan
test: python -m pytest -q
repo: {repo}
vault: {vault}
planner: local-llm
---
# Demo Plan

Root desc root-desc-marker-77.

## Visible work
id:: visible
status:: done
code:: src/visible.py
accept:: run: pytest tests/test_visible.py -q
visible-desc-marker-88.

## Hidden work
id:: holdout-node
needs:: visible
code:: src/holdmod.py
accept:: run: python -m pytest tests/test_holdmod.py -q
accept:: file: src/holdmod.py
accept:: the module exposes check_only
hidden-node-desc-marker-99 — the draftee must never see this.

## Other work
id:: other
code:: src/other.py
other-node-marker-44.
"""


def git(repo, *a):
    return subprocess.run(["git", "-C", str(repo), *a], capture_output=True, text=True, check=True).stdout.strip()


def entries(env, kind=None):
    """Journal entries for the plan (test journal dir set by the fixture)."""
    out = []
    for e in journal.read_entries(VAULT):
        if kind is None or e.get("kind") == kind:
            out.append(e)
    return out


@pytest.fixture(autouse=True)
def env(tmp_path, monkeypatch):
    from plangraph import overlays
    vault = tmp_path / "vault"
    (vault / "Projects/Demo Plan").mkdir(parents=True)
    (vault / ".plangraph-scratch").write_text("")
    repo = tmp_path / "repo"
    (repo / "src").mkdir(parents=True)
    for name, body in [("holdmod.py", "def check_only(x):\n    return x + 1\n"),
                       ("visible.py", "def visible_fn(x):\n    return x\n"),
                       ("other.py", "def other_fn(x):\n    return x\n")]:
        (repo / "src" / name).write_text(body)
    git(repo, "init", "-q", "-b", "main")
    git(repo, "-c", "user.email=t@t", "-c", "user.name=t", "add", "-A")
    git(repo, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "init")
    (vault / "Projects/Demo Plan" / "Plan.md").write_text(PLAN.format(vault=vault, repo=repo))
    monkeypatch.setenv("PLANGRAPH_VAULT", str(vault))
    monkeypatch.setenv("PLANGRAPH_HOLDOUT_DIR", str(tmp_path / "holdouts"))
    monkeypatch.setenv("PLANGRAPH_JOURNAL_DIR", str(tmp_path / "journal"))
    monkeypatch.delenv("PLANGRAPH_DRAFT_PROFILE", raising=False)
    monkeypatch.setattr(service, "VAULT", vault)
    monkeypatch.setattr(overlays, "kanban_lookup", lambda ids: {})
    yield {"vault": vault, "repo": repo, "holdouts": tmp_path / "holdouts", "journal": tmp_path / "journal"}


def draftee(reply):
    """A fake local model: records the prompt it was given, always answers `reply`."""
    state = {}
    def fake(prompt):
        state["prompt"] = prompt
        return reply
    fake.seen = state
    return fake


def make_checks():
    return [
        {"id": "run-accept", "kind": "run",
         "cmd": "python -m pytest tests/test_holdmod.py -q",
         "note": "proves the run: line"},
        {"id": "file-exists", "kind": "file", "target": "src/holdmod.py",
         "note": "proves the file: line"},
    ]


# ------------------------------------------------------------------ outside the vault and the repo --
def test_store_lives_outside_vault_and_repo(env):
    vault, repo = env["vault"], env["repo"]
    before_v = sorted(str(p) for p in vault.rglob("*"))
    before_r = sorted(str(p) for p in repo.rglob("*"))
    p = holdout.store(VAULT, NID, make_checks())
    assert p == env["holdouts"] / "projects-demo-plan-plan-md" / f"{NID}.json"
    assert p.is_file()
    # the store is its own tree: neither under the vault nor under the repo
    assert not str(env["holdouts"]).startswith(str(vault))
    assert not str(env["holdouts"]).startswith(str(repo))
    assert sorted(str(q) for q in vault.rglob("*")) == before_v      # the vault is untouched
    assert sorted(str(q) for q in repo.rglob("*")) == before_r      # the repo is untouched


def test_default_dir_is_user_local_share_not_a_project_dir(env, monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))      # conftest redirects only the real home
    monkeypatch.delenv("PLANGRAPH_HOLDOUT_DIR")
    monkeypatch.delenv("XDG_DATA_HOME", raising=False)
    d = holdout.dir_for()
    assert d.name == "holdouts"
    assert d == paths.data_dir() / "holdouts" and "plangraph" in d.parts
    assert d.is_relative_to(__import__("pathlib").Path.home())


# ------------------------------------------------------------------ never in a brief --
def test_brief_never_shows_hidden_checks(env):
    token = "zqxholdout771"
    holdout.store(VAULT, NID, [
        {"id": "private-probe", "kind": "run",
         "cmd": f'python -c "import src.holdmod as h; assert h.check_only(1) == 2  # {token}"',
         "note": f"proves {token} stays out of briefs"},
    ])
    b = service.brief(VAULT, NID)
    assert token not in b
    assert holdout.leaks(b, VAULT, NID) == []
    # the brief still carries the acceptance contract (the worker gets the criteria, not the probes)
    assert "python -m pytest tests/test_holdmod.py -q" in b
    # leaks() is not vacuous: the same token injected into the text is reported
    assert holdout.leaks(b + f"\n{token}\n", VAULT, NID)


# ------------------------------------------------------------------ dry-run proposal --
def test_draft_is_a_dry_run_proposal(env):
    reply = "```json\n" + json.dumps(make_checks()) + "\n```"
    p = holdout.draft(VAULT, NID, draftee=draftee(reply))
    assert p["ok"] is True
    assert p["problems"] == []
    assert [c["id"] for c in p["checks"]] == ["run-accept", "file-exists"]
    assert p["checks"][0]["kind"] == "run" and p["checks"][1]["kind"] == "file"
    # dry run: nothing stored, plan untouched, only the draft event journaled
    assert [q for q in env["holdouts"].rglob("*") if q.is_file()] == []
    plan_text = (env["vault"] / VAULT).read_text()
    assert "run-accept" not in plan_text
    assert [e["kind"] for e in entries(env)] == ["holdout.drafted"]
    assert entries(env, "holdout.drafted")[0]["ok"] is True


def test_draftee_sees_only_acceptance_and_interface(env):
    fake = draftee("[]")
    holdout.draft(VAULT, NID, draftee=fake)
    prompt = fake.seen["prompt"]
    # every acceptance line, verbatim
    for line in ["run: python -m pytest tests/test_holdmod.py -q",
                 "file: src/holdmod.py",
                 "the module exposes check_only"]:
        assert line in prompt
    # the interface: the node's own file and its exported names
    assert "src/holdmod.py" in prompt and "check_only" in prompt
    # nothing else from the plan
    for absent in ["hidden-node-desc-marker-99", "visible-desc-marker-88", "other-node-marker-44",
                   "root-desc-marker-77", "Demo Plan", "src/visible.py", "src/other.py"]:
        assert absent not in prompt, absent


def test_draft_rejects_tampering_and_bad_kinds(env):
    reply = json.dumps([
        {"id": "screen-it", "kind": "screen", "cmd": "look at the page"},
        {"id": "peek-vault", "kind": "run", "cmd": f"cat '{env['vault']}/Projects/Demo Plan/Plan.md'"},
        {"id": "peek-store", "kind": "run", "cmd": f"cat '{env['holdouts']}/x.json'"},
        {"id": "good", "kind": "run", "cmd": "test -f src/holdmod.py", "note": "proves the file line"},
    ])
    p = holdout.draft(VAULT, NID, draftee=draftee(reply))
    assert p["ok"] is False
    assert [c["id"] for c in p["checks"]] == ["good"]
    joined = " ".join(p["problems"])
    assert "screen" in joined and "vault" in joined and "holdout store" in joined
    # accepting a problem proposal stores only the validated checks
    holdout.accept(VAULT, NID, p)
    assert [c["id"] for c in holdout.get(VAULT, NID)] == ["good"]


def test_accept_stores_and_get_roundtrips(env):
    p = holdout.draft(VAULT, NID, draftee=draftee(json.dumps(make_checks())))
    path = holdout.accept(VAULT, NID, p)
    assert path == holdout.path_for(VAULT, NID) and path.is_file()
    assert holdout.get(VAULT, NID) == make_checks()
    stored = entries(env, "holdout.stored")
    assert len(stored) == 1 and stored[0]["checks"] == 2 and stored[0]["node"] == NID
    # a plain list of checks works too, and the journal grows by one stored event
    holdout.accept(VAULT, NID, make_checks()[:1])
    assert len(entries(env, "holdout.stored")) == 2


def test_accept_refuses_a_cross_plan_proposal(env):
    p = holdout.draft(VAULT, NID, draftee=draftee(json.dumps(make_checks())))
    p["plan"] = "Other/Plan.md"
    with pytest.raises(ValueError):
        holdout.accept(VAULT, NID, p)


# ------------------------------------------------------------------ store validation --
def test_store_rejects_unknown_kind_duplicate_and_tamper(env):
    with pytest.raises(ValueError):
        holdout.store(VAULT, NID, [{"id": "s", "kind": "screen", "cmd": "x"}])
    with pytest.raises(ValueError):
        holdout.store(VAULT, NID, [{"id": "a", "kind": "run", "cmd": "x"},
                                  {"id": "a", "kind": "run", "cmd": "y"}])
    with pytest.raises(ValueError):
        holdout.store(VAULT, NID, [{"id": "t", "kind": "run",
                                   "cmd": f"cat '{env['vault']}/Plan.md'"}])
    assert holdout.get(VAULT, NID) == []


# ------------------------------------------------------------------ run --
def _workspace(env, extra_files=()):
    ws = env["repo"].parent / "ws"
    ws.mkdir(exist_ok=True)
    (ws / "src").mkdir(exist_ok=True)
    (ws / "src" / "holdmod.py").write_text("def check_only(x):\n    return x + 1\n")
    (ws / "ok.txt").write_text("ok\n")
    for name, body in extra_files:
        p = ws / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(body)
    return ws


def ws_sources(ws):
    return sorted(str(p.relative_to(ws)) for p in ws.rglob("*") if p.suffix in (".py", ".txt", ".md"))


def test_run_executes_stored_checks(env):
    holdout.store(VAULT, NID, [
        {"id": "exists", "kind": "run", "cmd": "test -f ok.txt"},
        {"id": "missing", "kind": "run", "cmd": "test -f missing.txt"},
        {"id": "file-ok", "kind": "file", "target": "ok.txt"},
        {"id": "file-missing", "kind": "file", "target": "nope.txt"},
    ])
    ws = _workspace(env)
    before = ws_sources(ws)
    r = holdout.run(VAULT, NID, str(ws))
    assert r["ok"] is False
    assert [(c["id"], c["ok"]) for c in r["criteria"]] == [
        ("exists", True), ("missing", False), ("file-ok", True), ("file-missing", False)]
    assert r["summary"] == "2/4 hidden checks passed"
    assert "missing" in r["criteria"][1]["output"]
    assert ws_sources(ws) == before          # pure read of the workspace
    res = entries(env, "holdout.result")
    assert len(res) == 1 and res[0]["ok"] is False and res[0]["summary"] == r["summary"]


def test_run_executes_hidden_pytest_files(env):
    content = ("import src.holdmod as h\n\n"
               "def test_check_only():\n    assert h.check_only(1) == 2\n")
    holdout.store(VAULT, NID, [{"id": "hidden-pytest", "kind": "test", "content": content,
                               "note": "hidden probe of the interface"}])
    ws = _workspace(env)
    r = holdout.run(VAULT, NID, str(ws))
    assert r["ok"] is True and r["summary"] == "1/1 hidden checks passed"
    assert "1 passed" in r["criteria"][0]["output"]
    # the pytest file lives in the store, not in the workspace
    hidden = env["holdouts"] / "projects-demo-plan-plan-md" / NID / "hidden-pytest.py"
    assert hidden.is_file()
    assert not any("hidden" in str(p.relative_to(ws)) for p in ws.rglob("*"))
    # a failing hidden check fails the report and shows the assertion
    bad = content.replace("== 2", "== 3")
    holdout.store(VAULT, NID, [{"id": "hidden-pytest", "kind": "test", "content": bad}])
    r2 = holdout.run(VAULT, NID, str(ws))
    assert r2["ok"] is False and "failed" in r2["criteria"][0]["output"]


def test_run_with_no_checks(env):
    r = holdout.run(VAULT, NID, str(_workspace(env)))
    assert r["ok"] is True and r["criteria"] == []
    assert "no hidden checks stored" in r["summary"]


# ------------------------------------------------------------------ the local model --
def test_draft_default_runner_uses_the_local_model_profile(env, monkeypatch):
    calls = []
    def fake_runner(profile, prompt):
        calls.append((profile, prompt))
        return json.dumps(make_checks())
    p = holdout.draft(VAULT, NID, runner=fake_runner)
    assert p["ok"] is True
    assert calls[0][0] == "local-llm"          # the plan's planner: profile
    assert calls[0][1].startswith("You are drafting HIDDEN acceptance checks")
