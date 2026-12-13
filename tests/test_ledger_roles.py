"""The ledger grouped by task role: rounds, worker time, tokens and (where billed) cost.

`retro.ledger` gains a `by_role` block: the plan's BUILD cards grouped by the `task_role` their
`card.dispatched` entry froze (an entry from before roles existed has none, so that work is the
builder's). Each run's OWN session decides what it cost — `billing.session_kind` of the session row
behind the run, found through the board's `task_runs.metadata` (`worker_session_id`) — so a
subscription role's OpenRouter fallback run is counted as the per_call work it really was, and a role
with no per_call run reports None rather than 0. `fallback_runs` counts the runs that fell back to a
paid provider and `local_share` is the share of the grouped worker time (rate-limit waits excluded)
that ran on local billing.

Adversarial cases pinned here: a subscription role with one OpenRouter fallback session shows that
session's cost and fallback_runs 1; a per_call role beside a local one takes all the cost and none of
the local time (the share follows time, not cost); a journal with no task_role fields gives one
'builder' row and leaves every other key of `ledger()` as it was.
"""
import json
import shutil
import sqlite3
from pathlib import Path

import pytest

FIX = Path(__file__).parent / "fixtures" / "vault"
P = "Projects/Demo/Plan.md"
T0 = 1_800_000_000.0

SUB = "model:\n  provider: claude-subscription\n  default: claude-x\n"
PAID = "model:\n  provider: openrouter\n  default: deepseek/deepseek-v4.1-flash\n"
LOCAL = "model:\n  provider: llama-local\n  default: my-model\n  base_url: http://localhost:8080/v1\n"


@pytest.fixture()
def env(tmp_path, monkeypatch):
    d = tmp_path / "vault"
    shutil.copytree(FIX, d)
    monkeypatch.setenv("PLANGRAPH_JOURNAL_DIR", str(tmp_path / "journal"))
    from plangraph import journal, service
    monkeypatch.setattr(service, "VAULT", d)
    return service, journal


def _home(tmp_path, monkeypatch) -> Path:
    """A fake HERMES home the overlays, the registry and the billing reader all point at."""
    from plangraph import overlays, registry
    home = tmp_path / "hermes"
    home.mkdir(exist_ok=True)
    monkeypatch.setattr(overlays, "HERMES", home)
    monkeypatch.setattr(registry, "HERMES", home)
    return home


def _config(home: Path, name: str, text: str):
    """A profile's config.yaml: the CONFIGURED primary provider billing_for_profile reads."""
    d = home if name == "default" else home / "profiles" / name
    d.mkdir(parents=True, exist_ok=True)
    (d / "config.yaml").write_text(text, encoding="utf-8")


def _state_db(home: Path, profile: str, sessions: list[tuple], billing_cols: bool = True):
    """A fake profile state.db. Each session: (id, model, input_tokens, output_tokens, cache_read_tokens,
    actual_cost_usd, estimated_cost_usd, billing_provider, billing_base_url, billing_mode). With
    billing_cols=False the table is an older Hermes one, with no billing columns to classify."""
    db = home / "state.db" if profile == "default" else home / "profiles" / profile / "state.db"
    db.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(db)
    if billing_cols:
        con.execute("create table sessions (id text primary key, model text, input_tokens int,"
                    " output_tokens int, cache_read_tokens int, actual_cost_usd real,"
                    " estimated_cost_usd real, billing_provider text, billing_base_url text,"
                    " billing_mode text)")
        con.executemany("insert into sessions values (?,?,?,?,?,?,?,?,?,?)", sessions)
    else:
        con.execute("create table sessions (id text primary key, model text, input_tokens int)")
        con.executemany("insert into sessions values (?,?,?)", sessions)
    con.commit()
    con.close()
    return db


def _board(home: Path, cards: dict):
    """A fake board at HERMES/kanban.db (board name 'default'): cards -> their run attempts.
    Each run: started_at, ended_at and optionally profile, outcome and session (the run's
    `worker_session_id`, as the board's task_runs.metadata carries it)."""
    con = sqlite3.connect(home / "kanban.db")
    con.execute("create table tasks (id text primary key, title text, status text, assignee text,"
                " branch_name text, completed_at int, started_at int, result text)")
    con.execute("create table task_runs (id integer primary key autoincrement, task_id text, profile text,"
                " status text, outcome text, summary text, started_at int, ended_at int, metadata text,"
                " error text)")
    for cid, runs in cards.items():
        profile = runs[0].get("profile", "builder")
        con.execute("insert into tasks values (?,?,?,?,?,?,?,?)",
                    (cid, "card", "done", profile, None, runs[-1]["ended_at"], runs[0]["started_at"], ""))
        for r in runs:
            meta = json.dumps({"worker_session_id": r["session"]}) if r.get("session") else None
            con.execute("insert into task_runs (task_id, profile, status, outcome, summary, started_at,"
                        " ended_at, metadata, error) values (?,?,?,?,?,?,?,?,?)",
                        (cid, r.get("profile", profile), "done", r.get("outcome", "completed"), "",
                         r["started_at"], r["ended_at"], meta, ""))
    con.commit()
    con.close()


