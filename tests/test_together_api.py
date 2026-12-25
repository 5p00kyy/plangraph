"""The board's data for a shared plan: `GET /api/together` and the taking routes behind it.

Real temporary git repositories and a TestClient on the API; no test touches the network. Covers a plan
that isn't shared, the board's grouping and ordering (people, free, waiting, outside), the kept file of a
hand edit, offline_since and reached_at, quiet_days for a held task with no push or status change (including a push not fetched yet), the
take, hand-back, suggest and commands-seen routes with NotFree and Offline as 409s, and outside.scan
failing or hanging while the rest of the board still answers.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from plangraph import api, journal, localnotes, outside, service, shared, taking, together

REL = "Shared/app.md"
OTHER = "P/other.md"


def _git(cwd, *args: str, env: dict[str, str]) -> str:
    r = subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True, env=env, timeout=120)
    assert r.returncode == 0, f"git {' '.join(args)} failed in {cwd}:\n{r.stderr}"
    return r.stdout.strip()


def _git_env(root: Path) -> dict[str, str]:
    """A git environment that reads no machine config and no host `PLANGRAPH_*`/`XDG_*`/`HERMES_*` variables."""
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("PLANGRAPH_", "XDG_", "GIT_", "HERMES_"))
           and k not in ("PYTHONPATH", "PYTHONHOME")}
    home = root / "home"
    home.mkdir(parents=True, exist_ok=True)
    env["HOME"] = str(home)
    env["GIT_CONFIG_NOSYSTEM"] = "1"
    env["GIT_CONFIG_GLOBAL"] = os.devnull
    return env


def _commit(repo: Path, env: dict[str, str], message: str, who: str = "bo") -> None:
    _git(repo, "-c", f"user.name={who}", "-c", f"user.email={who}@example.com", "-c", "commit.gpgsign=false",
         "commit", "-qm", message, env=env)


def _dated_env(env: dict[str, str], when: datetime) -> dict[str, str]:
    e = dict(env)
    s = when.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S+00:00")
    e["GIT_AUTHOR_DATE"] = s
    e["GIT_COMMITTER_DATE"] = s
    return e


def _seed_plan(origin: Path, work: Path, text: str, env: dict[str, str]) -> None:
    """Put a `plan` branch holding only PLAN.md with `text` on `origin`, committed well before any test's
    backdated `taken_at::` so creating the plan is not itself a status change."""
    if work.exists():
        shutil.rmtree(work)
    _git(work.parent, "clone", "-q", str(origin), str(work), env=env)
    _git(work, "checkout", "-q", "--orphan", shared.BRANCH, env=env)
    _git(work, "rm", "-qrf", "--ignore-unmatch", ".", env=env)
    (work / shared.FILE).write_text(text, encoding="utf-8")
    _git(work, "add", shared.FILE, env=env)
    _commit(work, _dated_env(env, datetime.now(timezone.utc) - timedelta(days=10)), "Start the plan", who="seed")
    _git(work, "push", "-q", "origin", f"{shared.BRANCH}:{shared.BRANCH}", env=env)


def _stamp(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%MZ")


def _days_ago(days: float) -> str:
    return _stamp(datetime.now(timezone.utc) - timedelta(days=days))


class Lab:
    """One person (alice by default) with their own vault, journal, settings, shared plan and TestClient."""

    def __init__(self, tmp_path: Path, monkeypatch, me: str = "alice"):
        self.root = tmp_path
        self.env = _git_env(tmp_path)
        self.vault = tmp_path / "vault"
        (self.vault / "Shared").mkdir(parents=True)
        for var, sub in (("XDG_CONFIG_HOME", "config"), ("XDG_DATA_HOME", "data"),
                         ("XDG_STATE_HOME", "state"), ("XDG_CACHE_HOME", "cache")):
            d = tmp_path / sub
            d.mkdir()
            monkeypatch.setenv(var, str(d))
        monkeypatch.setenv("HOME", str(tmp_path / "home"))
        monkeypatch.setenv("PLANGRAPH_VAULT", str(self.vault))
        monkeypatch.setenv("PLANGRAPH_JOURNAL_DIR", str(tmp_path / "journal"))
        monkeypatch.setenv("HERMES_HOME", str(tmp_path / "hermes"))
        cfg = tmp_path / "config.yaml"
        cfg.write_text(f"github:\n  name: {me}\n", encoding="utf-8")
        monkeypatch.setenv("PLANGRAPH_CONFIG", str(cfg))
        monkeypatch.setattr(service, "VAULT", self.vault)
        self.origin = tmp_path / "origin.git"
        _git(tmp_path, "init", "-q", "--bare", "--initial-branch=dev", str(self.origin), env=self.env)
        self.client = TestClient(api.app, client=("127.0.0.1", 50000))
        shared._STATE_CACHE.clear()

    def write(self, text: str, rel: str = REL) -> Path:
        p = self.vault / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
        return p

    def open(self, text: str) -> shared.Shared:
        """Seed the origin with `text` as PLAN.md, register the plan here and pull it."""
        _seed_plan(self.origin, self.root / "seed-work", text, self.env)
        s = shared.register(REL, str(self.origin))
        self.write(text)
        shared.pull(REL)
        return s

    def remote_push(self, text: str) -> None:
        """The other person pushes `text` as PLAN.md on the plan branch."""
        seed = self.root / "remote-work"
        if seed.exists():
            shutil.rmtree(seed)
        _git(self.root, "clone", "-q", "-b", shared.BRANCH, str(self.origin), str(seed), env=self.env)
        (seed / shared.FILE).write_text(text, encoding="utf-8")
        _git(seed, "add", shared.FILE, env=self.env)
        _commit(seed, self.env, "The other person's change")
        _git(seed, "push", "-q", "origin", shared.BRANCH, env=self.env)

    def get(self) -> dict:
        r = self.client.get("/api/together", params={"path": REL})
        assert r.status_code == 200, r.text
        return r.json()

    def post(self, url: str, **body):
        body.setdefault("path", REL)
        return self.client.post(url, json=body)


@pytest.fixture(autouse=True)
def _clean_state():
    shared._STATE_CACHE.clear()
    outside._CACHE.clear()
    outside._FAILED.clear()
    together._SCANS.clear()
    yield
    shared._STATE_CACHE.clear()
    outside._CACHE.clear()
    outside._FAILED.clear()
    together._SCANS.clear()


# ---------------------------------------------------------------- not shared

def test_a_plan_that_is_not_shared_answers_shared_false_and_asks_nobody_who_you_are(tmp_path, monkeypatch):
    lab = Lab(tmp_path, monkeypatch)
    lab.write("---\ntype: plan\n---\n# Other\n\n## One\nid:: one\nstatus:: next\n", OTHER)
    asked = []
    monkeypatch.setattr(together.people, "me", lambda: asked.append(1) or "alice")
    r = lab.client.get("/api/together", params={"path": OTHER})
    assert r.status_code == 200
    assert r.json() == {"shared": False}
    assert asked == []


# ---------------------------------------------------------------- the board

def test_the_board_groups_people_free_and_waiting(tmp_path, monkeypatch):
    lab = Lab(tmp_path, monkeypatch)
    me_taken = _days_ago(0.02)
    bo_taken = _days_ago(0.01)
    text = f"""---
