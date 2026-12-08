"""Acceptance proof for the finding: pausing a plan leaves its builders running.

The failure: `plangraph autopilot --pause` stopped only new sends, and the running
kanban_worker_client processes kept going until they were killed by PID by hand. What pause
now offers, which this file proves end to end:

- the "now" level parks the plan's open cards with `schedule` (never `block`, so no triage
  counters) and stops their claimed builders (the submitter pid from the run row and the
  agent pid from the `worker_bound` event, signalled only after the spawn fingerprint
  matches; design note p-pause.md);
- what is still running is said plainly: a worker that cannot be stopped safely is refused,
  left running, and named in the pause result (`stop_now.left`), the pause state
  (`parked.<card>.left`) and the `factory.stopped_now` journal event;
- a plain pause (`True`, the old-style `autopilot --pause`) signals and parks nothing;
- resume unblocks exactly what Stop now parked.

No test here signals a real process: `factory._PROC` (the only thing that reads /proc or
calls os.kill) is replaced by a fake process table, and the `hermes kanban` CLI by a fake
that mutates the fixture board the way Kanban would (the board, plan and fake CLI base are
the reconciler's).
"""
import json
import signal

import pytest

from test_reconciler import P, env  # noqa: F401  (env is a fixture)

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


class Kb:
    """The reconciler's FakeKanban plus the two verbs the pause uses: `schedule` parks (dropping the
    run's claim but keeping its worker pid, the way Kanban does), `unblock` puts the card back to ready."""

    def __init__(self, board, log):
        from test_reconciler import FakeKanban
        self.base = FakeKanban(board)
        self.board, self.log, self.calls = board, log, self.base.calls

    def __call__(self, *args, timeout=60, input=None):
        a = list(args)
        if a[:1] == ["--board"]:
            a = a[2:]
        if a[0] not in ("schedule", "unblock"):
            return self.base(*args, timeout=timeout, input=input)
        self.calls.append({"args": list(args), "input": input})
        card = a[1]
        st = self.board.get(card)[0]
        ok = st in (("todo", "ready", "running", "blocked") if a[0] == "schedule" else ("blocked", "scheduled"))
        if ok:
            self.log.append((a[0], card))
            self.board.set(card, "scheduled" if a[0] == "schedule" else "ready")
            if a[0] == "schedule":   # Kanban closes the run but keeps its worker_pid and fingerprint
                self.board.con.execute("update task_runs set status='scheduled', outcome='scheduled' where task_id=? and status='running'", (card,))
                self.board.con.commit()
        return type("R", (), {"returncode": 0 if ok else 1, "stdout": "", "stderr": "" if ok else "cannot " + a[0]})()


@pytest.fixture()
def pause(env, monkeypatch):
    from plangraph import dispatch
    log = []
    env.log, env.proc = log, FakeProc(log)
    env.k = Kb(env.board, log)
    monkeypatch.setattr(dispatch, "_hermes", env.k)
    monkeypatch.setattr(env.factory, "_PROC", env.proc)
    monkeypatch.setattr(env.factory, "_STOP_LOCK_WAIT", 0.0)

    def send():
        r = env.tick()
        assert [(a["did"], a["node"]) for a in r["actions"]] == [("sent", "alpha")], r
        env.board.set(env.card(), "running")
        env.k.calls.clear()
        log.clear()
        return env.card()

    def bind(card, submitter, agent=None):
        """A running run with the recorded submitter pid, and a worker_bound event for the agent pid."""
        con = env.board.con
        cur = con.execute("insert into task_runs(task_id,profile,status,started_at,worker_pid,worker_started_at) "
                          "values (?,?,?,?,?,?)", (card, "builder", "running", 1, submitter, FP.format(submitter)))
        con.commit()
        if agent:
            env.board.ev(card, "worker_bound", {"pid": agent, "claim_lock": "h:1", "started_at": FP.format(agent)}, run=cur.lastrowid)

    env.pause_send, env.pause_bind = send, bind
    return env


def state(p):
    return json.loads((p.journal.journal_dir() / "autopilot.json").read_text())[P]


def verbs(p):
    return [c["args"][2] for c in p.k.calls]


