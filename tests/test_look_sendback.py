"""A low look score sends the task back: `look:` lines are scored before a finished card is reviewed.

`_tick_lane` scores a finished card's `look:` accept lines before its review is acted on: one
`look.run_look` call per line (plangraph.look), on the first tick that sees the card's newest
hand-off, whatever the card's status by then. A line whose result is `passed False` calls
`_lane_send_back` with the score and the numbered defects as the note, so the card goes back to the
profile that carries its role (`card_role`) instead of on to the reviewer. That send-back counts as
one review round on the card's role (`factory.role_rounds`), the count the two-round reroute reads.

The reviewer's dispatcher claims a `review` card within seconds, inside the tick interval, so the
look has to gate the landing as well: `_lane_done` scores the newest hand-off itself and never
verifies or lands a card whose look failed - a card Kanban cannot move back (`done`) is raised for
the owner with the look note as the reason, the way a self-review or an unreviewed card is.

Adversarial case the plan names: two look lines, the first passes (and still names a nit of its own)
and the second fails - the note carries only the failing line's defects.

Fixtures come from test_reconciler (fixture sqlite board, real scratch repo, faked `hermes kanban`
runner) and test_rework_role (the fake's Send back verbs; `reopen-review` restores the implementer the
hand-off named). The vision call is stubbed at `look._run_hermes`, the one place `look._ask` finds it.
"""
import json
from pathlib import Path

import pytest

from plangraph import dispatch, look, settings
from plangraph.verify import LOOK_MIN_DEFAULT

from test_reconciler import P, env, sent  # noqa: F401  (fixtures)
from test_rework_role import Kanban

ACCEPT = 'accept:: run: grep -q "A = 3" a.py\n'


def _roles():
    """Settings > Roles: the builder, plus the designer row whose profile can see screenshots."""
    settings.save_roles([
        {"name": "builder", "purpose": settings.BUILDER_PURPOSE,
         "carrier": {"kind": "hermes", "profile": "builder"}},
        {"name": "designer", "purpose": "Designs the screens.", "vision": True,
         "carrier": {"kind": "hermes", "profile": "plangraph-designer"}},
    ])


def _designer_profile(home):
    """A stand-in Hermes profile for the designer role (the vision role's carrier)."""
    d = home / "profiles" / "plangraph-designer"
    d.mkdir(parents=True, exist_ok=True)
    (d / "config.yaml").write_text("model: {default: d, provider: lan}\n")


@pytest.fixture()
def lane(env, monkeypatch):
    """Alpha was sent on the designer role and is running; the fake has the Send back verbs."""
    k = Kanban(env.board)
    monkeypatch.setattr(dispatch, "_hermes", k)
    env.k = k
    _roles()
    _designer_profile(env.repo.parent / "hermes")
    env.edit("id:: alpha\n", "id:: alpha\nrole:: designer\n")
    r = env.tick()
    assert [a["did"] for a in r["actions"]] == ["sent"], r
    env.board.set(env.card(), "running")
    env.k.calls.clear()
    return env


class Replies:
    """Stands in for the one `hermes chat` call each look line makes: a scripted reply per call."""

    def __init__(self, *replies):
        self.replies = list(replies)
        self.calls: list[dict] = []

    def __call__(self, profile, query_file, timeout, image) -> str:
        self.calls.append({"profile": profile, "image": Path(image),
                           "query": Path(query_file).read_text(encoding="utf-8")})
        return self.replies[min(len(self.calls) - 1, len(self.replies) - 1)]


def _look(env, monkeypatch, *replies):
    """The vision call, stubbed where `look._ask` finds the real one."""
    rec = Replies(*replies)
    monkeypatch.setattr(look, "_run_hermes", rec)
    return rec