def _ev(journal, kind, ts, node, **f):
    journal.append(journal.envelope(kind, P, "test", node, ts=ts, **f))


def test_a_subscription_role_counts_its_openrouter_fallback_run(env, tmp_path, monkeypatch):
    """A subscription role whose one run went out on OpenRouter: the role is still a subscription role
    (billing_for_profile reads its config), yet that session's cost is the role's cost."""
    svc, journal = env
    home = _home(tmp_path, monkeypatch)
    _config(home, "subs", SUB + "fallback_providers:\n  - provider: openrouter\n"
                                "    model: deepseek/deepseek-v4.1-flash\n")
    _state_db(home, "subs", [("s1", "claude-x", 1000, 100, 0, None, 0.42, "openrouter", "", "")])
    _board(home, {"t_d1": [{"started_at": T0 + 60, "ended_at": T0 + 660, "profile": "subs",
                            "session": "s1"}]})
    _ev(journal, "card.dispatched", T0, "api", card="t_d1", board="default", profile="subs",
        task_role="docs")
    journal.run_finished(P, "api", "t_d1", "completed", T0 + 60, T0 + 660, role="subs",
                         board="default", tokens_in=1000, tokens_out=100, cost_usd=0.42)
    from plangraph import billing, retro
    assert billing.billing_for_profile("subs") == "subscription"      # configured, not its sessions
    assert billing.session_kind_for("subs", "s1") == "per_call"       # but this session was paid
    d = retro.ledger(P)
    assert d["by_role"]["roles"] == [{"name": "docs", "rounds": 1, "worker_seconds": 600.0,
                                      "tokens": 1100, "cost_usd": 0.42, "fallback_runs": 1}]
    assert d["by_role"]["local_share"] == 0.0
    text = retro.render_ledger(d)
    assert "By task role (build cards, grouped by the role each was sent on):" in text
    assert "- docs: 1 round, 10m worker, 1,100 tokens, cost $0.4200, 1 fallback run" in text
    assert "Local share of worker time: 0.0%" in text


def test_only_the_per_call_role_costs_and_the_share_follows_time(env, tmp_path, monkeypatch):
    """A per_call role beside a local one: only the per_call role has a cost, and local_share is the
    local share of TIME — the local role's much bigger journaled cost is not a cost at all."""
    svc, journal = env
    home = _home(tmp_path, monkeypatch)
    _config(home, "paid", PAID)
    _config(home, "loc", LOCAL)
    _state_db(home, "paid", [("sp", "m", 1000, 100, 0, 0.25, None, "openrouter", "", "")])
    _state_db(home, "loc", [("sl", "m", 2000, 200, 0, 5.0, None, "llama-local",
                             "http://localhost:8080/v1", "")])
    _board(home, {"t_p1": [{"started_at": T0 + 60, "ended_at": T0 + 660, "profile": "paid",
                            "session": "sp"}],
                  "t_l1": [{"started_at": T0 + 700, "ended_at": T0 + 2500, "profile": "loc",
                            "session": "sl"}]})
    _ev(journal, "card.dispatched", T0, "api", card="t_p1", board="default", profile="paid",
        task_role="paid-docs")
    _ev(journal, "card.dispatched", T0, "api", card="t_l1", board="default", profile="loc",
        task_role="local-docs")
    journal.run_finished(P, "api", "t_p1", "completed", T0 + 60, T0 + 660, role="paid",
                         board="default", tokens_in=1000, tokens_out=100, cost_usd=0.25)
    journal.run_finished(P, "api", "t_l1", "completed", T0 + 700, T0 + 2500, role="loc",
                         board="default", tokens_in=2000, tokens_out=200, cost_usd=5.0)
    from plangraph import retro
    d = retro.ledger(P)
    rows = {r["name"]: r for r in d["by_role"]["roles"]}
    assert rows["paid-docs"]["cost_usd"] == 0.25 and rows["paid-docs"]["fallback_runs"] == 0
    assert rows["local-docs"]["cost_usd"] is None        # local billing: no dollars, and never 0
    assert rows["local-docs"]["worker_seconds"] == 1800.0 and rows["local-docs"]["tokens"] == 2200
    # 1800 of the grouped 2400 seconds ran locally — a share of time, not of the $5.25 recorded
    assert d["by_role"]["local_share"] == 0.75
    assert d["by_role"]["local_share"] != round(0.25 / 5.25, 4)


