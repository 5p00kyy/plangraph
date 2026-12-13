"""A factory commit reads like a careful person's: the builder writes the message.

The builder ends its hand-off summary with a `COMMIT:` block - a subject, a blank line and a body - and
plangraph cleans it: no product name, no tier code, no `factory`, no generated-by line. The plan reference
(`plangraph: <plan> node <id>`) is a setting, off by default, and the pull request carries the same subject
and the same body. The lane fixture board and repo come from the reconciler tests.
"""
import pytest

from plangraph import prland, service, settings
from test_reconciler import P, _git, build, env  # noqa: F401

SUMMARY = """Alpha passes now.

COMMIT: Fix the landing lock
The first draft held the lock per plan.

COMMIT: Stop re-sending a task whose builder is still running
The queue counted a running card as finished, so the next tick sent it twice.
Opened by the plangraph factory after review (T1, watched).
Generated with a local model.
"""
SUBJECT = "Stop re-sending a task whose builder is still running"
BODY = "The queue counted a running card as finished, so the next tick sent it twice."


# ------------------------------------------------------------------ the message the builder wrote --
def test_no_commit_block_is_no_message():
    assert service.commit_message_from("") is None
    assert service.commit_message_from("Done: alpha passes.\nLooked: opened it, shots/a.png") is None


def test_the_last_block_wins():
    assert service.commit_message_from(SUMMARY) == (SUBJECT, BODY)
    assert service.commit_message_from("COMMIT: First\n\none\n\nCOMMIT: Second\n\ntwo") == ("Second", "two")


def test_a_block_with_an_empty_subject_is_no_message():
    assert service.commit_message_from("COMMIT:") is None
    assert service.commit_message_from("COMMIT:   \n\n   \n") is None
    assert service.commit_message_from("Done: alpha passes.\n\nCOMMIT:") is None


def test_a_lower_case_commit_word_in_prose_is_not_a_block():
    """Only the marker `COMMIT:` starts a block: a later prose line like "Commit: none, per the rules" is
    not read as a new block, so it cannot become the commit subject."""
    msg = service.commit_message_from(SUMMARY + "\nCommit: none, per the rules\n")
    assert msg is not None and msg[0] == SUBJECT    # not "none, per the rules"
    assert msg[1].splitlines()[0] == BODY           # the real block's body, kept
    assert service.commit_message_from("Done: alpha passes.\n\ncommit: not a marker\n\nWhy.") is None


def test_the_subject_is_one_line_without_a_trailing_full_stop():
    assert service.commit_message_from("COMMIT: Fix the thing.\n\nWhy it was broken.") == \
        ("Fix the thing", "Why it was broken.")
    assert service.commit_message_from("COMMIT:\nFix the thing\n\nWhy.") == ("Fix the thing", "Why.")
    assert service.commit_message_from("**COMMIT:** Fix the thing\n\nWhy.") == ("Fix the thing", "Why.")


def test_the_subject_is_cut_to_72_characters_at_a_word():
    s, _ = service.commit_message_from("COMMIT: " + "word " * 20 + "\n\nbody")
    assert len(s) <= service.COMMIT_SUBJECT_MAX == 72 and s.endswith("word") and "wor " not in s
    # one word longer than the limit has no word to cut at: the limit still holds
    assert len(service.commit_message_from(f"COMMIT: {'x' * 90}\n\nbody")[0]) == 72


def test_body_lines_about_the_tool_are_dropped():
    _, body = service.commit_message_from(
        "COMMIT: Fix the thing\n\n"
        "Kept this line.\n"
        "plangraph ran the checks.\n"
        "Tier T1, watched.\n"
        "The factory landed it.\n"
        "Co-authored-by: Someone <a@b.c>\n"
        "Generated with a model.\n"
        "Kept this one too.\n")
    assert body == "Kept this line.\nKept this one too."


def test_a_body_paragraph_break_survives_a_dropped_line():
    _, body = service.commit_message_from("COMMIT: Fix the thing\n\nOne.\n\nT1 note.\n\nTwo.")
    assert body == "One.\n\nTwo."


