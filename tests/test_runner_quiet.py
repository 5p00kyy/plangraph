"""The factory loop must not go quiet while its process stays up (a past failure).

Each tick reloads the kanban, the journal and the plan fresh (nothing is cached across ticks), so a card that
finishes between ticks is judged by the next one. A pass that cannot read the kanban for cards the journal proves
the factory itself made raises BlindKanbanError instead of passing with 0 cards and 0 journal writes, and the
runner's `factory.error` line names the broken board.

The quiet exit is runner-only: only a tick driven by the `factory run` loop (plangraph.runner.tick_plan is on
the call stack) may end the process, and only when the plan's own heartbeat is stale (needs.py's threshold,
read fresh from the journal every pass) and two consecutive completed passes were quiet (no actions). A pass
that raised (a blind read or anything else) did not owe a beat - the runner writes the heartbeat only after a
successful tick - so it never counts toward the exit: one plan with unreadable cards stays loud (a
factory.error line every pass) and never takes the other plans down. The long-lived API, the autopilot loop and
one-shot `factory tick` calls have no runner frame, so a stopped runner must never take the web UI down with it,
and a one-pass run can never accumulate the streak. A single-plan loop still exits when its own beat goes stale
on completed quiet passes; a plan that never beat cannot go stale; a fresh beat resets the count.
Kanban and the hermes CLI are faked.
"""
import json
import subprocess
import time
import uuid

import pytest

from plangraph import dispatch, factory, journal, overlays, registry, runner, service


def git(repo, *a):
    return subprocess.run(["git", "-C", str(repo), "-c", "user.email=t@t", "-c", "user.name=t", *a],
                          capture_output=True, text=True, check=True).stdout.strip()


def _cfg(path, text):
    path.mkdir(parents=True, exist_ok=True)
    (path / "config.yaml").write_text(text)


APPROVE = ("VERDICT: approve\n"
           "- run: true | `true` | exit 0, fine\n"
           "- probe | `git diff HEAD` | exit 0, one line changed")


class Env:
    def __init__(self, tmp_path, monkeypatch):
        self.monkeypatch = monkeypatch
        self.repo = tmp_path / "game"
        (self.repo / "src").mkdir(parents=True)
        (self.repo / "src" / "ship.py").write_text("X = 1\n")
        (self.repo / "README.md").write_text("game\n")
        git(self.repo, "init", "-q", "-b", "main")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-qm", "init")
        home = tmp_path / "hermes"
        _cfg(home, "model: {default: big, provider: cloud}\n")
        _cfg(home / "profiles" / "builder", "model: {default: m, provider: cloud}\n")
        _cfg(home / "profiles" / "reviewer", "model: {default: big, provider: cloud}\n")
        (home / "kanban" / "boards" / "game").mkdir(parents=True)
        monkeypatch.setattr(registry, "HERMES", home)
        monkeypatch.setattr(overlays, "HERMES", home)
        self.vault = tmp_path / "vault"
        (self.vault / "P").mkdir(parents=True)
        self.plan = f"P/{uuid.uuid4().hex[:8]}.md"
        self.plan2 = f"P/{uuid.uuid4().hex[:8]}.md"
        monkeypatch.setattr(service, "VAULT", self.vault)
        monkeypatch.setenv("PLANGRAPH_JOURNAL_DIR", str(tmp_path / "journal"))
        self.cards: dict[str, dict] = {}      # card id -> {status, result}
        self.created: list[dict] = []
        monkeypatch.setattr(overlays, "kanban_lookup", self.lookup)
        monkeypatch.setattr(factory, "card_text", lambda c: self.cards.get(c, {}).get("result", ""))
        monkeypatch.setattr(dispatch, "_hermes", self.hermes)
        factory._QUIET.clear()                # streak bookkeeping is process-local: fresh process per test

    def lookup(self, ids):
        return {c: {"board": "game", "status": self.cards[c]["status"], "result": self.cards[c].get("result", "")[:300],
                    "last_run": self.cards[c].get("last_run")} for c in ids if c in self.cards}

    def set_lookup(self, fn):
        self.monkeypatch.setattr(overlays, "kanban_lookup", fn)

    def hermes(self, *args, timeout=60, input=None):
        tid = f"t_{len(self.created) + 1:08x}"
        self.created.append({"args": list(args), "input": input, "id": tid})
        self.cards[tid] = {"status": "running"}
        return type("R", (), {"returncode": 0, "stdout": json.dumps({"id": tid}), "stderr": ""})()

    def write_plan(self, autonomy="auto", card="t_build1", file=None, node="ship", code="src/ship.py"):
        card_line = f"card:: {card}\n" if card else ""
        (self.vault / (file or self.plan)).write_text(
            f"---\ntype: plan\nrepo: {self.repo}\nworkspace: dir:{self.repo}\nboard: game\nassignee: builder\n"
            f"commit_on_accept: true\nautonomy: {autonomy}\n---\n# Game\n\n"
            f"## {node.title()}\nid:: {node}\ncode:: {code}\naccept:: run: true\n{card_line}")
        if card:
            self.cards[card] = {"status": "running"}
        return file or self.plan

    def build_done(self, card="t_build1"):
        (self.repo / "src" / "ship.py").write_text("X = 2\n")
        self.cards[card]["status"] = "done"

    def review_card(self):
        return [c for c in self.created if c["args"][3].startswith("Review:")][-1]["id"]

    def reviewer_says(self, text):
        rc = self.review_card()
        self.cards[rc].update(status="done", result=text)
        return rc

    def beat(self, rel, every=20, ago=0.0):
        """A `factory.heartbeat` the journal already holds - the last one that landed."""
        journal.emit("factory.heartbeat", rel, "runner", took_ms=5, every=every, ts=time.time() - ago)

    def drop_beats(self):
        """The journal's heartbeat writes die: the failure's shape, where the beat never lands."""
        real_emit = journal.emit
        self.monkeypatch.setattr(journal, "emit",
                                 lambda *a, **kw: None if a and a[0] == "factory.heartbeat" else real_emit(*a, **kw))
        return real_emit


