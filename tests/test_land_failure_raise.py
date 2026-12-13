"""A landing refused after the reviewer approved it is raised for the owner, once per failed worktree state.

`_lane_land` and the pull-request path (`_lane_pr`) journal `factory.land_failed` through their local `fail`
helper, and that used to be all they did: `_lane_done` returned an empty action list once the recorded failure
fingerprint matched the current worktree, no `factory.raised` line was written, `_notify_owner` was never
called, and the card sat in `done` for hours holding every task that shares its files. A repository pre-push
hook refusing the push is one way to get there.

A refused landing now raises the card the way a blocked one is raised: `factory.raised` with the card, the
hand-off event id and the first lines of the error, plus one owner message, keyed on the `_tree_fingerprint`
the `factory.land_failed` entry carries and on the same test `_lane_done` uses to decide it will not retry.
A repeat on the identical worktree state raises and notifies once, not every tick; a state the owner changes
fails again and raises again. The card reads as held for the owner in the plan view (`_lane_stage` turns the
raise into a stopped stage) and in the idle reason (`_idle_reasons`).

Uses the lane fixture board and repo from the reconciler tests; the pull-request fake is the one the
`land: pr` tests use.
"""
from plangraph import factory, notify, service
from test_land_pr import FakeGitHub  # noqa: F401  (the fake gh the pull-request tests use)
from test_reconciler import P, _git, build, env  # noqa: F401


def _approved(env, text=3):
    """Send alpha, build it, get the reviewer's approval: its card sits in `done`, waiting for its landing."""
    assert [a["did"] for a in env.tick()["actions"]] == ["sent"]
    c = env.card()
    env.board.set(c, "running")
    build(env, text)
    env.board.builder_ships(c)
    env.board.reviewer_approves(c)
    return c


def _master_moves(env):
    """Master takes a different `a.py`, so the landing merge conflicts: `_lane_land`'s `fail` runs."""
    (env.repo / "a.py").write_text("A = 9\n")
    _git(env.repo, "commit", "-qam", "meanwhile")


def _told(monkeypatch):
    """The owner's messages, in order: (key, text) per `notify.once`."""
    told: list[tuple[str, str]] = []
    monkeypatch.setattr(notify, "once", lambda key, text, **k: told.append((key, text)) or True)
    return told


def _dids(r):
    return [a["did"] for a in r["actions"]]


# ------------------------------------------------------- a refused merge --
def test_a_refused_landing_raises_the_card_and_tells_the_owner(env, monkeypatch):
    c = _approved(env)
    _master_moves(env)
    told = _told(monkeypatch)

    r = env.tick()
    assert _dids(r) == ["verified", "decided", "land failed"], r     # the landing is tried and refused
    assert env.kinds("factory.raised") == []                        # the tick that failed reports the failure

    assert env.tick()["actions"] == []                              # the tick after it holds the card for the owner
    lf = env.kinds("factory.land_failed")[-1]
    raised = env.kinds("factory.raised")
    assert len(raised) == 1, raised
    ev = raised[0]
    assert ev["card"] == c and ev["node"] == "alpha" and ev["what"] == "land_failed"
    # the hand-off event and the failed worktree state: the values the land_failed entry carries
    assert ev["event"] == lf["event"] and ev["fingerprint"] and ev["fingerprint"] == lf["fingerprint"]
    assert "the landing failed" in ev["reason"] and "conflict" in ev["reason"]
    assert len(told) == 1 and "held for you" in told[0][1] and "conflict" in told[0][1]
    assert told[0][0] == f"raised:{c}:{lf['event']}:{lf['fingerprint']}"
    # the plan view reads as held for the owner, and nothing landed
    st = env.stage()
    assert st["stage"] == "stopped" and st["lane_stage"] == "stopped" and "the landing failed" in st["reasons"][0]
    assert env.status() != "done" and env.wt().is_dir() and not env.kinds("factory.landed")


def test_two_ticks_on_the_same_failed_state_raise_and_notify_once(env, monkeypatch):
    c = _approved(env)
    _master_moves(env)
    told = _told(monkeypatch)

    assert "land failed" in _dids(env.tick())          # tried, refused
    assert env.tick()["actions"] == []                 # the tick that raises the card takes no action
    assert env.tick()["actions"] == []                 # and neither does the one after it

    raised = env.kinds("factory.raised")
    assert len(raised) == 1 and raised[0]["card"] == c
    assert len(told) == 1                              # one message, not one per tick
    assert env.stage()["stage"] == "stopped"           # and it still reads as held


def test_a_multi_line_error_keeps_only_its_first_lines(env, monkeypatch):
    _approved(env)
    boom = "\n".join(f"line {n} of the hook output" for n in range(1, 8))
    monkeypatch.setattr(service, "commit_owned", lambda *a, **k: {"error": boom})
    told = _told(monkeypatch)

    assert "land failed" in _dids(env.tick())
    assert env.tick()["actions"] == []

    ev = env.kinds("factory.raised")[-1]
    assert "line 1" in ev["reason"] and "line 2" in ev["reason"] and "line 3" in ev["reason"]
    assert "line 4" not in ev["reason"] and "line 7" not in ev["reason"]
    assert len(told) == 1
    assert "line 1" in told[0][1] and "line 4" not in told[0][1] and "line 7" not in told[0][1]


