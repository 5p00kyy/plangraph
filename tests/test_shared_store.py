"""Tests for plangraph.shared: the local copy of a plan that lives on a repository's `plan` branch."""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import threading
import time
from contextlib import contextmanager
from pathlib import Path

import pytest

from plangraph import shared
from plangraph.model import sha
from tests import two_people as bench
from tests.two_people import two_people  # noqa: F401  (fixture re-export)

REL = "Shared/app.md"
INITIAL = "---\ntype: plan\nproject: Demo\n---\n# Demo plan\n\nFirst step.\n"


def _git(cwd: Path, *args: str, env: dict[str, str] | None = None) -> str:
    r = subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True, env=env, timeout=120)
    assert r.returncode == 0, f"git {' '.join(args)} failed in {cwd}:\n{r.stderr}"
    return r.stdout.strip()


def _seed_plan(origin: Path, tmp_path: Path, text: str = INITIAL) -> None:
    """Put a `plan` branch holding only PLAN.md on the bare origin, beside its `dev` branch."""
    home = tmp_path / "seed-home"
    home.mkdir(exist_ok=True)
    env = bench._setup_env(home)
    seed = tmp_path / "plan-seed"
    _git(tmp_path, "clone", "-q", str(origin), str(seed), env=env)
    _git(seed, "checkout", "-q", "--orphan", shared.BRANCH, env=env)
    _git(seed, "rm", "-qrf", ".", env=env)
    (seed / "PLAN.md").write_text(text, encoding="utf-8")
    _git(seed, "add", "PLAN.md", env=env)
    _git(seed, "-c", "user.name=seed", "-c", "user.email=seed@example.com",
         "commit", "-qm", "Start the plan", env=env)
    _git(seed, "push", "-q", "origin", f"{shared.BRANCH}:{shared.BRANCH}", env=env)


@pytest.fixture
def bench_plan(two_people, tmp_path):  # noqa: F811
    alice, bo, origin = two_people
    _seed_plan(origin, tmp_path)
    return alice, bo, origin


@pytest.fixture(autouse=True)
def _fresh_state_cache():
    shared._STATE_CACHE.clear()
    yield
    shared._STATE_CACHE.clear()


@contextmanager
def _as(person):
    """Switch this process to one person's folders and git identity, as two processes on one machine would."""
    keys = ("HOME", "PLANGRAPH_VAULT", "PLANGRAPH_JOURNAL_DIR", "PLANGRAPH_CONFIG",
            "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME", "XDG_CACHE_HOME",
            "GIT_CONFIG_NOSYSTEM")
    old = {k: os.environ.get(k) for k in keys}
    env = person.env
    for k in keys:
        if k in env:
            os.environ[k] = env[k]
        else:
            os.environ.pop(k, None)
    try:
        yield person
    finally:
        for k, v in old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


def _put_plan(person, rel: str = REL, text: str = INITIAL) -> Path:
    path = person.vault / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _open(person, origin, rel: str = REL, text: str = INITIAL):
    """Register the plan as this person and put its current text in their plans folder."""
    with _as(person):
        s = shared.register(rel, str(origin))
        _put_plan(person, rel, text)
        return s


def _state_file(person) -> Path:
    return Path(person.env["XDG_STATE_HOME"]) / "plangraph" / "shared.json"


def _e(rel: str = REL) -> shared.Shared:
    s = shared.entry(rel)
    assert s is not None, f"{rel} is not registered"
    return s


def _park_other_commit(person, origin, text: str, message: str = "Bo's change") -> str:
    """A commit on top of the plan branch in this person's clone, pushed to a side ref for a hook to move to."""
    with _as(person):
        s = shared.register(REL, str(origin))
        (s.clone / shared.FILE).write_text(text, encoding="utf-8")
        _git(s.clone, "-c", f"user.name={person.name}", "-c", f"user.email={person.name}@example.com",
             "commit", "-qam", message, env=person.env)
        other = _git(s.clone, "rev-parse", "HEAD")
        _git(s.clone, "push", "-q", "origin", "HEAD:refs/heads/other", env=person.env)
    return other


