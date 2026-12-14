"""Hold a running card that has spent its role's dollar limit.

`factory._dollar_hold` runs on every tick, beside the stall check. For a card the board says is `running`
whose send froze a role (`factory.card_role`) that carries a `dollar_limit`, and whose carrier profile may
spend money at all (`billing.may_bill`), it sums the card's own sessions -- `overlays.session_usage` cost_usd,
but only the sessions whose `billing.session_kind` is per_call (`factory.card_spend`) -- and at or over the
limit it stops the card's workers (`_stop_workers` on `_card_workers`) and holds the card for the owner with
the reason `spent $X.XX of $Y.YY limit on role <name>` (2 decimals).

Adversarial cases pinned here: a subscription role with a $0.01 limit and a $5.00 session is NOT held; a
local or unknown profile applies no dollar limit, whatever its sessions billed as; a subscription role with a
paid fallback IS limited, and only its per_call sessions count; a per_call role's subscription session is not
dollars; a role with no limit, and a card that is not running, are left alone; and the hold fires once.

Hermes stamps a run's session id only when the worker hands off, so the run that is going on -- and one that
ended by blocking, crashing or timing out -- carries no stamp at all. Those runs are matched to their sessions
through the profile's state.db instead: the `source='kanban'` sessions whose `cwd` is the card's worktree and
which started inside the run's own window. `_run(sid=None)` writes exactly the NULL metadata Hermes leaves.

The board, the git repo and the `hermes kanban` CLI are the reconciler's fixtures (tests/test_reconciler.py):
this file's own pieces are the profile's state.db, its sessions and the card's runs.
"""
import json
import sqlite3

import pytest

from plangraph import billing, settings

from test_reconciler import env  # noqa: F401  (the board, the repo and the faked kanban CLI)

ROLE = "docs"
PROFILE = "plangraph-docs"
LIMIT = 0.05

PAID = "model:\n  provider: openrouter\n  default: deepseek/deepseek-v4.1-flash\n"
SUB = "model:\n  provider: claude-subscription\n  default: claude-x\n"
SUB_PAID = SUB + ("fallback_providers:\n  - provider: openrouter\n    model: deepseek/deepseek-v4.1-flash\n")
LOCAL = "model:\n  provider: llama-local\n  default: my-model\n  base_url: http://localhost:8080/v1\n"
NO_PROVIDER = "model:\n  default: some-model\n"

# One session's own billing columns per kind: (billing_provider, billing_base_url, billing_mode).
OWN = {"per_call": ("openrouter", "", ""),
       "subscription": ("claude-subscription", "", ""),
       "local": ("llama-local", "http://localhost:8080/v1", ""),
       "unknown": ("", "", "")}


def _builder_row():
    return {"name": "builder", "purpose": settings.BUILDER_PURPOSE,
            "carrier": {"kind": "hermes", "profile": "builder"}}


def _row(role=ROLE, profile=PROFILE, limit=LIMIT):
    """One Settings > Roles row: a role a task can be sent on, with its own dollar limit."""
    return {"name": role, "purpose": f"{role} work.", "max_size": "L",
            "carrier": {"kind": "hermes", "profile": profile}, "dollar_limit": limit}


def _config(home, profile, text):
    """A stand-in Hermes profile: its config.yaml decides what it can spend."""
    d = home / "profiles" / profile
    d.mkdir(parents=True, exist_ok=True)
    (d / "config.yaml").write_text(text, encoding="utf-8")


