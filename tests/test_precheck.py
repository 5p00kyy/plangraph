"""A plan's `precheck:` frontmatter command runs in the card's worktree after the accept lines:
a non-zero exit fails verify with the command's last 20 lines as the reason (passed through
unchanged, never with the diff), so a trace is caught on the builder's own card before review.
A plan that does not set `precheck:` is untouched; a missing command is a plain failure.

`verify.run` also reads the card's own added lines itself and reports every one that cites the plan
under `traces`: the file, the line, and what to write instead.
"""
import json

import pytest

from plangraph import journal, service, verify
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


# ---- plan traces: the card's own added lines must stand on their own ---------------------------------
OTHER = "old-worker"      # a node of the fixture plan: long enough, and hyphenated, to count


def _phrase(*words):
    """The words of a phrase the trace check looks for, joined at run time: written this way the test
    file carries none of them itself and is never a trace of its own."""
    return " ".join(words)


def _write_plan(env, code="src/ship.py", meta=""):
    """The Env plan plus one more node (`OTHER`), so an id in a comment can name another task."""
    (env.vault / env.plan).write_text(
        f"---\ntype: plan\nworkspace: dir:{env.repo}\n{meta}---\n# Game\n\n"
        f"## Ship\nid:: ship\ncode:: {code}\naccept:: run: true\n\n"
        f"## Old worker\nid:: {OTHER}\ncode:: src/old.py\naccept:: run: true\n")


def test_a_comment_citing_another_task_is_a_finding(env):
    _write_plan(env)
    (env.repo / "src" / "ship.py").write_text(
        f"X = 1\n\n# left to the next task ({OTHER})\n# see also [{OTHER}]\n")
    r = env.verify()
    assert r["ok"] is False
    tr = r["traces"]
    assert tr["ok"] is False and tr["files"] == ["src/ship.py"] and tr["count"] == 2
    assert tr["reason"] == (f"src/ship.py:3: {verify.TRACE_MESSAGE}\n"
                            f"src/ship.py:4: {verify.TRACE_MESSAGE}")
    assert "plan traces found" in r["summary"]
    text = verify.format_report(r)
    assert "src/ship.py:3" in text and verify.TRACE_MESSAGE in text


def test_a_comment_saying_who_owns_a_file_is_a_finding(env):
    env.write_plan()
    (env.repo / "src" / "ship.py").write_text(
        f"X = 1\n\n# {_phrase('whoever', 'next', 'owns')} cli.py wires this in\n")
    r = env.verify()
    assert r["ok"] is False
    assert r["traces"]["reason"] == f"src/ship.py:3: {verify.TRACE_MESSAGE}"


def test_a_comment_with_the_tasks_own_id_is_a_finding(env):
    (env.vault / env.plan).write_text(
        f"---\ntype: plan\nworkspace: dir:{env.repo}\n---\n# Game\n\n"
        f"## Old worker\nid:: {OTHER}\ncode:: src/ship.py\naccept:: run: true\n")
    (env.repo / "src" / "ship.py").write_text(f"X = 1\n\n# {OTHER} leaves this to the next one\n")
    r = verify.run(env.plan, OTHER, journal_result=False)
    assert r["ok"] is False
    assert r["traces"]["reason"] == f"src/ship.py:3: {verify.TRACE_MESSAGE}"


def _write_task_named_like_its_file(env, code):
    (env.vault / env.plan).write_text(
        f"---\ntype: plan\nworkspace: dir:{env.repo}\n---\n# Game\n\n"
        f"## Old worker\nid:: {OTHER}\ncode:: {code}\naccept:: run: true\n\n"
        f"## Next one\nid:: next-one\ncode:: src/ship.py\naccept:: run: true\n")


@pytest.mark.parametrize("path", [f"src/{OTHER}.ts", f"tests/{OTHER}.test.ts", f"src/{OTHER}/start/route.ts"])
def test_a_task_may_write_the_name_of_a_file_it_owns(env, path):
    _write_task_named_like_its_file(env, path)
    f = env.repo / path
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(f'import {{ run }} from "../src/{OTHER}.ts";\n// Send the {OTHER} home.\n')
    r = verify.run(env.plan, OTHER, journal_result=False)
    assert "traces" not in r and r["ok"] is True, r["summary"]


def test_a_task_named_like_its_file_still_may_not_cite_the_plan(env):
    path = f"src/{OTHER}.ts"
    _write_task_named_like_its_file(env, path)
    (env.repo / path).write_text(
        f"// done in ({OTHER})\n// left to (next-one)\n// {_phrase('another', 'task', 'owns')} this\n")
    r = verify.run(env.plan, OTHER, journal_result=False)
    assert r["ok"] is False and r["traces"]["count"] == 3, r.get("traces")


