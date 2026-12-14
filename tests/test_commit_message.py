"""A factory commit and pull request read like a careful person's: the builder writes them, plangraph checks them.

The builder ends its hand-off summary with a `COMMIT:` block (a subject, a blank line and a body) and a
`TESTING:` paragraph. plangraph never rewrites those words: `message_problems` refuses a missing, thin or
tool-flavoured message with the reason (the hand-off gate shows it to the builder; the landing refuses it as a last
line of defence), so nothing thin is published. The commit carries the subject and body; the pull request carries
the body and the testing paragraph. The plan reference (`plangraph: <plan> node <id>`) is a setting, off by
default. The lane fixture board and repo come from the reconciler tests.
"""
import pytest

from plangraph import prland, service, settings, verify
from test_reconciler import HANDOFF, P, _git, build, env  # noqa: F401

BODY = ("The queue counted a running card as finished, so the next tick sent it twice. A running card now\n"
        "counts as in flight until its builder exits.")
TESTING = "test_queue.py sends the same card on two ticks and checks it went out once."
SUMMARY = f"""Alpha passes now.

COMMIT: Fix the landing lock
The first draft held the lock per plan.

COMMIT: Stop re-sending a task whose builder is still running

{BODY}

TESTING: {TESTING}
"""
SUBJECT = "Stop re-sending a task whose builder is still running"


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
    assert msg[1].startswith(BODY.splitlines()[0])  # the real block's body, kept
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


def test_the_builders_words_are_kept_as_written():
    # a sentence about the project's own factory is honest text in this repo: it is never stripped
    body = "The factory now refuses a thin message. plangraph tells the builder why, in the same session."
    m = service.handoff_message(f"COMMIT: Refuse a thin message\n\n{body}\n\nTESTING: test_gate.py covers it.")
    assert m == {"subject": "Refuse a thin message", "body": body, "testing": "test_gate.py covers it."}


def test_a_body_paragraph_break_survives():
    _, body = service.commit_message_from("COMMIT: Fix the thing\n\nOne.\n\n\nTwo.")
    assert body == "One.\n\nTwo."


def test_the_testing_paragraph_is_not_part_of_the_commit_body():
    m = service.handoff_message(SUMMARY)
    assert (m["subject"], m["body"], m["testing"]) == (SUBJECT, BODY, TESTING)
    assert service.commit_message_from(SUMMARY) == (SUBJECT, BODY)


# ------------------------------------------------------------------------- what may be published --
def test_a_good_message_has_no_problems():
    assert service.message_problems(service.handoff_message(SUMMARY), "Alpha", "alpha") == []


@pytest.mark.parametrize("summary, why", [
    ("Alpha passes now.", "no COMMIT: block"),
    (f"COMMIT: {SUBJECT}\n\nTESTING: {TESTING}", "at least two sentences"),
    (f"COMMIT: {SUBJECT}\n\nFixed it.\n\nTESTING: {TESTING}", "at least two sentences"),
    (f"COMMIT: Alpha\n\n{BODY}\n\nTESTING: {TESTING}", "repeats the task title"),
    (f"COMMIT: {SUBJECT}\n\n{BODY}", "no TESTING: paragraph"),
    (f"COMMIT: {SUBJECT}\n\n{BODY}\n\nTESTING: tests 732 pass", "only a count"),
    (f"COMMIT: {SUBJECT}\n\n{BODY} Tier T1.\n\nTESTING: {TESTING}", "risk tier"),
    (f"COMMIT: {SUBJECT}\n\n{BODY} Card t_a5d201fd.\n\nTESTING: {TESTING}", "task card id"),
    (f"COMMIT: {SUBJECT}\n\n{BODY}\n\nTESTING: {TESTING}\n\nOpened by the factory after review.", "own words"),
    (f"COMMIT: {SUBJECT}\n\n{BODY}\nCo-authored-by: A <a@b.c>\n\nTESTING: {TESTING}", "co-author"),
    (f"COMMIT: {SUBJECT}\n\n{BODY} Written by DeepSeek.\n\nTESTING: {TESTING}", "model name"),
    (f"COMMIT: {SUBJECT}\n\n{BODY} See Projects/Lane/notes.md.\n\nTESTING: {TESTING}", "local or vault path"),
    (f"COMMIT: {SUBJECT}\n\n{BODY} Done for alpha-task.\n\nTESTING: {TESTING}", "names the task id"),
])
def test_a_thin_or_tool_flavoured_message_is_refused_with_the_reason(summary, why):
    problems = service.message_problems(service.handoff_message(summary), "Alpha", "alpha-task")
    assert any(why in p for p in problems), problems


