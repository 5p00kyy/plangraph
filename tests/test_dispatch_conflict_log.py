"""Predicted vs observed wave conflicts: each dispatched wave writes ONE JSONL record -- the file
overlaps the analysis flagged at dispatch -- and once the wave's integration is known, the observed
outcome (clean merge, merge conflict, test regression) lands on the SAME record, keyed by wave id, so
a prediction and its result stay one entry instead of two things that have to be joined.

Adversarial case from the brief: a wave the predictor flagged with ZERO overlaps still gets its
outcome recorded once integration completes -- both the clean-merge and the real-conflict outcomes --
because a log that only writes entries for flagged waves biases the calibration exactly on the cases
that would teach us whether file overlap predicts conflict: the missed predictions.

Self-contained tmp vault with a faked `hermes kanban` (no board, no profile, no repo, no live
journal): the session conftest already keeps the whole run out of the real journal, and this
fixture points PLANGRAPH_JOURNAL_DIR (and with it the conflict log) at its own tmp dir.
"""
import json
import subprocess

import pytest

from plangraph import dispatch
from plangraph import service

P = "Projects/ClashDemo/Plan.md"

# Disjoint files: the predictor flags nothing for this wave.
PLAN = """---
type: plan
project: ClashDemo
---
# Clash demo

## Alpha
status:: next
code:: src/alpha.py
accept:: run: pytest tests/test_alpha.py

## Beta
status:: next
code:: src/beta.py
accept:: run: pytest tests/test_beta.py
"""

# Both nodes own the shared file: the analysis flags a hard clash between them at dispatch.
PLAN_CLASH = """---
type: plan
project: ClashDemo
---
# Clash demo

## Alpha
status:: next
code:: src/alpha.py
code:: src/shared.py
accept:: run: pytest tests/test_alpha.py

## Beta
status:: next
code:: src/beta.py
code:: src/shared.py
accept:: run: pytest tests/test_beta.py
"""


def _write(env, body, rel=P):
    p = env["vault"] / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(body, encoding="utf-8")
    return rel


def _runner(calls, failing=()):
    """Record each command; return non-zero for any command containing a `failing` substring."""
    def run(cmd, cwd):
        calls.append(cmd)
        for f in failing:
            if f in cmd:
                return 1, "E 12 errors; FAILED"
        return 0, "ok"
    return run


def _git(d, *a, ok=0):
    r = subprocess.run(["git", "-C", str(d), "-c", "user.email=t@t", "-c", "user.name=t",
                        "-c", "core.editor=true", *a], capture_output=True, text=True)
    assert r.returncode == ok, (a, r.stderr)
    return r


def _conflicted_tree(tmp_path):
    """A real git tree left mid-merge: two branches change the same line, the second merge stops
    with an unresolved conflict."""
    ws = tmp_path / "conflicted"
    ws.mkdir()
    (ws / "x.py").write_text("v = 0\n")
    _git(ws, "init", "-q", "-b", "master")
    _git(ws, "add", "-A")
    _git(ws, "commit", "-qm", "base")
    _git(ws, "checkout", "-q", "-b", "b1")
    (ws / "x.py").write_text("v = 1\n")
    _git(ws, "commit", "-qam", "b1")
    _git(ws, "checkout", "-q", "-b", "b2", "master")
    (ws / "x.py").write_text("v = 2\n")
    _git(ws, "commit", "-qam", "b2")
    _git(ws, "checkout", "-q", "master")
    _git(ws, "merge", "-m", "merge b1", "b1")      # fast-forward
    _git(ws, "merge", "-m", "merge b2", "b2", ok=1)  # conflict, left unresolved
    return str(ws)


@pytest.fixture()
def env(tmp_path, monkeypatch):
    vault = tmp_path / "vault"
    (vault / "Projects" / "ClashDemo").mkdir(parents=True)
    home = tmp_path / "hermes"
    for cfg in ("config.yaml", "profiles/builder/config.yaml"):
        f = home / cfg
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text("model: {default: m, provider: lan}\n")
    (home / "kanban" / "boards" / "plans").mkdir(parents=True)
    ws = tmp_path / "merged"
    ws.mkdir()
    from plangraph import overlays, registry
    monkeypatch.setattr(registry, "HERMES", home)
    monkeypatch.setattr(overlays, "HERMES", home)
    monkeypatch.setattr(service, "VAULT", vault)
    monkeypatch.setenv("PLANGRAPH_JOURNAL_DIR", str(tmp_path / "journal"))
    calls = []

    def fake(*args, timeout=60, input=None):
        calls.append(list(args))
        return type("R", (), {"returncode": 0,
                              "stdout": json.dumps({"id": f"t_{len(calls):08x}"}),
                              "stderr": ""})()

    monkeypatch.setattr(dispatch, "_hermes", fake)
    return {"vault": vault, "ws": str(ws), "calls": calls, "tmp": tmp_path,
            "log": dispatch.conflict_log_file(P)}


def _records():
    return dispatch.read_conflict_log(P)