@pytest.fixture()
def env(tmp_path, monkeypatch):
    return Env(tmp_path, monkeypatch)


def did(r):
    return [a["did"] for a in r["actions"]]


# ---------------------------------------------------------------- reload per tick

def test_a_card_finished_between_ticks_is_judged_by_the_next_tick(env):
    rel = env.write_plan()
    assert did(factory.tick(rel)) == []              # nothing finished yet: the fresh read finds no work
    env.build_done()                                  # the builder hands the card back outside the loop
    r = factory.tick(rel)
    assert did(r) == ["verified", "review requested"]  # the next tick sees the finished card
    env.reviewer_says(APPROVE)
    r = factory.tick(rel)
    assert did(r)[:2] == ["review read", "decided"] and "landed" in did(r)


def test_a_journal_entry_written_between_ticks_changes_the_next_pass(env):
    rel = env.write_plan()
    env.build_done()
    r1 = factory.tick(rel)
    rc = next(a.get("card") for a in r1["actions"] if a["did"] == "review requested")
    # a verdict that lands in the journal between ticks (not via a kanban card) moves the next pass on
    journal.emit("review.verdict", rel, "reviewer", "ship", verdict="approve",
                 lines=APPROVE.splitlines(), card=rc, builds_card="t_build1",
                 probes={"git diff HEAD": "one line changed"}, evidence_checked=True)
    r2 = factory.tick(rel)
    assert "decided" in did(r2) and "landed" in did(r2)


# --------------------------------------------------------------- blind reads are loud

def test_a_blind_kanban_read_is_loud_not_quiet(env):
    rel = env.write_plan(card=None)
    r = factory.tick(rel)                             # the factory sent the build: the card is journaled as made
    assert "error" not in r and any(a["did"] == "sent" for a in r["actions"])
    env.set_lookup(lambda ids: {})                    # the board read dies: an empty board, not an error
    with pytest.raises(factory.BlindKanbanError):
        factory.tick(rel)                             # a pass that cannot see cards it made must not pass quietly


def test_a_hand_set_card_missing_from_kanban_does_not_raise(env):
    rel = env.write_plan()                            # a card the owner set by hand (never journaled as factory-made)
    env.set_lookup(lambda ids: {})
    r = factory.tick(rel)                             # it may legitimately be absent: the pass stays quiet, not blind
    assert r is not None and "error" not in r and did(r) == []


# ------------------------------------------------- the quiet exit: runner-only, beat-tied

def test_a_runner_loop_exits_when_its_own_heartbeat_goes_stale(env):
    rel = env.write_plan(card=None)
    env.beat(rel, every=20, ago=91)                    # the last beat that landed: stale after max(60, 3*20)
    env.drop_beats()
    r1 = runner.tick_plan(rel, every=20)               # the last pass whose beat can still land
    assert "error" not in r1
    r2 = runner.tick_plan(rel, every=20)               # quiet pass, beat lost
    assert "error" not in r2
    with pytest.raises(SystemExit) as e:
        runner.tick_plan(rel, every=20)                # second quiet pass under a stale beat: the loop exits non-zero
    assert e.value.code == factory.QUIET_EXIT_CODE
    q = journal.read_entries(rel, kinds=["factory.quiet"])
    assert q and "quiet" in q[-1]["reason"]


def test_a_beating_runner_loop_never_exits(env):
    rel = env.write_plan(card=None)
    for _ in range(5):                                 # the beat lands every pass: nothing ever goes stale
        r = runner.tick_plan(rel, every=20)
        assert "error" not in r
    assert not journal.read_entries(rel, kinds=["factory.quiet"])
    assert len(journal.read_entries(rel, kinds=["factory.heartbeat"])) == 5


