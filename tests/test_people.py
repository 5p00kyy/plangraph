"""Who is using this plangraph: the `github.name` setting, the `gh` fallback, and the username rules."""
import os
import stat
import subprocess
import time

import pytest

from plangraph import people, settings


@pytest.fixture(autouse=True)
def fresh_login():
    """The kept `gh` answer must not outlive a test."""
    people._LOGIN.clear()
    yield
    people._LOGIN.clear()


class FakeRun:
    """Stands in for `people.subprocess.run`: records every call and answers with a result or raises."""

    def __init__(self, result=None, error=None):
        self.calls, self.result, self.error = [], result, error

    def __call__(self, argv, **kwargs):
        self.calls.append((list(argv), kwargs))
        if self.error is not None:
            raise self.error
        return self.result


def _gh_says(stdout="alice\n", returncode=0):
    return subprocess.CompletedProcess(["gh"], returncode, stdout, "")


def _fake_gh(tmp_path, monkeypatch, body):
    """A real `gh` executable on PATH that runs this shell body, for the behaviour of a missing or slow gh."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    script = bin_dir / "gh"
    script.write_text("#!/bin/sh\n" + body)
    script.chmod(script.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}")
    return script


# ---- the setting ---------------------------------------------------------------------------------------------

def test_github_name_is_a_general_setting_empty_by_default():
    s = settings.BY_KEY["github.name"]
    assert s.section == "general"
    assert s.label == "Your GitHub name"
    assert s.default == ""
    e = {x["key"]: x for x in settings.effective()}
    assert e["github.name"]["value"] == "" and e["github.name"]["source"] == "default"


# ---- the name rules ------------------------------------------------------------------------------------------

@pytest.mark.parametrize("name", ["alice", "a", "Alice-1", "a" * 39, "bo", "a-b-c"])
def test_valid_accepts_github_names(name):
    assert people.valid(name)


@pytest.mark.parametrize("name", [
    "", "a" * 40, "-alice", "alice-", "--", "a--b", "alice_1", "alice.1", "alice bo", "alice\n",
    "álice", "alice@example.com", None, 123,
])
def test_valid_rejects_what_github_does_not_allow(name):
    assert not people.valid(name)


def test_same_ignores_case():
    assert people.same("alice", "ALICE")
    assert people.same("Alice", "alice")
    assert people.same(" alice ", "alice")
    assert not people.same("alice", "bo")


def test_same_does_not_match_unknown_names():
    assert not people.same("", "")
    assert not people.same("", "alice")
    assert not people.same("alice", None)
    assert not people.same(None, None)


# ---- me(): the setting first ---------------------------------------------------------------------------------

def test_me_returns_the_setting_and_does_not_ask_gh(monkeypatch):
    settings.save({"github.name": "Alice"})
    run = FakeRun(_gh_says())
    monkeypatch.setattr(people.subprocess, "run", run)
    assert people.me() == "Alice"
    assert run.calls == []


# ---- me(): the gh fallback -----------------------------------------------------------------------------------

def test_me_asks_gh_once_and_keeps_the_answer(monkeypatch):
    run = FakeRun(_gh_says("alice\n"))
    monkeypatch.setattr(people.subprocess, "run", run)
    assert people.me() == "alice"
    assert people.me() == "alice"
    assert people.me() == "alice"
    assert len(run.calls) == 1, run.calls
    argv, kwargs = run.calls[0]
    assert argv == ["gh", "api", "user", "-q", ".login"]
    assert 0 < kwargs["timeout"] <= 10
    assert kwargs["env"]["GH_PROMPT_DISABLED"] == "1"


def test_me_returns_empty_when_gh_is_missing(monkeypatch, tmp_path):
    # PATH with no gh on it: the real call fails with FileNotFoundError, and is not retried
    empty = tmp_path / "empty-bin"
    empty.mkdir()
    monkeypatch.setenv("PATH", str(empty))
    assert people.me() == ""
    assert people.me() == ""


def test_me_returns_empty_when_gh_is_signed_out(monkeypatch):
    run = FakeRun(_gh_says("alice\n", returncode=1))
    monkeypatch.setattr(people.subprocess, "run", run)
    assert people.me() == ""
    people.me()
    assert len(run.calls) == 1          # a failure is kept too, so a slow signed-out gh is not asked again


def test_me_rejects_a_gh_answer_that_is_not_a_name(monkeypatch):
    monkeypatch.setattr(people.subprocess, "run", FakeRun(_gh_says("not a login\n")))
    assert people.me() == ""


def test_me_returns_empty_when_gh_times_out(monkeypatch):
    err = subprocess.TimeoutExpired(["gh"], people.GH_TIMEOUT)
    monkeypatch.setattr(people.subprocess, "run", FakeRun(error=err))
    assert people.me() == ""


def test_me_never_raises_when_gh_fails_unexpectedly(monkeypatch):
    monkeypatch.setattr(people.subprocess, "run", FakeRun(error=RuntimeError("boom")))
    assert people.me() == ""


def test_me_answers_within_ten_seconds_while_gh_hangs(tmp_path, monkeypatch):
    assert 0 < people.GH_TIMEOUT <= 10
    _fake_gh(tmp_path, monkeypatch, "exec sleep 30\n")
    monkeypatch.setattr(people, "GH_TIMEOUT", 0.5)      # the test does not wait the full limit
    start = time.monotonic()
    assert people.me() == ""
    assert time.monotonic() - start < 5


def test_me_reads_the_login_from_a_real_gh(tmp_path, monkeypatch):
    _fake_gh(tmp_path, monkeypatch, "printf 'alice\\n'\n")
    assert people.me() == "alice"


def test_valid_and_same_never_ask_gh(monkeypatch):
    run = FakeRun(_gh_says())
    monkeypatch.setattr(people.subprocess, "run", run)
    assert people.valid("alice")
    assert people.same("alice", "ALICE")
    assert run.calls == []
