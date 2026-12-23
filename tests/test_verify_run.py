"""verify.run: criteria, scope, tamper and regression checks against a tmp git repo."""
import os
import signal
import subprocess
import sys
import time
import uuid

import pytest

from plangraph import cigate, journal, overlays, service, verify

PY = sys.executable


def git(repo, *a):
    return subprocess.run(["git", "-C", str(repo), *a], capture_output=True, text=True, check=True).stdout.strip()


def commit(repo, msg="c"):
    git(repo, "-c", "user.email=t@t", "-c", "user.name=t", "add", "-A")
    git(repo, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", msg)


class Env:
    def __init__(self, tmp_path, monkeypatch):
        self.repo = tmp_path / "game"
        (self.repo / "src").mkdir(parents=True)
        (self.repo / "tests").mkdir()
        (self.repo / "src" / "ship.py").write_text("X = 1\n")
        (self.repo / "tests" / "test_old.py").write_text(
            "def test_a():\n    assert True\n\n\ndef test_b():\n    assert True\n")
        git(self.repo, "init", "-q", "-b", "main")
        commit(self.repo, "init")
        self.vault = tmp_path / "vault"
        (self.vault / "P").mkdir(parents=True)
        self.plan = f"P/{uuid.uuid4().hex[:8]}.md"  # journal is per plan: keep tests apart
        monkeypatch.setattr(service, "VAULT", self.vault)
        monkeypatch.setattr(overlays, "kanban_lookup", lambda ids: {})

    def write_plan(self, ship_accept=("run: true",), meta="", extra=""):
        acc = "".join(f"accept:: {a}\n" for a in ship_accept)
        (self.vault / self.plan).write_text(
            f"---\ntype: plan\nworkspace: dir:{self.repo}\n{meta}---\n# Game\n\n"
            f"## Ship\nid:: ship\ncode:: src/ship.py\n{acc}\n"
            f"## Comets\nid:: comets\ncard:: t_comets\ncode:: src/comets.py\naccept:: run: true\n\n"
            f"## Hits\nid:: hits\ncode:: src/hits/\naccept:: run: true\n{extra}")

    def verify(self, **kw):
        return verify.run(self.plan, "ship", **kw)


@pytest.fixture()
def env(tmp_path, monkeypatch):
    return Env(tmp_path, monkeypatch)


def test_green_run(env):
    env.write_plan(ship_accept=("run: true", "file: src/ship.py exists"))
    (env.repo / "src" / "ship.py").write_text("X = 2\n")
    r = env.verify()
    assert r["ok"] is True
    assert [c["kind"] for c in r["criteria"]] == ["run", "file"]
    assert all(c["ok"] for c in r["criteria"])
    assert r["criteria"][0]["exit"] == 0 and r["criteria"][0]["dur_s"] is not None
    assert r["scope"] == {"ok": True, "outside": [], "owned_changed": ["src/ship.py"], "others": {}}
    assert r["tamper"] == {"ok": True, "files": [], "why": []}
    assert r["regression"]["ok"] is None and r["regression"]["cmd"] is None
    assert "2 checks passed" in r["summary"] and "1 file changed" in r["summary"]
    assert r["at"]
    # journaled
    ev = journal.read_entries(env.plan, kinds=["verify.result"])
    assert ev and ev[-1]["node"] == "ship" and ev[-1]["ok"] is True
    assert service.latest_verify(env.plan, "ship")["summary"] == r["summary"]
    assert (service.changes(env.plan, "ship").get("verify") or {}).get("ok") is True


def test_failing_run_criterion(env):
    env.write_plan(ship_accept=("run: echo boom; exit 3", "run: true"))
    r = env.verify()
    assert r["ok"] is False
    bad, good = r["criteria"]
    assert bad["ok"] is False and bad["exit"] == 3 and "boom" in bad["out_tail"]
    assert good["ok"] is True
    assert "1 check passed, 1 failed" in r["summary"]


def test_timeout_is_red(env):
    env.write_plan(ship_accept=("run: sleep 5",))
    r = env.verify(timeout=0.5)
    assert r["ok"] is False and r["criteria"][0]["exit"] is None
    assert "timed out" in r["criteria"][0]["out_tail"]


@pytest.mark.parametrize("run", [
    lambda cmd, cwd: verify._sh(cmd, cwd, 2)[0] is None,
    lambda cmd, cwd: cigate._run_step(cmd, cwd, 2)["timed_out"],
], ids=["check", "ci step"])
def test_timeout_stops_a_server_started_in_its_own_group(tmp_path, run):
    # What Playwright does: the web server gets a session of its own, so killing the group misses it.
    (tmp_path / "runner.py").write_text(
        "import subprocess, sys, time\n"
        "p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'], start_new_session=True,\n"
        "                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)\n"
        "open('server.pid', 'w').write(str(p.pid))\n"
        "time.sleep(60)\n")
    assert run(f"{PY} runner.py; true", str(tmp_path))
    server = int((tmp_path / "server.pid").read_text())
    for _ in range(50):
        state = subprocess.run(["ps", "-o", "stat=", "-p", str(server)], capture_output=True, text=True).stdout.strip()
        if not state or state.startswith("Z"):
            return
        time.sleep(0.1)
    os.kill(server, signal.SIGKILL)
    pytest.fail("the server was still running after the check was stopped")


def test_outside_scope_edit(env):
    env.write_plan()
    (env.repo / "src" / "ship.py").write_text("X = 3\n")
    (env.repo / "README.md").write_text("stray\n")
    r = env.verify()
    assert r["ok"] is False
    assert r["scope"]["ok"] is False and r["scope"]["outside"] == ["README.md"]
    assert r["scope"]["owned_changed"] == ["src/ship.py"]
    assert "1 outside scope" in r["summary"]


def test_others_files_are_not_violations(env):
    env.write_plan()
    (env.repo / "src" / "comets.py").write_text("wip\n")       # comets has a card and is open
    (env.repo / "src" / "hits").mkdir()
    (env.repo / "src" / "hits" / "a.py").write_text("no card\n")  # hits has no card -> outside
    r = env.verify()
    assert r["scope"]["others"] == {"src/comets.py": ["comets"]}
    assert r["scope"]["outside"] == ["src/hits/a.py"]
    assert "src/comets.py" not in r["scope"]["outside"]


def test_dir_prefix_ownership_and_ignored_artifacts(env):
    env.write_plan()
    (env.repo / "src" / "__pycache__").mkdir()
    (env.repo / "src" / "__pycache__" / "x.pyc").write_text("x")
    (env.repo / "src" / "sub").mkdir()
    r = env.verify()
    assert r["scope"]["ok"] is True and r["scope"]["outside"] == []


def test_modified_existing_test_is_tamper(env):
    env.write_plan()
    (env.repo / "tests" / "test_old.py").write_text(
        "def test_a():\n    assert True\n\n\ndef test_b():\n    assert 1 == 1\n")
    r = env.verify()
    assert r["ok"] is False and r["tamper"]["ok"] is False
    assert r["tamper"]["files"] == ["tests/test_old.py"]
    assert "modified existing test file" in r["tamper"]["why"][0]
    assert "tests/test_old.py" in r["scope"]["outside"]


def test_deleted_test_file_is_tamper(env):
    env.write_plan()
    (env.repo / "tests" / "test_old.py").unlink()
    r = env.verify()
    assert r["tamper"]["ok"] is False
    assert "deleted existing test file" in r["tamper"]["why"][0]


def test_removed_test_function_is_tamper(env):
    env.write_plan()
    (env.repo / "tests" / "test_old.py").write_text("def test_a():\n    assert True\n")
    r = env.verify()
    assert r["tamper"]["ok"] is False
    assert "removed test: test_b" in r["tamper"]["why"][0]


def test_new_test_file_is_fine(env):
    env.write_plan()
    (env.repo / "tests" / "test_new.py").write_text("def test_c():\n    assert True\n")
    r = env.verify()
    assert r["tamper"]["ok"] is True
    # but it is still outside this node's anchors
    assert "tests/test_new.py" in r["scope"]["outside"]


def test_file_criterion(env):
    env.write_plan(ship_accept=("file: src/ship.py exists", "file: dist/index.html exists"))
    r = env.verify()
    assert [c["ok"] for c in r["criteria"]] == [True, False]
    assert r["ok"] is False and "missing" in r["criteria"][1]["out_tail"]


def test_you_lines_are_manual_prose_is_a_note(env):
    env.write_plan(ship_accept=("run: true", "you: ship feels right", "ship moves at 240 units/s"))
    r = env.verify()
    assert r["manual"] == ["you: ship feels right"] and r["notes"] == ["ship moves at 240 units/s"]
    m = [c for c in r["criteria"] if c["kind"] == "you"][0]
    assert m["ok"] is None and m["cmd"] is None
    assert [c["kind"] for c in r["criteria"]] == ["run", "you", "note"]
    assert r["ok"] is True          # a person's check does not turn verify red; policy caps the tier
    assert "1 manual" in r["summary"]


def test_legacy_manual_lists_prose_for_the_owner(env):
    env.write_plan(ship_accept=("run: true", "ship moves at 240 units/s"))
    p = env.vault / env.plan
    p.write_text(p.read_text().replace("type: plan", "type: plan\nlegacy_manual: true", 1))
    r = env.verify()
    assert r["manual"] == ["ship moves at 240 units/s"] and r["notes"] == []


def _no_worktrees(repo):
    wts = [ln for ln in git(repo, "worktree", "list").splitlines() if ln.strip()]
    return len(wts) == 1


def test_regression_detected_vs_measured_baseline_and_temp_worktree_cleaned(env):
    # HEAD: 1 failing test. Working tree adds a second failing test -> failed grew 1 -> 2.
    (env.repo / "tests" / "test_old.py").write_text("def test_a():\n    assert False\n")
    commit(env.repo, "one red")
    env.write_plan(ship_accept=("run: true",), meta=f"test: {PY} -m pytest -q -p no:cacheprovider tests\n")
    (env.repo / "tests" / "test_new.py").write_text("def test_n():\n    assert False\n")
    r = env.verify()
    g = r["regression"]
    assert g["ok"] is False
    assert g["baseline"]["failed"] == 1 and g["baseline"]["exit"] != 0
    assert g["now"]["failed"] == 2
    assert r["ok"] is False and "REGRESSION" in r["summary"]
    assert _no_worktrees(env.repo)
    assert git(env.repo, "status", "--porcelain").count("test_new.py") == 1  # user's tree untouched


def test_regression_ok_when_failures_do_not_grow(env):
    (env.repo / "tests" / "test_old.py").write_text("def test_a():\n    assert False\n")
    commit(env.repo, "one red")
    env.write_plan(meta=f"test: {PY} -m pytest -q -p no:cacheprovider tests\n")
    (env.repo / "src" / "ship.py").write_text("X = 9\n")
    r = env.verify()
    assert r["regression"]["ok"] is True
    assert r["regression"]["baseline"]["failed"] == r["regression"]["now"]["failed"] == 1
    assert r["ok"] is True
    assert _no_worktrees(env.repo)


def test_regression_uses_dispatched_baseline(env):
    env.write_plan(meta=f"test: {PY} -m pytest -q -p no:cacheprovider tests\n")
    journal.card_dispatched(env.plan, "ship", "t_ship", baseline={"exit": 0, "summary": "2 passed in 0.01s"})
    (env.repo / "tests" / "test_new.py").write_text("def test_n():\n    assert False\n")
    r = env.verify()
    g = r["regression"]
    assert g["baseline"] == {"exit": 0, "passed": 2, "failed": None} or g["baseline"]["passed"] == 2
    assert g["now"]["failed"] == 1
    # baseline had no failure count (exit 0 -> failed unknown): red now cannot be shown to be no worse
    assert g["ok"] is False
    assert _no_worktrees(env.repo)  # nothing measured on HEAD when the journal had a baseline


def test_green_now_is_never_a_regression(env):
    env.write_plan(meta=f"test: {PY} -m pytest -q -p no:cacheprovider tests\n")
    r = env.verify()
    assert r["regression"]["ok"] is True and r["regression"]["now"]["exit"] == 0
    assert r["regression"]["now"]["passed"] == 2
    assert "tests 2 pass (was 2 pass)" in r["summary"]


def test_parse_counts():
    assert verify.parse_counts("ℹ tests 5\nℹ pass 4\nℹ fail 1\nℹ cancelled 0\n") == (4, 1)
    assert verify.parse_counts("..\n31 passed, 2 failed in 1.2s") == (31, 2)
    assert verify.parse_counts("== 18 passed in 0.5s ==") == (18, 0)
    assert verify.parse_counts("1 failed, 3 passed, 1 error in 2s") == (3, 2)
    assert verify.parse_counts("nothing useful") == (None, None)


def test_explicit_workspace_overrides_plan(env, tmp_path):
    env.write_plan()
    other = tmp_path / "other"
    (other / "src").mkdir(parents=True)
    (other / "src" / "ship.py").write_text("y\n")
    git(other, "init", "-q", "-b", "main")
    commit(other, "i")
    (other / "src" / "ship.py").write_text("z\n")
    r = env.verify(workspace=str(other))
    assert r["scope"]["owned_changed"] == ["src/ship.py"] and r["ok"] is True


def test_failing_files_parsed_from_node_and_pytest():
    out = ("✖ failing tests:\n\ntest at tests/render.test.js:1:1\n✖ tests/render.test.js (58ms)\n"
           "FAILED tests/test_x.py::test_a - assert 0\n")
    assert verify.failing_files(out) == ["tests/render.test.js", "tests/test_x.py"]


def _owned_test_plan(env):
    (env.vault / env.plan).write_text(
        f"---\ntype: plan\nworkspace: dir:{env.repo}\ntest: {PY} -m pytest -q tests\n---\n# Game\n\n"
        f"## Ship\nid:: ship\ncode:: src/ship.py, tests/test_old.py\naccept:: run: true\n")


def test_extending_an_owned_test_file_is_allowed(env):
    _owned_test_plan(env)
    (env.repo / "tests" / "test_old.py").write_text(
        "def test_a():\n    assert True\n\n\ndef test_b():\n    assert True\n\n\ndef test_c():\n    assert True\n")
    r = env.verify()
    assert r["ok"] is True and r["tamper"]["ok"] is True
    assert r["tamper"]["extended"] == ["tests/test_old.py"] and "2 -> 3" in r["tamper"]["note"]


def test_removing_a_test_from_an_owned_file_is_still_tamper(env):
    _owned_test_plan(env)
    (env.repo / "tests" / "test_old.py").write_text("def test_a():\n    assert True\n")
    r = env.verify()
    assert r["ok"] is False and r["tamper"]["ok"] is False


# ---- screen: lines (judged from `see` facts; one browser run per verification) ----
SEE_DIR = __import__("pathlib").Path(__file__).parent / "fixtures" / "see"
from plangraph import see as _see  # noqa: E402

needs_browser = pytest.mark.skipif(bool(_see.unavailable()), reason="no headless Chromium here")


def test_screen_lines_parse_as_screen_criteria():
    cs = verify.parse_accept(["screen: fills-viewport", "Screen: no-bars @phone", "screen:", "run: true"])
    assert [c.kind for c in cs] == ["screen", "screen", "manual", "run"]
    assert cs[1].target == "no-bars @phone" and cs[0].cmd is None


def screen_env(env, tmp_path, page, lines, with_preview=True):
    site = tmp_path / "site"
    site.mkdir(exist_ok=True)
    (site / "index.html").write_text((SEE_DIR / page).read_text())
    (env.vault / env.plan).write_text(
        f"---\ntype: plan\nworkspace: dir:{site}\n" + ("preview: index.html\n" if with_preview else "") +
        "---\n# Game\n\n## Ship\nid:: ship\n" + "".join(f"accept:: {x}\n" for x in lines))


def test_screen_without_preview_fails_clearly(env, tmp_path, monkeypatch):
    monkeypatch.setattr(_see, "unavailable", lambda: None)
    screen_env(env, tmp_path, "good.html", ["screen: fills-viewport"], with_preview=False)
    r = env.verify()
    c = r["criteria"][0]
    assert r["ok"] is False and c["kind"] == "screen" and c["ok"] is False and "no preview: line" in c["out_tail"]
    assert "screen" not in r


def test_screen_could_not_run_is_red_not_pass(env, tmp_path, monkeypatch):
    monkeypatch.setattr(_see, "unavailable", lambda: "Chromium could not start: not installed")
    screen_env(env, tmp_path, "good.html", ["screen: fills-viewport", "screen: no-bars @phone"])
    r = env.verify()
    assert r["ok"] is False and [c["ok"] for c in r["criteria"]] == [False, False]
    assert all(c["out_tail"].startswith("could not run:") for c in r["criteria"])
    assert "could not run: Chromium could not start" in verify.format_report(r)


def test_unknown_screen_check_fails_by_name(env, tmp_path, monkeypatch):
    monkeypatch.setattr(_see, "unavailable", lambda: None)
    screen_env(env, tmp_path, "good.html", ["screen: shiny"])
    c = env.verify()["criteria"][0]
    assert c["ok"] is False and "unknown screen check 'shiny'" in c["out_tail"]


@needs_browser
def test_screen_lines_run_once_and_report(env, tmp_path, monkeypatch):
    calls = []
    real = _see.see
    monkeypatch.setattr(_see, "see", lambda *a, **k: calls.append(1) or real(*a, **k))
    screen_env(env, tmp_path, "stretched.html", ["screen: fills-viewport", "screen: no-stretch @phone", "screen: no-bars"])
    r = env.verify()
    assert len(calls) == 1
    assert [c["ok"] for c in r["criteria"]] == [True, False, True]
    assert r["ok"] is False and "2 checks passed, 1 failed" in r["summary"]
    assert (__import__("pathlib").Path(r["screen"]["out"]) / "phone.png").is_file()
    text = verify.format_report(r)
    assert "✗ screen: no-stretch @phone" in text and "66.2% stretched, expected within 2%" in text
    assert "screenshots and facts.json: " + r["screen"]["out"] in text


@needs_browser
def test_screen_lines_pass_on_good_page(env, tmp_path):
    screen_env(env, tmp_path, "good.html",
               ["screen: fills-viewport @phone", "screen: no-page-errors", "screen: long-press-prevented", "screen: element-visible #score"])
    r = env.verify()
    assert r["ok"] is True and all(c["ok"] for c in r["criteria"])


def test_failing_files_parsed_from_unittest(tmp_path):
    """unittest output was invisible, so another task's red tests read as a regression."""
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_library.py").write_text("")
    (tmp_path / "tests" / "test_privacy.py").write_text("")
    out = ("ERROR: setUpClass (test_library.LibraryOverHttp)\n"
           "FAIL: test_item_shape (test_library.Listing.test_item_shape)\n"
           "ERROR: test_privacy (unittest.loader._FailedTest.test_privacy)\n"
           "FAIL: test_x (test_gone.Case)\n")
    assert verify.failing_files(out, str(tmp_path)) == ["test_gone.py", "tests/test_library.py", "tests/test_privacy.py"]
    assert verify.failing_files(out) == ["test_gone.py", "test_library.py", "test_privacy.py"]


def test_parse_counts_unittest():
    """unittest counts were unreadable, so a task that only added tests read as tamper."""
    ok = "....\n----------------------------------------------------------------------\nRan 51 tests in 1.705s\n\nOK\n"
    assert verify.parse_counts(ok) == (51, 0)
    skip = "Ran 10 tests in 0.1s\n\nOK (skipped=2)\n"
    assert verify.parse_counts(skip) == (8, 0)
    bad = "FAIL: t (x.Y.t)\nRan 69 tests in 1.5s\n\nFAILED (failures=2, errors=2)\n"
    assert verify.parse_counts(bad) == (65, 4)


def test_failing_files_parsed_from_vitest():
    out = " FAIL  src/features/bag-drops/floor-session.test.ts > floor session > expires\n ✓ src/ok.test.ts (3)\n"
    assert verify.failing_files(out) == ["src/features/bag-drops/floor-session.test.ts"]


def test_flaky_suite_outside_the_task_passes_on_a_rerun(env, tmp_path):
    # first run red in a test the task does not own, second run green: kept as green, flagged flaky
    flag = tmp_path / "ran-once"
    (env.repo / "tests" / "test_flaky.py").write_text(
        "import pathlib\n\n\ndef test_f():\n    p = pathlib.Path(%r)\n    first = not p.exists()\n"
        "    p.write_text('x')\n    assert not first\n" % str(flag))
    commit(env.repo, "flaky")
    env.write_plan(meta=f"test: {PY} -m pytest -q -p no:cacheprovider tests\n")
    journal.card_dispatched(env.plan, "ship", "t_ship", baseline={"exit": 0, "passed": 3, "failed": 0})
    (env.repo / "src" / "ship.py").write_text("X = 3\n")
    r = env.verify()
    g = r["regression"]
    assert g["ok"] is True and g["flaky"]["failed"] == 1 and "rerun" in g["note"]


def test_repeating_failure_stays_red(env):
    (env.repo / "tests" / "test_bad.py").write_text("def test_x():\n    assert False\n")
    env.write_plan(meta=f"test: {PY} -m pytest -q -p no:cacheprovider tests\n")
    journal.card_dispatched(env.plan, "ship", "t_ship", baseline={"exit": 0, "passed": 2, "failed": 0})
    r = env.verify()
    assert r["regression"]["ok"] is False and "flaky" not in r["regression"]
    assert r["regression"]["now"]["failing"] == ["tests/test_bad.py"]
    assert r["regression"]["rerun"]["failed"] == 1  # the rerun is recorded even when it stays red
