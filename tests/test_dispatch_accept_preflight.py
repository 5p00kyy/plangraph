"""Dispatch preflight: a node whose accept:: lines fail checks.validate_accept is refused
with the validator's plain msg — no card is created for it — while the other nodes in the
same batch are still dispatched. The dry run shows the same refusal before anything is
written. checks.py is not re-implemented here: the expected msg comes from validate_accept.
"""
import json
import shutil
from pathlib import Path

import pytest

FIX = Path(__file__).parent / "fixtures" / "vault"
P = "Projects/Demo/Plan.md"
# A run: line that gives -m unittest a path without .py: exactly what validate_accept flags.
BAD = "run: .venv/bin/python -m unittest tests/test_api"
GOOD = "endpoints return 200"

from plangraph.checks import validate_accept

MSG = validate_accept([BAD])[0]["msg"]


def _set_api_accept(vault: Path, line: str) -> None:
    plan = vault / P
    text = plan.read_text()
    for old in (GOOD, BAD):
        text = text.replace(f"accept:: {old}", f"accept:: {line}")
    plan.write_text(text)


@pytest.fixture()
def env(tmp_path, monkeypatch):
    home = tmp_path / "hermes"
    for d, cfg in ((home, "model: {default: big-model, provider: cloud}\n"),
                   (home / "profiles" / "builder", "model: {default: m, provider: lan}\n")):
        d.mkdir(parents=True, exist_ok=True)
        (d / "config.yaml").write_text(cfg)
    (home / "kanban" / "boards" / "plans").mkdir(parents=True)
    v = tmp_path / "vault"
    shutil.copytree(FIX, v)
    _set_api_accept(v, BAD)
    from plangraph import dispatch, overlays, registry, service
    monkeypatch.setattr(registry, "HERMES", home)
    monkeypatch.setattr(overlays, "HERMES", home)
    monkeypatch.setattr(service, "VAULT", v)
    monkeypatch.setenv("PLANGRAPH_JOURNAL_DIR", str(tmp_path / "j"))
    calls = []

    def fake(*args, timeout=60, input=None):
        calls.append(list(args))
        return type("R", (), {"returncode": 0,
                              "stdout": json.dumps({"id": f"t_{len(calls):08x}"}),
                              "stderr": ""})()

    monkeypatch.setattr(dispatch, "_hermes", fake)
    return type("E", (), {"calls": calls, "vault": v})


def test_bad_node_refused_with_msg_and_good_sibling_still_dispatched(env):
    from plangraph import dispatch
    out = dispatch.dispatch(P, "plans", "builder", nodes=["api", "shared-model"], dry_run=False)
    # the bad node is in errors with the validator's plain msg — nothing else refused
    assert out["errors"] == [{"node": "api", "error": MSG}]
    assert not out.get("refused")
    # no card for the bad node; the good sibling was dispatched
    assert {c["node"] for c in out["created"]} == {"shared-model"}
    assert len(env.calls) == 1 and "shared-model" in " ".join(env.calls[0])
    assert out["plan_written"]


def test_dry_run_reports_the_refusal_before_writing(env):
    from plangraph import dispatch, mcp_server
    out = dispatch.dispatch(P, "plans", "builder", nodes=["api", "shared-model"], dry_run=True)
    assert out["dry_run"] and not env.calls
    assert out["errors"] == [{"node": "api", "error": MSG}]
    # the good sibling is still planned in the same dry run
    cards = {c["node"]: c for c in out["cards"]}
    assert cards["shared-model"]["skip"] is None
    # and the owner sees the refusal in the report, without the whole batch being refused
    rep = mcp_server.plan_dispatch(P, "plans", "builder", nodes=["api", "shared-model"])
    assert rep.startswith("DRY RUN")
    assert "dispatch refused" not in rep
    assert f"- ERROR api: {MSG}" in rep
    assert "[shared-model]" in rep


def test_all_bad_batch_creates_nothing(env):
    from plangraph import dispatch
    out = dispatch.dispatch(P, "plans", "builder", nodes=["api"], dry_run=False)
    assert {c["node"] for c in out["created"]} == set()
    assert out["errors"] == [{"node": "api", "error": MSG}]
    assert not env.calls and not out["plan_written"]


def test_clean_plan_unaffected(env):
    from plangraph import dispatch
    _set_api_accept(env.vault, GOOD)  # back to the original fixture accept line
    out = dispatch.dispatch(P, "plans", "builder", nodes=["api", "shared-model"], dry_run=False)
    assert out["errors"] == []
    assert {c["node"] for c in out["created"]} == {"api", "shared-model"}
    assert len(env.calls) == 2
    assert out["plan_written"]
