"""Missing-anchor reporting: files a task will create must not read as missing.

view() flags code:: anchors that are absent from the repo as live.missing_anchors (the
"not in repo yet" tag in the sheet, and the done-node check in the MCP plan_check). Absence
is expected — not a problem — exactly two ways: the node has not started yet (status
idea/next, while its worker is still creating the files), or the entry carries the new::
marker (the task creates that file). Everything else — a node that is active, review, done
or dropped, pointing at an absent, unmarked file — is a real missing anchor and must still
be reported; an over-broad "never report missing" would hide exactly that.

The new:: marker exempts only the marked entries, not the node's other code:: paths.
"""
import subprocess

import pytest

PLAN_REL = "Projects/Demo/Plan.md"
D = "plangraph"

PLAN_TEXT = """---
type: plan
repo: <REPO>
---
# Anchor missingness

## Not started, unmarked
id:: unstarted-unmarked
status:: next
code:: {d}/missing_a.py, {d}/exists.py
accept:: it reads cleanly

## Not started, marked
id:: unstarted-marked
status:: idea
code:: {d}/missing_b.py
new:: {d}/missing_b.py
accept:: it reads cleanly

## Active, unmarked
id:: active-unmarked
status:: active
code:: {d}/missing_c.py
accept:: it reads cleanly

## Review, unmarked
id:: review-unmarked
status:: review
code:: {d}/missing_d.py
accept:: it reads cleanly

## Done, unmarked
id:: done-unmarked
status:: done
code:: {d}/missing_e.py
accept:: it reads cleanly

## Active, mixed entries
id:: active-mixed
status:: active
code:: {d}/exists.py, {d}/missing_f.py, {d}/missing_g.py
new:: {d}/missing_f.py
accept:: it reads cleanly

## Active, two marked
id:: active-two-marked
status:: active
code:: {d}/missing_i.py, {d}/missing_j.py, {d}/missing_k.py
new:: {d}/missing_i.py, {d}/missing_j.py
accept:: it reads cleanly

## Done, marked
id:: done-marked
status:: done
code:: {d}/missing_h.py
new:: {d}/missing_h.py
accept:: it reads cleanly

## All present
id:: all-present
status:: active
code:: {d}/exists.py, {d}/shared.py
accept:: it reads cleanly
"""


def git(cwd, *args):
    r = subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True)
    assert r.returncode == 0, f"git {' '.join(args)} failed: {r.stderr.strip()}"


@pytest.fixture()
def svc(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    (repo / D).mkdir(parents=True)
    (repo / D / "exists.py").write_text("x = 1\n")
    (repo / D / "shared.py").write_text("y = 2\n")
    git(repo, "init", "-q", "-b", "main")
    git(repo, "config", "user.email", "tester@example.com")
    git(repo, "config", "user.name", "Tester")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "seed")

    vault = tmp_path / "vault"
    plan_dir = vault / "Projects" / "Demo"
    plan_dir.mkdir(parents=True)
    (plan_dir / "Plan.md").write_text(PLAN_TEXT.format(d=D).replace("<REPO>", str(repo)))

    from plangraph import service
    monkeypatch.setattr(service, "VAULT", vault)
    return service


def _by_id(svc):
    return svc.view(PLAN_REL, overlays=True)["nodes"]


def _node(nodes, nid):
    for n in nodes:
        if n.get("id") == nid:
            return n
    raise AssertionError(f"no node {nid!r}; ids={sorted(x.get('id') for x in nodes)}")


def _missing(n):
    return (n.get("live") or {}).get("missing_anchors", [])


def test_not_started_node_is_exempt(svc):
    """The case: a next/idea node whose files the worker is creating must not read as
    missing — with or without the new:: marker."""
    nodes = _by_id(svc)
    assert _missing(_node(nodes, "unstarted-unmarked")) == []
    assert _missing(_node(nodes, "unstarted-marked")) == []


def test_started_nodes_still_report_missing_anchors(svc):
    """Adversarial: a node that is already active, review or done, with an absent, unmarked
    code:: file, must still be reported — the exemption must not swallow in-flight misses."""
    nodes = _by_id(svc)
    assert _missing(_node(nodes, "active-unmarked")) == [f"{D}/missing_c.py"]
    assert _missing(_node(nodes, "review-unmarked")) == [f"{D}/missing_d.py"]
    assert _missing(_node(nodes, "done-unmarked")) == [f"{D}/missing_e.py"]


def test_marker_exempts_only_marked_entries(svc):
    """new:: exempts the marked entry, not the node's other code:: paths: an absent, unmarked
    sibling on the same started node is still reported."""
    nodes = _by_id(svc)
    # exists.py is present, missing_f.py is marked new::, missing_g.py is absent and unmarked
    assert _missing(_node(nodes, "active-mixed")) == [f"{D}/missing_g.py"]
    # a comma list on one new:: line marks both entries; the third, unmarked one is reported
    assert _missing(_node(nodes, "active-two-marked")) == [f"{D}/missing_k.py"]
    # a started node whose only absent entry is marked is quiet
    assert _missing(_node(nodes, "done-marked")) == []


def test_present_anchors_never_reported(svc):
    nodes = _by_id(svc)
    n = _node(nodes, "all-present")
    assert _missing(n) == []
    assert "missing_anchors" not in (n.get("live") or {})
