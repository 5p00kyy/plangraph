"""Wave integration run: when a wave lands, a throwaway worktree re-merges the wave's landed
branches and re-runs EVERY machine-runnable accept (run: / test:) plus the hidden holdout
checks against the combined tree. Two cards that pass alone but break each other are caught,
the culprit is named (its own broken landing, the co-wave card whose work breaks the check, or
the whole combination), and the red outcome HOLDS EVERY DISPATCH BEYOND THE WAVE'S NODES until a
re-run is clean.
Run as a command: `python -m plangraph.integrate <plan> --wave N`.

Everything here is local: a scratch vault, a scratch journal dir, a scratch holdout store and a
throwaway git repo in tmp. No live vault, no live journal, no dispatch.
"""
import os
import subprocess

import pytest

from plangraph import dispatch, holdout, integrate, service

REL = "Projects/WaveLab/Plan.md"

BASE_CALC = """# calc
def answer():
    return 42
def extra():
    return None
# beta area
"""
ALPHA_CALC = BASE_CALC.replace("# calc", "# calc (alpha)")
BETA_CALC = BASE_CALC.replace("return 42", "return 99").replace("# beta area", "# beta area v2")


def _git(d, *a):
    r = subprocess.run(["git", "-C", str(d), "-c", "user.email=t@t", "-c", "user.name=t", *a],
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stderr or r.stdout
    return r.stdout.strip()


def _branch(repo, name, files):
    """Cut `name` off master and commit `files` {relpath: content} on it."""
    _git(repo, "checkout", "-q", "-b", name, "master")
    for rel, content in files.items():
        p = repo / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", name)
    _git(repo, "checkout", "-q", "master")


def _plan(env, body):
    text = f"""---
type: plan
project: WaveLab
workspace: worktrees:master
repo: {env['repo']}
---
# Wave lab

Two cards that pass alone can still break each other.

{body}"""
    d = env["vault"] / "Projects" / "WaveLab"
    d.mkdir(parents=True, exist_ok=True)
    (d / "Plan.md").write_text(text)


def _two_file_plan(env, alpha_accept='accept:: run: test -f src/a.py',
                   beta_accept='accept:: run: test -f src/b.py', extra=""):
    _plan(env, f"""## Alpha
status:: done
code:: src/a.py
branch:: feat/a
{alpha_accept}

## Beta
status:: done
code:: src/b.py
branch:: feat/b
{beta_accept}

{extra}""")


@pytest.fixture()
def env(tmp_path, monkeypatch):
    vault = tmp_path / "vault"
    vault.mkdir()
    (vault / ".plangraph-scratch").write_text("scratch\n")
    journal_dir = tmp_path / "journal"
    journal_dir.mkdir()
    holdout_dir = tmp_path / "holdout"
    holdout_dir.mkdir()
    monkeypatch.setattr(service, "VAULT", vault)
    monkeypatch.setenv("PLANGRAPH_VAULT", str(vault))
    monkeypatch.setenv("PLANGRAPH_JOURNAL_DIR", str(journal_dir))
    monkeypatch.setenv("PLANGRAPH_HOLDOUT_DIR", str(holdout_dir))
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "master")
    (repo / "src").mkdir()
    (repo / "src" / "calc.py").write_text(BASE_CALC)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "base")
    return {
        "vault": vault, "repo": repo, "base": _git(repo, "rev-parse", "HEAD"),
        "journal": journal_dir, "holdout": holdout_dir, "workdir": tmp_path / "wt",
    }


def test_clean_wave_merges_and_runs_every_check_and_hidden_check(env):
    _branch(env["repo"], "feat/a", {"src/a.py": "alpha\n"})
    _branch(env["repo"], "feat/b", {"src/b.py": "beta\n"})
    _two_file_plan(env)
    holdout.store(REL, "alpha", [{"id": "a1", "kind": "file", "target": "src/a.py"}])
    out = integrate.run(REL, wave=1, nodes=["alpha", "beta"], workdir=str(env["workdir"]))
    assert out["clean"] is True
    assert out["outcome"] == "clean"
    assert [m["node"] for m in out["merged"]] == ["alpha", "beta"]
    # the run happened in a throwaway worktree that is dropped again
    assert out["worktree"] != str(env["repo"])
    assert not os.path.isdir(out["worktree"])
    # every run: check ran in the combined tree and passed
    assert sorted(out["checks"]["passed"]) == ["alpha", "beta"]
    assert out["checks"]["failed"] == []
    # the hidden check ran too
    assert out["hidden"]["alpha"]["ok"] is True
    assert out["culprits"] == []
    # the outcome is recorded on the wave's calibration record
    log = dispatch.read_conflict_log(REL)
    assert log and log[0]["wave"] == "nodes:alpha,beta" and log[0]["integration"]["clean"] is True
    assert log[0]["integration"]["wave_no"] == 1


