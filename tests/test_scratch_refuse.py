"""A scratch vault refuses live actions.

`plangraph tick` was once run against a scratch copy of the vault and it verified inside a
LIVE builder worktree: a scratch vault's plans still point their workspaces at live repos and their
boards at live Kanban. So when the vault carries the .plangraph-scratch marker, `tick`, `autopilot`,
`factory run` and `dispatch --go` print one line, 'scratch vault: refusing live action', and exit 2 —
unless PLANGRAPH_ALLOW_SCRATCH_LIVE=1 (the tests set it where they need a real tick). Adversarial:
a dry run (`dispatch` without --go) still works on a scratch vault, and a vault without the marker is
never refused.
"""
import json
import shutil
from pathlib import Path

import pytest

FIX = Path(__file__).parent / "fixtures" / "vault"
P = "Projects/Demo/Plan.md"
MSG = "scratch vault: refusing live action"


def _bomb(*a, **k):
    raise AssertionError("a live action reached the engine from a scratch vault")


@pytest.fixture()
def scratch(tmp_path, monkeypatch):
    """The preflight fixture's hermes home and plan vault, plus the .plangraph-scratch marker."""
    from plangraph import dispatch, overlays, registry, service
    home = tmp_path / "hermes"
    for d, cfg in ((home, "model: {default: big-model, provider: cloud}\n"),
                   (home / "profiles" / "builder", "model: {default: m, provider: lan}\n")):
        d.mkdir(parents=True, exist_ok=True)
        (d / "config.yaml").write_text(cfg)
    (home / "kanban" / "boards" / "plans").mkdir(parents=True)
    v = tmp_path / "vault"
    shutil.copytree(FIX, v)
    (v / ".plangraph-scratch").write_text("")
    monkeypatch.setattr(registry, "HERMES", home)
    monkeypatch.setattr(overlays, "HERMES", home)
    monkeypatch.setattr(service, "VAULT", v)
    monkeypatch.setenv("PLANGRAPH_VAULT", str(v))
    monkeypatch.setenv("PLANGRAPH_JOURNAL_DIR", str(tmp_path / "j"))
    calls = []

    def fake(*args, timeout=60, input=None):
        calls.append(list(args))
        return type("R", (), {"returncode": 0, "stdout": json.dumps({"id": f"t_{len(calls):08x}"}), "stderr": ""})()

    monkeypatch.setattr(dispatch, "_hermes", fake)
    return type("E", (), {"vault": v, "calls": calls})


def test_tick_refuses_a_scratch_vault(scratch, monkeypatch, capsys):
    from plangraph import cli, factory
    monkeypatch.setattr(factory, "tick", _bomb)
    code = cli.main(["tick", P])
    assert code == 2
    assert capsys.readouterr().out.strip() == MSG


@pytest.mark.parametrize("argv", [["autopilot", P], ["autopilot", P, "--pause"]])
def test_autopilot_refuses_a_scratch_vault(scratch, monkeypatch, capsys, argv):
    from plangraph import cli, factory
    monkeypatch.setattr(factory, "autopilot", _bomb)
    monkeypatch.setattr(factory, "set_paused", _bomb)
    code = cli.main(argv)
    assert code == 2, argv
    assert capsys.readouterr().out.strip() == MSG, argv


def test_factory_run_refuses_a_scratch_vault(scratch, monkeypatch, capsys):
    from plangraph import cli, runner
    monkeypatch.setattr(runner, "run", _bomb)
    code = cli.main(["factory", "run", "--once", "--every", "5"])
    assert code == 2
    assert capsys.readouterr().out.strip() == MSG


def test_dispatch_go_refuses_a_scratch_vault(scratch, capsys):
    """--go is the live part of dispatch: no card may be created."""
    from plangraph import cli
    code = cli.main(["dispatch", P, "--board", "plans", "--assignee", "builder", "--node", "api", "--go"])
    assert code == 2
    assert capsys.readouterr().out.strip() == MSG
    assert not scratch.calls


def test_dry_run_dispatch_still_works_on_a_scratch_vault(scratch, capsys):
    from plangraph import cli
    code = cli.main(["dispatch", P, "--board", "plans", "--assignee", "builder", "--node", "api"])
    assert code == 0
    out = capsys.readouterr().out
    assert out.startswith("DRY RUN: would create on board 'plans'")
    assert MSG not in out and not scratch.calls