def test_dispatch_writes_one_record_with_the_predicted_clashes(env):
    _write(env, PLAN_CLASH)
    r = dispatch.dispatch(P, "plans", "builder", nodes=["alpha", "beta"], dry_run=False)
    assert not r["errors"] and len(r["created"]) == 2, r
    recs = _records()
    assert len(recs) == 1
    rec = recs[0]
    assert rec["plan"] == P
    assert rec["wave"] == "nodes:alpha,beta"   # the id the outcome will key on
    assert rec["sent"] == ["alpha", "beta"]
    assert rec["predicted"] == [{"a": "alpha", "b": "beta", "files": ["src/shared.py"]}]
    assert rec["outcome"] is None
    assert rec["dispatched"] and rec["dispatched"]["ts"] > 0


def test_zero_predicted_wave_still_gets_its_record(env):
    _write(env, PLAN)
    r = dispatch.dispatch(P, "plans", "builder", dry_run=False)  # scheduled wave 1
    assert not r["errors"] and len(r["created"]) == 2, r
    recs = _records()
    assert len(recs) == 1
    rec = recs[0]
    assert rec["wave"] == "wave:1"
    assert rec["predicted"] == []      # the predictor saw no overlap in this wave
    assert rec["outcome"] is None
    assert env["log"].exists() and env["log"].read_text(encoding="utf-8").count("\n") == 1


def test_zero_predicted_clean_merge_outcome_updates_the_same_record(env):
    _write(env, PLAN)
    dispatch.dispatch(P, "plans", "builder", dry_run=False)
    out = dispatch.wave_acceptance(P, wave=1, workspace=env["ws"], runner=_runner([]))
    assert out["clean"] is True and out["outcome"] == "clean"
    recs = _records()
    assert len(recs) == 1              # the outcome updated the record, it did not append a new one
    rec = recs[0]
    assert rec["wave"] == "wave:1"
    assert rec["predicted"] == []      # the zero prediction is still there
    assert rec["outcome"] == "clean"
    assert rec["failed_nodes"] == [] and rec["conflict_files"] == []
    assert rec["integrated"] and rec["integrated"]["ts"] > 0


def test_zero_predicted_real_conflict_outcome_updates_the_same_record(env):
    _write(env, PLAN)
    dispatch.dispatch(P, "plans", "builder", dry_run=False)
    out = dispatch.wave_acceptance(P, wave=1, workspace=env["ws"], runner=_runner([], failing=("test_alpha",)))
    assert out["clean"] is False and out["outcome"] == "regression"
    recs = _records()
    assert len(recs) == 1
    rec = recs[0]
    assert rec["predicted"] == []      # a missed prediction: nothing the log could have flagged
    assert rec["outcome"] == "regression"
    assert rec["failed_nodes"] == ["alpha"]


def test_merge_conflict_outcome_recorded(env):
    _write(env, PLAN)
    dispatch.dispatch(P, "plans", "builder", dry_run=False)
    ws = _conflicted_tree(env["tmp"])
    out = dispatch.wave_acceptance(P, wave=1, workspace=ws, runner=_runner([]))
    assert out["outcome"] == "merge_conflict"
    recs = _records()
    assert len(recs) == 1
    assert recs[0]["outcome"] == "merge_conflict"
    assert recs[0]["conflict_files"] == ["x.py"]
    assert recs[0]["predicted"] == []


def test_flagged_wave_outcome_lands_on_the_predicted_record(env):
    _write(env, PLAN_CLASH)
    dispatch.dispatch(P, "plans", "builder", nodes=["alpha", "beta"], dry_run=False)
    out = dispatch.wave_acceptance(P, nodes=["alpha", "beta"], workspace=env["ws"],
                                   runner=_runner([], failing=("test_alpha",)))
    assert out["outcome"] == "regression"
    recs = _records()
    assert len(recs) == 1
    rec = recs[0]
    assert rec["predicted"] == [{"a": "alpha", "b": "beta", "files": ["src/shared.py"]}]
    assert rec["outcome"] == "regression"
    assert rec["failed_nodes"] == ["alpha"]


def test_re_dispatch_of_the_same_wave_does_not_duplicate_the_record(env):
    _write(env, PLAN)
    dispatch.dispatch(P, "plans", "builder", dry_run=False)
    r2 = dispatch.dispatch(P, "plans", "builder", dry_run=False)
    assert r2["skipped"], "the second dispatch finds the cards already written back"
    assert len(_records()) == 1


def test_dry_run_writes_no_record(env):
    _write(env, PLAN)
    dispatch.dispatch(P, "plans", "builder", dry_run=True)
    assert not env["log"].exists()


def test_outcome_without_prior_prediction_still_logs(env):
    # the integration knows a result even if the dispatch prediction never arrived (a hand-made
    # acceptance, a log from before this feature): the outcome is still calibration data
    _write(env, PLAN)
    rec = dispatch.record_wave_outcome(P, 1, None, "clean", sent=["alpha", "beta"])
    assert rec and rec["outcome"] == "clean"
    recs = _records()
    assert len(recs) == 1
    assert recs[0]["wave"] == "wave:1"
    assert recs[0]["nodes"] == ["alpha", "beta"]
    assert recs[0]["predicted"] is None    # no prediction existed; the record says so, not omits it
    assert recs[0]["outcome"] == "clean"


def test_record_wave_outcome_rejects_unknown_outcome(env):
    _write(env, PLAN)
    with pytest.raises(ValueError):
        dispatch.record_wave_outcome(P, 1, ["alpha"], "exploded")
