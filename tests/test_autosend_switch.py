"""The Send dialog's "Keep going" tick and Home's toggle write `autosend` with a `meta` op through the normal edit
API. `autosend` is a gated key, so the server holds that edit as a proposal; the web accepts it straight away
(the owner's own click is the say-so). The factory then reads the switch: false = nothing is sent on its own."""
import shutil
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

FIX = Path(__file__).parent / "fixtures" / "vault"
P = "Projects/Demo/Plan.md"
SWITCH = {"op": "meta", "field": "autosend", "value": "true"}


@pytest.fixture()
def env(tmp_path, monkeypatch):
    d = tmp_path / "vault"
    shutil.copytree(FIX, d)
    (d / ".plangraph-scratch").write_text("")
    monkeypatch.setenv("PLANGRAPH_JOURNAL_DIR", str(tmp_path / "journal"))
    monkeypatch.setenv("PLANGRAPH_HOST", "127.0.0.1")
    monkeypatch.delenv("PLANGRAPH_TOKEN", raising=False)
    from plangraph import api, journal, overlays, service
    monkeypatch.setattr(service, "VAULT", d)
    monkeypatch.setattr(overlays, "kanban_lookup", lambda ids: {})
    journal.last_error = None
    text = (d / P).read_text(encoding="utf-8").replace("---\ntype: plan\n", "---\ntype: plan\nautosend: false\n", 1)
    (d / P).write_text(text, encoding="utf-8")
    client = TestClient(api.app, client=("127.0.0.1", 50000))
    return type("E", (), {"d": d, "client": client, "meta": lambda self: service.load_plan(d, P).meta})()


def _base(env):
    return env.client.get("/api/plan", params={"path": P}).json()["base"]


def test_a_meta_autosend_apply_is_held_and_accepting_it_switches_the_factory_on(env):
    assert env.meta()["autosend"] == "false"
    r = env.client.post("/api/apply", json={"path": P, "ops": [SWITCH], "base": _base(env), "dry_run": False})
    assert r.status_code == 202 and r.json()["applied"] is False        # the gate: nothing written yet
    assert env.meta()["autosend"] == "false"
    pid = r.json()["proposal_id"]
    done = env.client.post("/api/proposal/accept", json={"path": P, "id": pid})
    assert done.status_code == 200
    assert env.meta()["autosend"] == "true"


def test_switching_it_off_again_is_the_same_op(env):
    pid = env.client.post("/api/apply", json={"path": P, "ops": [SWITCH], "base": _base(env), "dry_run": False}).json()["proposal_id"]
    env.client.post("/api/proposal/accept", json={"path": P, "id": pid})
    off = {**SWITCH, "value": "false"}
    r = env.client.post("/api/apply", json={"path": P, "ops": [off], "base": _base(env), "dry_run": False})
    env.client.post("/api/proposal/accept", json={"path": P, "id": r.json()["proposal_id"]})
    assert env.meta()["autosend"] == "false"


def test_a_stale_base_is_a_409_not_a_silent_overwrite(env):
    base = _base(env)
    (env.d / P).write_text((env.d / P).read_text(encoding="utf-8") + "\nedited elsewhere\n", encoding="utf-8")
    r = env.client.post("/api/apply", json={"path": P, "ops": [SWITCH], "base": base, "dry_run": False})
    assert r.status_code in (409, 202)
    if r.status_code == 202:   # held first; the stale base shows when the proposal is accepted
        assert env.client.post("/api/proposal/accept", json={"path": P, "id": r.json()["proposal_id"]}).status_code == 409