type: plan
---
# Two people

## My task
id:: mine
status:: next
taken:: alice
taken_at:: {me_taken}

## Bo's task
id:: theirs
status:: next
taken:: bo
taken_at:: {bo_taken}

## Free one
id:: free-one
status:: next
suggested:: alice

## Free two
id:: free-two
status:: next

## Waiting one
id:: waits
status:: next
needs:: theirs

## Done one
id:: done-one
status:: done
taken:: bo

## Pick a name
id:: pick
kind:: decision
status:: next
option:: A
option:: B
"""
    lab.open(text)
    body = lab.get()

    assert set(body) == {"shared", "me", "people", "free", "waiting", "outside",
                         "reached_at", "offline_since", "kept"}
    assert body["shared"] is True and body["me"] == "alice"
    assert [p["name"] for p in body["people"]] == ["alice", "bo"]
    assert body["people"][0]["tasks"] == [{"id": "mine", "title": "My task", "since": me_taken, "stage": "next"}]
    assert body["people"][1]["tasks"] == [{"id": "theirs", "title": "Bo's task", "since": bo_taken,
                                          "stage": "next"}]
    assert body["free"] == [
        {"id": "free-one", "title": "Free one", "stage": "next", "suggested": "alice"},
        {"id": "free-two", "title": "Free two", "stage": "next", "suggested": ""},
    ]
    assert body["waiting"] == [{"id": "waits", "title": "Waiting one", "on": ["theirs"]}]
    assert body["outside"] == []
    assert isinstance(body["reached_at"], float) and body["reached_at"] > 0
    assert body["offline_since"] is None and body["kept"] is None


def test_the_board_shows_this_person_even_when_they_hold_nothing(tmp_path, monkeypatch):
    lab = Lab(tmp_path, monkeypatch)
    lab.open("---\ntype: plan\n---\n# Shared\n\n## One\nid:: one\nstatus:: next\n")
    body = lab.get()
    assert body["people"] == [{"name": "alice", "tasks": []}]
    assert [t["id"] for t in body["free"]] == ["one"]


def test_kept_names_the_file_a_hand_edit_was_saved_to(tmp_path, monkeypatch):
    lab = Lab(tmp_path, monkeypatch)
    text = "---\ntype: plan\n---\n# Shared\n\n## One\nid:: one\nstatus:: next\n"
    lab.open(text)
    assert lab.get()["kept"] is None

    lab.write(text + "\nEdited by hand.\n")
    lab.remote_push(text.replace("status:: next", "status:: active"))
    assert shared.pull(REL) is True

    entry = shared.entry(REL)
    assert entry is not None and entry.kept
    assert entry.kept.startswith("app (your edit ") and entry.kept.endswith(".md")
    assert (lab.vault / "Shared" / entry.kept).is_file()
    assert lab.get()["kept"] == entry.kept


def test_offline_since_and_the_last_reached_time_are_reported(tmp_path, monkeypatch):
    lab = Lab(tmp_path, monkeypatch)
    lab.open("---\ntype: plan\n---\n# Shared\n\n## One\nid:: one\nstatus:: next\n")
    first = lab.get()
    assert first["offline_since"] is None and isinstance(first["reached_at"], float)
    reached = first["reached_at"]

    gone = lab.origin.with_name("origin-gone")
    lab.origin.rename(gone)
    try:
        with pytest.raises(shared.Offline):
            shared.pull(REL)
        body = lab.get()
        assert body["offline_since"] is not None and body["offline_since"] >= reached
        assert body["reached_at"] == reached
        assert [t["id"] for t in body["free"]] == ["one"]
    finally:
        gone.rename(lab.origin)


# ---------------------------------------------------------------- quiet days

def test_a_held_task_quiet_for_three_days_carries_quiet_days(tmp_path, monkeypatch):
    lab = Lab(tmp_path, monkeypatch)
    repo = tmp_path / "code"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main", env=lab.env)
    (repo / "a.txt").write_text("x\n", encoding="utf-8")
    _git(repo, "add", "a.txt", env=lab.env)
    _commit(repo, lab.env, "Start the code", who="alice")
    # a recent push on the branch of "pushed" (type fix -> fix/pushed)
    _git(repo, "checkout", "-q", "-b", "fix/pushed", env=lab.env)
    (repo / "a.txt").write_text("y\n", encoding="utf-8")
    _git(repo, "add", "a.txt", env=lab.env)
    _commit(repo, lab.env, "Work on pushed", who="alice")
    _git(repo, "checkout", "-q", "main", env=lab.env)

    old = _days_ago(5)
    fresh = _days_ago(0.01)
    text = f"""---