def _png(path, w=40, h=20, rgb=(10, 20, 30)) -> Path:
    """A tiny real PNG in the worktree (`look.write_png` is the stdlib writer the sheet uses)."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    look.write_png(path, w, h, [bytes(rgb) * w for _ in range(h)])
    return path


def _look_lines(env, *lines):
    """Add `look:` accept lines to alpha, the task the card was sent for."""
    env.edit(ACCEPT, ACCEPT + "".join(f"accept:: {l}\n" for l in lines))


def _args(env, verb):
    """The fake `hermes kanban` calls with `verb` in the first three words (`--board <board> <verb>`)."""
    return [c["args"] for c in env.k.calls if verb in c["args"][:3]]


def _shots(env):
    return _png(env.wt() / "shots" / "home.png")


# ------------------------------------------------------- a low score sends the card back --
def test_a_low_look_score_sends_the_card_back_to_its_role(lane, monkeypatch):
    """The note carries the score and the numbered defects, and the card goes to `card_role`'s profile."""
    c = lane.card()
    _shots(lane)
    _look_lines(lane, "look: shots/*.png")
    rec = _look(lane, monkeypatch,
                '{"score": 4, "defects": ["the header overflows the panel", "the footer is cut off"]}')
    lane.board.builder_ships(c)

    r = lane.tick()

    note = ("look score 4/10 (min 7):\n"
            "1. the header overflows the panel\n"
            "2. the footer is cut off")
    assert [a["did"] for a in r["actions"]] == ["sent back"], r
    assert r["actions"][0]["look"] is True and r["actions"][0]["card"] == c
    # the note went onto the card as the reason of the reopen, and the card left `review`
    (args,) = _args(lane, "reopen-review")
    assert args[:4] == ["--board", "plans", "reopen-review", c] and f"--reason={note}" in args
    assert lane.board.get(c) == ("ready", "plangraph-designer")
    assert ["--board", "plans", "assign", c, "plangraph-designer"] in _args(lane, "assign")
    e = lane.kinds("factory.sent_back")[-1]
    assert e["card"] == c and e["node"] == "alpha" and e["from_status"] == "review"
    assert e["note"] == note and e["to"] == "plangraph-designer"
    assert not _args(lane, "create") and lane.card() == c          # the same card, no new one
    # the score and the numbered defects are in the journal, and the factory's own entry says so
    scored = lane.kinds("look.scored")[-1]
    assert scored["score"] == 4 and scored["passed"] is False and scored["min_score"] == LOOK_MIN_DEFAULT
    assert scored["defects"] == ["the header overflows the panel", "the footer is cut off"]
    assert scored["node"] == "alpha" and scored["glob"] == "shots/*.png"
    marked = lane.kinds("factory.look")[-1]
    assert marked["card"] == c and marked["passed"] is False and marked["scores"] == [4]
    assert marked["note"].startswith("look score 4/10")
    assert len(rec.calls) == 1 and rec.calls[0]["profile"] == "plangraph-designer"
    # a send-back is one round toward the two-round reroute, on the role the card went out on
    assert lane.factory.role_rounds(P, c) == {"designer": 1}


def test_only_the_failing_look_lines_defects_reach_the_note(lane, monkeypatch):
    """The plan's adversarial case: line 1 passes (and names a nit), line 2 fails."""
    c = lane.card()
    _shots(lane)
    _png(lane.wt() / "shots" / "settings.png")
    _look_lines(lane, "look: shots/home.png", "look: shots/settings.png")
    rec = _look(lane, monkeypatch,
                '{"score": 8, "defects": ["the logo sits a shade low"]}',
                '{"score": 2, "defects": ["the grid is empty", "the text is clipped at the right edge"]}')
    lane.board.builder_ships(c)

    lane.tick()

    note = ("look score 2/10 (min 7):\n"
            "1. the grid is empty\n"
            "2. the text is clipped at the right edge")
    (args,) = _args(lane, "reopen-review")
    assert f"--reason={note}" in args
    assert "the logo sits a shade low" not in " ".join(args)       # the passing line contributes nothing
    assert lane.kinds("factory.sent_back")[-1]["note"] == note
    assert [s["passed"] for s in lane.kinds("look.scored")] == [True, False]
    assert len(rec.calls) == 2                                     # one call per line, both scored


def test_two_failing_lines_are_one_note_with_both_scores(lane, monkeypatch):
    """Every failing line is reported, each with its own score and pass mark."""
    c = lane.card()
    _shots(lane)
    _png(lane.wt() / "shots" / "settings.png")
    _look_lines(lane, "look: shots/home.png", "look: shots/settings.png min 9")
    _look(lane, monkeypatch, '{"score": 3, "defects": ["nothing is drawn"]}')
    lane.board.builder_ships(c)

    lane.tick()

    note = ("look score 3/10 (min 7):\n"
            "1. nothing is drawn\n"
            "\n"
            "look score 3/10 (min 9):\n"
            "1. nothing is drawn")
    assert lane.kinds("factory.sent_back")[-1]["note"] == note


def test_a_look_line_with_no_screenshots_is_a_failure(lane, monkeypatch):
    """Nothing matched the glob: `look.run_look` answers score 0 with that defect, and the card goes back."""
    c = lane.card()
    _look_lines(lane, "look: shots/*.png")
    rec = _look(lane, monkeypatch, '{"score": 9, "defects": []}')
    lane.board.builder_ships(c)

    r = lane.tick()

    assert [a["did"] for a in r["actions"]] == ["sent back"], r
    assert lane.kinds("factory.sent_back")[-1]["note"] == \
        "look score 0/10 (min 7):\n1. no screenshots matched shots/*.png"
    assert rec.calls == []                                         # nothing to score: no vision call