def running_builders(p, card):
    """The card's claimed workers as the factory records them: submitter pid + agent pid."""
    p.pause_bind(card, 4001, 4002)
    p.proc.add(4001, 4001)                                   # the kanban_worker_client submitter
    p.proc.add(4002, 4002, "python -m agent.managed_worker")  # the real agent, under the gateway


# ------------------------------------------------------------------ the finding --
def test_pause_now_parks_the_running_card_and_stops_its_builders(pause):
    """The failure, fixed: the pause stops the builders instead of leaving them running."""
    card = pause.pause_send()
    running_builders(pause, card)

    r = pause.factory.set_paused(P, "now")

    # parked with schedule (never block: no triage counters), then both builders signalled
    assert verbs(pause) == ["schedule"]
    assert pause.k.calls[0]["args"] == ["--board", "plans", "schedule", card, "plangraph paused"]
    assert [p for p, _ in pause.proc.signals()] == [4001, 4002]
    assert set(s for _, s in pause.proc.signals()) == {int(signal.SIGTERM)}
    assert pause.board.get(card)[0] == "scheduled"
    assert not pause.proc.alive(4001) and not pause.proc.alive(4002)
    # and it says plainly what is still running: nothing
    assert r["paused"] is True and r["pause"] == "now" and r["parked"] == [card]
    assert r["stop_now"]["left"] == []
    assert state(pause)["paused"] == "now" and state(pause)["parked"][card]["left"] == []
    ev = pause.kinds("factory.stopped_now")[-1]
    assert [c["card"] for c in ev["cards"]] == [card] and ev["left"] == []


def test_a_builder_that_cannot_be_stopped_is_named_as_still_running(pause):
    """What is still running is said plainly, on every surface the owner reads."""
    card = pause.pause_send()
    pause.pause_bind(card, 4001)
    con = pause.board.con
    con.execute("update task_runs set worker_started_at=NULL")     # no verified fingerprint: a kill would be unsafe
    con.commit()
    pause.proc.add(4001, 4001)

    r = pause.factory.set_paused(P, "now")

    assert pause.proc.signals() == [] and pause.proc.alive(4001)   # refused, still running
    assert pause.board.get(card)[0] == "scheduled"                 # the card is still parked
    assert [(w["card"], w["pid"], w["result"]) for w in r["stop_now"]["left"]] == [(card, 4001, "refused")]
    assert state(pause)["parked"][card]["left"][0]["pid"] == 4001
    assert pause.kinds("factory.stopped_now")[-1]["left"][0]["pid"] == 4001


def test_a_plain_pause_stops_sending_and_now_stops_the_builders_too(pause):
    """The old-style pause (the exact command) signals nothing; the same pause now offers to stop."""
    card = pause.pause_send()
    running_builders(pause, card)

    r = pause.factory.set_paused(P, True)
    assert r["paused"] is True and "pause" not in r
    assert verbs(pause) == [] and pause.proc.signals() == []
    assert pause.board.get(card)[0] == "running" and pause.proc.alive(4001) and pause.proc.alive(4002)

    r = pause.factory.set_paused(P, "now")
    assert verbs(pause) == ["schedule"] and pause.board.get(card)[0] == "scheduled"
    assert [p for p, _ in pause.proc.signals()] == [4001, 4002]
    assert not pause.proc.alive(4001) and not pause.proc.alive(4002) and r["stop_now"]["left"] == []


def test_resume_unblocks_only_what_stop_now_parked(pause):
    """Resume (unblock + the pause off) carries the plan on, as it did before."""
    card = pause.pause_send()
    running_builders(pause, card)
    pause.factory.set_paused(P, "now")
    pause.k.calls.clear()

    r = pause.factory.set_paused(P, False)

    assert verbs(pause) == ["unblock"]
    assert pause.k.calls[0]["args"] == ["--board", "plans", "unblock", card]
    assert pause.board.get(card)[0] == "ready"
    assert r == {"mode": "auto", "paused": False, "flow": "lane", "resumed": {"unblocked": [card], "failed": []}}
    assert state(pause).get("parked", {}) == {} and not pause.factory.is_paused(P)
    assert pause.kinds("factory.resumed")[-1]["unblocked"] == [card]
