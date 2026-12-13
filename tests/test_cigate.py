"""The project CI gate: a plan's `ci_check:` (the project's own lint, typecheck and tests) runs before work lands.

Everything is a tmp git repo with a tiny fake CI command (a shell script), never the project's real toolchain:
- config: `ci_check:` split into steps, `auto` read from the GitHub workflow, the timeout setting;
- running: stops at the first red step, bounded by a timeout, excerpt keeps the errors;
- landing (`service.commit_owned(ci_gate=True)`): a red run refuses the merge and keeps the card; the check runs on the
  card merged onto the CURRENT integration tip, so a combination that is only red together is caught;
- the factory's `_lane_land` journals the refusal, comments on the card, and tries again only when the tip moved;
- the hand-off gate (`verify.run(ci=True)`) vetoes a red CI check and spends nothing on work that is already red.
"""
import json
import os
import subprocess
import time
from pathlib import Path

import pytest

from plangraph import cigate, factory, journal, service, verify

P = "Projects/Demo/Plan.md"

PLAN = """---
type: plan
repo: {repo}
workspace: worktrees:factory
commit_on_accept: true
flow: lane
reviewer: reviewer
board: demo
{extra}---
# Demo

## Mine
id:: mine
code:: a.txt
worktree:: {wt}
accept:: run: true
"""

# the fake project's CI: lint fails when any file holds the word BAD; the "test" fails when a.txt and b.txt are both
# changed to say ONE (the pair is only red together)
LINT = "! grep -rl BAD --include='*.txt' ."
TEST = "! (grep -q ONE a.txt && grep -q ONE b.txt)"


def git(d, *a, check=True):
    r = subprocess.run(["git", "-C", str(d), "-c", "user.email=t@t", "-c", "user.name=t", *a],
                       capture_output=True, text=True)
    assert not check or r.returncode == 0, (a, r.stderr)
    return r.stdout.strip()


