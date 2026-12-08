"""Git co-change as the third clash signal (Zimmermann TSE 2005): files that change
together in real history are likely related, so two open leaves in the same wave whose
files co-change get a *soft* clash — a ranking signal, never a dispatch blocker.

Adversarial cases the signal must survive: co-change comes from real shared commits —
a single non-merge commit that changed both files' content, weighted toward recent
history — NOT from a time window ("both changed within N days"). A merge commit, a
rebase replay or a repo-wide reformat touches every file and must not turn every leaf
pair into a co-change, or the plan floods with soft clashes."""
import os
import subprocess

import pytest

from plangraph.analysis import analyse, CO_CHANGE_MIN
from plangraph.model import load_plan
from plangraph import overlays as ov

HALF = 90.0  # overlays.co_change's default half-life, in days
NOW = 1794240000  # fixed "scan time" epoch, so recency weights are deterministic


def iso(days_ago: float) -> str:
    """Absolute git date `days_ago` days before NOW (git date env vars reject @-N)."""
    from datetime import datetime, timezone
    return datetime.fromtimestamp(NOW - days_ago * 86400.0, tz=timezone.utc).strftime(
        "%Y-%m-%dT%H:%M:%S+00:00")


def w(days: float) -> float:
    """Recency weight: a commit `days` old contributes this much to a co-change score."""
    return 0.5 ** (days / HALF)


def sh(repo, *args, date=None):
    env = dict(os.environ)
    if date:
        env["GIT_AUTHOR_DATE"] = date
        env["GIT_COMMITTER_DATE"] = date
    subprocess.run(["git", "-C", str(repo), *args], check=True, env=env, capture_output=True)


def _write(repo, files: dict):
    for f, content in files.items():
        p = repo / f
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content)


def make_repo(tmp_path, commits: list) -> object:
    """Fresh git repo; each entry in `commits` is one non-merge commit on main:
    (days_ago_before_now, {path: content}, message)."""
    repo = tmp_path / "repo"
    repo.mkdir()
    sh(repo, "init", "-q", "-b", "main", ".")
    sh(repo, "config", "user.email", "t@t.local")
    sh(repo, "config", "user.name", "t")
    for days, files, msg in commits:
        _write(repo, files)
        sh(repo, "add", "-A")
        sh(repo, "commit", "-qm", msg, date=iso(days))
    return repo


def branch_commit(repo, branch: str, days_ago: float, files: dict, msg: str):
    """Commit on a side branch off main, then back on main."""
    sh(repo, "checkout", "-q", "-b", branch, "main")
    _write(repo, files)
    sh(repo, "add", "-A")
    sh(repo, "commit", "-qm", msg, date=iso(days_ago))
    sh(repo, "checkout", "-q", "main")


def merge(repo, branch: str):
    sh(repo, "merge", "-q", "--no-ff", "--no-edit", branch, date=iso(1))


def co(repo, *anchors) -> dict:
    return ov.co_change(str(repo), list(anchors), now=NOW)


def plan_with(tmp_path, extra: str = ""):
    (tmp_path / "P").mkdir(exist_ok=True)
    (tmp_path / "P" / "a.md").write_text(
        "---\ntype: plan\n---\n# P\n\n"
        "## A\nid:: a\ncode:: src/a.py\n\n"
        "## B\nid:: b\ncode:: src/b.py\n\n"
        "## C\nid:: c\ncode:: src/c.py\n\n"
        "## D\nid:: d\ncode:: src/d.py\n" + extra)
    return load_plan(tmp_path, "P/a.md")


def co_conflicts(an):
    return [c for c in an.conflicts if c.get("signal") == "co-change"]


# ---------------- overlays.co_change: what counts as a shared commit ----------

