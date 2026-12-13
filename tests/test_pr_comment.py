"""The check summary is a pull-request comment: it is useful on the pull request, but it does not belong in the
commit (a squash merge copies the pull request body into the commit, and the commit reads like a person wrote it).

Pinned: `land: pr` posts the landing check summary as one comment on the pull request, with one plain sentence saying
why the work may land - in words, with no tier code, no internal word and no product name; each of the three
decisions gets its own sentence; `prland.comment` is one `gh pr comment` that never raises; and a comment that fails
to post is journaled and never stops the landing (the pull request is open either way).
"""
import subprocess

import pytest

from plangraph import factory, prland
from test_reconciler import P, _git, build, env  # noqa: F401  (the fixture board + repo the reconciler tests run on)

SUMMARY = "1 check passed · 1 file changed · tests 691 pass"
BANNED = ("T0", "T1", "T2", "watched", "sampled", "plangraph")
CASES = [
    pytest.param({"tier": "T0", "reasons": ["reviewer approved"]},
                 "Low risk: checks passed and the reviewer approved.", id="checked"),
    pytest.param({"tier": "T1", "reasons": ["1 in 5 audit sample"]}, "Picked for a spot check.", id="sampled"),
    pytest.param({"tier": "T1", "reasons": ["risk 30 (>= 25)"]},
                 "Middle risk: listed in the owner's summary.", id="watched"),
]


# ------------------------------------------------------------------ the text of the comment --
@pytest.mark.parametrize("d, sentence", CASES)
def test_the_comment_is_the_check_summary_then_why_it_may_land(d, sentence):
    text = factory.pr_comment_text({"ok": True, "summary": SUMMARY}, d)
    assert text == f"{SUMMARY}\n\n{sentence}", text
    assert factory.safe_sentence(d) == sentence
    assert factory.safe_word(d) in ("checked", "sampled", "watched")     # the same choice the digest makes


@pytest.mark.parametrize("d, sentence", CASES)
def test_the_comment_never_leaks_a_tier_code_an_internal_word_or_the_product_name(d, sentence):
    text = factory.pr_comment_text({"ok": True, "summary": SUMMARY}, d)
    for bad in BANNED:
        assert bad not in text, (bad, text)
    assert sentence in text


def test_the_comment_has_no_tier_code_when_the_decision_is_unknown():
    # a decision the factory has no tier for is the digest's `watched` case, and its sentence is still plain
    text = factory.pr_comment_text({"summary": SUMMARY}, {})
    assert text.endswith("Middle risk: listed in the owner's summary.")
    for bad in BANNED:
        assert bad not in text, (bad, text)


def test_a_comment_with_no_summary_is_still_the_sentence():
    # the sentence is the comment's point; a verify report that carried no summary must not leave a blank line
    assert factory.pr_comment_text({}, {"tier": "T0"}) == "Low risk: checks passed and the reviewer approved."
    assert factory.pr_comment_text({"summary": "   "}, {"tier": "T0"}) == factory.pr_comment_text({}, {"tier": "T0"})


# ------------------------------------------------------------------ prland.comment itself --
def _gh_stub(monkeypatch, calls, code=0, out="", err=""):
    def run(args, **kw):
        calls.append(args)
        return subprocess.CompletedProcess(args, code, out, err)
    monkeypatch.setattr(prland.subprocess, "run", run)


def test_comment_is_one_gh_pr_comment(monkeypatch):
    calls = []
    _gh_stub(monkeypatch, calls, out="https://github.com/o/r/pull/7#issuecomment-1\n")
    monkeypatch.setattr(prland, "slug", lambda repo: "o/r")
    got = prland.comment("/anywhere", 7, "hello\n\nLow risk.")
    assert got == {"url": "https://github.com/o/r/pull/7#issuecomment-1"}, got
    assert len(calls) == 1, calls
    assert calls[0] == ["gh", "pr", "comment", "7", "--repo", "o/r", "--body", "hello\n\nLow risk."], calls[0]


def test_comment_returns_an_error_when_gh_fails_and_never_raises(monkeypatch):
    calls = []
    _gh_stub(monkeypatch, calls, code=1, err="could not add comment: not found")
    monkeypatch.setattr(prland, "slug", lambda repo: "o/r")
    got = prland.comment("/anywhere", 7, "x")
    assert got == {"error": "commenting on pull request #7 failed: could not add comment: not found"}, got


def test_comment_returns_an_error_when_gh_is_missing_and_never_raises(monkeypatch):
    def boom(args, **kw):
        raise FileNotFoundError("gh")
    monkeypatch.setattr(prland.subprocess, "run", boom)
    monkeypatch.setattr(prland, "slug", lambda repo: "o/r")
    got = prland.comment("/anywhere", 7, "x")
    assert got["error"].startswith("FileNotFoundError:") and "gh" in got["error"], got