def test_a_longer_file_name_holding_the_id_does_not_excuse_it(env):
    path = f"src/{OTHER}s.ts"
    _write_task_named_like_its_file(env, path)
    (env.repo / path).write_text(f"// {OTHER} leaves this to the next one\n")
    r = verify.run(env.plan, OTHER, journal_result=False)
    assert r["ok"] is False and r["traces"]["count"] == 1


def test_a_new_file_with_a_trace_is_a_finding(env):
    _write_plan(env, code="src/")
    (env.repo / "src" / "new.py").write_text(f"# {_phrase('another', 'task', 'owns')} this\n")
    r = env.verify()
    assert r["ok"] is False
    assert r["traces"]["reason"] == f"src/new.py:1: {verify.TRACE_MESSAGE}"


def test_a_card_with_no_plan_traces_is_untouched(env):
    _write_plan(env)
    (env.repo / "src" / "ship.py").write_text("X = 2\n")
    r = env.verify()
    assert r["ok"] is True
    assert "traces" not in r
    assert "traces" not in verify.format_report(r) and "traces" not in r["summary"]


def test_the_plans_own_words_without_an_id_are_not_a_finding(env):
    _write_plan(env)
    (env.repo / "src" / "ship.py").write_text(
        "X = 1\n\n# the node, the task and the plan all name this file\n")
    r = env.verify()
    assert "traces" not in r and r["ok"] is True


def test_a_markdown_file_citing_a_task_is_not_a_finding(env):
    _write_plan(env, code="src/")
    (env.repo / "src" / "notes.md").write_text(f"# Notes\n\nsee ({OTHER}) for how this works\n")
    r = env.verify()
    assert "traces" not in r and r["ok"] is True


def test_a_traced_line_in_a_generated_path_is_not_a_finding(env):
    # a rebuilt bundle (`generated:`) carries text the card never wrote and cannot fix in its Owns
    _write_plan(env, code="src/", meta="generated: dist\n")
    (env.repo / "dist" / "assets").mkdir(parents=True)
    (env.repo / "dist" / "assets" / "index-abc.js").write_text(
        f"// {_phrase('this', 'task', 'owns')} the bundle\n")
    r = env.verify()
    assert r["ok"] is True
    assert "traces" not in r and "traces" not in verify.format_report(r)
    assert r["scope"]["generated"] == ["dist/assets/index-abc.js"]   # skipped as generated, not traced


def test_a_trace_beside_a_generated_one_still_fails(env):
    _write_plan(env, code="src/", meta="generated: dist\n")
    (env.repo / "dist" / "assets").mkdir(parents=True)
    (env.repo / "dist" / "assets" / "index-abc.js").write_text(
        f"// {_phrase('this', 'task', 'owns')} the bundle\n")
    (env.repo / "src" / "ship.py").write_text(f"X = 1\n\n# see ({OTHER}) for how this works\n")
    r = env.verify()
    assert r["ok"] is False
    tr = r["traces"]
    assert tr["files"] == ["src/ship.py"] and tr["count"] == 1   # only the card's own file
    assert tr["reason"] == f"src/ship.py:3: {verify.TRACE_MESSAGE}"
    assert "dist/assets/index-abc.js" not in tr["reason"]


def test_an_old_line_citing_a_task_is_not_a_finding(env):
    _write_plan(env)
    (env.repo / "src" / "ship.py").write_text(f"X = 1  # ({OTHER}) was here first\n")
    commit(env.repo, "the id was already there")
    (env.repo / "src" / "ship.py").write_text(f"X = 1  # ({OTHER}) was here first\nY = 2\n")
    r = env.verify()
    assert "traces" not in r and r["ok"] is True


def test_ids_too_short_or_without_a_hyphen_are_ignored(env):
    env.write_plan()                       # ship, comets and hits: none of them looks like a task id
    (env.repo / "src" / "ship.py").write_text("X = 1\n\n# see (comets), (ship) and (hits)\n")
    r = env.verify()
    assert "traces" not in r and r["ok"] is True


def test_trace_hit_reads_brackets_the_own_id_and_the_phrases():
    hit = verify.trace_hit
    assert hit("x = 1  # (old-worker)", "", {"old-worker"}) is True
    assert hit("x = 1  # [old-worker]", "", {"old-worker"}) is True
    assert hit("x = 1  # old-worker", "", {"old-worker"}) is False            # another task needs brackets
    assert hit("x = 1  # old-worker", "old-worker", {"old-worker"}) is True   # the task's own id does not
    assert hit("# " + _phrase("this", "node", "owns") + " x", "", set()) is True
    assert hit("# the node, the task and the plan", "", set()) is False


def test_trace_ids_skips_short_and_hyphenless_ids(env):
    _write_plan(env)
    plan = service.load_plan(service.VAULT, env.plan)
    assert verify.trace_ids(plan, "ship") == {OTHER}