def test_shared_nonmerge_commits_are_counted(tmp_path):
    repo = make_repo(tmp_path, [
    (30, {"src/a.py": "1", "src/b.py": "1"}, "c1"),
    (10, {"src/a.py": "2", "src/b.py": "2"}, "c2"),
    (5, {"src/a.py": "3"}, "c3"),
    ])
    t = co(repo, "src/a.py", "src/b.py", "src/c.py")
    assert t["scores"][("src/a.py", "src/b.py")] == pytest.approx(w(30) + w(10), rel=1e-3)
    # c never shared a commit with either one: no evidence either way
    assert ("src/a.py", "src/c.py") not in t["scores"]
    assert ("src/b.py", "src/c.py") not in t["scores"]
    assert t["commits"] == 3


def test_recency_weighting_favors_recent_history(tmp_path):
    repo = make_repo(tmp_path, [
    (300, {"x.py": "1", "y.py": "1"}, "old"),
    (10, {"x.py": "2", "y.py": "2"}, "recent"),
    ])
    s = co(repo, "x.py", "y.py")["scores"][("x.py", "y.py")]
    assert s == pytest.approx(w(300) + w(10), rel=1e-3)
    # the 300-day-old commit contributes less than a tenth of the recent one
    assert s - w(10) == pytest.approx(w(300), rel=1e-3)


def test_merge_commits_never_count(tmp_path):
    # p and q each changed on their own side branch: the ONLY commit in the log that
    # touched both is the second merge. If merges counted, p–q would be a co-change.
    repo = make_repo(tmp_path, [(40, {"src/a.py": "1", "src/b.py": "1"}, "c1")])
    branch_commit(repo, "br1", 30, {"src/p.py": "1"}, "b1")
    merge(repo, "br1")
    branch_commit(repo, "br2", 20, {"src/q.py": "1"}, "b2")
    merge(repo, "br2")
    t = co(repo, "src/a.py", "src/b.py", "src/p.py", "src/q.py")
    assert t["scores"][("src/a.py", "src/b.py")] == pytest.approx(w(40), rel=1e-3)
    assert ("src/p.py", "src/q.py") not in t["scores"]
    # a (branch c1) and p (branch br1) share no non-merge commit either
    assert ("src/a.py", "src/p.py") not in t["scores"]
    # merges are scanned (they are commits) but contribute nothing
    assert t["commits"] == 3


def test_repo_wide_reformat_does_not_flood_pairs(tmp_path):
    # 60 files in one commit (> the 50-file mass-change cap): a repo-wide reformat
    # must not make every pair of files a co-change
    files = {f"pkg/f{i:02d}.py": str(i) for i in range(60)}
    repo = make_repo(tmp_path, [(10, files, "reformat everything")])
    t = co(repo, "pkg/f00.py", "pkg/f59.py", "pkg")
    assert t["scores"] == {}
    # a later small commit that really did touch two of them still counts
    _write(repo, {"pkg/f00.py": "0b", "pkg/f59.py": "59b"})
    sh(repo, "add", "-A")
    sh(repo, "commit", "-qm", "real fix", date=iso(5))
    t = co(repo, "pkg/f00.py", "pkg/f59.py", "pkg")
    assert t["scores"][("pkg/f00.py", "pkg/f59.py")] == pytest.approx(w(5), rel=1e-3)
    assert t["scores"][("pkg", "pkg/f00.py")] == pytest.approx(w(5), rel=1e-3)


def test_directory_anchors_co_change_through_their_files(tmp_path):
    repo = make_repo(tmp_path, [
    (10, {"src/web/one.py": "1", "src/api/two.py": "1"}, "c1"),
    ])
    t = co(repo, "src/web", "src/api")
    assert t["scores"][("src/api", "src/web")] == pytest.approx(w(10), rel=1e-3)
    # the commit co-changed exactly one web file with api/two.py
    assert t["files"][("src/api", "src/web")] == [["src/api/two.py", "src/web/one.py"]]