def test_comment_returns_an_error_when_gh_times_out_and_never_raises(monkeypatch):
    def slow(args, **kw):
        raise subprocess.TimeoutExpired(args, kw.get("timeout") or 60)
    monkeypatch.setattr(prland.subprocess, "run", slow)
    monkeypatch.setattr(prland, "slug", lambda repo: "o/r")
    assert "TimeoutExpired" in prland.comment("/anywhere", 7, "x")["error"]


def test_comment_with_no_github_origin_asks_gh_for_nothing(monkeypatch, tmp_path):
    repo = tmp_path / "r"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "master")
    calls = []
    _gh_stub(monkeypatch, calls)
    got = prland.comment(str(repo), 7, "x")
    assert "error" in got and [c for c in calls if c[0] == "gh"] == [], (got, calls)


def test_comment_with_no_gh_output_is_still_a_comment(monkeypatch):
    calls = []
    _gh_stub(monkeypatch, calls, out="")
    monkeypatch.setattr(prland, "slug", lambda repo: "o/r")
    assert prland.comment("/anywhere", 7, "x") == {"url": ""}


# ------------------------------------------------------------------ the factory, end to end --
class FakeGitHub:
    """`prland`'s GitHub calls as the factory makes them: the pull request it opens, and the comment on it."""

    def __init__(self, monkeypatch, comment=None):
        self.opened, self.comments = [], []
        monkeypatch.setattr(prland, "open_pr", self.open_pr)
        monkeypatch.setattr(prland, "comment", comment or self.comment)

    def open_pr(self, repo, wt, base, title, body):
        self.opened.append({"base": base, "title": title, "body": body,
                            "head": _git(wt, "log", "-1", "--format=%s")})
        return {"pr": 7, "url": "https://github.com/o/r/pull/7",
                "branch": _git(wt, "rev-parse", "--abbrev-ref", "HEAD")}

    def comment(self, repo, number, text):
        self.comments.append({"repo": repo, "number": number, "text": text})
        return {"url": "https://github.com/o/r/pull/7#issuecomment-1"}


def _pr_plan(env):
    env.edit("commit_on_accept: true\n", "commit_on_accept: true\nland: pr\n")


def _approve(env):
    r = env.tick()
    assert [a["did"] for a in r["actions"]] == ["sent"], r
    c = env.card()
    env.board.set(c, "running")
    build(env, 3)
    env.board.builder_ships(c)
    env.board.reviewer_approves(c)
    return c


def test_the_factory_comments_the_summary_after_opening_the_pull_request(env, monkeypatch):
    _pr_plan(env)
    gh = FakeGitHub(monkeypatch)
    _approve(env)
    r = env.tick()
    assert [a["did"] for a in r["actions"]][:3] == ["verified", "decided", "pr opened"], r
    assert len(gh.opened) == 1 and len(gh.comments) == 1, (gh.opened, gh.comments)
    summary = env.kinds("verify.result")[-1]["summary"]
    d = env.kinds("decision.made")[-1]
    text = gh.comments[0]["text"]
    assert (gh.comments[0]["number"], gh.comments[0]["repo"]) == (7, str(env.repo))
    assert text == f"{summary}\n\n{factory.safe_sentence(d)}", text
    assert text.splitlines()[-1] in ("Low risk: checks passed and the reviewer approved.",
                                     "Picked for a spot check.",
                                     "Middle risk: listed in the owner's summary."), text
    for bad in BANNED:
        assert bad not in text, (bad, text)
    assert gh.opened[0]["body"] == ""                       # the summary is NOT in the pull request body
    ev = env.kinds("factory.pr_commented")[-1]
    assert (ev["pr"], ev["url"]) == (7, "https://github.com/o/r/pull/7#issuecomment-1"), ev
    assert env.kinds("factory.pr_comment_failed") == []


def test_a_comment_that_fails_to_post_never_stops_the_landing(env, monkeypatch):
    _pr_plan(env)
    asked = []

    def refuse(repo, number, text):
        asked.append((repo, number, text))
        return {"error": "could not add comment: not found"}

    gh = FakeGitHub(monkeypatch, comment=refuse)
    _approve(env)
    r = env.tick()
    dids = [a["did"] for a in r["actions"]]
    assert dids[:3] == ["verified", "decided", "pr opened"], r
    opened = next(a for a in r["actions"] if a["did"] == "pr opened")
    assert (opened["pr"], opened["url"]) == (7, "https://github.com/o/r/pull/7"), opened
    assert len(asked) == 1 and asked[0][1] == 7, asked
    assert factory.safe_sentence({"tier": env.kinds("decision.made")[-1]["tier"],
                                  "reasons": env.kinds("decision.made")[-1]["reasons"]}) in asked[0][2], asked
    assert env.kinds("factory.pr_opened")[-1]["pr"] == 7
    ev = env.kinds("factory.pr_comment_failed")[-1]
    assert (ev["pr"], ev["error"]) == (7, "could not add comment: not found"), ev
    assert env.kinds("factory.pr_commented") == []
    assert env.kinds("factory.land_failed") == []           # only the comment is missing: nothing failed to land
    assert env.status() != "done"                           # still open: it lands when GitHub merges it
