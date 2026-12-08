"""On a `repo_host:` plan verify reads the host's checkout over ssh — not the stale local copy
named by `repo:`.

`overlays._remote` is faked the way tests/test_commit_owned_remote.py fakes ssh, except the
fake rewrites the plan's `repo:` path to a second local temp repo standing in for the
checkout on the host machine, so the two checkouts can diverge.
"""
import shlex
import subprocess
import uuid
from pathlib import Path

import pytest

from plangraph import journal, overlays, service, verify

TESTS_AB = "def test_one():\n    assert True\n\n\ndef test_two():\n    assert True\n"


def git(d, *a):
    r = subprocess.run(["git", "-C", str(d), "-c", "user.email=t@t", "-c", "user.name=t", *a],
                       capture_output=True, text=True)
    assert r.returncode == 0, (a, r.stderr)
    return r.stdout.strip()


def commit_all(d, msg):
    git(d, "add", "-A")
    git(d, "commit", "-qm", msg)
    return git(d, "rev-parse", "HEAD")


class Env:
    """Two checkouts of the same project: `local` is the stale copy the plan's `repo:` names
    (what verify used to read), `host` is the real checkout on the `repo_host:` machine.
    The `_remote` fake rewrites the plan's `repo:` path to the host checkout, the way ssh
    lands on the other machine."""

    def __init__(self, tmp_path, monkeypatch):
        monkeypatch.setenv("PLANGRAPH_JOURNAL_DIR", str(tmp_path / "journal"))
        self.host = tmp_path / "host"
        self.local = tmp_path / "local"
        self.base_sha = self._seed(self.host)      # the host checkout's base commit
        self.local_base = self._seed(self.local)   # the stale copy's own base (a different sha)
        self.vault = tmp_path / "vault"
        (self.vault / "P").mkdir(parents=True)
        self.plan = f"P/{uuid.uuid4().hex[:8]}.md"
        (self.vault / self.plan).write_text(
            f"---\ntype: plan\nrepo: {self.local}\nrepo_host: fakehost\n---\n# Calc\n\n"
            f"## Calc\nid:: calc\ncard:: t_calc\ncode:: src/calc.py\naccept:: run: true\n")
        monkeypatch.setattr(service, "VAULT", self.vault)
        monkeypatch.setattr(overlays, "kanban_lookup", lambda ids: {})
        self.calls: list[str] = []
        monkeypatch.setattr(overlays, "_remote", self.fake_remote)

    def _seed(self, d: Path) -> str:
        """A checkout of the project at `d`; returns its base sha."""
        (d / "src").mkdir(parents=True)
        (d / "tests").mkdir(parents=True)
        (d / "src" / "calc.py").write_text("def add(a, b):\n    return a + b\n")
        (d / "tests" / "test_a.py").write_text(TESTS_AB)
        (d / "README.md").write_text("hello\n")
        git(d, "init", "-q", "-b", "main")
        return commit_all(d, "base")

    def dispatch(self):
        """Journal the hand-over: the base the card was cut from — the host's base sha."""
        journal.card_dispatched(self.plan, "calc", "t_calc",
                                base_branch="main", base_sha=self.base_sha)

    def fake_remote(self, host, args, timeout=300):
        assert host == "fakehost"
        assert args[:2] == ["sh", "-c"]
        # model sshd: ssh joins the remote argv with spaces and the remote shell parses the
        # result again, so the production code must send the whole script as a single quoted
        # word — run the joined line through one shell, with no extra quoting of our own.
        # (An unquoted script runs only its first token as `sh -c`'s command: bare `git`.)
        line = " ".join(args)
        line = line.replace(shlex.quote(str(self.local)), shlex.quote(str(self.host)))
        self.calls.append(line)
        return subprocess.run(["sh", "-c", line], capture_output=True, text=True, timeout=timeout)

    def went_to_host_only(self) -> bool:
        """Every git command went over the faked ssh, against the host checkout, never the local copy."""
        return bool(self.calls) and all(
            str(self.host) in c and str(self.local) not in c for c in self.calls)

    def verify(self):
        return verify.run(self.plan, "calc", journal_result=False)


@pytest.fixture()
def env(tmp_path, monkeypatch):
    return Env(tmp_path, monkeypatch)