def test_missing_or_bare_repo_is_a_missing_overlay(tmp_path):
    assert ov.co_change(str(tmp_path / "nope"), ["a.py"])["scores"] == {}
    empty = tmp_path / "empty"
    empty.mkdir()
    sh(empty, "init", "-q", "-b", "main", ".")
    sh(empty, "config", "user.email", "t@t.local")
    sh(empty, "config", "user.name", "t")
    assert ov.co_change(str(empty), ["a.py"])["scores"] == {}


def test_concrete_file_pairs_are_reported_for_the_clash(tmp_path):
    repo = make_repo(tmp_path, [
    (10, {"src/web/one.py": "1", "src/web/three.py": "1", "src/api/two.py": "1"}, "c1"),
    (2, {"src/web/two.py": "1", "src/api/two.py": "1b"}, "c2"),
    ])
    t = co(repo, "src/web", "src/api")
    top = t["files"][("src/api", "src/web")]
    # the freshest concrete pair (c2, weight 0.975) ranks above c1's (0.707)
    assert top[0] == ["src/api/two.py", "src/web/two.py"]
    assert len(top) <= 3


# ---------------- analyse(): the third signal is soft, same-wave, ranked --------

def test_co_change_is_a_soft_third_signal(tmp_path):
    p = plan_with(tmp_path)
    def cc(fa, fb):
        if "src/a.py" in fa and "src/b.py" in fb:
            return {"score": 2.5, "files": [["src/a.py", "src/b.py"]]}
        return {"score": 0.0, "files": []}
    an = analyse(p, co_change=cc)
    soft = [c for c in an.conflicts if c["kind"] == "soft"]
    assert soft == [{"a": "a", "b": "b", "kind": "soft", "signal": "co-change",
                     "score": 2.5, "files": [["src/a.py", "src/b.py"]]}]
    # soft never blocks: all four leaves still dispatch in the first wave
    assert set(an.waves[0]["nodes"]) == {"a", "b", "c", "d"}
    assert all(d["reason"] != "clash" for wv in an.waves for d in wv["deferred"])


def test_below_threshold_is_not_a_clash(tmp_path):
    p = plan_with(tmp_path)
    an = analyse(p, co_change=lambda fa, fb: {"score": CO_CHANGE_MIN / 2, "files": []})
    assert an.conflicts == []
    assert set(an.waves[0]["nodes"]) == {"a", "b", "c", "d"}


def test_only_same_wave_pairs_are_compared(tmp_path):
    # c needs b: (b, c) is ordered, and (a, c) lands in different waves — neither is
    # compared even though the overlay would score them; (a, b) shares wave 1 and is.
    (tmp_path / "P").mkdir(exist_ok=True)
    (tmp_path / "P" / "a.md").write_text(
        "---\ntype: plan\n---\n# P\n\n"
        "## A\nid:: a\ncode:: src/a.py\n\n"
        "## B\nid:: b\ncode:: src/b.py\n\n"
        "## C\nid:: c\nneeds:: b\ncode:: src/c.py\n\n"
        "## D\nid:: d\ncode:: src/d.py\n")
    p = load_plan(tmp_path, "P/a.md")
    hot = {("a", "b"), ("b", "c"), ("a", "c")}
    ids = {"src/a.py": "a", "src/b.py": "b", "src/c.py": "c", "src/d.py": "d"}
    def cc(fa, fb):
        for x in (ids[f] for f in fa):
            for y in (ids[f] for f in fb):
                if (x, y) in hot or (y, x) in hot:
                    return {"score": 3.0, "files": []}
        return {"score": 0.0, "files": []}
    an = analyse(p, co_change=cc)
    # entry orientation follows the wave's chosen order (b leads: its critical path
    # runs through c), so compare unordered leaf pairs
    pairs = {(min(c["a"], c["b"]), max(c["a"], c["b"])) for c in co_conflicts(an)}
    assert pairs == {("a", "b")}
    assert set(an.waves[0]["nodes"]) == {"a", "b", "d"}
    assert set(an.waves[1]["nodes"]) == {"c"}