def test_two_cards_that_pass_alone_but_break_each_other(env):
    # alpha keeps `return 42` (its check greps for it); beta changes the same function to
    # `return 99` (its check greps for its own marker). Each branch passes alone; merged,
    # alpha's check fails.
    _branch(env["repo"], "feat/a", {"src/calc.py": ALPHA_CALC})
    _branch(env["repo"], "feat/b", {"src/calc.py": BETA_CALC})
    _two_file_plan(env,
                   alpha_accept='accept:: run: grep -q "return 42" src/calc.py',
                   beta_accept='accept:: run: grep -q "beta area v2" src/calc.py',
                   extra="""## Gamma
status:: next
needs:: alpha, beta
code:: src/g.py
accept:: run: test -f src/g.py
""")
    out = integrate.run(REL, wave=1, nodes=["alpha", "beta"], workdir=str(env["workdir"]))
    assert out["outcome"] == "regression"
    assert out["clean"] is False
    assert out["failed"] == ["alpha"]
    # the culprit is named: beta's work breaks alpha's check
    assert out["culprits"] == ["beta"]
    assert any("merging beta's work breaks it" in d["why"] for d in out["culprit_detail"])
    # both branches did merge (the breakage is a regression, not a conflict)
    assert [m["node"] for m in out["merged"]] == ["alpha", "beta"]

    # the red wave holds the next one, naming the culprit. Wave numbers restart once a wave
    # lands, so the next open wave is wave 1 AGAIN — and it is held (keyed on the node set,
    # not the number).
    hold = dispatch.integration_hold(REL, selection=["gamma"])
    assert hold == {"wave": 1, "wave_id": "nodes:alpha,beta", "outcome": "regression",
                    "culprits": ["beta"], "files": [], "nodes": ["alpha", "beta"]}
    # an empty selection holds nothing; a selection inside the red set is the rework exemption
    assert dispatch.integration_hold(REL, selection=[]) is None
    d = dispatch.dispatch(REL, "boards", "builder-x", wave=1, dry_run=True)
    assert d["refused"] is True
    assert d["errors"][0]["node"] == "(integration-hold)"
    assert "culprit: beta" in d["errors"][0]["error"]
    # force (the lead agent, by hand) bypasses the hold
    df = dispatch.dispatch(REL, "boards", "builder-x", wave=1, dry_run=True, force=True)
    assert "(integration-hold)" not in [e["node"] for e in df["errors"]]

    # reworking the culprit and re-running the integration is clean and lifts the hold
    fixed = BETA_CALC.replace("return 99", "return 42")
    _git(env["repo"], "checkout", "-q", "feat/b")
    (env["repo"] / "src" / "calc.py").write_text(fixed)
    _git(env["repo"], "add", "-A")
    _git(env["repo"], "commit", "-qm", "fix")
    _git(env["repo"], "checkout", "-q", "master")
    out2 = integrate.run(REL, wave=1, workdir=str(env["workdir"]))
    assert out2["clean"] is True
    assert dispatch.integration_hold(REL, selection=["gamma"]) is None
    d2 = dispatch.dispatch(REL, "boards", "builder-x", wave=1, dry_run=True)
    assert "(integration-hold)" not in [e["node"] for e in d2["errors"]]


def test_a_card_that_fails_its_own_check_is_named_itself(env):
    _branch(env["repo"], "feat/a", {"src/a.py": "alpha\n"})
    _branch(env["repo"], "feat/b", {"src/b.py": "beta\n"})
    _two_file_plan(env)
    # beta's HIDDEN check fails on its own work: its landing was broken, not an interference
    holdout.store(REL, "beta", [{"id": "b1", "kind": "run", "cmd": "test -f src/missing.py"}])
    out = integrate.run(REL, wave=1, nodes=["alpha", "beta"], workdir=str(env["workdir"]))
    assert out["outcome"] == "regression"
    assert out["failed"] == ["beta"]
    assert out["hidden"]["beta"]["ok"] is False
    assert out["culprits"] == ["beta"]
    assert any("fails on its own branch" in d["why"] for d in out["culprit_detail"])


def test_merge_conflict_caught_and_next_wave_held(env):
    # both cards rewrite the same line: they pass alone, they cannot merge
    a = BASE_CALC.replace("return 42", "return 100")
    b = BASE_CALC.replace("return 42", "return 99")
    _branch(env["repo"], "feat/a", {"src/calc.py": a})
    _branch(env["repo"], "feat/b", {"src/calc.py": b})
    _two_file_plan(env,
                   alpha_accept='accept:: run: grep -q "return 100" src/calc.py',
                   beta_accept='accept:: run: grep -q "return 99" src/calc.py',
                   extra="""## Gamma
status:: next
needs:: alpha, beta
code:: src/g.py
accept:: run: test -f src/g.py
""")
    out = integrate.run(REL, wave=1, nodes=["alpha", "beta"], workdir=str(env["workdir"]))
    assert out["outcome"] == "merge_conflict"
    assert out["clean"] is False
    assert out["conflicts"][0]["node"] == "beta"
    assert out["conflicts"][0]["files"] == ["src/calc.py"]
    assert out["culprits"] == ["beta"]
    assert [m["node"] for m in out["merged"]] == ["alpha"]
    h = dispatch.integration_hold(REL, selection=["gamma"])
    assert h and h["outcome"] == "merge_conflict" and h["files"] == ["src/calc.py"]
    assert h["nodes"] == ["alpha", "beta"]
    d = dispatch.dispatch(REL, "boards", "builder-x", wave=1, dry_run=True)
    assert d["refused"] is True
    assert d["errors"][0]["node"] == "(integration-hold)"