def test_a_journal_without_task_role_gives_one_builder_row(env, tmp_path, monkeypatch):
    """An older journal: no task_role anywhere gives one 'builder' row, and every other key of the
    ledger dict is exactly what it was before the block existed."""
    svc, journal = env
    home = tmp_path / "hermes"
    home.mkdir(exist_ok=True)
    from plangraph import overlays, registry
    monkeypatch.setattr(overlays, "HERMES", home)     # no board and no state.db: journal only
    monkeypatch.setattr(registry, "HERMES", home)
    _ev(journal, "card.dispatched", T0, "api", card="t_b1")
    journal.run_finished(P, "api", "t_b1", "completed", T0 + 60, T0 + 660, role="builder",
                         tokens_in=1000, tokens_out=100, cache_reads=50, cost_usd=0.123456)
    from plangraph import retro
    d = retro.ledger(P)
    assert d["by_role"]["roles"] == [{"name": "builder", "rounds": 1, "worker_seconds": 600.0,
                                      "tokens": 1100, "cost_usd": None, "fallback_runs": 0}]
    assert d["by_role"]["local_share"] == 0.0
    assert set(d) == {"plan", "title", "tasks", "totals", "roles", "costs", "by_role"}
    assert d["costs"] == {"builder": 0.1235} and d["totals"]["cost_usd"] == 0.1235
    assert d["totals"]["tokens_in"] == 1000 and d["totals"]["worker_wall_s"] == 600.0
    assert d["roles"]["builder"]["runs"] == 1
    task = {x["id"]: x for x in d["tasks"]}["api"]
    assert task["builder_rounds"] == 1
    # the old lines are still there; the new block is additive
    text = retro.render_ledger(d)
    assert "Per-role totals (every worker run, incl. rework and retries):" in text
    assert "TOTAL: 1,000 tokens in / 100 out" in text
    assert "- builder: 1 round, 10m worker, 1,100 tokens, no per-call cost" in text


def test_a_review_card_is_no_roles_round(env, tmp_path, monkeypatch):
    """A review card (the entry's `role` is the run kind 'review') carries no task_role and is no build
    round: neither it nor its reviewer run lands in a role's row."""
    svc, journal = env
    home = tmp_path / "hermes"
    home.mkdir(exist_ok=True)
    from plangraph import overlays, registry
    monkeypatch.setattr(overlays, "HERMES", home)
    monkeypatch.setattr(registry, "HERMES", home)
    _ev(journal, "card.dispatched", T0, "api", card="t_b1", task_role="docs")
    _ev(journal, "card.dispatched", T0, "api", card="t_r1", role="review")
    journal.run_finished(P, "api", "t_b1", "completed", T0 + 60, T0 + 660, role="docs",
                         tokens_in=10, tokens_out=1)
    journal.run_finished(P, "api", "t_r1", "completed", T0 + 700, T0 + 1300, role="reviewer",
                         tokens_in=999, tokens_out=9)
    from plangraph import retro
    rows = retro.ledger(P)["by_role"]["roles"]
    assert [r["name"] for r in rows] == ["docs"]
    assert rows[0]["rounds"] == 1 and rows[0]["tokens"] == 11


def test_rate_limit_waits_stay_out_and_unreadable_billing_is_no_cost(env, tmp_path, monkeypatch):
    """A rate-limited attempt is wait, not worker time, so it stays out of local_share; a role whose
    session billing cannot be read (an older state.db) reports no cost rather than 0."""
    svc, journal = env
    home = _home(tmp_path, monkeypatch)
    _config(home, "loc", LOCAL)
    _state_db(home, "loc", [("sl", "m", 1, 1, 0, 0.0, None, "llama-local",
                             "http://localhost:8080/v1", "")])
    _state_db(home, "old", [("so", "m", 1)], billing_cols=False)   # an older Hermes: no billing columns
    _board(home, {"t_l1": [{"started_at": T0, "ended_at": T0 + 600, "profile": "loc",
                            "outcome": "rate_limited"},
                           {"started_at": T0 + 600, "ended_at": T0 + 1200, "profile": "loc",
                            "session": "sl"}],
                  "t_o1": [{"started_at": T0, "ended_at": T0 + 600, "profile": "old",
                            "session": "so"}]})
    _ev(journal, "card.dispatched", T0, "api", card="t_l1", board="default", profile="loc",
        task_role="local-docs")
    _ev(journal, "card.dispatched", T0, "api", card="t_o1", board="default", profile="old",
        task_role="old-docs")
    journal.run_finished(P, "api", "t_l1", "rate_limited", T0, T0 + 600, role="loc", board="default")
    journal.run_finished(P, "api", "t_l1", "completed", T0 + 600, T0 + 1200, role="loc",
                         board="default", tokens_in=10, tokens_out=1)
    journal.run_finished(P, "api", "t_o1", "completed", T0, T0 + 600, role="old", board="default",
                         tokens_in=20, tokens_out=2, cost_usd=0.9)
    from plangraph import retro
    d = retro.ledger(P)
    rows = {r["name"]: r for r in d["by_role"]["roles"]}
    assert rows["local-docs"]["worker_seconds"] == 600.0     # the rate-limited 600s is not worker time
    assert rows["local-docs"]["cost_usd"] is None
    assert rows["old-docs"]["cost_usd"] is None              # unreadable billing: no dollars, never 0
    assert rows["old-docs"]["tokens"] == 22
    assert d["by_role"]["local_share"] == 0.5                # 600 local of the grouped 1200 seconds
    text = retro.render_ledger(d)
    assert "no per-call cost" in text and "Local share of worker time: 50.0%" in text