# ------------------------------------------------------------------------------- the commit itself --
def test_a_commit_without_a_message_is_the_task_title_alone():
    assert service._commit_message("Alpha", P, "alpha") == "Alpha"
    assert service._commit_message("Alpha", P, "alpha", None) == "Alpha"


def test_a_commit_with_a_message_is_the_subject_and_the_body_and_nothing_else():
    assert service._commit_message("Alpha", P, "alpha", (SUBJECT, BODY)) == f"{SUBJECT}\n\n{BODY}"
    assert service._commit_message("Alpha", P, "alpha", (SUBJECT, "")) == SUBJECT


def test_the_trailer_is_a_setting_off_by_default(tmp_path, monkeypatch):
    assert settings.BY_KEY["commits.trailer"].section == "factory"
    assert settings.BY_KEY["commits.trailer"].label == "Add a plan reference to commits"
    assert settings.BY_KEY["commits.trailer"].default is False
    assert settings.get("commits.trailer") is False
    monkeypatch.setenv("PLANGRAPH_CONFIG", str(tmp_path / "config.yaml"))
    (tmp_path / "config.yaml").write_text("commits:\n  trailer: true\n")
    assert settings.get("commits.trailer") is True
    assert service._commit_message("Alpha", "Projects/Lane/Plan.md", "alpha") == \
        "Alpha\n\nplangraph: Plan node alpha"
    assert service._commit_message("Alpha", "", "alpha").endswith("plangraph: plan node alpha")


# ------------------------------------------------------------------------ the factory's own landing --
def ships(env, card, summary):
    """The builder hands the card to the reviewer with `summary` as its hand-off summary.

    A real board stores the whole hand-off text on the run; the `review_requested` event payload carries
    only the lead paragraph (the first line), so the `COMMIT:` block at the end lives on the run alone."""
    rid = env.board.run(card, "review_requested", summary)
    lead = next((l for l in summary.splitlines() if l.strip()), "")
    env.board.ev(card, "review_requested",
                 {"summary": lead, "implementer": "builder", "reviewer": "reviewer"}, run=rid)
    env.board.set(card, "review", "reviewer")


def approve(env, summary):
    """Send alpha, build it, hand it over with `summary` and have the reviewer approve it."""
    assert [a["did"] for a in env.tick()["actions"]] == ["sent"]
    c = env.card()
    env.board.set(c, "running")
    build(env, 3)
    ships(env, c, summary)
    env.board.reviewer_approves(c)
    return c


def test_the_landed_commit_is_the_builders_own_message(env):
    approve(env, SUMMARY)
    assert "landed" in [a["did"] for a in env.tick()["actions"]]
    assert _git(env.repo, "log", "-1", "--format=%B", "master") == f"{SUBJECT}\n\n{BODY}"
    assert _git(env.repo, "log", "-1", "--format=%s", "master") == SUBJECT


def test_the_commit_block_is_read_from_the_hand_off_run_not_the_event_payload(env):
    """A real board stores only the lead paragraph in the `review_requested` payload; the `COMMIT:` block is
    at the end of the run's own summary, so the factory must read the run the event names, not the payload."""
    assert [a["did"] for a in env.tick()["actions"]] == ["sent"]
    c = env.card()
    env.board.set(c, "running")
    build(env, 3)
    rid = env.board.run(c, "review_requested", SUMMARY)      # the whole hand-off, block and all
    env.board.ev(c, "review_requested",                       # the payload: the lead line only
                 {"summary": "Alpha passes now.", "implementer": "builder", "reviewer": "reviewer"}, run=rid)
    env.board.set(c, "review", "reviewer")
    env.board.reviewer_approves(c)
    assert "landed" in [a["did"] for a in env.tick()["actions"]]
    assert _git(env.repo, "log", "-1", "--format=%B", "master") == f"{SUBJECT}\n\n{BODY}"