def test_soft_never_blocks_even_with_a_parallel_cap(tmp_path):
    p = plan_with(tmp_path)
    an = analyse(p, co_change=lambda fa, fb: {"score": 9.0, "files": []}, max_parallel=1)
    assert {n for wv in an.waves for n in wv["nodes"]} == {"a", "b", "c", "d"}
    # every deferral is the parallel limit itself: co-change never deferred a leaf
    deferred = [d for wv in an.waves for d in wv["deferred"]]
    assert deferred and all(d["reason"] == "parallel limit" for d in deferred)
    # one leaf per wave, so no co-change clash is even reported
    assert co_conflicts(an) == []


def test_co_change_entries_ranked_by_score(tmp_path):
    p = plan_with(tmp_path)
    scores = {frozenset({"src/a.py", "src/b.py"}): 5.0,
              frozenset({"src/c.py", "src/d.py"}): 2.0}
    def cc(fa, fb):
        s = scores.get(frozenset(fa + fb), 0.0)
        return {"score": s, "files": []}
    an = analyse(p, co_change=cc)
    assert [(c["a"], c["b"]) for c in co_conflicts(an)] == [("a", "b"), ("c", "d")]
    assert [c["score"] for c in co_conflicts(an)] == [5.0, 2.0]


def test_failed_overlay_is_a_missing_signal(tmp_path):
    p = plan_with(tmp_path)
    def cc(fa, fb):
        raise RuntimeError("git blew up")
    an = analyse(p, co_change=cc)
    assert an.conflicts == []
    assert set(an.waves[0]["nodes"]) == {"a", "b", "c", "d"}


def test_bare_float_overlay_works(tmp_path):
    p = plan_with(tmp_path)
    an = analyse(p, co_change=lambda fa, fb: 3.0)
    co = co_conflicts(an)
    assert len(co) == 6  # all six pairs of the four wave-1 leaves
    assert all(c["score"] == 3.0 and c["files"] == [] for c in co)


# ---------------- end to end: real git history drives the wave simulation ------

def test_overlays_co_change_drives_analyse(tmp_path):
    repo = make_repo(tmp_path, [
    (30, {"src/a.py": "1", "src/b.py": "1"}, "c1"),
    (10, {"src/a.py": "2", "src/b.py": "2"}, "c2"),
    ])
    branch_commit(repo, "br1", 5, {"src/c.py": "1"}, "b1")
    merge(repo, "br1")
    branch_commit(repo, "br2", 2, {"src/d.py": "1"}, "b2")
    merge(repo, "br2")
    p = plan_with(tmp_path)
    universe = ["src/a.py", "src/b.py", "src/c.py", "src/d.py"]
    cc = ov.co_change_callable(str(repo), universe, now=NOW)
    an = analyse(p, co_change=cc)
    co = co_conflicts(an)
    # a–b share two non-merge commits; c–d share only the second merge -> no evidence
    assert {(c["a"], c["b"]) for c in co} == {("a", "b")}
    entry = co[0]
    assert entry["score"] == pytest.approx(round(w(30) + w(10), 2), abs=1e-2)
    assert entry["files"] == [["src/a.py", "src/b.py"]]
    assert set(an.waves[0]["nodes"]) == {"a", "b", "c", "d"}  # soft: never blocks


def test_co_change_callable_sums_across_anchor_pairs(tmp_path):
    repo = make_repo(tmp_path, [
    (10, {"src/a1.py": "1", "src/b1.py": "1", "src/a2.py": "1", "src/b2.py": "1"}, "c1"),
    ])
    cc = ov.co_change_callable(str(repo), ["src/a1.py", "src/a2.py", "src/b1.py", "src/b2.py"], now=NOW)
    r = cc(["src/a1.py", "src/a2.py"], ["src/b1.py", "src/b2.py"])
    assert r["score"] == pytest.approx(4 * w(10), rel=1e-3)  # two anchor pairs, one commit each
    assert len(r["files"]) <= 3
    assert ov.co_change_callable(str(repo), [])(["x.py"], ["y.py"]) == {"score": 0.0, "files": []}