def test_a_merge_plan_needs_no_testing_paragraph():
    m = service.handoff_message(f"COMMIT: {SUBJECT}\n\n{BODY}")
    assert service.message_problems(m, "Alpha", "alpha", testing=False) == []


def test_docs_only_is_a_testing_paragraph():
    m = service.handoff_message(f"COMMIT: {SUBJECT}\n\n{BODY}\n\nTESTING: Docs only.")
    assert service.message_problems(m, "Alpha", "alpha") == []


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
    assert lines[0] == SUBJECT and "\n".join(lines[2:-2]) == BODY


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


def test_a_pull_request_carries_the_subject_then_the_body_and_testing_and_nothing_else(env, monkeypatch):
    env.edit("commit_on_accept: true\n", "commit_on_accept: true\nland: pr\n")
    gh = FakeGitHub(monkeypatch)
    approve(env, SUMMARY)
    dids = [a["did"] for a in env.tick()["actions"]]
    assert dids[:3] == ["verified", "decided", "pr opened"], dids
    assert gh.opened[0]["title"] == SUBJECT
    assert gh.opened[0]["body"] == f"{BODY}\n\n{TESTING}"
    assert gh.opened[0]["head"] == SUBJECT and gh.opened[0]["full"] == f"{SUBJECT}\n\n{BODY}"
    opened = env.kinds("factory.pr_opened")[-1]
    assert (opened["subject"], opened["body"]) == (SUBJECT, BODY)      # what the squash commit will say


def test_a_pull_request_is_never_opened_without_a_real_description(env, monkeypatch):
    env.edit("commit_on_accept: true\n", "commit_on_accept: true\nland: pr\n")
    gh = FakeGitHub(monkeypatch)
    approve(env, "Alpha passes now.\nLooked: opened it, shots/a.png")
    r = env.tick()
    assert [a["did"] for a in r["actions"]][:3] == ["verified", "decided", "land failed"], r
    assert gh.opened == []
    assert "no COMMIT: block" in env.kinds("factory.land_failed")[-1]["error"]


def test_the_squash_commit_is_the_subject_and_body_without_the_testing_paragraph(env, monkeypatch):
    from test_land_pr import FakeGitHub as Hub
    env.edit("commit_on_accept: true\n", "commit_on_accept: true\nland: pr\n")
    gh = Hub(monkeypatch)
    approve(env, SUMMARY)
    env.tick()
    gh.checks()
    env.tick()
    assert gh.merged == [7] and gh.squash == (f"{SUBJECT} (#7)", BODY)


def test_the_gate_refuses_a_thin_message_at_hand_off_with_the_format(env):
    env.edit("commit_on_accept: true\n", "commit_on_accept: true\nland: pr\n")
    assert verify._message_gate(P, "alpha", None) == []                # an older plugin sent no summary
    assert verify._message_gate(P, "alpha", SUMMARY) == []
    problems = verify._message_gate(P, "alpha", "built it, tests pass")
    assert problems == ["no COMMIT: block at the end of the hand-off summary"]
    assert "TESTING:" in verify.MESSAGE_HELP and "COMMIT:" in verify.MESSAGE_HELP


def test_a_merge_plan_with_no_published_commits_is_not_checked(env):
    env.edit("commit_on_accept: true\n", "commit_on_accept: false\n")
    assert verify._message_gate(P, "alpha", "built it") == []


# ------------------------------------------------------------------------------- the house style --
GOOD = f"COMMIT: {SUBJECT}\n\n{BODY}\n\nTESTING: {TESTING}"


def test_a_dash_is_refused_by_default_and_allowed_when_turned_off(tmp_path, monkeypatch):
    m = service.handoff_message(GOOD.replace("finished, so", "finished \u2014 so"))
    assert any("dash" in p for p in service.message_problems(m, "Alpha", "alpha"))
    monkeypatch.setenv("PLANGRAPH_CONFIG", str(tmp_path / "config.yaml"))
    (tmp_path / "config.yaml").write_text("writing:\n  no_dashes: false\n")
    assert service.message_problems(m, "Alpha", "alpha") == []


