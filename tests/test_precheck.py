"""A plan's `precheck:` frontmatter command runs in the card's worktree after the accept lines:
a non-zero exit fails verify with the command's last 20 lines as the reason (passed through
unchanged, never with the diff), so a trace is caught on the builder's own card before review.
A plan that does not set `precheck:` is untouched; a missing command is a plain failure.
"""
import json

import pytest

from plangraph import journal, verify
from tests.test_verify_run import Env, commit  # noqa: F401  (the tmp git repo harness)

TRACE_LINES = [f"src/ship.py:{i}: private term 'Marlowe' (rule: no-names)" for i in range(1, 26)]


@pytest.fixture()
def env(tmp_path, monkeypatch):
    return Env(tmp_path, monkeypatch)


def _script(env, name, body):
    (env.repo / "scripts").mkdir(exist_ok=True)
    p = env.repo / "scripts" / name
    p.write_text(body)
    p.chmod(0o755)                                        # the precheck command is executed directly
    commit(env.repo, "precheck script")


# ---- the default: nothing changes for a plan that does not set precheck ---------------------------
def test_a_plan_without_precheck_is_untouched(env):
    env.write_plan()
    r = env.verify()
    assert r["ok"] is True
    assert "precheck" not in r
    assert "precheck" not in verify.format_report(r)
    assert "precheck" not in r["summary"]


# ---- a passing precheck keeps verify green --------------------------------------------------------
def test_a_passing_precheck_keeps_verify_green(env):
    _script(env, "ok.sh", "#!/bin/sh\necho all clear\nexit 0\n")
    env.write_plan(meta="precheck: scripts/ok.sh\n")
    r = env.verify()
    assert r["ok"] is True
    pc = r["precheck"]
    assert pc["cmd"] == "scripts/ok.sh" and pc["ok"] is True and pc["exit"] == 0
    assert set(pc) == {"cmd", "ok", "exit", "dur_s"}      # no reason carried when it passes
    assert "precheck" not in r["summary"]


# ---- a failing precheck fails verify with the command's last 20 lines ------------------------------
def test_a_failing_precheck_fails_verify_with_its_last_20_lines(env):
    (env.repo / "scripts").mkdir()
    (env.repo / "scripts" / "trace.out").write_text("\n".join(TRACE_LINES) + "\n")
    _script(env, "trace.sh", "#!/bin/sh\ncat scripts/trace.out\nexit 1\n")
    env.write_plan(meta="precheck: scripts/trace.sh\n")
    r = env.verify()
    assert r["ok"] is False
    pc = r["precheck"]
    assert pc["exit"] == 1 and pc["ok"] is False
    assert pc["reason"] == "\n".join(TRACE_LINES[-20:])   # the last 20 lines, unchanged
    assert TRACE_LINES[0] not in pc["reason"]             # ... and only the last 20
    assert "precheck FAILED" in r["summary"]
    text = verify.format_report(r)
    assert "\u2717 precheck: scripts/trace.sh (exit 1)" in text
    assert all(ln in text for ln in TRACE_LINES[-20:])    # the builder sees the reason


# ---- it runs in the card's worktree, with the worktree path as its only argument -------------------
def test_the_precheck_runs_in_the_worktree_with_the_path_as_its_only_argument(env):
    _script(env, "args.sh", "#!/bin/sh\necho \"pwd=$PWD args=$# first=$1\"\nexit 1\n")
    env.write_plan(meta="precheck: scripts/args.sh\n")
    r = env.verify()
    reason = r["precheck"]["reason"]
    assert r["ok"] is False
    assert f"args=1 first={env.repo}" in reason           # exactly one argument: the worktree path
    assert f"pwd={env.repo}" in reason                    # ... and it ran in the worktree


# ---- a missing precheck command is a plain failure, not a crash -------------------------------------
def test_a_missing_precheck_command_is_a_plain_failure(env):
    env.write_plan(meta="precheck: no-such-precheck-command-xyz\n")
    r = env.verify()                                      # must not raise
    assert r["ok"] is False
    pc = r["precheck"]
    assert pc["exit"] == 127                              # the shell's plain "not found" exit
    assert "no-such-precheck-command-xyz" in pc["reason"]


# ---- it runs under the same timeout as the accept lines ----------------------------------------------
def test_the_precheck_runs_under_the_same_timeout(env):
    _script(env, "slow.sh", "#!/bin/sh\nsleep 5\n")
    env.write_plan(meta="precheck: scripts/slow.sh\n")
    r = env.verify(timeout=0.5)
    assert r["ok"] is False
    assert r["precheck"]["exit"] is None                  # cut off, like a criterion
    assert "timed out" in r["precheck"]["reason"]
    assert "(timed out)" in verify.format_report(r)


# ---- the hand-off gate (verify with handoff=True) runs it too ----------------------------------------
def test_a_failing_precheck_fails_the_handoff_too(env):
    env.write_plan(meta="precheck: false\n")
    r = env.verify(handoff=True)
    assert r["ok"] is False
    assert r["precheck"]["ok"] is False and r["precheck"]["reason"] == ""
    assert "(no output)" in verify.format_report(r)


# ---- adversarial: the journal carries the precheck's own output, never the diff ----------------------
def test_the_journal_carries_the_precheck_output_and_never_the_diff(env):
    (env.repo / "scripts").mkdir()
    (env.repo / "scripts" / "trace.out").write_text(
        "src/ship.py:4: private term 'Marlowe' (rule: no-names)\n"
        "docs/notes.md:2: private term '/srv/u/private' (rule: no-home-paths)\n")
    _script(env, "trace.sh", "#!/bin/sh\ncat scripts/trace.out\nexit 1\n")
    env.write_plan(meta="precheck: scripts/trace.sh\n")
    (env.repo / "src" / "ship.py").write_text("X = 99\n")     # the card's own change
    r = env.verify()
    ev = journal.read_entries(env.plan, kinds=["verify.result"])[-1]
    assert ev["ok"] is False
    # the precheck's output passes through unchanged: the file:line and rule labels it printed, and
    # nothing beyond them is copied into the journal ...
    assert ev["report"]["precheck"]["reason"] == (
        "src/ship.py:4: private term 'Marlowe' (rule: no-names)\n"
        "docs/notes.md:2: private term '/srv/u/private' (rule: no-home-paths)")
    # ... and the engine never adds the diff (nor the changed line a diff would carry)
    blob = json.dumps(ev)
    assert "diff --git" not in blob
    assert "X = 99" not in blob


# ---- the reason tail is the last n lines, exactly ----------------------------------------------------
def test_reason_tail_is_the_last_n_lines_unchanged():
    f = verify._reason_tail
    lines = [f"line {i}" for i in range(25)]
    assert f("\n".join(lines), 20) == "\n".join(lines[5:])
    assert f("", 20) == "" and f(None, 20) == ""
    assert f("only two\nlines", 20) == "only two\nlines"
    assert f("trailing spaces kept \n", 5) == "trailing spaces kept "