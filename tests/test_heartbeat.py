"""heartbeat: each completed tick journals factory.heartbeat; needs.py says so when an auto plan has gone quiet."""
import json
import time

import pytest

from plangraph import factory, journal, needs, runner, service


@pytest.fixture
def env(tmp_path, monkeypatch):
    """A scratch vault and a scratch journal (never the real ones)."""
    vault = tmp_path / "vault"
    (vault / "P").mkdir(parents=True)
    monkeypatch.setattr(service, "VAULT", vault)
    monkeypatch.setenv("PLANGRAPH_JOURNAL_DIR", str(tmp_path / "journal"))
    monkeypatch.setattr(factory, "_tick", lambda rel: {"mode": "auto", "paused": False, "actions": []})

    class E:
        pass
    e = E()
    e.vault = vault

    def plan(name="graph", autonomy="auto", title="Demo Plan"):
        rel = f"P/{name}.md"
        (vault / rel).write_text(f"---\ntype: plan\ntitle: {title}\nautonomy: {autonomy}\n---\n# {title}\n\n## Task\nid:: t\n")
        return rel
    e.plan = plan
    return e


def beat(rel, ago, every=None, took_ms=5):
    extra = {} if every is None else {"every": every}
    journal.append(journal.envelope("factory.heartbeat", rel, "runner", ts=time.time() - ago, took_ms=took_ms, **extra))


def stale(rel=None):
    return [x for x in needs.needs() if x["kind"] == "factory" and (rel is None or x["plan"] == rel)]


# --------------------------------------------------------------- the beat --
def test_a_completed_tick_journals_a_heartbeat(env):
    rel = env.plan()
    runner.run_pass(every=20)
    (hb,) = journal.read_entries(rel, ["factory.heartbeat"])
    assert isinstance(hb["took_ms"], int) and hb["took_ms"] >= 0
    assert hb["plan"] == rel and hb["every"] == 20


def test_took_ms_measures_the_tick(env, monkeypatch):
    rel = env.plan()
    monkeypatch.setattr(factory, "_tick", lambda r: time.sleep(0.05) or {"actions": []})
    runner.run_pass()
    (hb,) = journal.read_entries(rel, ["factory.heartbeat"])
    assert hb["took_ms"] >= 50


def test_skipped_paused_off_and_failed_ticks_do_not_beat(env, monkeypatch):
    busy, paused, off, bad = env.plan("busy"), env.plan("paused"), env.plan("off", "off"), env.plan("bad")
    factory.set_paused(paused, True)

    def tick(r):
        if r == bad:
            raise RuntimeError("boom")
        return {"actions": []}
    monkeypatch.setattr(factory, "_tick", tick)
    real = factory.tick
    monkeypatch.setattr(factory, "tick", lambda r: {"skipped": "another tick is running"} if r == busy else real(r))
    runner.run_pass()
    for rel in (busy, paused, off, bad):
        assert journal.read_entries(rel, ["factory.heartbeat"]) == [], rel


# ----------------------------------------------------------- the alert --
def test_a_quiet_auto_plan_raises_one_needs_you_item_in_plain_words(env):
    rel = env.plan()
    beat(rel, ago=4 * 60 + 10, every=20)
    (item,) = stale()
    assert item["plan"] == rel and item["plan_title"] == "Demo Plan"
    assert item["reason"] == "The factory hasn't checked Demo Plan for 4 minutes"
    assert item["url"].startswith("#/plan/P/graph.md")
    assert abs(item["since"] - (time.time() - 250)) < 5            # oldest-first ordering uses the last beat


def test_a_recent_heartbeat_raises_nothing(env):
    rel = env.plan()
    beat(rel, ago=30, every=20)
    assert stale() == []


def test_the_limit_is_three_times_the_interval_with_a_sixty_second_floor(env):
    a, b, c = env.plan("a"), env.plan("b"), env.plan("c")
    beat(a, ago=70, every=20)             # 3 x 20 = 60 s: 70 s is late
    beat(b, ago=70, every=60)             # 3 x 60 = 180 s: 70 s is fine
    beat(c, ago=50, every=5)              # 3 x 5 = 15 s, but never less than 60 s: 50 s is fine
    assert [x["plan"] for x in stale()] == [a]


def test_no_interval_on_the_beat_means_sixty_seconds(env):
    rel = env.plan()
    beat(rel, ago=90)
    assert len(stale(rel)) == 1
    beat(rel, ago=1)                      # the latest beat is the one that counts
    assert stale(rel) == []


def test_the_newest_beat_is_used_even_when_older_ones_are_stale(env):
    rel = env.plan()
    for ago in (3600, 1800, 10):
        beat(rel, ago, every=20)
    assert stale() == []


def test_only_auto_plans_unpaused_with_a_past_heartbeat_are_checked(env):
    shadow, off, paused, never = env.plan("s", "shadow"), env.plan("o", "off"), env.plan("p"), env.plan("n")
    for rel in (shadow, off, paused):
        beat(rel, ago=3600, every=20)
    factory.set_paused(paused, True)
    assert stale() == []                  # `never` has no beat at all: nothing to say how long it has been


def test_the_wording_scales_and_is_singular_at_one(env):
    rel = env.plan()
    for ago, words in ((61, "1 minute"), (125 * 60, "2 hours"), (3600 + 60, "1 hour"), (3 * 86400, "3 days")):
        beat(rel, ago, every=20)
        assert stale(rel)[0]["reason"] == f"The factory hasn't checked Demo Plan for {words}"
        (journal.plan_file(rel)).unlink()


def test_a_big_journal_is_read_from_the_end(env):
    rel = env.plan()
    path = journal.plan_file(rel)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(journal.envelope("factory.heartbeat", rel, "runner", ts=time.time() - 9000 + i,
                                                        took_ms=1, every=20)) + "\n" for i in range(3000)))
    assert path.stat().st_size > 4 * needs._TAIL                   # the newest beat is not in the first window
    beat(rel, ago=400, every=20)
    (item,) = stale()
    assert item["reason"].endswith("for 6 minutes")


def test_heartbeats_then_silence_end_to_end(env):
    rel = env.plan()
    runner.run_pass(every=20)
    assert stale() == []
    path = journal.plan_file(rel)
    path.write_text(path.read_text().replace('"ts": ', '"ts": 1.0, "was": '))  # the beat is now ancient
    assert len(stale()) == 1