def test_release_alone_is_still_a_dry_run(scratch, capsys):
    from plangraph import cli
    code = cli.main(["dispatch", P, "--board", "plans", "--assignee", "builder", "--node", "api", "--release"])
    assert code == 0 and MSG not in capsys.readouterr().out and not scratch.calls


def test_allow_env_lifts_the_refusal_for_tick(scratch, monkeypatch, capsys):
    """PLANGRAPH_ALLOW_SCRATCH_LIVE=1 is how a test that needs a real tick keeps working."""
    from plangraph import cli, factory
    seen = []
    monkeypatch.setattr(factory, "tick", lambda path: seen.append(path) or {"mode": "auto", "paused": False, "actions": []})
    monkeypatch.setenv("PLANGRAPH_ALLOW_SCRATCH_LIVE", "1")
    code = cli.main(["tick", P])
    assert code == 0
    assert seen == [P]
    assert MSG not in capsys.readouterr().out


def test_allow_env_lets_dispatch_go(scratch, monkeypatch, capsys):
    from plangraph import cli
    monkeypatch.setenv("PLANGRAPH_ALLOW_SCRATCH_LIVE", "1")
    code = cli.main(["dispatch", P, "--board", "plans", "--assignee", "builder", "--node", "api", "--go"])
    assert code == 0
    out = capsys.readouterr().out
    assert MSG not in out and "- created t_" in out
    assert scratch.calls


def test_only_one_lifts_the_refusal(scratch, monkeypatch, capsys):
    from plangraph import cli, factory
    for value in ("0", ""):
        monkeypatch.setenv("PLANGRAPH_ALLOW_SCRATCH_LIVE", value)
        monkeypatch.setattr(factory, "tick", _bomb)
        code = cli.main(["tick", P])
        assert code == 2, value
        assert capsys.readouterr().out.strip() == MSG, value


def test_an_unmarked_vault_is_not_refused(tmp_path, monkeypatch, capsys):
    """The marker is what refuses, not the location: the same vault without it ticks on."""
    from plangraph import cli, factory, service
    v = tmp_path / "vault"
    shutil.copytree(FIX, v)
    monkeypatch.setattr(service, "VAULT", v)
    monkeypatch.setenv("PLANGRAPH_VAULT", str(v))
    monkeypatch.setenv("PLANGRAPH_JOURNAL_DIR", str(tmp_path / "j"))
    seen = []
    monkeypatch.setattr(factory, "tick", lambda path: seen.append(path) or {"mode": "auto", "paused": False, "actions": []})
    code = cli.main(["tick", P])
    assert code == 0 and seen == [P]
    assert MSG not in capsys.readouterr().out


def test_refusal_follows_the_engine_vault_not_a_stale_env_var(tmp_path, monkeypatch, capsys):
    """The guard checks the vault the engine operates on (service.VAULT): a PLANGRAPH_VAULT that
    was exported elsewhere (e.g. inherited into a test process) neither refuses nor unrefuses."""
    from plangraph import cli, factory, service
    marked = tmp_path / "marked"
    (marked / "Projects" / "Demo").mkdir(parents=True)
    (marked / P).write_text("---\ntype: plan\nproject: Demo\n---\n# Demo plan\n\n## Build\nid:: build\n")
    (marked / ".plangraph-scratch").write_text("")
    clean = tmp_path / "clean"
    (clean / "Projects" / "Demo").mkdir(parents=True)
    (clean / P).write_text("---\ntype: plan\nproject: Demo\n---\n# Demo plan\n\n## Build\nid:: build\n")
    monkeypatch.setenv("PLANGRAPH_VAULT", str(marked))
    monkeypatch.delenv("PLANGRAPH_ALLOW_SCRATCH_LIVE", raising=False)

    # engine pointed at the marked vault -> refused
    monkeypatch.setattr(service, "VAULT", marked)
    monkeypatch.setattr(factory, "tick", _bomb)
    code = cli.main(["tick", P])
    assert code == 2
    assert capsys.readouterr().out.strip() == MSG

    # engine re-pointed at an unmarked vault while the env still says marked -> not refused
    seen = []
    monkeypatch.setattr(service, "VAULT", clean)
    monkeypatch.setattr(factory, "tick", lambda path: seen.append(path) or {"mode": "auto", "paused": False, "actions": []})
    code = cli.main(["tick", P])
    assert code == 0 and seen == [P]
    assert MSG not in capsys.readouterr().out