def test_a_send_back_that_cannot_move_the_card_is_retried_without_a_second_call(lane, monkeypatch):
    """The vision call is spent once per hand-off: a reopen Kanban refuses is tried again from the entry.

    A refused send-back moves nothing and burns no review round: the round is counted from the send-back
    Kanban actually made, so a reroute cannot trigger on a look the card never went back for.
    """
    c = lane.card()
    _shots(lane)
    _look_lines(lane, "look: shots/*.png")
    rec = _look(lane, monkeypatch, '{"score": 1, "defects": ["nothing renders"]}')
    lane.board.builder_ships(c)
    lane.k.fail.add("reopen-review")                               # Kanban refuses the verb this tick

    r = lane.tick()
    assert [a["did"] for a in r["actions"]] == ["send back failed"], r
    assert lane.board.get(c) == ("review", "reviewer")             # the card did not move
    assert len(rec.calls) == 1 and len(lane.kinds("look.scored")) == 1
    assert not lane.kinds("factory.sent_back")                     # nothing moved: no send-back recorded
    assert lane.factory.role_rounds(P, c) == {}                    # ...so no round toward the reroute

    lane.k.fail.clear()
    r = lane.tick()
    assert [a["did"] for a in r["actions"]] == ["sent back"], r
    assert lane.board.get(c) == ("ready", "plangraph-designer")
    assert lane.kinds("factory.sent_back")[-1]["note"] == \
        "look score 1/10 (min 7):\n1. nothing renders"
    assert len(rec.calls) == 1 and len(lane.kinds("look.scored")) == 1   # no second scoring
    assert lane.factory.role_rounds(P, c) == {"designer": 1}       # the send-back that did happen counts


def test_a_note_longer_than_the_journal_send_back_line_survives_the_retry(lane, monkeypatch):
    """The retry re-sends the note the `factory.look` entry recorded, not a shorter one."""
    c = lane.card()
    _shots(lane)
    _look_lines(lane, "look: shots/*.png")
    defects = [f"defect {i} " + "x" * 60 for i in range(1, 13)]
    rec = _look(lane, monkeypatch, json.dumps({"score": 1, "defects": defects}))
    lane.board.builder_ships(c)
    lane.k.fail.add("reopen-review")

    lane.tick()
    note = ("look score 1/10 (min 7):\n"
            + "\n".join(f"{i}. {d}" for i, d in enumerate(defects, 1)))
    assert len(note) > 500                                         # longer than the sent_back entry keeps
    assert lane.kinds("factory.look")[-1]["note"] == note          # the whole note is recorded

    lane.k.fail.clear()
    lane.tick()
    (args,) = _args(lane, "reopen-review")[-1:]                    # the refused attempt is in the log too
    assert f"--reason={note}" in args                              # and the retry carries all of it
    assert len(rec.calls) == 1


# ------------------------------------------------ the reviewer got there first -- tick racing --
def test_a_failing_look_is_scored_and_held_when_the_reviewer_claimed_the_card(lane, monkeypatch):
    """The reviewer's dispatcher claims a `review` card within seconds, so the tick never sees `review`.

    The look lines are still scored - on the tick that sees the hand-off, whatever the card's status - and
    the approved card is held for the owner, never verified and never landed.
    """
    c = lane.card()
    _shots(lane)
    _look_lines(lane, "look: shots/*.png")
    lane.edit("code:: a.py\n", "code:: a.py\ncode:: shots\n")   # the shots are part of what the task owns
    rec = _look(lane, monkeypatch, '{"score": 1, "defects": ["nothing renders"]}')
    lane.board.builder_ships(c)
    (lane.wt() / "a.py").write_text("A = 3\n")          # the build passes its checks: only the look fails
    lane.board.set(c, "running", "reviewer")            # claimed before the tick...

    assert lane.tick()["actions"] == []                 # scored while the reviewer holds it; nothing to move
    assert len(rec.calls) == 1 and lane.kinds("look.scored")[-1]["passed"] is False
    assert lane.board.get(c) == ("running", "reviewer")  # the card is the reviewer's: untouched

    lane.board.reviewer_approves(c)                     # ...and answered before the next tick

    r = lane.tick()

    assert [a["did"] for a in r["actions"]] == ["raised"], r
    assert r["actions"][0]["kind"] == "look" and r["actions"][0]["card"] == c
    assert not _args(lane, "reopen-review")             # the card is done: nothing can move it
    assert len(rec.calls) == 1                          # the score was spent on the running tick
    raised = lane.kinds("factory.raised")[-1]
    assert raised["what"] == "look" and raised["card"] == c and raised["node"] == "alpha"
    assert "look score 1/10 (min 7):" in raised["reason"]
    assert lane.stage()["stage"] == "stopped" and lane.status() != "done"
    assert not lane.kinds("verify.result") and not lane.kinds("factory.landed")


