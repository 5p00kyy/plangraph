"""commit_owned on a `repo_host:` plan commits the node's own files in the checkout on that host, and leaves other
tasks' files in the shared checkout alone."""
import subprocess

from plangraph import overlays as ov
from plangraph import service as svc


def _git(d, *a):
    return subprocess.run(["git", "-C", str(d), *a], capture_output=True, text=True, check=True).stdout.strip()


def test_remote_commit_takes_only_owned_files(tmp_path, monkeypatch):
    for k, v in {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}.items():
        monkeypatch.setenv(k, v)
    repo = tmp_path / "repo"; repo.mkdir()
    _git(repo, "init", "-q", "-b", "main"); (repo / "x").write_text("x\n"); _git(repo, "add", "x"); _git(repo, "commit", "-qm", "base")
    (repo / "mine").mkdir(); (repo / "mine" / "a.sh").write_text("echo a\n")
    (repo / "theirs.py").write_text("other task\n")
    vault = tmp_path / "vault"; (vault / "Projects").mkdir(parents=True)
    (vault / "Projects" / "P.md").write_text(
        "---\ntype: plan\nrepo: %s\nrepo_host: fakehost\ncommit_on_accept: true\n---\n# P\n\n## t\nid:: t\ncode:: mine/a.sh\naccept:: run: true\n\n"
        "## o\nid:: o\ncode:: theirs.py\ncard:: t_other\naccept:: run: true\n" % repo)
    monkeypatch.setattr(svc, "VAULT", vault)
    calls = []

    def fake_remote(host, args, timeout=300):
        calls.append(host)
        assert args[:2] == ["sh", "-c"]
        return subprocess.run(f"sh -c {args[2]}", shell=True, capture_output=True, text=True)
    monkeypatch.setattr(ov, "_remote", fake_remote)

    sha = svc.commit_owned("Projects/P.md", "t")
    assert calls == ["fakehost"] and isinstance(sha, str) and sha
    assert _git(repo, "log", "-1", "--format=%s") == "t"
    assert _git(repo, "show", "--name-only", "--format=", "HEAD") == "mine/a.sh"
    assert "?? theirs.py" in _git(repo, "status", "--porcelain")
    assert svc.commit_owned("Projects/P.md", "t") is None   # nothing new: no empty commit