@pytest.fixture()
def env(tmp_path, monkeypatch):
    for k, v in {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t",
                 "GIT_COMMITTER_EMAIL": "t@t"}.items():
        monkeypatch.setenv(k, v)
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "master")
    (repo / "a.txt").write_text("A\n")
    (repo / "b.txt").write_text("B\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "init")
    factory_wt = tmp_path / "factory"            # the integration branch lives in its own worktree
    git(repo, "worktree", "add", "-q", "-b", "factory", factory_wt)
    vault = tmp_path / "vault"
    (vault / "Projects" / "Demo").mkdir(parents=True)
    monkeypatch.setenv("PLANGRAPH_JOURNAL_DIR", str(tmp_path / "j"))
    monkeypatch.setattr(service, "VAULT", vault)

    def card(name="mine"):
        wt = tmp_path / f"wt-{name}"
        git(repo, "worktree", "add", "-q", "-b", f"plangraph/t/{name}", wt, "factory")
        return wt

    def plan(wt, ci="", extra=""):
        extra = (f"ci_check: {ci}\n" if ci else "") + extra
        (vault / P).write_text(PLAN.format(repo=repo, wt=wt, extra=extra))

    return type("E", (), {"tmp": tmp_path, "repo": repo, "factory": factory_wt, "vault": vault, "card": staticmethod(card),
                          "plan": staticmethod(plan)})()


def tip(env):
    return git(env.repo, "rev-parse", "factory")


def throwaways(env):
    return [w for w in git(env.repo, "worktree", "list").splitlines() if "/_ci/" in w]


# ---- config ----------------------------------------------------------------------------------

def test_steps_split_on_and_and_command_is_the_frontmatter_line():
    assert cigate.steps("pnpm lint && pnpm typecheck  &&  pnpm test") == ["pnpm lint", "pnpm typecheck", "pnpm test"]
    assert cigate.steps("") == []
    assert cigate.steps("! (a && b) && c") == ["! (a && b)", "c"]
    assert cigate.steps("echo 'x && y' && { p && q; } && echo \"a && b\"") == ["echo 'x && y'", "{ p && q; }", 'echo "a && b"']
    assert cigate.steps("a && ") == ["a"]
    assert cigate.command({"ci_check": " a && b "}) == "a && b"
    assert cigate.command({}) == ""


def test_timeout_setting_falls_back_to_the_default():
    assert cigate.timeout_of({"ci_check_timeout": "90"}) == 90.0
    for bad in ("", "soon", "0", "-5"):
        assert cigate.timeout_of({"ci_check_timeout": bad}) == cigate.DEFAULT_TIMEOUT


WORKFLOW = """name: CI
on: [push]
jobs:
  checks:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - name: Enable Corepack
        run: corepack enable
      - name: Install dependencies
        run: pnpm install --frozen-lockfile
      - name: Lint
        run: pnpm lint
      - name: Typecheck
        run: pnpm typecheck
      - name: Test
        run: pnpm test
  phone-e2e:
    needs: checks
    runs-on: ubuntu-latest
    steps:
      - run: pnpm exec playwright install --with-deps chromium
      - run: CI=1 pnpm exec playwright test e2e/office-shell-phone.spec.ts
"""


def test_auto_reads_the_workflow_and_leaves_out_installs_and_the_e2e_job(env):
    wf = env.repo / ".github" / "workflows"
    wf.mkdir(parents=True)
    (wf / "ci.yml").write_text(WORKFLOW)
    git(env.repo, "add", "-A")
    git(env.repo, "commit", "-qm", "ci")
    assert cigate.derive_from_workflow(str(env.repo)) == "pnpm lint && pnpm typecheck && pnpm test"
    assert cigate.command({"ci_check": "auto"}, str(env.repo)) == "pnpm lint && pnpm typecheck && pnpm test"
    # read from git at the ref, not the working tree
    (wf / "ci.yml").write_text(WORKFLOW.replace("pnpm test", "pnpm nope"))
    assert cigate.derive_from_workflow(str(env.repo), "HEAD").endswith("pnpm test")


def _commit_workflow(env, text, where=None):
    where = where or env.repo
    wf = Path(where) / ".github" / "workflows"
    wf.mkdir(parents=True, exist_ok=True)
    (wf / "ci.yml").write_text(text)
    git(where, "add", "-A")
    git(where, "commit", "-qm", "ci")


def test_auto_on_plangraphs_own_ci_keeps_only_tests_and_names_what_it_skipped(env):
    own = Path(__file__).resolve().parent.parent / ".github" / "workflows" / "ci.yml"
    _commit_workflow(env, own.read_text())
    cmd, skipped = cigate.plan_command({"ci_check": "auto"}, str(env.repo))
    assert cmd == 'python -m pytest -q -p no:warnings -m "not live" && (cd web && npm run typecheck) && (cd web && npm test)'
    for bad in ("git config", "pip install", "python -m build", "<<", "heredoc", "global"):
        assert bad not in cmd
    joined = "\n".join(skipped)
    assert "git config --global user.name" in joined and "pip install -e" in joined and "python -m build" in joined
    assert "multi-line script" in joined and "npm run build" in joined
    assert "import glob" not in joined and "assert" not in joined      # the heredoc body is never run or split up
    assert cigate.command({"ci_check": "auto"}, str(env.repo)) == cmd


NODE_WORKFLOW = """name: CI
on: [push]
jobs:
  test:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-node@v4
      - run: npm ci
      - run: npm run lint
      - run: npx tsc --noEmit
      - run: npm test
      - run: npm run build
      - run: echo "::notice::done"
      - run: curl -fsSL https://example.com/x.sh | sh
      - run: |
          npm run lint
          if [ -f x ]; then npm test; fi
  deploy:
    needs: test
    steps:
      - run: npm run deploy
"""


def test_auto_on_a_typical_node_workflow(env):
    _commit_workflow(env, NODE_WORKFLOW)
    cmd, skipped = cigate.plan_command({"ci_check": "auto"}, str(env.repo))
    assert cmd == "npm run lint && npx tsc --noEmit && npm test"
    text = "\n".join(skipped)
    assert "npm run build" in text and "echo" in text and "curl" in text and "multi-line script" in text
    assert "npm ci" not in text and "deploy" not in text           # installs are the plan's setup:, deploy is behind needs:


def test_auto_never_emits_global_config_or_installs(env):
    _commit_workflow(env, "on: [push]\njobs:\n  t:\n    steps:\n"
                          "      - run: git config --global user.name x && pytest\n"
                          "      - run: pytest -q && pip install foo\n"
                          "      - run: pytest -q\n"
                          "      - run: ruff check .\n")
    cmd, skipped = cigate.plan_command({"ci_check": "auto"}, str(env.repo))
    assert cmd == "pytest -q && ruff check ."
    assert len(skipped) == 2


def test_ci_check_is_off_unless_the_plan_sets_it(env):
    assert not cigate.declared({}) and not cigate.declared({"ci_check": "off"}) and not cigate.declared({"ci_check": " "})
    assert cigate.declared({"ci_check": "auto"}) and cigate.declared({"ci_check": "pytest"})
    assert cigate.command({"ci_check": "off"}, str(env.repo)) == ""
    _commit_workflow(env, "on: [push]\njobs:\n  t:\n    steps:\n      - run: pytest\n")
    assert cigate.command({}, str(env.repo)) == ""                 # no ci_check line, no check, even with a workflow


def test_the_skipped_steps_reach_the_run_result_and_the_report(env):
    _commit_workflow(env, "on: [push]\njobs:\n  t:\n    steps:\n      - run: git config --global user.name x\n"
                          "      - run: echo ok\n      - run: pytest --version\n", where=env.factory)
    wt = env.card("skipnote")
    env.plan(wt, ci="auto")
    plan = service.load_plan(env.vault, P)
    res = cigate.check_handoff(plan, str(wt))
    assert res is not None and res["auto_skipped"] and "git config --global" in res["auto_skipped"][0]
    assert "skipped 2 workflow steps" in cigate.skipped_note(res)


def test_auto_without_a_workflow_is_no_command(env):
    assert cigate.derive_from_workflow(str(env.repo)) == ""
    assert cigate.command({"ci_check": "auto"}, str(env.repo)) == ""


# ---- running ---------------------------------------------------------------------------------

def test_run_ci_green_runs_every_step(env):
    r = cigate.run_ci(str(env.repo), "echo one && echo two", 60)
    assert r["ok"] and [s["cmd"] for s in r["steps"]] == ["echo one", "echo two"] and "failed" not in r


def test_run_ci_stops_at_the_first_red_step_and_keeps_its_output(env):
    r = cigate.run_ci(str(env.repo), "echo lint ok && (echo 'src/x.ts'; echo '  3:1  error  no-any'; exit 2) && echo never", 60)
    assert not r["ok"] and [s["cmd"] for s in r["steps"]][-1].startswith("(echo")
    assert len(r["steps"]) == 2 and r["failed"]["exit"] == 2
    assert "no-any" in r["failed"]["excerpt"]
    assert "CI check failed at" in cigate.format_failure(r) and "(exit 2)" in cigate.format_failure(r)


def test_run_ci_is_bounded_by_the_timeout(env):
    t0 = time.monotonic()
    r = cigate.run_ci(str(env.repo), "sleep 30", 1.0)       # below MIN_STEP_SECONDS: not even started
    assert not r["ok"] and r["failed"]["timed_out"] and time.monotonic() - t0 < 5


def test_run_ci_kills_a_step_that_overruns(env, monkeypatch):
    monkeypatch.setattr(cigate, "MIN_STEP_SECONDS", 0.0)
    t0 = time.monotonic()
    r = cigate.run_ci(str(env.repo), "sleep 30", 1.5)
    assert not r["ok"] and r["failed"]["timed_out"] and r["failed"]["exit"] is None
    assert time.monotonic() - t0 < 10 and "timed out" in cigate.format_failure(r)


def test_run_ci_without_a_command_or_folder_is_an_error_not_a_pass(env):
    assert cigate.run_ci(str(env.repo), "", 5)["ok"] is False
    r = cigate.run_ci(str(env.tmp / "nope"), "true", 5)
    assert r["ok"] is False and "no working folder" in cigate.format_failure(r)


def test_run_ci_adds_the_user_bin_to_a_bare_path_and_sets_ci(env, monkeypatch):
    monkeypatch.setenv("PATH", "/usr/bin:/bin")
    r = cigate.run_ci(str(env.repo), 'echo "$CI|$PATH" > out.txt', 60)
    assert r["ok"]
    ci, path = (env.repo / "out.txt").read_text().strip().split("|", 1)
    assert ci == "1" and str(Path("~/.local/bin").expanduser()) in path.split(":")


def test_excerpt_keeps_short_logs_whole_and_picks_the_errors_from_long_ones():
    assert cigate.excerpt("a\n\x1b[31mred\x1b[0m\n") == "a\nred"
    noise = [f"line {i} fine" for i in range(900)]
    log = "\n".join(noise[:400] + ["/work/UploadButton.tsx", "  87:17  error  Cannot call impure function"] + noise[400:])
    out = cigate.excerpt(log, max_chars=800)
    assert "UploadButton.tsx" in out and "impure function" in out and len(out) <= 800 + 10
    assert "line 100 fine" not in out


# ---- landing: commit_owned(ci_gate=True) -----------------------------------------------------

def land(env, ci_gate=True):
    return service.commit_owned(P, "mine", ci_gate=ci_gate)


def test_green_ci_lands_and_the_throwaway_folder_is_gone(env):
    wt = env.card()
    env.plan(wt, ci=f"{LINT} && {TEST}")
    (wt / "a.txt").write_text("A2\n")
    assert isinstance(land(env), str)
    assert git(env.repo, "log", "-1", "--format=%s", "factory") == "Mine"
    assert throwaways(env) == [] and not (env.tmp / ".plangraph-worktrees" / "_ci").exists()


def test_red_ci_refuses_the_merge_and_keeps_the_card(env):
    wt = env.card()
    env.plan(wt, ci=f"{LINT} && {TEST}")
    (wt / "a.txt").write_text("BAD\n")
    before = tip(env)
    r = land(env)
    assert isinstance(r, dict) and r["ci"]["failed"]["cmd"] == LINT
    assert "CI check failed at" in r["error"] and "a.txt" in r["error"]
    assert tip(env) == before and wt.exists()                                    # nothing merged, work kept
    assert git(env.repo, "rev-parse", "--verify", "-q", "plangraph/t/mine", check=False)
    assert r["ci_base"] == before[:12] and throwaways(env) == []


def test_ci_runs_on_the_card_merged_onto_the_current_tip(env):
    """Card and integration are each green alone; together they are red. Only a check on the MERGE sees it."""
    wt = env.card()                                   # forked before the integration moved
    (env.factory / "b.txt").write_text("ONE\n")       # integration moves on: b.txt now says ONE
    git(env.factory, "add", "-A")
    git(env.factory, "commit", "-qm", "other card landed")
    env.plan(wt, ci=f"{LINT} && {TEST}")
    (wt / "a.txt").write_text("ONE\n")                # on its own the card is fine (b.txt is still B there)
    before = tip(env)
    r = land(env)
    assert isinstance(r, dict) and r["ci"]["failed"]["cmd"] == TEST
    assert tip(env) == before and r["ci_base"] == before[:12]


def test_no_ci_check_means_no_run_and_no_change(env, monkeypatch):
    wt = env.card()
    env.plan(wt)                                                         # no ci_check:
    monkeypatch.setattr(cigate, "run_ci", lambda *a, **k: pytest.fail("ran CI without ci_check:"))
    (wt / "a.txt").write_text("BAD\n")
    assert isinstance(land(env), str)


def test_a_hand_accept_is_not_gated(env, monkeypatch):
    wt = env.card()
    env.plan(wt, ci=LINT)
    (wt / "a.txt").write_text("BAD\n")
    assert isinstance(land(env, ci_gate=False), str)                     # the owner's call stands
    assert git(env.repo, "log", "-1", "--format=%s", "factory") == "Mine"


def test_a_card_that_does_not_merge_cleanly_is_left_to_the_real_merge(env):
    wt = env.card()
    (env.factory / "a.txt").write_text("OTHER\n")
    git(env.factory, "add", "-A")
    git(env.factory, "commit", "-qm", "conflicting")
    env.plan(wt, ci=LINT)
    (wt / "a.txt").write_text("MINE\n")
    r = land(env)
    assert isinstance(r, dict) and "conflict" in r["error"].lower() and "ci" not in r      # the usual conflict error
    assert throwaways(env) == []


def test_a_failing_setup_in_the_test_folder_is_a_red_not_a_pass(env):
    wt = env.card()
    env.plan(wt, ci="true", extra="setup: exit 4\n")
    (wt / "a.txt").write_text("A2\n")
    r = land(env)
    assert isinstance(r, dict) and r["ci"]["error"].startswith("the plan's setup command failed")
    assert throwaways(env) == []


def test_setup_runs_in_the_test_folder_before_the_checks(env):
    wt = env.card()
    env.plan(wt, ci="test -f installed.flag", extra="setup: touch installed.flag\n")
    (wt / "a.txt").write_text("A2\n")
    assert isinstance(land(env), str)


# ---- the factory's landing --------------------------------------------------------------------

class Node:
    id = "mine"

    def f(self, k):
        return {"card": "t_card0001"}.get(k, "")


def test_lane_land_journals_the_refusal_comments_on_the_card_and_retries_only_when_the_tip_moves(env, monkeypatch):
    wt = env.card()
    env.plan(wt, ci=LINT)
    (wt / "a.txt").write_text("BAD\n")
    said = []
    monkeypatch.setattr(factory, "_kanban", lambda board, *a: said.append((board, a)) or (True, ""))
    out = factory._lane_land(P, Node(), "t_card0001", {"tier": "T0", "action": "land"}, {"summary": "s"}, 7, str(wt))
    assert out["did"] == "land failed" and out["ci"] is True
    # the failing step reached the card thread
    board, args = said[0]
    assert board == "demo" and args[0] == "comment" and args[1] == "t_card0001" and "CI CHECK RED AT LANDING" in args[2]
    assert LINT in args[2]
    ev = [e for e in journal.read_entries(P) if e.get("kind") == "factory.land_failed"][-1]
    assert ev["ci"] is True and ev["ci_base"] == tip(env)[:12] and "CI check failed" in ev["error"]
    assert git(env.repo, "log", "-1", "--format=%s", "factory") != "Mine"
    plan = service.load_plan(service.VAULT, P)
    assert factory._ci_base_moved(plan, ev) is False                     # same tip: not retried
    (env.factory / "c.txt").write_text("moved\n")
    git(env.factory, "add", "-A")
    git(env.factory, "commit", "-qm", "integration moved")
    assert factory._ci_base_moved(plan, ev) is True                      # new tip: tried again
    assert factory._ci_base_moved(plan, {"error": "a plain conflict"}) is False


# ---- the hand-off gate (verify.run) ------------------------------------------------------------

def gate_plan(env, ci, accept="run: true"):
    wt = env.card()
    (env.vault / P).write_text(PLAN.format(repo=env.repo, wt=wt, extra=f"ci_check: {ci}\n").replace("run: true", accept))
    return wt


def test_handoff_ci_red_blocks_the_report_and_names_the_step(env):
    wt = gate_plan(env, LINT)
    (wt / "a.txt").write_text("BAD\n")
    rep = verify.run(P, "mine", journal_result=False, handoff=True, ci=True)
    assert rep["ok"] is False and rep["ci"]["failed"]["cmd"] == LINT and "CI check FAILED" in rep["summary"]
    text = verify.format_report(rep)
    assert text.startswith("FAIL") and "CI check failed at" in text and "a.txt" in text
    assert any(f["code"] == "ci_red" for f in rep["findings"])


def test_handoff_ci_green_passes_and_is_reported(env):
    wt = gate_plan(env, f"{LINT} && {TEST}")
    (wt / "a.txt").write_text("A2\n")
    rep = verify.run(P, "mine", journal_result=False, handoff=True, ci=True)
    assert rep["ok"] is True and rep["ci"]["ok"] is True and "CI check passed" in rep["summary"]
    assert "CI check: " in verify.format_report(rep)


def test_handoff_without_the_flag_or_the_plan_line_runs_nothing(env, monkeypatch):
    monkeypatch.setattr(cigate, "run_ci", lambda *a, **k: pytest.fail("CI ran"))
    wt = gate_plan(env, LINT)
    (wt / "a.txt").write_text("BAD\n")
    assert "ci" not in verify.run(P, "mine", journal_result=False, handoff=True)         # recheck, CLI: not gated
    (env.vault / P).write_text(PLAN.format(repo=env.repo, wt=wt, extra=""))
    assert "ci" not in verify.run(P, "mine", journal_result=False, handoff=True, ci=True)


def test_handoff_does_not_spend_the_ci_run_on_work_that_is_already_red(env, monkeypatch):
    monkeypatch.setattr(cigate, "run_ci", lambda *a, **k: pytest.fail("CI ran on red work"))
    wt = gate_plan(env, LINT, accept="run: false")
    rep = verify.run(P, "mine", journal_result=False, handoff=True, ci=True)
    assert rep["ok"] is False and "ci" not in rep


def test_handoff_deadline_caps_the_ci_budget(env, monkeypatch):
    seen = []
    monkeypatch.setattr(cigate, "run_ci", lambda cwd, cmd, timeout=0: seen.append(timeout) or {"ok": True, "cmd": cmd, "dur": 0})
    wt = gate_plan(env, LINT)
    (wt / "a.txt").write_text("A2\n")
    verify.run(P, "mine", journal_result=False, handoff=True, ci=True, ci_deadline=time.monotonic() + 40)
    assert 0 < seen[0] <= 40 and seen[0] < cigate.DEFAULT_TIMEOUT


def test_gate_entry_point_reads_the_budget_the_plugin_hands_over(env, monkeypatch):
    wt = gate_plan(env, LINT)
    (wt / "a.txt").write_text("BAD\n")
    monkeypatch.setenv("PLANGRAPH_GATE_BUDGET", "120")
    g = verify.gate(P, "mine", str(wt))
    assert g["lane"] and g["ok"] is False and "CI check failed at" in g["text"]


def test_the_plugin_tells_verify_how_long_it_may_take(env, monkeypatch):
    import importlib.util
    spec = importlib.util.spec_from_file_location("gate_under_test", Path(__file__).resolve().parent.parent
                                                  / "hermes" / "plugins" / "plangraph-gate" / "__init__.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    seen = {}

    class Done:
        pid, returncode = 1, 0

        def communicate(self, input=None, timeout=None):
            return json.dumps({"lane": False}), ""

    def fake_popen(cmd, **kw):
        seen.update(kw["env"])
        return Done()
    monkeypatch.setattr(mod.subprocess, "Popen", fake_popen)
    monkeypatch.setenv("PLANGRAPH_GATE_TIMEOUT", "500")
    monkeypatch.setattr(mod, "_hook_timeout", lambda: 600.0)
    mod._run_gate("P.md", "n", "")
    assert float(seen["PLANGRAPH_GATE_BUDGET"]) == mod._timeout() == 500.0