@contextmanager
def _hook_moves_branch(origin: Path, target: str, calls: Path | None = None):
    """A pre-receive hook that moves the plan branch after git has read its tip, then lets the push go on."""
    hook = origin / "hooks" / "pre-receive"
    hook.parent.mkdir(parents=True, exist_ok=True)
    log = f'echo called >> "{calls}"\n' if calls is not None else ""
    hook.write_text(
        "#!/bin/sh\n"
        "cat >/dev/null\n"
        + log
        + f'env -u GIT_QUARANTINE_PATH git -C "{origin}" update-ref "refs/heads/{shared.BRANCH}" "{target}"\n'
        + "exit 0\n", encoding="utf-8")
    hook.chmod(0o755)
    try:
        yield
    finally:
        hook.unlink(missing_ok=True)


def test_entry_unknown_plan_is_none_without_running_git(bench_plan, monkeypatch):
    alice, bo, origin = bench_plan
    with _as(alice):
        assert shared.entry(REL) is None
        calls = []
        monkeypatch.setattr(shared, "_run", lambda *a, **k: calls.append(a))
        assert shared.entry("Shared/never-registered.md") is None
        assert calls == []


def test_register_clones_only_the_plan_branch_and_records_seen(bench_plan):
    alice, bo, origin = bench_plan
    with _as(alice):
        s = shared.register(REL, str(origin))
        data = Path(alice.env["XDG_DATA_HOME"]) / "plangraph"
        assert s.rel == REL and s.url == str(origin) and s.kept is None
        assert s.clone.parent == data / "shared"
        assert re.fullmatch(r"[a-z0-9._-]+-origin", s.clone.name)
        assert s.seen == sha(INITIAL)
        assert _git(s.clone, "rev-parse", "--abbrev-ref", "HEAD") == shared.BRANCH
        heads = _git(s.clone, "for-each-ref", "--format=%(refname:short)", "refs/heads").splitlines()
        assert heads == [shared.BRANCH]
        remotes = _git(s.clone, "for-each-ref", "--format=%(refname:short)", "refs/remotes").splitlines()
        assert remotes == [f"origin/{shared.BRANCH}"]
        assert _git(s.clone, "ls-tree", "--name-only", "-r", "HEAD") == shared.FILE
        assert (s.clone / shared.FILE).read_text(encoding="utf-8") == INITIAL
        assert shared.entry(REL) == s
        raw = json.loads(_state_file(alice).read_text(encoding="utf-8"))
        assert raw[REL] == {"url": str(origin), "clone": str(s.clone), "seen": sha(INITIAL), "kept": None}