def test_node_without_branch_is_checked_not_merged(env):
    _branch(env["repo"], "feat/a", {"src/a.py": "alpha\n"})
    _two_file_plan(env, extra="""## Ghost
status:: done
code:: src/ghost.py
accept:: run: test -f src/ghost.py
""")
    out = integrate.run(REL, wave=1, nodes=["alpha", "ghost"], workdir=str(env["workdir"]))
    assert [m["node"] for m in out["merged"]] == ["alpha"]
    # ghost's check still ran on the combined tree and failed
    assert out["failed"] == ["ghost"]
    assert out["outcome"] == "regression"


def test_rework_of_the_red_wave_is_not_held_but_unrelated_work_is(env):
    # The owner resets the named culprit for rework (status back to next) and re-dispatches it
    # the way the factory does — nodes=..., no wave number. That selection is all inside the
    # red record's node set, so the gate must let it through: holding it would deadlock the
    # wave (the only escape is the clean re-run, which needs the rework to land first).
    # Unrelated work — the next wave's node — is still held.
    _branch(env["repo"], "feat/a", {"src/a.py": "alpha\n"})
    _branch(env["repo"], "feat/b", {"src/b.py": "beta\n"})
    _plan(env, """## Alpha
status:: done
code:: src/a.py
branch:: feat/a
accept:: run: test -f src/a.py

## Beta
status:: next
needs:: alpha
code:: src/b.py
branch:: feat/b
accept:: run: test -f src/b.py

## Gamma
status:: next
needs:: alpha, beta
code:: src/g.py
accept:: run: test -f src/g.py
""")
    # beta's hidden file check fails: its branch never creates the file, so the wave is red
    holdout.store(REL, "beta", [{"id": "b1", "kind": "file", "target": "src/missing.py"}])
    out = integrate.run(REL, wave=1, nodes=["alpha", "beta"], workdir=str(env["workdir"]))
    assert out["outcome"] == "regression"
    assert out["culprits"] == ["beta"]
    # re-dispatching the culprit is the red wave's own rework: not held
    d = dispatch.dispatch(REL, "boards", "builder-x", nodes=["beta"], dry_run=True)
    assert "(integration-hold)" not in [e["node"] for e in d["errors"]]
    # unrelated work (the next wave's node) is held, naming the culprit
    d2 = dispatch.dispatch(REL, "boards", "builder-x", nodes=["gamma"], dry_run=True)
    assert d2["refused"] is True
    assert d2["errors"][0]["node"] == "(integration-hold)"
    assert "culprit: beta" in d2["errors"][0]["error"]


def test_hidden_file_check_without_command_is_bisected_itself(env):
    # A hidden file: check has no re-runnable command to read back (no cmd: it is the stored
    # criterion). Bisection must re-run holdout.run in each tree, not give up and blame the
    # whole co-wave: beta's branch never creates the file, so it fails on its own branch —
    # the culprit is beta itself.
    _branch(env["repo"], "feat/a", {"src/a.py": "alpha\n"})
    _branch(env["repo"], "feat/b", {"src/b.py": "beta\n"})
    _two_file_plan(env)
    holdout.store(REL, "beta", [{"id": "b1", "kind": "file", "target": "src/missing.py"}])
    out = integrate.run(REL, wave=1, nodes=["alpha", "beta"], workdir=str(env["workdir"]))
    assert out["outcome"] == "regression"
    assert out["failed"] == ["beta"]
    assert out["hidden"]["beta"]["ok"] is False
    assert out["culprits"] == ["beta"]
    assert any("fails on its own branch" in d["why"] for d in out["culprit_detail"])


def test_single_branch_base_resolves_from_its_landing_merge(env):
    # the branch already landed on master: the base is the landing merge's base-side parent
    _branch(env["repo"], "feat/a", {"src/a.py": "alpha\n"})
    _git(env["repo"], "merge", "--no-ff", "-m", "land feat/a", "feat/a")
    _plan(env, """## Alpha
status:: done
code:: src/a.py
branch:: feat/a
accept:: run: test -f src/a.py

## Beta
status:: done
code:: src/calc.py
accept:: run: test -f src/calc.py
""")
    # beta has no branch: nothing to merge for it, but its check still runs on the tree
    out = integrate.run(REL, wave=1, nodes=["alpha", "beta"], workdir=str(env["workdir"]))
    assert out["clean"] is True
    assert [m["node"] for m in out["merged"]] == ["alpha"]
    assert out["base"] == env["base"]
