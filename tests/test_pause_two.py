"""Two pause buttons for lane-flow plans.

Stop sending: the reconciler creates no cards, running work finishes (nothing is signalled, nothing parked).
Stop now: every open card is parked with `schedule` (never `block`), then its recorded worker pids are terminated
only after the spawn fingerprint matches the live process (design note p-pause.md); resume is `unblock`.

No test here signals a real process: `factory._PROC` (the only thing that reads /proc or calls os.kill) is replaced
by a fake process table, and the `hermes kanban` CLI by a fake that mutates the fixture board.
"""
import fcntl
import json
import signal

import pytest

# the fixture board, fake CLI and lane plan are the reconciler's (same table shapes, same scratch repo)
from test_reconciler import Board, FakeKanban, P, env  # noqa: F401  (env is a fixture)

FP = "boot:1|{}"          # a recorded spawn fingerprint: <epoch>|<start ticks>


class FakeProc:
    """A process table: pid -> fingerprint, cmdline, whether TERM works. Records every signal in `log`."""

    def __init__(self, log):
        self.procs, self.log, self.slept = {}, log, 0.0

    def add(self, pid, ticks, cmd="python -m hermes_cli.kanban_worker_client", term_ok=True, dies_with=None):
        self.procs[pid] = {"alive": True, "fp": FP.format(ticks), "cmd": cmd, "term_ok": term_ok, "dies_with": dies_with}

    def signals(self, pid=None):
        return [(e[1], e[2]) for e in self.log if e[0] == "signal" and pid in (None, e[1])]

    # ---- the interface factory._PROC provides
    def alive(self, pid):
        return pid in self.procs and self.procs[pid]["alive"]

    def fingerprint(self, pid):
        return self.procs[pid]["fp"] if self.alive(pid) else None

    def cmdline(self, pid):
        return self.procs[pid]["cmd"] if self.alive(pid) else ""

    def signal(self, pid, sig):
        self.log.append(("signal", pid, int(sig)))
        p = self.procs.get(pid)
        if p and p["alive"] and (sig == signal.SIGKILL or p["term_ok"]):
            p["alive"] = False
            for other in self.procs.values():
                if other["dies_with"] == pid:
                    other["alive"] = False

    def sleep(self, s):
        self.slept += s


class Kb(FakeKanban):
    """FakeKanban plus the two verbs the pause uses. `fail` names verbs that return a non-zero exit."""

    def __init__(self, board, log):
        super().__init__(board)
        self.log, self.fail = log, set()

    def __call__(self, *args, timeout=60, input=None):
        a = list(args)
        if a[:1] == ["--board"]:
            a = a[2:]
        if a[0] not in ("schedule", "unblock"):
            return super().__call__(*args, timeout=timeout, input=input)
        self.calls.append({"args": list(args), "input": input})
        card = a[1]
        st = self.board.get(card)[0]
        ok = a[0] not in self.fail and st in (("todo", "ready", "running", "blocked") if a[0] == "schedule" else ("blocked", "scheduled"))
        if ok:
            self.log.append((a[0], card))
            self.board.set(card, "scheduled" if a[0] == "schedule" else "ready")
            if a[0] == "schedule":   # Kanban closes the run but keeps its worker_pid and fingerprint
                self.board.con.execute("update task_runs set status='scheduled', outcome='scheduled' where task_id=? and status='running'", (card,))
                self.board.con.commit()
        return type("R", (), {"returncode": 0 if ok else 1, "stdout": "", "stderr": "" if ok else "cannot " + a[0]})()


@pytest.fixture()
def lane(env, monkeypatch):
    from plangraph import dispatch
    log = []
    env.log, env.proc = log, FakeProc(log)
    env.k = Kb(env.board, log)
    monkeypatch.setattr(dispatch, "_hermes", env.k)
    monkeypatch.setattr(env.factory, "_PROC", env.proc)
    monkeypatch.setattr(env.factory, "_STOP_LOCK_WAIT", 0.0)

    def send(nid="alpha"):
        r = env.tick()
        assert [(a["did"], a["node"]) for a in r["actions"]] == [("sent", nid)], r
        env.board.set(env.card(nid), "running")
        env.k.calls.clear()
        log.clear()
        return env.card(nid)

    def bind(card, submitter, agent=None, sub_fp=None):
        """A running run with the recorded submitter pid, and a worker_bound event for the agent pid."""
        con = env.board.con
        cur = con.execute("insert into task_runs(task_id,profile,status,started_at,worker_pid,worker_started_at) "
                          "values (?,?,?,?,?,?)", (card, "builder", "running", 1, submitter, sub_fp or FP.format(submitter)))
        con.commit()
        if agent:
            env.board.ev(card, "worker_bound", {"pid": agent, "claim_lock": "h:1", "started_at": FP.format(agent)}, run=cur.lastrowid)

    env.send, env.bind = send, bind
    return env