def test_entry_rereads_shared_json_only_when_mtime_changes(bench_plan):
    alice, bo, origin = bench_plan
    with _as(alice):
        shared.register(REL, str(origin))
        state = _state_file(alice)
        st = state.stat()
        assert _e().url == str(origin)
        raw = json.loads(state.read_text(encoding="utf-8"))
        old_url = raw[REL]["url"]
        new_url = old_url.replace("origin", "ORIGIN")
        assert len(new_url) == len(old_url)
        raw[REL]["url"] = new_url
        state.write_text(json.dumps(raw, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        os.utime(state, ns=(st.st_atime_ns, st.st_mtime_ns))
        assert _e().url == old_url          # same mtime, same size, same file: the cache answers
        os.utime(state, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000))
        assert _e().url == new_url          # mtime moved: read again


def test_two_processes_updating_different_plans_keep_each_others_shared_json_updates(bench_plan, tmp_path):
    alice, bo, origin = bench_plan
    state = _state_file(alice)
    state.parent.mkdir(parents=True, exist_ok=True)
    rels = ["Shared/one.md", "Shared/two.md"]
    seed = {rel: {"url": str(origin), "clone": str(tmp_path / f"clone-{i}"), "seen": "seed", "kept": None}
            for i, rel in enumerate(rels)}
    state.write_text(json.dumps(seed, indent=2, sort_keys=True) + "\n", encoding="utf-8")

    rounds = 300
    script = tmp_path / "update_probe.py"
    script.write_text(
        "import json\n"
        "import sys\n"
        "from plangraph import shared\n"
        "rel, rounds = sys.argv[1], int(sys.argv[2])\n"
        "lost = 0\n"
        "for i in range(rounds):\n"
        "    want = f'{rel}#{i}'\n"
        "    shared._update(rel, seen=want)\n"
        "    got = shared.entry(rel)\n"
        "    if got is None or got.seen != want:\n"
        "        lost += 1\n"
        "last = shared.entry(rel)\n"
        "print(json.dumps({'rel': rel, 'lost': lost, 'last': last.seen if last else None}))\n",
        encoding="utf-8",
    )
    procs = [subprocess.Popen([sys.executable, str(script), rel, str(rounds)], cwd=str(alice.repo),
                              env=dict(alice.env), stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
             for rel in rels]
    results = []
    for p in procs:
        stdout, stderr = p.communicate(timeout=120)
        assert p.returncode == 0, stderr
        results.append(json.loads(stdout))
    assert [r["lost"] for r in results] == [0, 0]
    final = json.loads(state.read_text(encoding="utf-8"))
    assert set(final) == set(rels)
    for r in results:
        assert r["last"] == f"{r['rel']}#{rounds - 1}"
        assert final[r["rel"]]["seen"] == f"{r['rel']}#{rounds - 1}"
        assert final[r["rel"]]["url"] == str(origin)
    shared._STATE_CACHE.clear()
    with _as(alice):
        for rel in rels:
            assert _e(rel).seen == f"{rel}#{rounds - 1}"


def test_pull_writes_only_when_the_remote_file_differs_from_seen(bench_plan):
    alice, bo, origin = bench_plan
    _open(alice, origin)
    path = alice.vault / REL
    with _as(alice):
        before = path.stat().st_mtime_ns
        assert shared.pull(REL) is False
        assert path.stat().st_mtime_ns == before
        assert path.read_text(encoding="utf-8") == INITIAL
    bo_text = INITIAL + "\nSecond step.\n"
    with _as(bo):
        shared.register(REL, str(origin))
        assert shared.push(REL, bo_text, "Add a step") is True
    with _as(alice):
        assert shared.pull(REL) is True
        assert path.read_text(encoding="utf-8") == bo_text
        assert _e().seen == sha(bo_text)
        assert shared.pull(REL) is False
    assert not list(path.parent.glob(".pg-*.tmp"))


def test_push_commits_plan_md_on_top_of_the_last_fetched_tip(bench_plan):
    alice, bo, origin = bench_plan
    s = _open(alice, origin)
    root_commit = _git(origin, "rev-list", "--max-parents=0", shared.BRANCH)
    text2 = INITIAL + "\nMore.\n"
    with _as(alice):
        assert shared.push(REL, text2, "Add more") is True
        assert _e().seen == sha(text2)
        assert shared.push(REL, text2 + "Again.\n", "Third") is True
    assert _git(origin, "show", f"{shared.BRANCH}:{shared.FILE}").strip() == (text2 + "Again.").strip()
    tip = _git(origin, "rev-parse", shared.BRANCH)
    assert _git(origin, "rev-list", "--count", shared.BRANCH) == "3"
    assert _git(origin, "log", "--format=%s", shared.BRANCH).splitlines() == [
        "Third", "Add more", "Start the plan"]
    assert _git(origin, "rev-parse", f"{shared.BRANCH}~2") == root_commit
    assert _git(s.clone, "rev-parse", f"refs/heads/{shared.BRANCH}") == tip
    assert _git(s.clone, "rev-parse", f"refs/remotes/origin/{shared.BRANCH}") == tip
    assert (s.clone / shared.FILE).read_text(encoding="utf-8") == text2 + "Again.\n"


def test_push_returns_false_when_someone_else_was_first_and_drops_the_commit(bench_plan):
    alice, bo, origin = bench_plan
    sa = _open(alice, origin)
    bo_text = INITIAL + "\nBo's line.\n"
    with _as(bo):
        shared.register(REL, str(origin))
        assert shared.push(REL, bo_text, "Bo adds a line") is True
    bo_tip = _git(origin, "rev-parse", shared.BRANCH)
    with _as(alice):
        old_tip = _git(sa.clone, "rev-parse", f"refs/remotes/origin/{shared.BRANCH}")
        assert shared.push(REL, INITIAL + "\nAlice's line.\n", "Alice adds a line") is False
        assert _e().seen == sha(INITIAL)
        assert _git(sa.clone, "rev-parse", f"refs/heads/{shared.BRANCH}") == old_tip
        assert _git(sa.clone, "rev-parse", f"refs/remotes/origin/{shared.BRANCH}") == old_tip
    assert _git(origin, "rev-parse", shared.BRANCH) == bo_tip
    assert _git(origin, "show", f"{shared.BRANCH}:{shared.FILE}").strip() == bo_text.strip()
    assert _git(origin, "log", "-1", "--format=%s", shared.BRANCH) == "Bo adds a line"
    with _as(alice):
        assert shared.pull(REL) is True
        assert (alice.vault / REL).read_text(encoding="utf-8") == bo_text
        assert shared.push(REL, bo_text + "\nAlice's line.\n", "Alice adds a line") is True
    assert _git(origin, "rev-list", "--count", shared.BRANCH) == "3"


def test_push_returns_false_when_the_branch_moves_between_ref_read_and_update(bench_plan, tmp_path):
    alice, bo, origin = bench_plan
    s = _open(alice, origin)
    t0 = _git(origin, "rev-parse", shared.BRANCH)
    bo_text = INITIAL + "\nBo moved the branch.\n"
    other = _park_other_commit(bo, origin, bo_text)
    assert other != t0 and _git(origin, "rev-parse", shared.BRANCH) == t0
    calls = tmp_path / "hook-calls"
    with _hook_moves_branch(origin, other, calls):
        with _as(alice):
            assert shared.push(REL, INITIAL + "\nAlice's change.\n", "Alice's change") is False
            assert calls.read_text(encoding="utf-8").splitlines() == ["called"]
            assert _e().seen == sha(INITIAL)
            assert _git(s.clone, "rev-parse", f"refs/heads/{shared.BRANCH}") == t0
            assert _git(s.clone, "rev-parse", f"refs/remotes/origin/{shared.BRANCH}") == t0
            # The next pull sees the commit the hook moved to.
            assert shared.pull(REL) is True
            assert (alice.vault / REL).read_text(encoding="utf-8") == bo_text
            assert _e().seen == sha(bo_text)
    assert _git(origin, "rev-parse", shared.BRANCH) == other
    assert _git(origin, "rev-list", "--count", shared.BRANCH) == "2"


def test_pull_saves_a_hand_edit_when_the_branch_moves_during_its_push(bench_plan):
    alice, bo, origin = bench_plan
    _open(alice, origin)
    bo_text = INITIAL + "\nBo moved the branch.\n"
    edit = INITIAL.replace("First step.", "First step, edited.")
    path = alice.vault / REL
    path.write_text(edit, encoding="utf-8")
    other = _park_other_commit(bo, origin, bo_text)
    with _hook_moves_branch(origin, other):
        with _as(alice):
            assert shared.pull(REL) is True
            e = _e()
            assert e.seen == sha(bo_text)
            assert e.kept is not None
            assert re.fullmatch(r"app \(your edit \d{4}-\d{2}-\d{2} \d{2}-\d{2}\)\.md", e.kept)
            assert (path.parent / e.kept).read_text(encoding="utf-8") == (
                "---\nproject: Demo\n---\n# Demo plan\n\nFirst step, edited.\n")
            assert path.read_text(encoding="utf-8") == bo_text
    assert _git(origin, "rev-parse", shared.BRANCH) == other
    assert _git(origin, "rev-list", "--count", shared.BRANCH) == "2"
    assert _git(origin, "log", "-1", "--format=%s", shared.BRANCH) == "Bo's change"


def test_hand_edit_goes_out_as_a_commit_when_the_remote_has_not_moved(bench_plan):
    alice, bo, origin = bench_plan
    s = _open(alice, origin)
    edited = INITIAL.replace("First step.", "First step, edited by hand.")
    path = alice.vault / REL
    with _as(alice):
        path.write_text(edited, encoding="utf-8")
        assert shared.pull(REL) is False
        assert _e().seen == sha(edited)
        assert shared.pull(REL) is False
    assert _git(origin, "show", f"{shared.BRANCH}:{shared.FILE}").strip() == edited.strip()
    assert _git(origin, "log", "-1", "--format=%s", shared.BRANCH) == "Edit the plan by hand"
    assert path.read_text(encoding="utf-8") == edited
    assert not list(path.parent.glob("*your edit*"))
    with _as(alice):
        assert shared.push(REL, edited + "\nNext.\n", "Next") is True
    assert _git(origin, "rev-list", "--count", shared.BRANCH) == "3"
    assert _git(s.clone, "rev-parse", f"refs/heads/{shared.BRANCH}") == _git(origin, "rev-parse", shared.BRANCH)


def test_hand_edit_is_kept_beside_the_plan_when_the_remote_moved_first(bench_plan):
    alice, bo, origin = bench_plan
    _open(alice, origin)
    edited = ("---\ntype: plan\nproject: Demo\nowner: alice\n---\n"
              "# Demo plan\n\nFirst step, edited by hand.\n")
    bo_text = INITIAL + "\nBo's new step.\n"
    path = alice.vault / REL
    path.write_text(edited, encoding="utf-8")
    with _as(bo):
        shared.register(REL, str(origin))
        assert shared.push(REL, bo_text, "Bo's step") is True
    with _as(alice):
        assert shared.pull(REL) is True
        e = _e()
        assert e.seen == sha(bo_text)
        assert e.kept is not None
        assert re.fullmatch(r"app \(your edit \d{4}-\d{2}-\d{2} \d{2}-\d{2}\)\.md", e.kept)
        saved = path.parent / e.kept
        assert saved.is_file()
        text = saved.read_text(encoding="utf-8")
        assert text == ("---\nproject: Demo\nowner: alice\n---\n"
                        "# Demo plan\n\nFirst step, edited by hand.\n")
        assert "type: plan" not in text
        assert path.read_text(encoding="utf-8") == bo_text
        raw = json.loads(_state_file(alice).read_text(encoding="utf-8"))
        assert raw[REL]["kept"] == e.kept
        assert shared.push(REL, bo_text + "\nAlice after.\n", "After") is True
    assert _git(origin, "rev-list", "--count", shared.BRANCH) == "3"


def test_an_untouched_crlf_plan_is_not_treated_as_a_hand_edit(tmp_path, two_people):
    alice, bo, origin = two_people
    crlf = ("---\r\ntype: plan\r\nproject: Demo\r\n---\r\n"
            "# Demo plan\r\n\r\nFirst step.\r\n")
    _seed_plan(origin, tmp_path, crlf)
    _open(alice, origin, text=crlf)
    path = alice.vault / REL
    with _as(alice):
        assert path.read_bytes().decode("utf-8") == crlf
        assert shared.pull(REL) is False
        assert _e().seen == sha(crlf)
        assert _git(origin, "rev-list", "--count", shared.BRANCH) == "1"
        assert not list(path.parent.glob("*your edit*"))
    bo_text = crlf + "Second step.\r\n"
    with _as(bo):
        shared.register(REL, str(origin))
        assert shared.push(REL, bo_text, "Bo adds a step") is True
    with _as(alice):
        assert shared.pull(REL) is True
        e = _e()
        assert e.seen == sha(bo_text)
        assert e.kept is None
        assert path.read_bytes().decode("utf-8") == bo_text
        assert not list(path.parent.glob("*your edit*"))
    assert _git(origin, "rev-list", "--count", shared.BRANCH) == "2"
    assert _git(origin, "log", "-1", "--format=%s", shared.BRANCH) == "Bo adds a step"


def test_without_plan_type_drops_only_the_plan_line():
    assert shared._without_plan_type("---\ntype: plan\n---\n# Demo\n") == "# Demo\n"
    assert shared._without_plan_type("---\ntype: note\n---\n# Demo\n") == "---\ntype: note\n---\n# Demo\n"
    assert shared._without_plan_type("# Demo\n") == "# Demo\n"
    assert shared._without_plan_type(INITIAL) == "---\nproject: Demo\n---\n# Demo plan\n\nFirst step.\n"


def test_offline_is_raised_with_a_plain_sentence_for_pull_and_push(bench_plan):
    alice, bo, origin = bench_plan
    s = _open(alice, origin)
    path = alice.vault / REL
    gone = origin.with_name("origin-gone")
    origin.rename(gone)
    try:
        with _as(alice):
            with pytest.raises(shared.Offline) as exc:
                shared.pull(REL)
            msg = str(exc.value)
            assert "GitHub can't be reached" in msg
            assert "conflict" not in msg.lower() and "non-fast-forward" not in msg.lower()
            assert path.read_text(encoding="utf-8") == INITIAL
            assert _e().seen == sha(INITIAL)
            with pytest.raises(shared.Offline) as exc2:
                shared.push(REL, INITIAL + "\nNo.\n", "Should not land")
            assert "GitHub can't be reached" in str(exc2.value)
            assert _e().seen == sha(INITIAL)
            assert _git(s.clone, "rev-parse", f"refs/heads/{shared.BRANCH}") == \
                _git(s.clone, "rev-parse", f"refs/remotes/origin/{shared.BRANCH}")
    finally:
        gone.rename(origin)
    with _as(alice):
        assert shared.push(REL, INITIAL + "\nReached again.\n", "Reached again") is True


def test_error_classification_tells_offline_from_a_refusal():
    auth = subprocess.CompletedProcess(
        ["git"], 128, b"",
        b"fatal: Authentication failed for 'https://github.com/o/r.git/'\n"
        b"fatal: could not read Username for 'https://github.com': terminal prompts disabled\n")
    exc = shared._error("fetch", auth)
    assert isinstance(exc, shared.Offline)
    assert "refused the login" in str(exc)

    net = subprocess.CompletedProcess(
        ["git"], 128, b"",
        b"fatal: unable to access 'https://github.com/o/r.git/': Could not resolve host: github.com\n")
    exc = shared._error("fetch", net)
    assert isinstance(exc, shared.Offline)
    assert "can't be reached" in str(exc)

    protected = subprocess.CompletedProcess(
        ["git"], 1, b"",
        b"remote: error: GH006: Protected branch update failed for refs/heads/plan.\n"
        b" ! [remote rejected] plan -> plan (protected branch hook declined)\n"
        b"error: failed to push some refs to 'https://github.com/o/r.git'\n")
    exc = shared._error("push", protected)
    assert type(exc) is RuntimeError
    assert "protected branch" in str(exc)


def test_a_remote_refusal_with_offline_words_in_a_hook_message_is_still_a_refusal():
    refused = subprocess.CompletedProcess(
        ["git"], 1, b"",
        b"remote: repository 'plan' does not exist here\n"
        b" ! [remote rejected] plan -> plan (pre-receive hook declined)\n"
        b"error: failed to push some refs to 'https://github.com/o/r.git'\n")
    exc = shared._error("push", refused)
    assert type(exc) is RuntimeError
    assert "pre-receive hook declined" in str(exc)


def test_push_refused_by_a_protected_branch_raises_with_gits_reason(bench_plan):
    alice, bo, origin = bench_plan
    s = _open(alice, origin)
    calls = origin / "hook-calls"
    hook = origin / "hooks" / "pre-receive"
    hook.parent.mkdir(parents=True, exist_ok=True)
    hook.write_text(
        "#!/bin/sh\n"
        "cat >/dev/null\n"
        f'echo called >> "{calls}"\n'
        'echo "protected branch: changes must go through a pull request" >&2\n'
        "exit 1\n", encoding="utf-8")
    hook.chmod(0o755)
    try:
        with _as(alice):
            with pytest.raises(RuntimeError) as exc:
                shared.push(REL, INITIAL + "\nBlocked.\n", "Blocked change")
            assert not isinstance(exc.value, shared.Offline)
            assert "protected branch: changes must go through a pull request" in str(exc.value)
            assert calls.read_text(encoding="utf-8").splitlines() == ["called"]
            assert _e().seen == sha(INITIAL)
            assert _git(s.clone, "rev-parse", f"refs/heads/{shared.BRANCH}") == \
                _git(s.clone, "rev-parse", f"refs/remotes/origin/{shared.BRANCH}")
        assert _git(origin, "show", f"{shared.BRANCH}:{shared.FILE}").strip() == INITIAL.strip()
        assert _git(origin, "rev-list", "--count", shared.BRANCH) == "1"
    finally:
        hook.unlink()
    with _as(alice):
        assert shared.push(REL, INITIAL + "\nAllowed.\n", "Allowed change") is True
    assert _git(origin, "rev-list", "--count", shared.BRANCH) == "2"


def test_pull_recovers_a_commit_left_unpushed_by_a_crash(bench_plan):
    alice, bo, origin = bench_plan
    s = _open(alice, origin)
    new_text = INITIAL + "\nMade just before the crash.\n"
    path = alice.vault / REL
    path.write_text(new_text, encoding="utf-8")
    (s.clone / shared.FILE).write_text(new_text, encoding="utf-8")
    _git(s.clone, "-c", "user.name=alice", "-c", "user.email=alice@example.com",
         "commit", "-qam", "Made before the crash", env=alice.env)
    assert _git(origin, "rev-list", "--count", shared.BRANCH) == "1"
    with _as(alice):
        assert shared.pull(REL) is False
        e = _e()
        assert e.seen == sha(new_text)
        assert e.kept is None
        assert path.read_text(encoding="utf-8") == new_text
        assert not list(path.parent.glob("*your edit*"))
        assert _git(s.clone, "rev-parse", f"refs/heads/{shared.BRANCH}") == _git(origin, "rev-parse", shared.BRANCH)
    assert _git(origin, "show", f"{shared.BRANCH}:{shared.FILE}").strip() == new_text.strip()
    assert _git(origin, "log", "-1", "--format=%s", shared.BRANCH) == "Edit the plan by hand"
    assert _git(origin, "rev-list", "--count", shared.BRANCH) == "2"


def test_pull_recovers_a_push_that_landed_before_the_crash_without_a_saved_edit(bench_plan):
    alice, bo, origin = bench_plan
    s = _open(alice, origin)
    initial_tip = _git(origin, "rev-parse", shared.BRANCH)
    new_text = INITIAL + "\nLanded just before the crash.\n"
    path = alice.vault / REL
    path.write_text(new_text, encoding="utf-8")
    (s.clone / shared.FILE).write_text(new_text, encoding="utf-8")
    _git(s.clone, "-c", "user.name=alice", "-c", "user.email=alice@example.com",
         "commit", "-qam", "Landed before the crash", env=alice.env)
    _git(s.clone, "push", "-q", "origin", f"refs/heads/{shared.BRANCH}:refs/heads/{shared.BRANCH}", env=alice.env)
    # as if the process died right after the push: the last fetched ref and `seen` are still the old ones
    _git(s.clone, "update-ref", f"refs/remotes/origin/{shared.BRANCH}", initial_tip)
    assert _git(origin, "rev-list", "--count", shared.BRANCH) == "2"
    with _as(alice):
        assert shared.pull(REL) is True
        e = _e()
        assert e.seen == sha(new_text)
        assert e.kept is None
        assert path.read_text(encoding="utf-8") == new_text
        assert not list(path.parent.glob("*your edit*"))
        assert shared.pull(REL) is False
    assert _git(origin, "rev-list", "--count", shared.BRANCH) == "2"
    assert _git(origin, "log", "-1", "--format=%s", shared.BRANCH) == "Landed before the crash"


def test_locked_is_reentrant_within_one_thread_and_holds_around_pull_and_push(bench_plan):
    alice, bo, origin = bench_plan
    _open(alice, origin)
    out = {}

    def work():
        with _as(alice):
            with shared.locked(REL):
                with shared.locked(REL):
                    out["nested"] = True
                    out["pull"] = shared.pull(REL)
                    out["push"] = shared.push(REL, INITIAL + "\nLocked.\n", "Locked push")
            out["done"] = True

    t = threading.Thread(target=work, daemon=True)
    t.start()
    t.join(10)
    assert not t.is_alive(), "locked(rel) blocked its own thread"
    assert out == {"nested": True, "pull": False, "push": True, "done": True}
    assert _git(origin, "show", f"{shared.BRANCH}:{shared.FILE}").strip() == (INITIAL + "\nLocked.").strip()


def test_locked_waits_for_the_same_plan_only(bench_plan):
    alice, bo, origin = bench_plan
    _open(alice, origin)
    with _as(alice):
        held = threading.Event()
        release = threading.Event()

        def holder():
            with shared.locked(REL):
                held.set()
                release.wait(5)

        h = threading.Thread(target=holder, daemon=True)
        h.start()
        assert held.wait(5)
        got = {"same": False, "other": False}

        def same():
            with shared.locked(REL):
                got["same"] = True

        def other():
            with shared.locked("Shared/other.md"):
                got["other"] = True

        t_same = threading.Thread(target=same, daemon=True)
        t_other = threading.Thread(target=other, daemon=True)
        t_same.start()
        t_other.start()
        t_other.join(5)
        assert got["other"] is True
        time.sleep(0.2)
        assert got["same"] is False
        release.set()
        t_same.join(5)
        assert got["same"] is True
        h.join(5)


def test_pull_and_push_need_a_registered_plan(bench_plan):
    alice, bo, origin = bench_plan
    with _as(alice):
        with pytest.raises(RuntimeError):
            shared.pull(REL)
        with pytest.raises(RuntimeError):
            shared.push(REL, INITIAL, "No plan")