def _sessions(home, profile, rows, *, source="kanban", cwd="", started_at=0.0):
    """A fake running profile's state.db. Each session: (id, cost_usd, kind), the cost written as both the
    actual and the estimated one (the plan's adversarial case is an estimated cost). `source`, `cwd` and
    `started_at` are the columns Hermes records for a Kanban run, and the ones a run with no stamped session
    id is matched on."""
    db = home / "profiles" / profile / "state.db"
    db.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(db)
    con.execute("create table sessions (id text primary key, source text, cwd text, started_at real,"
                " model text, input_tokens int, output_tokens int, cache_read_tokens int,"
                " actual_cost_usd real, estimated_cost_usd real, billing_provider text,"
                " billing_base_url text, billing_mode text)")
    for sid, cost, kind in rows:
        prov, url, mode = OWN[kind]
        con.execute("insert into sessions values (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (sid, source, cwd, started_at, "m", 0, 0, 0, cost, cost, prov, url, mode))
    con.commit()
    con.close()
    return db


def _run(env, card, profile, sid, *, status="running", pid=4242, started_at=1000, ended_at=None):
    """One run of the card: the profile that ran it, the worker Kanban recorded, and the session id Hermes
    stamped at hand-off. `sid=None` writes the NULL metadata a run Hermes has not stamped really has -- a
    worker still going, or one that ended by blocking, crashing or timing out."""
    meta = {"worker_session_id": sid} if sid else None
    env.board.con.execute(
        "insert into task_runs(task_id,profile,status,started_at,ended_at,outcome,summary,metadata,"
        "worker_pid,worker_started_at) values (?,?,?,?,?,?,?,?,?,?)",
        (card, profile, status, started_at, ended_at, None, "",
         json.dumps(meta) if meta is not None else None, pid, 999))
    env.board.con.commit()


def _blocked_reason(env, card):
    """The reason on the card's newest `blocked` event, '' when it was never blocked."""
    rows = env.board.con.execute("select payload from task_events where task_id=? and kind='blocked' order by id",
                                 (card,)).fetchall()
    return (json.loads(rows[-1][0]).get("reason") if rows else "") or ""


def _holds(env):
    return env.kinds("factory.dollar_hold")


@pytest.fixture()
def stopped(env, monkeypatch):
    """Record what `_stop_workers` was handed: a test must never signal a real process."""
    seen = []

    def fake(workers):
        seen.append([dict(w) for w in workers])
        return [{"role": w["role"], "pid": w["pid"], "result": "terminated"} for w in workers]

    monkeypatch.setattr(env.factory, "_stop_workers", fake)
    return seen


@pytest.fixture()
def sent(env):
    """Send alpha on a role the test names, then put its card in `running`. Returns the card id."""
    def make(role=ROLE, profile=PROFILE, limit=LIMIT, config=PAID):
        home = env.repo.parent / "hermes"
        settings.save_roles([_builder_row(), _row(role, profile, limit)])
        _config(home, profile, config)
        env.edit("id:: alpha\n", f"id:: alpha\nrole:: {role}\n")
        r = env.tick()
        assert [a["did"] for a in r["actions"]] == ["sent"], r
        env.board.set(env.card(), "running")
        return env.card()
    return make


def _home(env):
    return env.repo.parent / "hermes"


# -------------------------------------------------------------------- the hold --

def test_a_running_card_past_its_roles_limit_is_held(env, sent, stopped):
    """$0.06 of per-call work against a $0.05 limit: the card's workers are stopped and the card is held."""
    card = sent()
    _sessions(_home(env), PROFILE, [("s1", 0.06, "per_call")])
    _run(env, card, PROFILE, "s1")
    r = env.tick()
    assert [a["did"] for a in r["actions"]] == ["held"], r
    a = r["actions"][0]
    assert (a["node"], a["card"], a["role"]) == ("alpha", card, ROLE)
    assert a["reason"] == "spent $0.06 of $0.05 limit on role docs"    # both numbers at 2 decimals
    assert env.board.get(card)[0] == "blocked"
    assert _blocked_reason(env, card) == a["reason"]                   # the owner reads the same reason
    assert stopped == [[{"role": "submitter", "pid": 4242, "fp": 999}]]  # the card's own worker
    e = _holds(env)
    assert len(e) == 1 and (e[0]["card"], e[0]["role"], e[0]["spent"], e[0]["limit"]) == (card, ROLE, 0.06, 0.05)
    assert e[0]["blocked"] is True and e[0]["ended"] == 1 and e[0]["left"] == []


def test_a_card_under_its_limit_is_left_alone(env, sent, stopped):
    """$0.04 of $0.05: nothing is stopped, nothing is held, and the card keeps running."""
    card = sent()
    _sessions(_home(env), PROFILE, [("s1", 0.04, "per_call")])
    _run(env, card, PROFILE, "s1")
    assert env.tick()["actions"] == []
    assert env.board.get(card)[0] == "running" and _blocked_reason(env, card) == ""
    assert stopped == [] and _holds(env) == []


def test_the_limit_holds_at_exactly_the_amount_spent(env, sent, stopped):
    """The boundary: $0.05 spent of a $0.05 limit is held (the sum is >= the limit), and the whole card's
    runs are summed, not just the newest one."""
    card = sent()
    _sessions(_home(env), PROFILE, [("s1", 0.02, "per_call"), ("s2", 0.03, "per_call")])
    _run(env, card, PROFILE, "s1")
    _run(env, card, PROFILE, "s2")
    r = env.tick()
    assert [a["did"] for a in r["actions"]] == ["held"] and r["actions"][0]["spent"] == 0.05


def test_the_hold_happens_once(env, sent, stopped):
    """Held once: the card is blocked, so the next tick finds nothing running to judge."""
    card = sent()
    _sessions(_home(env), PROFILE, [("s1", 0.06, "per_call")])
    _run(env, card, PROFILE, "s1")
    assert [a["did"] for a in env.tick()["actions"]] == ["held"]
    r = env.tick()
    assert [a for a in r["actions"] if a["did"] == "held"] == []       # the blocked card is not judged again
    assert env.board.get(card)[0] == "blocked" and len(stopped) == 1 and len(_holds(env)) == 1


# ------------------------------------------------------- roles that cannot bill --

def test_a_subscription_role_is_not_held_for_cost(env, sent, stopped):
    """The plan's adversarial case: a subscription role with a $0.01 limit and a $5.00 session is NOT held."""
    card = sent(role="sub", profile="plangraph-sub", limit=0.01, config=SUB)
    _sessions(_home(env), "plangraph-sub", [("s1", 5.00, "subscription")])
    _run(env, card, "plangraph-sub", "s1")
    assert billing.may_bill("plangraph-sub") is False                  # nothing about it can cost dollars
    assert env.tick()["actions"] == []
    assert env.board.get(card)[0] == "running" and stopped == [] and _holds(env) == []


def test_a_subscription_profile_with_no_paid_fallback_is_not_held(env, sent, stopped):
    """The gate is the profile, not the session: a subscription profile with no paid fallback may_bill False,
    so even a session that billed per call does not put the card past its role's limit."""
    card = sent(role="sub", profile="plangraph-sub", limit=0.01, config=SUB)
    _sessions(_home(env), "plangraph-sub", [("s1", 5.00, "per_call")])
    _run(env, card, "plangraph-sub", "s1")
    assert billing.may_bill("plangraph-sub") is False
    assert env.tick()["actions"] == []
    assert env.board.get(card)[0] == "running" and stopped == [] and _holds(env) == []


@pytest.mark.parametrize("config, kind", [(LOCAL, "local"), (NO_PROVIDER, "unknown")])
def test_a_profile_that_cannot_bill_applies_no_dollar_limit(env, sent, stopped, config, kind):
    """An unknown billing kind applies no dollar limit: the gate is the profile, not the session. The session
    here billed per call, so a hold could only come from the profile gate being ignored."""
    card = sent(limit=0.01, config=config)
    _sessions(_home(env), PROFILE, [("s1", 5.00, "per_call")])
    _run(env, card, PROFILE, "s1")
    assert billing.billing_for_profile(PROFILE) == kind
    assert env.tick()["actions"] == []
    assert env.board.get(card)[0] == "running" and stopped == [] and _holds(env) == []


# --------------------------------------- a paid fallback, and whose sessions count --

def test_a_subscription_role_with_a_paid_fallback_is_limited_to_its_per_call_sessions(env, sent, stopped):
    """may_bill is true because the fallback can cost money, so the limit applies -- and only the fallback
    session is dollars: $5.00 of subscription work plus $0.06 of per-call work is $0.06 spent."""
    card = sent(role="subpaid", profile="plangraph-subpaid", limit=LIMIT, config=SUB_PAID)
    _sessions(_home(env), "plangraph-subpaid", [("s1", 5.00, "subscription"), ("s2", 0.06, "per_call")])
    _run(env, card, "plangraph-subpaid", "s1")
    _run(env, card, "plangraph-subpaid", "s2")
    assert billing.may_bill("plangraph-subpaid") is True
    r = env.tick()
    assert [a["did"] for a in r["actions"]] == ["held"], r
    assert r["actions"][0]["spent"] == 0.06
    assert r["actions"][0]["reason"] == "spent $0.06 of $0.05 limit on role subpaid"


def test_a_subscription_role_with_a_paid_fallback_is_not_held_for_a_subscription_session(env, sent, stopped):
    """The same role with only subscription sessions: $5.00 of subscription work is not $5.00 of spend."""
    card = sent(role="subpaid", profile="plangraph-subpaid", limit=LIMIT, config=SUB_PAID)
    _sessions(_home(env), "plangraph-subpaid", [("s1", 5.00, "subscription")])
    _run(env, card, "plangraph-subpaid", "s1")
    assert env.tick()["actions"] == []
    assert env.board.get(card)[0] == "running" and stopped == [] and _holds(env) == []


def test_a_per_call_roles_subscription_session_is_not_counted(env, sent, stopped):
    """The role's profile bills per call, but this session was included in a subscription: not dollars."""
    card = sent(limit=0.01)
    _sessions(_home(env), PROFILE, [("s1", 5.00, "subscription")])
    _run(env, card, PROFILE, "s1")
    assert billing.billing_for_profile(PROFILE) == "per_call"
    assert env.tick()["actions"] == []
    assert env.board.get(card)[0] == "running" and stopped == [] and _holds(env) == []


# ----------------------------------------------------- nothing to judge it against --

def test_a_role_with_no_dollar_limit_is_never_held(env, sent, stopped):
    """A per-call role with no limit stored: $5.00 of work is not a hold."""
    card = sent(limit=None)
    _sessions(_home(env), PROFILE, [("s1", 5.00, "per_call")])
    _run(env, card, PROFILE, "s1")
    assert env.tick()["actions"] == []
    assert env.board.get(card)[0] == "running" and stopped == [] and _holds(env) == []


def test_a_card_that_is_not_running_is_not_held(env, sent, stopped):
    """The brief says a running card: a card still waiting for a worker has spent nothing."""
    card = sent(limit=0.01)
    _sessions(_home(env), PROFILE, [("s1", 5.00, "per_call")])
    _run(env, card, PROFILE, "s1")
    env.board.set(card, "ready")
    assert env.tick()["actions"] == []
    assert env.board.get(card)[0] == "ready" and stopped == [] and _holds(env) == []


def test_a_run_with_no_session_id_costs_nothing(env, sent, stopped):
    """A run whose session is unknown (an older Hermes, or a pruned session) never fires the limit."""
    card = sent(limit=0.01)
    _sessions(_home(env), PROFILE, [("s1", 5.00, "per_call")])
    env.board.con.execute("insert into task_runs(task_id,profile,status,started_at,ended_at,outcome,summary,"
                          "metadata,worker_pid,worker_started_at) values (?,?,?,?,?,?,?,?,?,?)",
                          (card, PROFILE, "running", 1000, None, None, "", "{}", 4242, 999))
    env.board.con.commit()
    assert env.tick()["actions"] == [] and _holds(env) == []


# --------------------------------------- the run Hermes has not stamped (a worker spending now) --

def test_a_running_run_with_no_stamped_session_is_held_by_its_worktree(env, sent, stopped):
    """The run that is going on now: Hermes stamps no session id until the worker hands off, so its session is
    found in the profile's state.db by the card's worktree and the run's own start -- and the card is held,
    which is the only way the limit can stop a worker that is still spending."""
    card = sent()
    _sessions(_home(env), PROFILE, [("s1", 0.06, "per_call")], cwd=str(env.wt()), started_at=1001.5)
    _run(env, card, PROFILE, None, started_at=1000)          # metadata NULL: exactly what Hermes leaves
    r = env.tick()
    assert [a["did"] for a in r["actions"]] == ["held"], r
    assert r["actions"][0]["reason"] == "spent $0.06 of $0.05 limit on role docs"
    assert env.board.get(card)[0] == "blocked" and len(stopped) == 1
    assert _holds(env)[0]["spent"] == 0.06


def test_a_run_that_ended_without_a_hand_off_is_still_counted(env, sent, stopped):
    """A run that died (blocked, crashed, timed out) stamps nothing either: its session is found by the run's
    own window, so the money it spent before it stopped is still the card's spend."""
    card = sent()
    _sessions(_home(env), PROFILE, [("s1", 0.06, "per_call")], cwd=str(env.wt()), started_at=1001.0)
    _run(env, card, PROFILE, None, status="crashed", started_at=1000, ended_at=1100)
    r = env.tick()
    assert [a["did"] for a in r["actions"]] == ["held"], r
    assert r["actions"][0]["spent"] == 0.06


def test_a_session_of_another_worktree_is_not_this_cards_spend(env, sent, stopped):
    """Two cards of one plan run in different worktrees: a kanban session whose cwd is not this card's
    worktree is another card's money, whatever it cost."""
    card = sent(limit=0.01)
    _sessions(_home(env), PROFILE, [("s_other", 5.00, "per_call")], cwd="/somewhere/else", started_at=1001.0)
    _run(env, card, PROFILE, None, started_at=1000)
    assert env.tick()["actions"] == [] and stopped == [] and _holds(env) == []


def test_a_session_that_started_before_the_run_is_not_counted(env, sent, stopped):
    """A worktree can outlive a card: a kanban session that started before this run began (the card that ran
    here earlier) is outside the run's window and is not dollars for this card."""
    card = sent(limit=0.01)
    _sessions(_home(env), PROFILE, [("s_old", 5.00, "per_call")], cwd=str(env.wt()), started_at=900.0)
    _run(env, card, PROFILE, None, started_at=1000)
    assert env.tick()["actions"] == [] and stopped == [] and _holds(env) == []


def test_a_session_is_counted_once_however_many_runs_point_at_it(env, sent, stopped):
    """One session, two of the card's runs: the stamped run and the unstamped one that finds the same session
    add up to $0.06, not $0.12."""
    card = sent()
    _sessions(_home(env), PROFILE, [("s1", 0.06, "per_call")], cwd=str(env.wt()), started_at=1001.0)
    _run(env, card, PROFILE, "s1", status="blocked", started_at=900, ended_at=1000)   # stamped
    _run(env, card, PROFILE, None, started_at=1000)                                   # unstamped: finds s1
    r = env.tick()
    assert [a["did"] for a in r["actions"]] == ["held"], r
    assert r["actions"][0]["spent"] == 0.06


def test_a_dollar_hold_stops_the_workers_once_and_still_sweeps_the_copy(env, sent, stopped, monkeypatch):
    """The hold stops the card's workers before blocking it. When the stop is then raised for the owner, the
    leftover sweep must not signal those workers a second time, but it still ends anything left in the copy."""
    swept = []
    monkeypatch.setattr(env.factory, "_end_in_tree", lambda wt: swept.append(wt) or {"ended": [], "left": []})
    card = sent()
    _sessions(_home(env), PROFILE, [("s1", 0.06, "per_call")])
    _run(env, card, PROFILE, "s1")
    env.tick()
    env.tick()
    assert len(stopped) == 1                                    # the hold's own stop, nothing more
    assert swept                                                # the copy was still swept when it was raised