def test_a_card_already_done_on_the_first_tick_is_held_not_landed(lane, monkeypatch):
    """The reviewer approved before the factory ever ticked: the look still gates the landing, once."""
    c = lane.card()
    _shots(lane)
    _look_lines(lane, "look: shots/*.png")
    lane.edit("code:: a.py\n", "code:: a.py\ncode:: shots\n")   # the shots are part of what the task owns
    rec = _look(lane, monkeypatch,
                '{"score": 2, "defects": ["the header overlaps the panel", "the grid is empty"]}')
    lane.board.builder_ships(c)
    (lane.wt() / "a.py").write_text("A = 3\n")          # the build passes its checks: only the look fails
    lane.board.reviewer_approves(c)

    r = lane.tick()

    assert [a["did"] for a in r["actions"]] == ["raised"], r
    assert len(rec.calls) == 1 and lane.kinds("look.scored")[-1]["passed"] is False
    raised = lane.kinds("factory.raised")[-1]
    assert raised["what"] == "look" and raised["card"] == c and raised["node"] == "alpha"
    # the whole note is the reason the owner reads: the score and every defect of the failing line
    assert raised["reason"] == ("the look check failed and the card could not be sent back: "
                               "look score 2/10 (min 7):\n1. the header overlaps the panel\n2. the grid is empty")
    assert not lane.kinds("verify.result") and not lane.kinds("factory.landed")
    assert lane.status() != "done" and lane.stage()["stage"] == "stopped"

    # raised once per hand-off: the card stays held, and it is never verified or landed later either
    assert lane.tick()["actions"] == []
    assert len(lane.kinds("factory.raised")) == 1 and len(rec.calls) == 1
    assert not lane.kinds("verify.result") and not lane.kinds("factory.landed")
    assert lane.status() != "done"


# ------------------------------------------------------------- a pass reviews as before --
def test_a_passing_look_line_leaves_the_card_in_review(lane, monkeypatch):
    """Nothing was sent back, so the card waits for its reviewer and no round is burned."""
    c = lane.card()
    _shots(lane)
    _look_lines(lane, "look: shots/*.png")
    _look(lane, monkeypatch, '{"score": 9, "defects": []}')
    lane.board.builder_ships(c)

    assert lane.tick()["actions"] == []

    assert lane.board.get(c) == ("review", "reviewer")
    assert not _args(lane, "reopen-review") and not lane.kinds("factory.sent_back")
    assert lane.kinds("look.scored")[-1]["passed"] is True
    assert lane.kinds("factory.look")[-1]["passed"] is True
    assert lane.factory.role_rounds(P, c) == {}


def test_a_card_with_no_look_line_is_never_scored(lane, monkeypatch):
    """A task with no `look:` accept line keeps exactly the flow it had before look checks existed."""
    c = lane.card()
    rec = _look(lane, monkeypatch, '{"score": 9, "defects": []}')
    lane.board.builder_ships(c)

    assert lane.tick()["actions"] == []

    assert rec.calls == [] and not lane.kinds("look.scored") and not lane.kinds("factory.look")
    assert lane.board.get(c) == ("review", "reviewer")


def test_a_look_line_with_no_usable_glob_is_left_out(lane, monkeypatch):
    """`look: min 8` names no glob: the plan check reports it and the tick neither scores nor crashes."""
    c = lane.card()
    _shots(lane)
    _look_lines(lane, "look: min 8")
    rec = _look(lane, monkeypatch, '{"score": 1, "defects": ["bad"]}')
    lane.board.builder_ships(c)

    assert lane.tick()["actions"] == []

    assert rec.calls == [] and not lane.kinds("look.scored")
    assert lane.board.get(c) == ("review", "reviewer")


# ------------------------------------------------------------------- once per hand-off --
def test_the_look_check_runs_once_per_hand_off(lane, monkeypatch):
    """Two ticks over one hand-off spend one vision call; a fresh hand-off is scored again."""
    c = lane.card()
    _shots(lane)
    _look_lines(lane, "look: shots/*.png")
    rec = _look(lane, monkeypatch, '{"score": 9, "defects": []}')
    lane.board.builder_ships(c)

    lane.tick()
    lane.tick()
    assert len(rec.calls) == 1 and len(lane.kinds("look.scored")) == 1
    assert len(lane.kinds("factory.look")) == 1

    lane.board.reviewer_asks(c, "make the heading bigger")     # the card is back with its role
    lane.board.builder_ships(c)                                 # ...and handed over again
    lane.tick()
    assert len(rec.calls) == 2 and len(lane.kinds("look.scored")) == 2