def test_a_word_from_the_avoid_list_is_named(tmp_path, monkeypatch):
    m = service.handoff_message(GOOD.replace("now\ncounts", "now\nrobustly counts").replace("A running", "A seamless running"))
    problems = service.message_problems(m, "Alpha", "alpha")
    assert any("'seamless'" in p for p in problems), problems
    assert not any("robust'" in p for p in problems)                  # whole words only: robustly is not robust
    monkeypatch.setenv("PLANGRAPH_CONFIG", str(tmp_path / "config.yaml"))
    (tmp_path / "config.yaml").write_text("writing:\n  avoid: ''\n")
    assert service.message_problems(m, "Alpha", "alpha") == []        # an empty list checks nothing


def test_the_style_settings_are_in_the_factory_section():
    for key in ("writing.no_dashes", "writing.avoid", "writing.examples"):
        assert settings.BY_KEY[key].section == "factory"
    assert settings.BY_KEY["writing.no_dashes"].default is True
    assert settings.BY_KEY["writing.examples"].default == 2


def test_style_examples_are_the_repos_own_commits_with_a_real_body(tmp_path):
    repo = tmp_path / "r"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    good = ("The counter was read once at start-up, so a later write left it stale. It is now read again "
            "after each write, which keeps the two in step and stops the second tick from double counting.")
    for i, (subj, body) in enumerate([("Keep the counter in step", good), ("wip", ""),
                                      ("Make it seamless", good + " Seamless."), ("Tidy", "short.")]):
        (repo / f"f{i}").write_text(str(i))
        _git(repo, "add", "-A")
        _git(repo, "commit", "-qm", subj + ("\n\n" + body if body else ""))
    assert service.style_examples(str(repo), "main", 5) == [f"Keep the counter in step\n\n{good}"]
    assert service.style_examples(str(repo), "main", 0) == []
    assert service.style_examples(str(tmp_path / "missing"), "main", 2) == []


def test_the_card_shows_the_examples_to_the_builder():
    from plangraph import dispatch
    body = dispatch.lane_body("## Goal\nDo it.\n", "reviewer", ["Keep the counter in step\n\nWhy it changed."])
    assert "Recent commits in this repository" in body and "Keep the counter in step" in body
    assert "Recent commits" not in dispatch.lane_body("## Goal\nDo it.\n", "reviewer")


@pytest.mark.parametrize("text, bad", [
    ("It stops \u2014 then waits.", True),
    ("It stops \u2013 then waits.", True),
    ("It stops - then waits.", True),
    ("Pages 3\u20135 are read.", False),
    ("- first item\n- second item", False),
    ("A per-role, old-flow change with `--squash` and `a - b` in code.", False),
])
def test_only_a_dash_used_as_punctuation_is_refused(text, bad):
    assert any("dash" in p for p in service.style_problems(text)) is bad


def test_the_builders_own_notes_are_never_published():
    m = service.handoff_message(f"{SUMMARY}\nLESSON: rm -r is refused here.\nKEEP: a repo note.\n")
    assert (m["body"], m["testing"]) == (BODY, TESTING)
    m = service.handoff_message(f"COMMIT: {SUBJECT}\n\n{BODY}\nLESSON: a note.\n\nTESTING: {TESTING}")
    assert m["body"] == BODY and "LESSON" not in m["body"]


def test_every_task_may_correct_agents_md(tmp_path):
    from plangraph import verify
    from plangraph.model import load_plan
    vault = tmp_path / "v"
    vault.mkdir()
    (vault / "p.md").write_text("---\nrepo: /r\n---\n# P\n## Task\nid:: t\ncode:: src/a.py\n")
    (vault / "q.md").write_text("---\nrepo: /r\n---\n# Q\n## Task\nid:: t\n")
    assert verify.owned_and_checkout(load_plan(vault, "p.md"), "t")[0] == ["src/a.py", "AGENTS.md"]
    assert verify.owned_and_checkout(load_plan(vault, "q.md"), "t")[0] == []   # no code:: still owns nothing