def test_a_fresh_beat_between_ticks_keeps_the_loop_up(env):
    rel = env.write_plan(card=None)
    env.beat(rel, every=20, ago=91)                    # the last beat that landed
    real_emit = env.drop_beats()
    env.set_lookup(lambda ids: {})                     # the board went unreadable: blind passes, loud and non-fatal
    for i in range(5):
        if i == 2:
            real_emit("factory.heartbeat", rel, "runner", took_ms=5, every=20)   # a beat that finally lands
        r = runner.tick_plan(rel, every=20)
        assert r is not None                            # the loop survives: no SystemExit
    assert not journal.read_entries(rel, kinds=["factory.quiet"])


def test_a_non_runner_process_never_exits_even_when_stale_and_blind(env):
    # the reviewer's blocker-1 shape: a long-lived process that calls factory.tick directly (the API's
    # POST /api/tick and the autopilot loop) must stay up no matter how stale and blind things get
    rel = env.write_plan(card=None)
    rel2 = env.write_plan(card="t_build2", file=env.plan2, node="ship2", code="src/ship2.py")
    r = factory.tick(rel)
    assert "error" not in r and any(a["did"] == "sent" for a in r["actions"])
    r2 = factory.tick(rel2)
    assert "error" not in r2
    env.beat(rel, every=20, ago=600)                    # the runner stopped an hour ago
    for _ in range(3):
        r = factory.tick(rel)                           # quiet ticks, stale beat: a normal loop would have exited
        assert "error" not in r
    env.set_lookup(lambda ids: {})
    for _ in range(2):
        with pytest.raises(factory.BlindKanbanError):
            factory.tick(rel)                           # the blind read is still loud...
    r2 = factory.tick(rel2)                             # ...but the process is not killed, and the other plan ticks
    assert r2 is not None and "error" not in r2
    assert not journal.read_entries(rel, kinds=["factory.quiet"])


def test_a_once_run_of_the_runner_never_exits_on_a_stale_beat(env):
    rel = env.write_plan(card=None)
    env.beat(rel, every=20, ago=600)                    # the last beat is an hour old
    r = runner.tick_plan(rel, every=20)                 # a one-pass run: one tick cannot accumulate the streak
    assert "error" not in r
    assert not journal.read_entries(rel, kinds=["factory.quiet"])


def test_a_persistently_blind_plan_keeps_the_loop_up_and_stays_loud(env):
    # the shape where the board read dies: the build went out, its card then left kanban (deleted,
    # or its board was archived), and the last beat is stale. Every pass is blind and loud (the runner's
    # error line, a factory.error in the journal) - but a tick that raised did not owe a beat, so the
    # passes never count toward the exit: the loop stays up
    rel = env.write_plan(card=None)
    r = factory.tick(rel)                              # the build goes out (no runner frame: no beat)
    assert "error" not in r and any(a["did"] == "sent" for a in r["actions"])
    env.beat(rel, every=20, ago=91)                    # the last beat that landed: stale after max(60, 3*20)
    env.cards.pop(env.created[-1]["id"])               # the card left kanban: every read is now blind
    for _ in range(4):
        r = runner.tick_plan(rel, every=20)            # loud every pass, never fatal
        assert "error" in r and "BlindKanbanError" in r["error"]
    errs = journal.read_entries(rel, kinds=["factory.error"])
    assert len(errs) == 4 and "BlindKanbanError" in errs[-1]["error"]
    assert len(journal.read_entries(rel, kinds=["factory.heartbeat"])) == 1  # A's beat stopped by design
    assert not journal.read_entries(rel, kinds=["factory.quiet"])


def test_a_blind_plan_never_stops_the_healthy_plan(env):
    # the reviewer's probe: plan A's factory-made card left kanban, so A's tick raises every pass and A's
    # beat stops by design; plan B is healthy and beats every pass. The loop keeps running B - one plan's
    # blind card must never exit the process - and A's errors keep coming
    rel = env.write_plan(card=None)                                     # plan A
    rel2 = env.write_plan(card="t_build2", file=env.plan2, node="ship2", code="src/ship2.py")  # plan B
    r = factory.tick(rel)                                               # A's build goes out (no runner frame: no beat)
    assert "error" not in r and any(a["did"] == "sent" for a in r["actions"])
    env.beat(rel, every=20, ago=91)                                     # A's last beat - and it is stale
    env.cards.pop(env.created[-1]["id"])                                # A's card left kanban
    for _ in range(4):
        ra = runner.tick_plan(rel, every=20)                            # A: loud, never fatal
        assert "error" in ra and "BlindKanbanError" in ra["error"]
        rb = runner.tick_plan(rel2, every=20)                           # B: still running, still beating
        assert "error" not in rb
    errs = journal.read_entries(rel, kinds=["factory.error"])
    assert len(errs) == 4 and "BlindKanbanError" in errs[-1]["error"]
    assert len(journal.read_entries(rel2, kinds=["factory.heartbeat"])) >= 4
    assert not journal.read_entries(rel, kinds=["factory.quiet"])
    assert not journal.read_entries(rel2, kinds=["factory.quiet"])