type: plan
---
# Quiet

## Stale
id:: stale
status:: next
taken:: bo
taken_at:: {old}

## Fresh
id:: fresh
status:: next
taken:: bo
taken_at:: {fresh}

## Changed
id:: changed
status:: next
taken:: bo
taken_at:: {old}

## Pushed
id:: pushed
type:: fix
status:: next
taken:: bo
taken_at:: {old}
"""
    lab.open(text)
    # the shared plan's text carries no per-machine repo; this machine's notes name its checkout
    localnotes.set_meta(REL, "repo", str(repo))
    # a status change on The Changed task, journaled here today
    journal.emit("plan.apply", REL, actor="web", node="changed",
                 statuses=[{"node": "changed", "from": "next", "to": "active"}],
                 ops=[{"op": "status", "node": "changed", "value": "active"}],
                 written=[REL], rev="r1", files=[], plans=[REL])

    before = (lab.vault / REL).read_text(encoding="utf-8")
    body = lab.get()
    after = (lab.vault / REL).read_text(encoding="utf-8")

    tasks = {t["id"]: t for p in body["people"] for t in p["tasks"]}
    assert tasks["stale"]["quiet_days"] == 5
    assert "quiet_days" not in tasks["fresh"]
    assert "quiet_days" not in tasks["changed"]
    assert "quiet_days" not in tasks["pushed"]
    assert [p["name"] for p in body["people"]] == ["alice", "bo"]
    # shown only: nothing took the task back or rewrote the plan
    assert after == before and "taken:: bo" in after


def test_a_push_the_other_person_made_and_this_machine_has_not_fetched_clears_quiet_days(
        tmp_path, monkeypatch):
    lab = Lab(tmp_path, monkeypatch)
    origin = tmp_path / "code-origin.git"
    _git(tmp_path, "init", "-q", "--bare", "--initial-branch=main", str(origin), env=lab.env)
    repo = tmp_path / "code"
    _git(tmp_path, "clone", "-q", str(origin), str(repo), env=lab.env)
    (repo / "a.txt").write_text("x\n", encoding="utf-8")
    _git(repo, "add", "a.txt", env=lab.env)
    _commit(repo, lab.env, "Start the code", who="alice")
    _git(repo, "push", "-q", "-u", "origin", "main", env=lab.env)

    text = f"""---