def state(env):
    return json.loads((env.journal.journal_dir() / "autopilot.json").read_text())[P]


def hermes_verbs(env):
    return [c["args"][2] for c in env.k.calls]


# ---------------------------------------------------------------- the state --
def test_old_boolean_is_still_read_and_written(lane):
    f = lane.journal.journal_dir() / "autopilot.json"
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(json.dumps({P: {"paused": True}}))                       # written by the old code
    assert lane.factory.is_paused(P) and lane.factory.autopilot(P) == {"mode": "auto", "paused": True, "flow": "lane"}
    lane.factory.set_paused(P, False)
    assert not lane.factory.is_paused(P) and state(lane)["paused"] is False
    assert lane.factory.set_paused(P, True)["paused"] is True and state(lane)["paused"] is True   # bool in, bool out


def test_levels_are_stored_additively_and_old_readers_still_see_a_bool(lane):
    r = lane.factory.set_paused(P, "sending")
    assert state(lane)["paused"] == "sending" and bool(state(lane)["paused"]) is True
    assert r == {"mode": "auto", "paused": True, "flow": "lane"} and lane.factory.is_paused(P)
    assert lane.kinds("factory.paused")[-1]["level"] == "sending"


def test_unknown_level_is_refused(lane):
    with pytest.raises(ValueError):
        lane.factory.set_paused(P, "halfway")
    assert not lane.factory.is_paused(P)


# ---------------------------------------------------------- stop sending --
def test_stop_sending_creates_no_cards_and_resume_sends(lane):
    lane.factory.set_paused(P, "sending")
    r = lane.tick()
    assert r["paused"] is True and r["actions"] == [] and lane.k.calls == []
    assert lane.card() == ""
    lane.factory.set_paused(P, False)
    assert [a["did"] for a in lane.tick()["actions"]] == ["sent"] and lane.card()


def test_stop_sending_leaves_running_work_alone(lane):
    card = lane.send()
    lane.bind(card, 4001, 4002)
    lane.proc.add(4001, 4001)
    lane.proc.add(4002, 4002, "python -m agent.managed_worker")
    lane.factory.set_paused(P, "sending")
    lane.tick()
    assert lane.k.calls == [] and lane.log == [] and lane.board.get(card)[0] == "running"
    assert lane.proc.alive(4001) and lane.proc.alive(4002)


# ------------------------------------------------------------ stop now --
def test_stop_now_parks_with_schedule_then_kills_both_pids(lane):
    card = lane.send()
    lane.bind(card, 4001, 4002)
    lane.proc.add(4001, 4001)
    lane.proc.add(4002, 4002, "python -m agent.managed_worker")
    r = lane.factory.set_paused(P, "now")
    # schedule first, then the submitter, then the agent; never `block`
    assert lane.log[0] == ("schedule", card)
    assert lane.k.calls[0]["args"] == ["--board", "plans", "schedule", card, "plangraph paused"]
    assert [p for p, _ in lane.proc.signals()] == [4001, 4002] and set(s for _, s in lane.proc.signals()) == {int(signal.SIGTERM)}
    assert "block" not in hermes_verbs(lane)
    assert lane.board.get(card)[0] == "scheduled" and not lane.proc.alive(4001) and not lane.proc.alive(4002)
    assert r["paused"] is True and r["pause"] == "now" and r["parked"] == [card]
    assert r["stop_now"]["parked"] == [card] and r["stop_now"]["left"] == []
    ev = lane.kinds("factory.stopped_now")[-1]
    assert ev["cards"][0]["card"] == card and sorted(w["pid"] for w in ev["cards"][0]["workers"]) == [4001, 4002]
    assert state(lane)["paused"] == "now" and list(state(lane)["parked"]) == [card]


def test_agent_that_died_with_the_submitter_is_not_signalled(lane):
    card = lane.send()
    lane.bind(card, 4001, 4002)
    lane.proc.add(4001, 4001)
    lane.proc.add(4002, 4002, "python -m agent.managed_worker", dies_with=4001)
    lane.factory.set_paused(P, "now")
    assert [p for p, _ in lane.proc.signals()] == [4001]


def test_agent_alone_is_killed_when_the_submitter_is_already_gone(lane):
    card = lane.send()
    lane.bind(card, 4001, 4002)                       # 4001 is not in the process table: already gone
    lane.proc.add(4002, 4002, "python -m agent.managed_worker")
    lane.factory.set_paused(P, "now")
    assert lane.proc.signals() == [(4002, int(signal.SIGTERM))] and not lane.proc.alive(4002)