def test_files_staged_in_the_local_copy_do_not_stop_the_card(env):
    # the stale local copy carries another task's staged work; the host's checkout holds only
    # this card's own change
    (env.local / "other.py").write_text("OTHER = 1\n")
    git(env.local, "add", "other.py")
    (env.host / "src" / "calc.py").write_text("def add(a, b):\n    return b + a\n")
    r = env.verify()
    assert r["ok"] is True, r["summary"]
    assert r["scope"]["owned_changed"] == ["src/calc.py"]
    assert r["scope"]["outside"] == []
    assert "other.py" not in r["summary"]
    assert env.went_to_host_only()


def test_out_of_scope_change_on_the_host_is_flagged(env):
    # the local copy is clean; the real work on the host touched a file this card does not own
    (env.host / "tests" / "test_b.py").write_text("def test_b():\n    assert True\n")
    r = env.verify()
    assert r["ok"] is False
    assert r["scope"]["outside"] == ["tests/test_b.py"]
    assert env.went_to_host_only()


def test_base_and_committed_diff_are_read_on_the_host(env):
    # the card's work is committed on the host's checkout; the local copy never receives it,
    # and it cannot even resolve the journaled base sha (different repo, different history)
    env.dispatch()
    git(env.host, "checkout", "-q", "-b", "card")
    (env.host / "src" / "calc.py").write_text("def add(a, b):\n    return a + b + 0\n")
    git(env.host, "rm", "-q", "tests/test_a.py")
    commit_all(env.host, "card: change add, drop a test")
    r = env.verify()
    assert r["ok"] is False
    assert r["base"] == {"ref": env.base_sha, "how": "merge-base"}
    assert r["tamper"]["files"] == ["tests/test_a.py"]
    assert "deleted existing test file tests/test_a.py" in r["tamper"]["why"]
    assert r["scope"]["owned_changed"] == ["src/calc.py"]
    assert r["scope"]["outside"] == ["tests/test_a.py"]
    assert env.went_to_host_only()


def test_tamper_reads_the_host_working_tree(env):
    # the host's working tree lost a test (uncommitted); the local copy still has it
    (env.host / "tests" / "test_a.py").write_text("def test_one():\n    assert True\n")
    r = env.verify()
    assert r["ok"] is False
    assert r["tamper"]["files"] == ["tests/test_a.py"]
    assert "removed test: test_two" in r["tamper"]["why"][0]
    assert env.went_to_host_only()


def test_remote_entries_keep_the_local_shape(env):
    # the same entry shape a local read returns: {x, y, path, orig, rel, orig_rel}
    (env.host / "src" / "calc.py").write_text("def add(a, b):\n    return b + a\n")
    (env.host / "notes.txt").write_text("scratch\n")
    entries, prefix = verify._status(str(env.local), host="fakehost", checkout=str(env.host))
    assert prefix == ""
    assert sorted(e["rel"] for e in entries) == ["notes.txt", "src/calc.py"]
    for e in entries:
        assert set(e) == {"x", "y", "path", "orig", "rel", "orig_rel"}
    since, _ = verify._entries_since(str(env.local), "HEAD", host="fakehost",
                                     checkout=str(env.host))
    assert sorted(e["rel"] for e in since) == ["notes.txt", "src/calc.py"]
    assert verify._status(str(env.local))[0] == []      # the stale copy itself sees nothing


def test_local_plan_never_goes_remote(env):
    # no `repo_host:` in frontmatter: everything stays local and ssh is never touched
    (env.vault / env.plan).write_text(
        f"---\ntype: plan\nrepo: {env.local}\n---\n# Calc\n\n"
        f"## Calc\nid:: calc\ncard:: t_calc\ncode:: src/calc.py\naccept:: run: true\n")
    (env.local / "src" / "calc.py").write_text("def add(a, b):\n    return b + a\n")
    r = env.verify()
    assert r["scope"]["owned_changed"] == ["src/calc.py"] and r["ok"] is True
    assert env.calls == []


def test_failed_remote_read_fails_scope(env, monkeypatch):
    # an unreachable host (ssh exit 255) means the read cannot see the work: scope and
    # tamper must fail with the reason, not pass as "not a git repository" (a dead read
    # silently switching the check off is worse than the stale-local-copy bug this card fixes)
    def dead(host, args, timeout=300):
        return subprocess.CompletedProcess(
            args=["ssh", host], returncode=255, stdout="",
            stderr="ssh: connect to host fakehost port 22: Connection timed out")
    monkeypatch.setattr(overlays, "_remote", dead)
    r = env.verify()
    assert r["ok"] is False
    assert r["scope"]["ok"] is False
    assert "fakehost unreachable" in r["scope"]["note"]
    assert r["tamper"]["ok"] is False
    assert "fakehost unreachable" in r["tamper"]["why"][0]