type: plan
---
# Quiet

## Stale
id:: stale
type:: fix
status:: next
taken:: bo
taken_at:: {_days_ago(5)}
"""
    lab.open(text)
    localnotes.set_meta(REL, "repo", str(repo))

    # the holder pushes the task's branch from another clone; this checkout has not fetched it
    other = tmp_path / "other-code"
    _git(tmp_path, "clone", "-q", str(origin), str(other), env=lab.env)
    _git(other, "checkout", "-q", "-b", "fix/stale", env=lab.env)
    (other / "a.txt").write_text("y\n", encoding="utf-8")
    _git(other, "add", "a.txt", env=lab.env)
    _commit(other, lab.env, "Work on stale", who="bo")
    _git(other, "push", "-q", "origin", "fix/stale", env=lab.env)

    first = lab.get()
    task = {t["id"]: t for p in first["people"] for t in p["tasks"]}["stale"]
    assert "quiet_days" not in task
    assert {t["id"]: t for p in lab.get()["people"] for t in p["tasks"]}["stale"].get("quiet_days") is None


def test_a_status_change_the_other_person_pushed_clears_quiet_days(tmp_path, monkeypatch):
    lab = Lab(tmp_path, monkeypatch)
    text = f"""---
type: plan
---
# Quiet

## Stale
id:: stale
status:: next
taken:: bo
taken_at:: {_days_ago(5)}
"""
    lab.open(text)
    assert {t["id"]: t for p in lab.get()["people"] for t in p["tasks"]}["stale"]["quiet_days"] == 5

    lab.remote_push(text.replace("status:: next", "status:: active"))
    assert shared.pull(REL) is True
    task = {t["id"]: t for p in lab.get()["people"] for t in p["tasks"]}["stale"]
    assert task["stage"] == "active" and "quiet_days" not in task


# ---------------------------------------------------------------- taking routes

def _taking_text(recent: str) -> str:
    return f"""---