def test_term_that_is_ignored_gets_a_kill_after_the_wait(lane):
    card = lane.send()
    lane.bind(card, 4001)
    lane.proc.add(4001, 4001, term_ok=False)
    lane.factory.set_paused(P, "now")
    assert lane.proc.signals() == [(4001, int(signal.SIGTERM)), (4001, int(signal.SIGKILL))]
    assert lane.proc.slept >= 5 and not lane.proc.alive(4001)


def test_a_recycled_pid_is_never_signalled(lane):
    card = lane.send()
    lane.bind(card, 4001, sub_fp=FP.format(111))      # recorded 111, the live process started at 4001
    lane.proc.add(4001, 4001)
    r = lane.factory.set_paused(P, "now")
    assert lane.proc.signals() == [] and lane.proc.alive(4001)
    assert r["stop_now"]["left"] == [] and lane.board.get(card)[0] == "scheduled"     # the worker is gone: a stranger has the pid
    assert lane.kinds("factory.stopped_now")[-1]["cards"][0]["workers"][0]["result"] == "recycled"


@pytest.mark.parametrize("fp", [None, "unverified"])
def test_a_worker_without_a_verified_fingerprint_is_refused_and_reported(lane, fp):
    card = lane.send()
    lane.bind(card, 4001)
    lane.board.con.execute("update task_runs set worker_started_at=?", (fp,))
    lane.board.con.commit()
    lane.proc.add(4001, 4001)
    r = lane.factory.set_paused(P, "now")
    assert lane.proc.signals() == [] and lane.board.get(card)[0] == "scheduled"
    assert [w["pid"] for w in r["stop_now"]["left"]] == [4001]          # still running: the owner must hear it
    assert state(lane)["parked"][card]["left"][0]["pid"] == 4001


def test_the_agent_pid_must_look_like_a_managed_worker(lane):
    card = lane.send()
    lane.bind(card, 4001, 4002)
    lane.proc.add(4001, 4001)
    lane.proc.add(4002, 4002, "vim notes.txt")
    r = lane.factory.set_paused(P, "now")
    assert lane.proc.signals(4002) == [] and [w["pid"] for w in r["stop_now"]["left"]] == [4002]


def test_old_style_integer_fingerprint_compares_start_ticks_only(lane):
    card = lane.send()
    lane.bind(card, 4001, sub_fp=4001)
    lane.board.con.execute("update task_runs set worker_started_at=4001")
    lane.board.con.commit()
    lane.proc.add(4001, 4001)
    lane.factory.set_paused(P, "now")
    assert lane.proc.signals() == [(4001, int(signal.SIGTERM))]


def test_nothing_is_killed_when_schedule_fails(lane):
    card = lane.send()
    lane.bind(card, 4001)
    lane.proc.add(4001, 4001)
    lane.k.fail.add("schedule")
    r = lane.factory.set_paused(P, "now")
    assert lane.proc.signals() == [] and lane.board.get(card)[0] == "running"       # a kill on a running card books a crash
    assert r["stop_now"]["parked"] == [] and r["stop_now"]["failed"][0]["card"] == card
    assert state(lane).get("parked", {}) == {}


def test_only_cards_a_worker_could_be_running_are_parked(lane):
    lane.send()
    lane.env = lane
    for card, st in (("t_review", "review"), ("t_done", "done"), ("t_blocked", "blocked"), ("t_owner", "scheduled"), ("t_ready", "ready")):
        lane.board.add(card, st)
    lane.edit("## Beta\n", "## Beta\ncard:: t_ready\n")
    lane.k.calls.clear()
    # only alpha (running) and beta (ready) are in the plan with cards; the rest are other boards' cards
    r = lane.factory.set_paused(P, "now")
    assert sorted(r["parked"]) == sorted([lane.card("alpha"), "t_ready"])
    assert hermes_verbs(lane) == ["schedule", "schedule"]


def test_review_and_blocked_cards_are_left_as_they_are(lane):
    card = lane.send()
    lane.board.builder_ships(card)                  # in review: schedule refuses it, there is no claim to drop
    r = lane.factory.set_paused(P, "now")
    assert r["parked"] == [] and lane.k.calls == [] and lane.board.get(card)[0] == "review"
    lane.board.set(card, "blocked")
    lane.factory.tick(P)
    assert lane.k.calls == []


def test_non_lane_plans_cannot_stop_now(lane):
    lane.edit("flow: lane\n", "")
    with pytest.raises(ValueError):
        lane.factory.set_paused(P, "now")
    assert not lane.factory.is_paused(P) and lane.k.calls == []


