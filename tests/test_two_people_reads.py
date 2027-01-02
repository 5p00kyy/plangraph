"""Faults found by running two separate plangraphs on one shared plan: stale reads, a held task deleted under the
person doing it, and `open owner/repo` for someone whose GitHub login is ssh."""
from __future__ import annotations

import pytest

from plangraph import shared, sharing
from tests.test_share_cli import REL, _cli, _plan_text, _put, _set_config
from tests.test_share_cli import bench_plan, two_people  # noqa: F401  (fixtures)
from tests.two_people import _git

THEIRS = "Shared/demo.md"


@pytest.fixture
def pair(bench_plan):  # noqa: F811
    """alice shared a plan and bo opened it; both know their own GitHub name."""
    alice, bo, origin = bench_plan
    ssh = "git@github.com:alice/demo.git"
    for person in (alice, bo):
        _git(person.repo, "remote", "set-url", "origin", ssh)
        (person.home / ".gitconfig").write_text(f'[url "{origin}"]\n\tinsteadOf = {ssh}\n', encoding="utf-8")
    _set_config(alice, **{"github.name": "alice"})
    _set_config(bo, **{"github.name": "bo", "repos_root": bo.root})
    _put(alice, REL, _plan_text(str(alice.repo)))
    assert _cli(alice, ["share", REL])["code"] == 0
    # Only ssh is mapped to the bench's repository: the slug has to go the way bo's own clone goes.
    got = _cli(bo, ["open", "alice/demo"])
    assert got["code"] == 0, got
    return alice, bo, origin


def _apply(person, rel, ops):
    import json
    return _cli(person, ["apply", rel, json.dumps(ops), "--write"])


def test_next_lists_what_the_other_person_just_took(pair):
    alice, bo, _ = pair
    assert _cli(bo, ["take", THEIRS, "first"])["code"] == 0
    out = _cli(alice, ["next", REL])["out"]
    assert "bo has (1):" in out


def test_a_read_leaves_a_hand_edit_unpublished(pair):
    alice, _, origin = pair
    path = alice.vault / REL
    edited = path.read_text(encoding="utf-8") + "\n## Half written\n"
    path.write_text(edited, encoding="utf-8")
    before = _git(origin, "rev-parse", "plan")
    _cli(alice, ["check", REL])
    assert _git(origin, "rev-parse", "plan") == before
    assert path.read_text(encoding="utf-8") == edited


def test_a_read_offline_says_it_is_the_last_copy(pair):
    alice, _, origin = pair
    origin.rename(origin.with_name("gone.git"))
    assert _cli(alice, ["next", REL])["out"].startswith("GitHub can't be reached, so this is the last copy")


@pytest.mark.parametrize("op,does", [
    ({"op": "remove", "node": "first"}, "removed"),
    ({"op": "status", "node": "first", "value": "dropped"}, "dropped"),
    ({"op": "split", "node": "first", "children": [{"title": "A"}, {"title": "B"}]}, "split"),
])
def test_a_task_the_other_person_has_is_not_taken_away(pair, op, does):
    alice, bo, _ = pair
    assert _cli(alice, ["take", REL, "first"])["code"] == 0
    got = _apply(bo, THEIRS, [op])
    assert got["code"] != 0
    assert "alice is working on" in got["out"] and f"can't be {does}" in got["out"]
    assert "id:: first" in (alice.vault / REL).read_text(encoding="utf-8")
    assert _apply(alice, REL, [op])["code"] == 0          # the person who has it still can


def _refusing(monkeypatch, answers):
    asked = []

    def register(rel, url):
        asked.append(url)
        said = answers[url.split(":")[0]]
        if said:
            raise shared.Offline(said)
        return shared.Shared(rel=rel, url=url, clone=None, seen="", kept=None)
    monkeypatch.setattr(shared, "register", register)
    return asked


def test_a_slug_falls_back_to_ssh_when_https_is_refused(monkeypatch):
    asked = _refusing(monkeypatch, {"https": "GitHub refused the login, so no", "git@github.com": ""})
    got = sharing._register_slug(THEIRS, "https://github.com/alice/demo", "alice/demo", "")
    assert got.url == "git@github.com:alice/demo.git" and len(asked) == 2


def test_when_both_logins_fail_the_https_answer_is_shown(monkeypatch):
    _refusing(monkeypatch, {"https": "GitHub refused the login, so no", "git@github.com": "Host key"})
    with pytest.raises(shared.Offline, match="refused the login"):
        sharing._register_slug(THEIRS, "https://github.com/alice/demo", "alice/demo", "")


def test_no_connection_is_not_retried_with_another_login(monkeypatch):
    asked = _refusing(monkeypatch, {"https": "GitHub can't be reached", "git@github.com": ""})
    with pytest.raises(shared.Offline):
        sharing._register_slug(THEIRS, "https://github.com/alice/demo", "alice/demo", "")
    assert len(asked) == 1


@pytest.mark.parametrize("meta,slug,added", [
    ("workspace: worktrees:main\n", "alice/demo", True),
    ("workspace: worktrees:main\nland: merge\n", "alice/demo", False),     # said on purpose
    ("workspace: worktrees:main\n", "", False),                            # not on GitHub: no pull requests
    ("", "alice/demo", False),                                             # lands on no branch
])
def test_sharing_a_github_plan_sends_finished_work_through_pull_requests(monkeypatch, tmp_path, meta, slug, added):
    """A merge that stays on one computer leaves the other person with a task ticked done and no code."""
    from plangraph import cifix, model
    monkeypatch.setattr(cifix, "slug_of", lambda repo: slug)
    text = f"---\ntype: plan\nrepo: {tmp_path}\n{meta}---\n# Demo\n\n## One\nid:: one\n"
    plan = model.load_plan(tmp_path, REL, reader=lambda p: text if p == REL else None)
    out = sharing._prepare(text, plan)[0]
    assert ("\nland: pr\n---\n# Demo" in out) is added
    assert out.count("land:") == (1 if added or "land:" in meta else 0)


def test_a_shared_plan_that_merges_on_one_computer_is_flagged(pair):
    alice, _, _ = pair
    path = alice.vault / REL
    path.write_text(path.read_text(encoding="utf-8").replace("workspace:", "land: merge\nworkspace:"), encoding="utf-8")
    assert "merged on one computer only" in _cli(alice, ["check", REL])["out"]
    path.write_text(path.read_text(encoding="utf-8").replace("land: merge", "land: pr"), encoding="utf-8")
    assert "merged on one computer only" not in _cli(alice, ["check", REL])["out"]