type: plan
test: pytest -q
---
# Shared

## Free one
id:: free-one
status:: next
accept:: run: pytest -q tests/test_one.py

## Free two
id:: free-two
status:: next
accept:: run: pytest -q tests/test_two.py

## Bo's task
id:: theirs
status:: next
taken:: bo
taken_at:: {recent}
accept:: run: true

## My task
id:: mine
status:: next
taken:: alice
taken_at:: {recent}
accept:: run: true
"""


def test_take_hand_back_suggest_and_commands_seen_go_through_taking(tmp_path, monkeypatch):
    lab = Lab(tmp_path, monkeypatch)
    lab.open(_taking_text(_days_ago(0.01)))

    # take a free task: now mine, with the commands it runs
    r = lab.post("/api/take", id="free-two")
    assert r.status_code == 200, r.text
    got = r.json()
    assert got["node"] == "free-two" and got["title"] == "Free two"
    assert got["taken"] == "alice" and got["taken_at"]
    assert "pytest -q tests/test_two.py" in got["commands"] and "pytest -q" in got["commands"]
    body = lab.get()
    alice = next(p for p in body["people"] if p["name"] == "alice")
    assert [t["id"] for t in alice["tasks"]] == ["free-two", "mine"]
    assert next(t for t in alice["tasks"] if t["id"] == "free-two")["since"] == got["taken_at"]
    assert [t["id"] for t in body["free"]] == ["free-one"]

    # a task bo holds is refused with 409 and the sentence
    r = lab.post("/api/take", id="theirs")
    assert r.status_code == 409
    assert r.json()["detail"].startswith("bo has had this since ")
    assert "taken:: bo" in (lab.vault / REL).read_text(encoding="utf-8")

    # hand back: only what I hold
    r = lab.post("/api/hand-back", id="theirs")
    assert r.status_code == 409 and r.json()["detail"].startswith("bo has had this since ")
    r = lab.post("/api/hand-back", id="mine")
    assert r.status_code == 200, r.text
    assert r.json()["taken"] == ""
    body = lab.get()
    alice = next(p for p in body["people"] if p["name"] == "alice")
    assert [t["id"] for t in alice["tasks"]] == ["free-two"]
    assert "mine" in [t["id"] for t in body["free"]]

    # suggest a person for a free task; refused for a held one with 409, for a bad name with 400
    r = lab.post("/api/suggest", id="free-one", person="bo")
    assert r.status_code == 200 and r.json()["suggested"] == "bo"
    assert next(t for t in lab.get()["free"] if t["id"] == "free-one")["suggested"] == "bo"
    r = lab.post("/api/suggest", id="theirs", person="alice")
    assert r.status_code == 409 and r.json()["detail"].startswith("bo has had this since ")
    r = lab.post("/api/suggest", id="free-one", person="not a name")
    assert r.status_code == 400

    # commands-seen answers my task and refuses bo's
    r = lab.post("/api/commands-seen", id="free-two")
    assert r.status_code == 200, r.text
    assert r.json()["node"] == "free-two" and r.json()["commands"] and r.json()["changed"] == []
    r = lab.post("/api/commands-seen", id="theirs")
    assert r.status_code == 409 and r.json()["detail"].startswith("bo has had this since ")


def test_suggest_without_person_still_asks_for_a_split(tmp_path, monkeypatch):
    lab = Lab(tmp_path, monkeypatch)
    lab.open("---\ntype: plan\n---\n# Shared\n\n## One\nid:: one\nstatus:: next\n")
    calls = []

    def fake(path, nid, hint):
        calls.append((path, nid, hint))
        return {"node": nid, "draft": "x"}

    import plangraph.suggest as suggest_mod
    monkeypatch.setattr(suggest_mod, "suggest_split", fake)
    r = lab.client.post("/api/suggest", json={"path": REL, "id": "one", "hint": "smaller"})
    assert r.status_code == 200 and r.json() == {"node": "one", "draft": "x"}
    assert calls == [(REL, "one", "smaller")]


def test_offline_on_a_taking_call_is_a_409_with_the_sentence(tmp_path, monkeypatch):
    lab = Lab(tmp_path, monkeypatch)
    lab.open("---\ntype: plan\n---\n# Shared\n\n## Free one\nid:: free-one\nstatus:: next\n")

    def offline(rel):
        raise shared.Offline("GitHub can't be reached, so the plan couldn't be synced.")

    monkeypatch.setattr(shared, "pull", offline)
    r = lab.post("/api/take", id="free-one")
    assert r.status_code == 409
    assert r.json()["detail"] == service.OFFLINE_MESSAGE
    assert "taken::" not in (lab.vault / REL).read_text(encoding="utf-8")

    def raise_offline(rel, nid):
        raise shared.Offline("GitHub can't be reached.")

    monkeypatch.setattr(taking, "hand_back", raise_offline)
    r = lab.post("/api/hand-back", id="free-one")
    assert r.status_code == 409 and r.json()["detail"] == "GitHub can't be reached."


# ---------------------------------------------------------------- outside work

def test_outside_work_failing_or_slow_still_answers_the_rest_of_the_board(tmp_path, monkeypatch):
    lab = Lab(tmp_path, monkeypatch)
    lab.open("---\ntype: plan\n---\n# Shared\n\n## One\nid:: one\nstatus:: next\n")

    def boom(rel):
        raise RuntimeError("Could not list pull requests: gh failed")

    monkeypatch.setattr(outside, "scan", boom)
    body = lab.get()
    assert body["outside"] is None
    assert body["me"] == "alice" and [t["id"] for t in body["free"]] == ["one"]

    # a scan that hangs: the board answers within SCAN_TIMEOUT with outside null, then shows the list later
    started = threading.Event()
    release = threading.Event()
    result = [{"kind": "pr", "who": "bo", "title": "A pull request", "url": "https://example.test/pr/1",
               "files": ["a.py"], "touches": []}]

    def slow(rel):
        started.set()
        release.wait(10)
        return [dict(result[0])]

    monkeypatch.setattr(outside, "scan", slow)
    monkeypatch.setattr(together, "SCAN_TIMEOUT", 0.5)
    t0 = time.monotonic()
    body = lab.get()
    elapsed = time.monotonic() - t0
    assert elapsed < 1.5
    assert body["outside"] is None
    assert [t["id"] for t in body["free"]] == ["one"]
    assert started.wait(1.0)

    # a second look while the scan is still hung answers at once instead of waiting the timeout again
    t1 = time.monotonic()
    body = lab.get()
    elapsed2 = time.monotonic() - t1
    assert elapsed2 < 0.2
    assert body["outside"] is None
    assert [t["id"] for t in body["free"]] == ["one"]
    assert together._SCANS[REL][0].is_alive()
    release.set()
    thread = together._SCANS[REL][0]
    thread.join(2.0)
    assert not thread.is_alive()

    monkeypatch.setattr(together, "SCAN_TIMEOUT", 2.0)
    assert lab.get()["outside"] == result
