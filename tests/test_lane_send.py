"""Send a task in lane flow: one card per task, the body names the reviewer, --max-retries / --max-runtime from
frontmatter, no review card; single-sequence profiles and code clashes still hold. `hermes` is faked: the test
asserts the exact `hermes kanban create` arguments."""
import json

import pytest

P = "Projects/Lane/Plan.md"
PLAN = """---
type: plan
board: lanes
flow: lane
assignee: builder
reviewer: reviewer
max_retries: 2
max_runtime: 30m
---
# Lane plan

## Alpha
id:: alpha
code:: src/alpha.py
size:: S
accept:: run: pytest -q tests/test_alpha.py

## Beta
id:: beta
code:: src/beta.py
size:: S
accept:: run: pytest -q tests/test_beta.py

## Gamma
id:: gamma
code:: src/beta.py
size:: S
accept:: run: pytest -q tests/test_gamma.py

## Delta
id:: delta
needs:: alpha
code:: src/delta.py
size:: S
accept:: run: pytest -q tests/test_delta.py
"""


def _cfg(path, text):
    path.mkdir(parents=True, exist_ok=True)
    (path / "config.yaml").write_text(text)


@pytest.fixture()
def env(tmp_path, monkeypatch):
    home = tmp_path / "hermes"
    _cfg(home, "model: {default: big, provider: cloud}\n")
    _cfg(home / "profiles" / "builder", "model: {default: m, provider: lan}\n")
    _cfg(home / "profiles" / "reviewer", "model: {default: big, provider: cloud}\n")
    (home / "kanban" / "boards" / "lanes").mkdir(parents=True)
    v = tmp_path / "vault"
    (v / "Projects" / "Lane").mkdir(parents=True)
    (v / P).write_text(PLAN)
    from plangraph import dispatch, overlays, registry, service
    monkeypatch.setattr(registry, "HERMES", home)
    monkeypatch.setattr(overlays, "HERMES", home)
    monkeypatch.setattr(service, "VAULT", v)
    monkeypatch.setenv("PLANGRAPH_JOURNAL_DIR", str(tmp_path / "j"))
    calls = []

    def fake(*args, timeout=60, input=None):
        calls.append({"args": list(args), "input": input})
        return type("R", (), {"returncode": 0, "stdout": json.dumps({"id": f"t_{len(calls):08x}"}), "stderr": ""})()

    monkeypatch.setattr(dispatch, "_hermes", fake)
    return type("E", (), {"calls": calls, "dispatch": dispatch, "vault": v, "home": home, "tmp": tmp_path})


def edit(env, old, new):
    p = env.vault / P
    assert old in p.read_text()
    p.write_text(p.read_text().replace(old, new, 1))


def send(env, nodes, **kw):
    return env.dispatch.dispatch(P, "lanes", "builder", nodes=nodes, dry_run=False, **kw)


def test_exact_create_arguments(env):
    r = send(env, ["alpha"])
    assert not r["errors"] and len(env.calls) == 1
    c = env.calls[0]
    assert c["args"] == ["--board", "lanes", "create", "Alpha", "--body-file", "-", "--assignee", "builder",
                         "--idempotency-key", f"plangraph:{P}:alpha", "--created-by", "plangraph", "--json",
                         "--initial-status", "blocked", "--max-runtime", "30m", "--max-retries", "2"]
    assert r["created"][0]["card"] == "t_00000001"


def test_unheld_send_has_no_initial_status(env):
    send(env, ["alpha"], hold=False)
    a = env.calls[0]["args"]
    assert "--initial-status" not in a and a[-4:] == ["--max-runtime", "30m", "--max-retries", "2"]


def test_body_names_the_reviewer_and_drops_the_old_rule(env):
    send(env, ["alpha"])
    body = env.calls[0]["input"]
    assert "## Hand-off (REQUIRED)" in body
    assert 'kanban_request_review with reviewer="reviewer"' in body and "do NOT call kanban_complete" in body
    assert "Don't request review" not in body
    assert body.index("## Hand-off (REQUIRED)") < body.index("## Stop and report if")
    assert "pytest -q tests/test_alpha.py" in body  # the contract is still there


def test_body_hand_off_follows_the_old_rule_even_with_commit_on_accept(env):
    edit(env, "flow: lane\n", "flow: lane\ncommit_on_accept: true\n")
    send(env, ["alpha"])
    body = env.calls[0]["input"]
    assert "Don't request review" not in body and "complete the card with a short summary" not in body
    assert "Do not commit." in body  # the other commit_on_accept rules stay


