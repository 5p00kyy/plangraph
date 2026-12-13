"""Pause levels from the API and the CLI: false | true | "sending" | "now" reach factory.set_paused unchanged
(true means "sending"), a refusal from it is a 400 / one ERROR line, and the old CLI flags still work.

factory.set_paused and factory.autopilot are replaced by fakes, so nothing here parks a card or signals a process.
The last test uses the real set_paused on an old-flow plan (it refuses Stop now before touching anything).

The CLI tests also isolate themselves from PLANGRAPH_VAULT (see `plain_vault`): a gate run's environment
points the variable at a scratch vault, whose .plangraph-scratch marker would make cli._scratch_live_refusal
refuse `autopilot` and `factory run` before they reach the fakes, even though nothing here is live.
"""
import pytest
from fastapi.testclient import TestClient

from plangraph import api, cli, factory


@pytest.fixture()
def local():
    return TestClient(api.app, client=("127.0.0.1", 50000))


def isolate_vault(monkeypatch, plain_dir):
    """Point the engine at a plain, unmarked directory: PLANGRAPH_VAULT and service.VAULT — the vault
    cli._scratch_live_refusal reads — both. tests/test_scratch_env_isolation.py calls this too, so a
    weakened isolation here fails there as well."""
    from plangraph import service
    plain_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("PLANGRAPH_VAULT", str(plain_dir))
    monkeypatch.setattr(service, "VAULT", plain_dir)
    return plain_dir


@pytest.fixture()
def plain_vault(tmp_path, monkeypatch):
    """The vault the CLI tests run against: a plain directory with no .plangraph-scratch marker.

    `autopilot` and `factory run` are live actions, so cli._scratch_live_refusal refuses them when
    service.VAULT — the vault the engine actually operates on — carries that marker, which is what a
    gate run's environment points PLANGRAPH_VAULT at. Nothing these tests exercise is live, so the
    vault is pointed at a plain directory: the commands reach their fakes whether the environment sets
    PLANGRAPH_VAULT to a scratch vault or leaves it unset. (Deleting the variable instead would fall
    back to Settings > Plans folder or ~/plangraph, a live path a test must not depend on.) The three
    CLI tests below take this fixture; tests/test_scratch_env_isolation.py runs the same three commands
    under the gate's environment and checks the guard itself still refuses them there.
    """
    return isolate_vault(monkeypatch, tmp_path)


class Fake:
    """Records set_paused calls and answers like factory does. Stop now needs `lane`."""

    def __init__(self, monkeypatch, lane=True):
        self.calls, self.lane = [], lane
        monkeypatch.setattr(factory, "set_paused", self.set_paused)
        monkeypatch.setattr(factory, "autopilot", lambda path: self.state(None))

    def state(self, level):
        out = {"mode": "auto", "paused": bool(level)}
        if self.lane:
            out["flow"] = "lane"
        if level == "now":
            out["pause"] = "now"
        return out

    def set_paused(self, path, paused):
        self.calls.append((path, paused))
        if isinstance(paused, str) and paused not in factory.PAUSE_LEVELS:
            raise ValueError(f"unknown pause level {paused!r}: use one of sending, now")
        if paused == "now" and not self.lane:
            raise ValueError("Stop now needs a lane-flow plan (flow: lane)")
        return self.state(paused if isinstance(paused, str) else "sending" if paused else None)


# ------------------------------------------------------------------ API --
@pytest.mark.parametrize("sent,passed", [(False, False), (True, True), ("sending", "sending"), ("now", "now"), (None, False)])
def test_api_passes_the_level_through(monkeypatch, local, sent, passed):
    fake = Fake(monkeypatch)
    body = {"path": "P/x.md"} if sent is None else {"path": "P/x.md", "paused": sent}
    r = local.post("/api/autopilot", json=body)
    assert r.status_code == 200, r.text
    assert fake.calls == [("P/x.md", passed)]
    if passed == "now":
        assert r.json()["pause"] == "now" and r.json()["paused"] is True
    elif passed:
        assert r.json()["paused"] is True and "pause" not in r.json()
    else:
        assert r.json()["paused"] is False