def test_a_hand_off_with_no_run_id_uses_the_newest_hand_off_run(env):
    """An older board can store the hand-off event with no run id: the builder's message is still the newest
    run that handed the card over."""
    assert [a["did"] for a in env.tick()["actions"]] == ["sent"]
    c = env.card()
    env.board.set(c, "running")
    build(env, 3)
    env.board.run(c, "review_requested", SUMMARY)            # the builder's run, unlinked to the event
    env.board.ev(c, "review_requested", {"implementer": "builder", "reviewer": "reviewer"})
    env.board.set(c, "review", "reviewer")
    env.board.reviewer_approves(c)
    assert "landed" in [a["did"] for a in env.tick()["actions"]]
    assert _git(env.repo, "log", "-1", "--format=%B", "master") == f"{SUBJECT}\n\n{BODY}"


def test_no_commit_block_lands_the_task_title_with_no_body_and_no_trailer(env):
    approve(env, "Alpha passes now.\nLooked: opened it, shots/a.png")
    assert "landed" in [a["did"] for a in env.tick()["actions"]]
    full = _git(env.repo, "log", "-1", "--format=%B", "master")
    assert full == "Alpha" and "plangraph" not in full


def test_the_trailer_setting_puts_the_plan_reference_last(env, tmp_path, monkeypatch):
    monkeypatch.setenv("PLANGRAPH_CONFIG", str(tmp_path / "config.yaml"))
    (tmp_path / "config.yaml").write_text("commits:\n  trailer: true\n")
    approve(env, SUMMARY)
    assert "landed" in [a["did"] for a in env.tick()["actions"]]
    lines = _git(env.repo, "log", "-1", "--format=%B", "master").splitlines()
    assert lines[-1] == "plangraph: Plan node alpha"
    assert lines[0] == SUBJECT and BODY in lines
    assert not [l for l in lines[:-1] if "plangraph" in l.lower() or "factory" in l.lower() or "T1" in l]


def test_a_hand_off_with_no_summary_falls_back_to_the_cards_run_summary(env):
    assert [a["did"] for a in env.tick()["actions"]] == ["sent"]
    c = env.card()
    env.board.set(c, "running")
    build(env, 3)
    env.board.ev(c, "review_requested", {"implementer": "builder", "reviewer": "reviewer"})
    env.board.set(c, "review", "reviewer")
    rid = env.board.run(c, "completed", "VERDICT: approve\nran the tests: ok\n\n" + SUMMARY, profile="reviewer")
    env.board.ev(c, "completed", {"summary": "approved"}, run=rid)
    env.board.set(c, "done", "reviewer")
    assert "landed" in [a["did"] for a in env.tick()["actions"]]
    assert _git(env.repo, "log", "-1", "--format=%B", "master") == f"{SUBJECT}\n\n{BODY}"


class FakeGitHub:
    """`prland.open_pr` stand-in: records what the factory asked GitHub to open."""

    def __init__(self, monkeypatch):
        self.opened = []
        monkeypatch.setattr(prland, "open_pr", self.open_pr)

    def open_pr(self, repo, wt, base, title, body):
        self.opened.append({"base": base, "title": title, "body": body,
                            "head": _git(wt, "log", "-1", "--format=%s"),
                            "full": _git(wt, "log", "-1", "--format=%B")})
        return {"pr": 7, "url": "https://example.invalid/7", "branch": _git(wt, "rev-parse", "--abbrev-ref", "HEAD")}


@pytest.mark.parametrize("summary, title, body", [
    (SUMMARY, SUBJECT, BODY),
    ("Alpha passes now.\nLooked: opened it, shots/a.png", "Alpha", ""),
])
def test_a_pull_request_carries_the_same_subject_and_body(env, monkeypatch, summary, title, body):
    env.edit("commit_on_accept: true\n", "commit_on_accept: true\nland: pr\n")
    gh = FakeGitHub(monkeypatch)
    approve(env, summary)
    dids = [a["did"] for a in env.tick()["actions"]]
    assert dids[:3] == ["verified", "decided", "pr opened"], dids
    assert gh.opened[0]["title"] == title
    assert gh.opened[0]["body"] == body
    assert gh.opened[0]["head"] == title and gh.opened[0]["full"].splitlines()[0] == title
    assert "Opened by" not in gh.opened[0]["body"] and "plangraph" not in gh.opened[0]["body"]