def test_one_card_per_task_no_review_card(env):
    r = send(env, ["alpha", "delta"])
    assert not r["errors"]
    assert [x["node"] for x in r["created"]] == ["alpha", "delta"]
    assert len(env.calls) == 2
    for c in env.calls:
        assert c["args"][:3] == ["--board", "lanes", "create"]
        assert "review" not in c["args"][3].lower()
        assert not any(a.startswith("plangraph:") and a.count(":") > 2 for a in c["args"])
    # needs:: becomes a parent link on the one card
    assert env.calls[1]["args"][env.calls[1]["args"].index("--parent") + 1] == "t_00000001"


def test_missing_settings_leave_flags_off(env):
    edit(env, "max_retries: 2\nmax_runtime: 30m\n", "")
    send(env, ["alpha"])
    a = env.calls[0]["args"]
    assert "--max-retries" not in a and "--max-runtime" not in a


def test_caller_max_runtime_beats_frontmatter(env):
    send(env, ["alpha"], max_runtime="45m")
    a = env.calls[0]["args"]
    assert a[a.index("--max-runtime") + 1] == "45m"


def test_dry_run_reports_the_lane_settings_and_makes_nothing(env):
    r = env.dispatch.dispatch(P, "lanes", "builder", nodes=["alpha"], dry_run=True)
    assert r["flow"] == "lane" and r["reviewer"] == "reviewer" and r["max_retries"] == 2 and r["max_runtime"] == "30m"
    assert env.calls == []
    assert "Hand-off" not in (r["cards"][0]["brief"] or "")  # the body is built at send time


@pytest.mark.parametrize("old,new,msg", [
    ("reviewer: reviewer\n", "", "needs a reviewer"),
    ("reviewer: reviewer\n", "reviewer: builder\n", "must not be the builder"),
    ("reviewer: reviewer\n", "reviewer: ghost\n", "unknown reviewer profile 'ghost'"),
    ("max_retries: 2", "max_retries: lots", "max_retries"),
    ("max_retries: 2", "max_retries: 0", "max_retries"),
    ("max_runtime: 30m", "max_runtime: soon", "max_runtime"),
])
def test_bad_lane_settings_refuse_before_any_card(env, old, new, msg):
    edit(env, old, new)
    r = send(env, ["alpha"])
    assert r["refused"] and env.calls == []
    assert any(msg in e["error"] for e in r["errors"]), r["errors"]


def test_old_flow_is_untouched(env):
    edit(env, "flow: lane\n", "")
    send(env, ["alpha"])
    a = env.calls[0]["args"]
    assert "--max-retries" not in a and "--max-runtime" not in a  # old flow takes only the caller's max_runtime
    assert "Hand-off (REQUIRED)" not in env.calls[0]["input"]


def test_a_concurrency_1_profile_is_not_chained(env):
    # `concurrency:` in a profile config used to make a serial lane; Hermes's own cap is the only limit now
    _cfg(env.home / "profiles" / "builder", "model: {default: m, provider: lan}\nconcurrency: 1\n")
    send(env, ["alpha", "beta"])
    assert len(env.calls) == 2 and all("--parent" not in c["args"] for c in env.calls)


def test_old_flow_still_dispatches_without_chaining(env):
    edit(env, "flow: lane\n", "")
    _cfg(env.home / "profiles" / "builder", "model: {default: m, provider: lan}\nconcurrency: 1\n")
    r = send(env, ["alpha", "beta", "delta"])
    assert not r["errors"] and len(r["created"]) == 3
    by = {c["node"]: c for c in r["created"]}
    assert by["alpha"]["parents"] == [] and by["beta"]["parents"] == []
    assert by["delta"]["parents"] == [by["alpha"]["card"]]  # only the real needs:: edge


def test_clashing_tasks_are_not_sent_together(env):
    r = send(env, ["beta", "gamma"])
    assert [x["node"] for x in r["created"]] == ["beta"]
    why = next(s["why"] for s in r["skipped"] if s["node"] == "gamma")
    assert "shares code with 'Beta'" in why and "in flight" in why
    assert len(env.calls) == 1


def test_clash_with_an_open_card_blocks_the_send(env):
    edit(env, "id:: beta\n", "id:: beta\ncard:: t_open01\n")
    r = send(env, ["gamma"])
    assert r["created"] == [] and env.calls == []
    assert "shares code with 'Beta'" in r["skipped"][0]["why"]


def test_old_flow_does_not_skip_clashes(env):
    edit(env, "flow: lane\n", "")
    r = send(env, ["beta", "gamma"])
    assert [x["node"] for x in r["created"]] == ["beta", "gamma"]


def test_journal_marks_the_card_as_lane(env):
    send(env, ["alpha"])
    from plangraph import journal
    evs = journal.read_entries(P, kinds=["card.dispatched"])
    assert evs and evs[-1]["flow"] == "lane" and evs[-1]["reviewer"] == "reviewer"