def test_api_unknown_level_is_400_with_the_plain_message(monkeypatch, local):
    fake = Fake(monkeypatch)
    r = local.post("/api/autopilot", json={"path": "P/x.md", "paused": "halt"})
    assert r.status_code == 400 and "unknown pause level" in r.json()["detail"] and "sending" in r.json()["detail"]
    assert fake.calls == [("P/x.md", "halt")]       # factory decides what a level is; the API does not guess


def test_api_stop_now_on_an_old_flow_plan_is_400(monkeypatch, local):
    Fake(monkeypatch, lane=False)
    r = local.post("/api/autopilot", json={"path": "P/x.md", "paused": "now"})
    assert r.status_code == 400 and "lane" in r.json()["detail"]


@pytest.mark.parametrize("bad", [3, ["now"], {"level": "now"}])
def test_api_refuses_a_level_that_is_not_a_bool_or_a_string(monkeypatch, local, bad):
    fake = Fake(monkeypatch)
    r = local.post("/api/autopilot", json={"path": "P/x.md", "paused": bad})
    assert r.status_code == 400 and "paused must be" in r.json()["detail"]
    assert fake.calls == []


def test_api_stop_now_on_a_real_old_flow_plan_is_400_and_changes_nothing(tmp_path, monkeypatch, local):
    from plangraph import service
    monkeypatch.setattr(service, "VAULT", tmp_path)
    monkeypatch.setenv("PLANGRAPH_JOURNAL_DIR", str(tmp_path / "journal"))
    (tmp_path / "p.md").write_text("---\ntype: plan\n---\n# P\n\n## One\nid:: one\n")
    r = local.post("/api/autopilot", json={"path": "p.md", "paused": "now"})
    assert r.status_code == 400 and "lane" in r.json()["detail"]
    assert local.get("/api/autopilot", params={"path": "p.md"}).json()["paused"] is False
    assert local.post("/api/autopilot", json={"path": "p.md", "paused": "sending"}).json()["paused"] is True


# ------------------------------------------------------------------ CLI --
def run(capsys, *argv):
    code = cli.main(list(argv))
    cap = capsys.readouterr()
    assert "Traceback" not in cap.out + cap.err
    return code, cap.out.strip()


def test_cli_pause_resume_and_now(monkeypatch, capsys):
    fake = Fake(monkeypatch)
    code, out = run(capsys, "factory", "pause", "P/x.md")
    assert code == 0 and "not sending new work" in out
    code, out = run(capsys, "factory", "pause", "P/x.md", "--now")
    assert code == 0 and "stopped now" in out
    code, out = run(capsys, "factory", "resume", "P/x.md")
    assert code == 0 and out.endswith("running")
    assert fake.calls == [("P/x.md", "sending"), ("P/x.md", "now"), ("P/x.md", False)]


def test_cli_old_autopilot_flags_still_work(plain_vault, monkeypatch, capsys):
    fake = Fake(monkeypatch)
    assert run(capsys, "autopilot", "P/x.md", "--pause")[0] == 0
    assert run(capsys, "autopilot", "P/x.md", "--resume")[0] == 0
    code, out = run(capsys, "autopilot", "P/x.md", "--pause", "--now")
    assert code == 0 and "stopped now" in out
    code, out = run(capsys, "autopilot", "P/x.md")            # no flag: just the state
    assert code == 0 and out.endswith("running")
    assert fake.calls == [("P/x.md", True), ("P/x.md", False), ("P/x.md", "now")]


def test_cli_now_without_pause_is_an_error_line(plain_vault, monkeypatch, capsys):
    fake = Fake(monkeypatch)
    code, out = run(capsys, "autopilot", "P/x.md", "--now")
    assert code == 1 and out.startswith("ERROR: ") and "--pause" in out and fake.calls == []


def test_cli_stop_now_on_an_old_flow_plan_is_one_error_line(monkeypatch, capsys):
    Fake(monkeypatch, lane=False)
    code, out = run(capsys, "factory", "pause", "P/x.md", "--now")
    assert code == 1 and out.startswith("ERROR: ") and "lane" in out and "\n" not in out


def test_cli_factory_run_is_still_the_runner(plain_vault, monkeypatch):
    from plangraph import runner
    seen = []
    monkeypatch.setattr(runner, "run", lambda plans, every, once: seen.append((plans, every, once)) or 0)
    assert cli.main(["factory", "run", "--once", "--every", "5"]) == 0
    assert seen == [("", 5.0, True)]
