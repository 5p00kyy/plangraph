"""runner: the loop that ticks every shadow/auto plan, and the per-plan lock inside factory.tick."""
import threading

import pytest

from plangraph import cli, factory, journal, runner, service


@pytest.fixture
def env(tmp_path, monkeypatch):
    """A scratch vault and a scratch journal (never the real ones)."""
    vault = tmp_path / "vault"
    (vault / "P").mkdir(parents=True)
    jdir = tmp_path / "journal"
    monkeypatch.setattr(service, "VAULT", vault)
    monkeypatch.setenv("PLANGRAPH_JOURNAL_DIR", str(jdir))
    ticked: list[str] = []
    monkeypatch.setattr(factory, "_tick", lambda rel: ticked.append(rel) or {"mode": "auto", "paused": False, "actions": []})

    class E:
        pass
    e = E()
    e.vault, e.jdir, e.ticked = vault, jdir, ticked

    def plan(name, autonomy="auto"):
        rel = f"P/{name}.md"
        (vault / rel).write_text(f"---\ntype: plan\nautonomy: {autonomy}\n---\n# {name}\n\n## Task\nid:: t\n")
        return rel
    e.plan = plan
    return e


def kinds(rel):
    return [journal.kind_of(x) for x in journal.read_entries(rel)]


# ------------------------------------------------------------------ the lock --
def test_two_concurrent_ticks_on_one_plan_only_one_runs(env, monkeypatch):
    rel = env.plan("a")
    inside, release = threading.Event(), threading.Event()
    runs: list[str] = []

    def slow(r):
        runs.append(r)
        inside.set()
        assert release.wait(10)
        return {"mode": "auto", "paused": False, "actions": []}
    monkeypatch.setattr(factory, "_tick", slow)

    first: dict = {}
    t = threading.Thread(target=lambda: first.update(factory.tick(rel)))
    t.start()
    assert inside.wait(10)
    second = factory.tick(rel)
    assert second == {"skipped": "another tick is running"}
    release.set()
    t.join(10)
    assert first["mode"] == "auto" and runs == [rel]           # the second never reached the state machine
    assert kinds(rel) == ["factory.skipped"]                   # and journaled nothing but the skip
    assert factory.tick(rel).get("mode") == "auto"             # the lock was let go: the next tick runs


def test_lock_is_per_plan_and_lives_next_to_the_journal(env, monkeypatch):
    a, b = env.plan("a"), env.plan("b")
    got: list = []
    inside, release = threading.Event(), threading.Event()

    def slow(r):
        if r == a:
            inside.set()
            release.wait(10)
        return {"mode": "auto", "actions": []}
    monkeypatch.setattr(factory, "_tick", slow)
    t = threading.Thread(target=lambda: factory.tick(a))
    t.start()
    assert inside.wait(10)
    got.append(factory.tick(b))                                # another plan is not blocked
    release.set()
    t.join(10)
    assert got == [{"mode": "auto", "actions": []}]
    assert (env.jdir / f"{journal.plan_file(a).stem}.lock").exists()


def test_a_tick_that_raises_lets_go_of_the_lock(env, monkeypatch):
    rel = env.plan("a")
    monkeypatch.setattr(factory, "_tick", lambda r: (_ for _ in ()).throw(RuntimeError("boom")))
    with pytest.raises(RuntimeError):
        factory.tick(rel)
    monkeypatch.setattr(factory, "_tick", lambda r: {"actions": []})
    assert factory.tick(rel) == {"actions": []}