def test_a_failure_on_a_changed_worktree_state_raises_again(env, monkeypatch):
    c = _approved(env)
    _master_moves(env)
    told = _told(monkeypatch)

    assert "land failed" in _dids(env.tick())
    assert env.tick()["actions"] == []
    first = env.kinds("factory.raised")[-1]
    assert len(told) == 1

    (env.wt() / "a.py").write_text("A = 3\n# the owner changed the copy\n")   # a new worktree state

    assert "land failed" in _dids(env.tick())          # tried once more on the new state, and failed again
    assert env.tick()["actions"] == []
    raised = env.kinds("factory.raised")
    assert len(raised) == 2 and raised[-1]["card"] == c
    assert raised[-1]["fingerprint"] != first["fingerprint"]
    assert raised[-1]["event"] == first["event"]       # the same hand-off, a different state
    assert len(told) == 2 and told[1][0] != told[0][0]  # a second message, with its own key
    assert env.status() != "done" and not env.kinds("factory.landed")


# ----------------------------------------------------------- a red CI check --
def test_a_ci_refusal_raises_once_and_is_still_retried_when_the_tip_moves(env, monkeypatch):
    """The `_ci_refused` path is untouched: the refusal is still retried when the integration tip moves, and
    the owner hears about it once per failed worktree state."""
    env.edit("commit_on_accept: true\n",
             "commit_on_accept: true\nci_check: ! grep -rl BAD --include='*.py' .\n")
    c = _approved(env)
    (env.wt() / "a.py").write_text("A = 3\nBAD\n")     # the project's own check is red on this work
    told = _told(monkeypatch)

    assert "land failed" in _dids(env.tick())          # the landing is tried, the CI check refuses it
    lf = env.kinds("factory.land_failed")[-1]
    assert lf["ci"] is True and lf["ci_base"] and "CI check failed" in lf["error"]
    assert env.kinds("factory.raised") == []           # the tick that failed reports the failure

    assert env.tick()["actions"] == []                 # the tick after it holds the card for the owner
    raised = env.kinds("factory.raised")
    assert len(raised) == 1 and raised[0]["card"] == c
    assert raised[0]["fingerprint"] == lf["fingerprint"] and len(told) == 1

    # the integration tip moves: the red may have been the other side's, so the landing is tried again
    (env.repo / "b.py").write_text("B = 2\n")
    _git(env.repo, "commit", "-qam", "the tip moved")
    assert "land failed" in _dids(env.tick())
    assert env.tick()["actions"] == []
    assert len(env.kinds("factory.raised")) == 1       # one raise for this state, however often it is tried
    assert len(told) == 1


# --------------------------------------------------- the pull-request path --
def test_a_pull_request_failure_raises_once_and_the_pull_request_is_still_followed(env, monkeypatch):
    env.edit("commit_on_accept: true\n", "commit_on_accept: true\nland: pr\n")
    gh = FakeGitHub(monkeypatch)
    c = _approved(env)
    assert "pr opened" in _dids(env.tick())
    gh.checks(merge_state="DIRTY")                     # the pull request conflicts with its base
    told = _told(monkeypatch)

    r = env.tick()

    assert _dids(r) == ["land failed"], r
    raised = env.kinds("factory.raised")
    assert len(raised) == 1 and raised[0]["card"] == c and raised[0]["what"] == "land_failed"
    assert "conflicts with master" in raised[0]["reason"] and len(told) == 1
    assert env.stage()["stage"] == "stopped" and env.status() != "done"

    assert env.tick()["actions"] == []                 # said once, not every tick
    assert len(env.kinds("factory.raised")) == 1 and len(told) == 1

    gh.checks()                                        # the conflict is fixed on the pull request
    assert "landed" in _dids(env.tick())               # the raise does not stop the follow-up
    assert env.status() == "done" and len(env.kinds("factory.landed")) == 1


# ------------------------------------------------------- the idle reason --
def test_the_idle_reason_names_the_held_card_and_its_reason(env, monkeypatch):
    c = _approved(env)
    _master_moves(env)
    monkeypatch.setattr(notify, "once", lambda *a, **k: True)
    assert "land failed" in _dids(env.tick())
    assert env.tick()["actions"] == []                 # the card is raised

    held = factory._held_for_owner(P)
    assert list(held) == ["alpha"] and "the landing failed" in held["alpha"]
    # the dry run's generic verdict for the node gives way to the reason it is held for
    prev = {"cards": [{"node": "alpha", "skip": f"already has card {c}"}]}
    want = [{"node": "alpha", "why": held["alpha"], "blocked_by": []}]
    assert factory._idle_reasons(P, prev, set(), set()) == want
    assert factory._idle_skip_reasons(prev["cards"], held=held) == want
    # a card the dry run never listed is named too, and the status line's reason carries it
    assert factory._idle_reasons(P, {"cards": []}, set(), set()) == want
    factory._emit_idle(P, {"cards": []}, set(), set())
    idle = factory.autopilot(P)["idle"]
    assert idle["node"] == "alpha" and "the landing failed" in idle["why"]