def test_a_tick_while_stopped_now_parks_new_cards_once(lane):
    card = lane.send()
    lane.factory.set_paused(P, "now")
    lane.k.calls.clear()
    assert lane.tick() == {"mode": "auto", "paused": True, "pause": "now", "actions": []}     # nothing new to park
    # a rework or a late send leaves a card ready: the next tick parks it
    lane.board.set(card, "ready")
    r = lane.tick()
    assert [(a["did"], a["card"]) for a in r["actions"]] == [("parked", card)] and hermes_verbs(lane) == ["schedule"]
    assert lane.tick()["actions"] == [] and hermes_verbs(lane) == ["schedule"]                # idempotent


def test_a_tick_retries_a_worker_that_was_left_standing(lane):
    card = lane.send()
    lane.bind(card, 4001)
    lane.board.con.execute("update task_runs set worker_started_at=NULL")
    lane.board.con.commit()
    lane.proc.add(4001, 4001)
    lane.factory.set_paused(P, "now")
    assert lane.proc.alive(4001)
    lane.proc.procs[4001]["alive"] = False          # the owner killed it by hand
    r = lane.tick()
    assert r["actions"] == [] and state(lane)["parked"][card]["left"] == []


def test_stop_now_waits_for_the_plan_lock_and_reports_when_it_cannot_get_it(lane):
    card = lane.send()
    with lane.factory._lock_file(P).open("a") as fh:
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)      # a tick is running
        r = lane.factory.set_paused(P, "now")                         # recorded, not parked yet: says so, does not fail
    assert r["paused"] is True and r["parked"] == [] and "check is still running" in r["stop_now"]["deferred"]
    assert state(lane)["paused"] == "now" and lane.k.calls == []     # no more sending meanwhile; the next tick parks
    assert [a["did"] for a in lane.tick()["actions"]] == ["parked"] and lane.board.get(card)[0] == "scheduled"


# -------------------------------------------------------------- resume --
def test_resume_unblocks_only_what_stop_now_parked(lane):
    card = lane.send()
    lane.board.add("t_owner", "scheduled")           # someone else's parked card on the same board
    lane.factory.set_paused(P, "now")
    lane.k.calls.clear()
    r = lane.factory.set_paused(P, False)
    assert hermes_verbs(lane) == ["unblock"] and lane.k.calls[0]["args"] == ["--board", "plans", "unblock", card]
    assert lane.board.get(card)[0] == "ready" and lane.board.get("t_owner")[0] == "scheduled"
    assert r == {"mode": "auto", "paused": False, "flow": "lane", "resumed": {"unblocked": [card], "failed": []}}
    assert state(lane).get("parked", {}) == {} and not lane.factory.is_paused(P)
    assert lane.kinds("factory.resumed")[-1]["unblocked"] == [card]


def test_resume_skips_a_card_that_is_no_longer_scheduled(lane):
    card = lane.send()
    lane.factory.set_paused(P, "now")
    lane.board.set(card, "ready")                    # the owner unblocked it in Kanban
    lane.k.calls.clear()
    lane.factory.set_paused(P, False)
    assert lane.k.calls == [] and state(lane).get("parked", {}) == {}


def test_failed_unblock_keeps_the_card_listed_for_the_next_resume(lane):
    card = lane.send()
    lane.factory.set_paused(P, "now")
    lane.k.fail.add("unblock")
    r = lane.factory.set_paused(P, False)
    assert r["resumed"]["failed"][0]["card"] == card and list(state(lane)["parked"]) == [card]
    lane.k.fail.clear()
    assert lane.factory.set_paused(P, False)["resumed"]["unblocked"] == [card]


def test_resume_then_the_reconciler_carries_on(lane):
    card = lane.send()
    lane.factory.set_paused(P, "now")
    lane.factory.set_paused(P, False)
    lane.board.builder_ships(card)
    assert lane.tick()["paused"] is False and lane.board.get(card)[0] == "review"
    assert lane.k.verbs("block") == []


def test_stop_now_then_stop_sending_keeps_the_parked_list(lane):
    card = lane.send()
    lane.factory.set_paused(P, "now")
    r = lane.factory.set_paused(P, "sending")
    assert r["paused"] is True and "pause" not in r and list(state(lane)["parked"]) == [card]
    lane.factory.set_paused(P, False)
    assert lane.board.get(card)[0] == "ready"


# ------------------------------------------------- the real process table --
def test_the_real_process_table_reads_but_this_test_never_signals():
    from plangraph import factory
    real = factory._Proc()
    me = __import__("os").getpid()
    fp = real.fingerprint(me)
    assert fp and "|" in fp and fp.rsplit("|", 1)[1].isdigit()
    assert real.alive(me) and not real.alive(2 ** 22 + 12345)
    assert "python" in real.cmdline(me).lower() or "pytest" in real.cmdline(me).lower()
    with pytest.raises(ValueError):
        real.signal(1, signal.SIGTERM)                # pid 1 and below are refused before os.kill