# ---------------------------------------------------------------- the loop --
def test_a_raising_tick_logs_factory_error_and_the_next_plan_still_ticks(env, monkeypatch):
    a, b = env.plan("a"), env.plan("b")

    def tick(r):
        if r == a:
            raise ValueError("plan a is broken")
        env.ticked.append(r)
        return {"mode": "auto", "actions": []}
    monkeypatch.setattr(factory, "_tick", tick)
    res = {r["plan"]: r for r in runner.run_pass()}
    assert "ValueError: plan a is broken" in res[a]["error"]
    assert env.ticked == [b] and "result" in res[b]
    (err,) = journal.read_entries(a, ["factory.error"])
    assert "plan a is broken" in err["error"] and "Traceback" in err["traceback"] and err["actor"] == "runner"
    assert "ValueError" in err["traceback"].splitlines()[-1]
    assert journal.read_entries(b, ["factory.error"]) == []


def test_an_import_error_is_journaled_too(env, monkeypatch):
    a, b = env.plan("a"), env.plan("b")

    def broken():
        raise ImportError("No module named 'yaml'")
    monkeypatch.setattr(runner, "_factory", broken)
    res = runner.run_pass()
    assert [r["plan"] for r in res] == [a, b] and all("ImportError" in r["error"] for r in res)
    for rel in (a, b):
        (err,) = journal.read_entries(rel, ["factory.error"])
        assert "No module named 'yaml'" in err["error"]


def test_the_traceback_is_a_tail_not_the_whole_thing(env, monkeypatch):
    a = env.plan("a")

    def deep(n=60):
        return deep(n - 1) if n else 1 / 0
    monkeypatch.setattr(factory, "_tick", lambda r: deep())
    runner.run_pass()
    (err,) = journal.read_entries(a, ["factory.error"])
    assert len(err["traceback"].splitlines()) <= runner.TRACE_TAIL_LINES
    assert err["traceback"].splitlines()[-1].startswith("ZeroDivisionError")


def test_off_and_paused_plans_are_skipped(env):
    env.plan("on")
    env.plan("shadow", "shadow")
    env.plan("off", "off")
    env.plan("none", "")
    paused = env.plan("paused")
    factory.set_paused(paused, True)
    res = {r["plan"]: r for r in runner.run_pass()}
    assert sorted(env.ticked) == ["P/on.md", "P/shadow.md"]
    assert res["P/off.md"]["skipped"] == "autonomy is off" and res["P/none.md"]["skipped"] == "autonomy is off"
    assert res[paused]["skipped"] == "paused"


def test_a_busy_plan_is_reported_skipped_not_errored(env, monkeypatch):
    rel = env.plan("a")
    monkeypatch.setattr(factory, "tick", lambda r: {"skipped": "another tick is running"})
    (r,) = runner.run_pass()
    assert r == {"plan": rel, "skipped": "another tick is running"}
    assert journal.read_entries(rel, ["factory.error"]) == []


def test_plans_glob_narrows_the_pass(env):
    env.plan("a")
    env.plan("b")
    runner.run_pass("P/a*")
    assert env.ticked == ["P/a.md"]


def test_superseded_plans_are_left_alone(env):
    env.plan("a")
    (env.vault / "P" / "old.md").write_text("---\ntype: plan\nautonomy: auto\nsuperseded_by: P/a.md\n---\n# old\n\n## T\nid:: t\n")
    runner.run_pass()
    assert env.ticked == ["P/a.md"]


def test_once_runs_one_pass_and_returns(env):
    env.plan("a")
    lines: list[str] = []
    assert runner.run(once=True, every=0.01, out=lines.append) == 0
    assert env.ticked == ["P/a.md"] and lines == ["P/a.md: ticked, 0 action(s)"]


def test_the_loop_passes_every_interval_until_stopped(env):
    env.plan("a")
    stop = threading.Event()
    n = []

    def out(_):
        n.append(1)
        if len(n) == 3:
            stop.set()
    assert runner.run(every=0.01, stop=stop, out=out) == 0
    assert env.ticked == ["P/a.md"] * 3


def test_cli_factory_run_once(env, capsys):
    env.plan("a")
    env.plan("b", "off")
    assert cli.main(["factory", "run", "--once", "--every", "5", "--plans", "P/*"]) == 0
    assert env.ticked == ["P/a.md"]
    assert "P/a.md: ticked" in capsys.readouterr().out
