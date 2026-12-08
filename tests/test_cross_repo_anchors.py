"""Cross-repo lanes: a node's ``repo::`` points its ``code::`` (and ``branch::``) at another repo.

A plan's ``repo:`` makes ``code::`` paths resolve only inside that repo, so work that lives in
another repo (Demo App's demo-voice lanes) had no anchors to clash-check
against and read ``no-anchors``. ``repo::`` on a node or section fixes that: the leaves under it
keep plain-path anchors that resolve in the named repo, and the engine consumers read them
through ``model.effective_repo`` (node's own > nearest ancestor's > plan's frontmatter ``repo:``).

Covered: resolution and inheritance; ``no-anchors`` goes away for cross-repo leaves (and still
fires when there genuinely are no anchors); cross-repo leaves are clash-checked against each
other; the shared-entry check ignores anchors that live in another repo; doctor reports each
node-level ``repo::`` path; the risk score reads "code moved since the plan was edited" from the
other repo's git log.
"""
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from plangraph.analysis import analyse
from plangraph.checks import shared_entry_context
from plangraph.model import effective_repo, load_plan

FIX = Path(__file__).parent / "fixtures" / "vault"


def _git(repo: Path, *a: str, date: str | None = None) -> str:
    env = {**os.environ}
    if date:
        env["GIT_AUTHOR_DATE"] = date
        env["GIT_COMMITTER_DATE"] = date
    return subprocess.run(["git", "-C", str(repo), *a], capture_output=True, text=True, check=True, env=env).stdout.strip()


def _fresh_repo(tmp_path, name, files, commit_date="2020-01-01 00:00:00"):
    d = tmp_path / name
    d.mkdir()
    _git(d, "init", "-q", "-b", "main")
    for rel, text in files.items():
        p = d / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
    _git(d, "add", "-A")
    _git(d, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "init", date=commit_date)
    return d


CROSS = """---
type: plan
repo: {app}
---
# Cross plan
Goal.

## Build
### API
id:: api
code:: src/api.py
size:: M
accept:: endpoints return 200

## Calls in flight
repo:: {pvc}

### Voice live
id:: calls-v15
code:: server/live.py
size:: M
accept:: run: pytest -q

### Live UI
id:: live-ui
code:: server/live.py
size:: S
accept:: run: pytest -q

### Call screen
id:: call-screen
repo:: {web}
code:: web/callscreen.js
size:: S
accept:: run: pytest -q
"""

BARE_LEAF = """
## No anchors yet
id:: bare
size:: S
accept:: run: pytest -q
"""

SAME_NAME = """
### Same name other repo
id:: same-name
repo:: {web}
code:: src/api.py
size:: S
accept:: run: pytest -q
"""


NOREPO = """---
type: plan
---
# Cross plan
Goal.

## Build
### API
id:: api
code:: src/api.py

## Calls in flight
repo:: {pvc}

### Voice live
id:: calls-v15
code:: server/live.py
"""


def write_plan(vault, text, rel="Projects/Cross/Plan.md"):
    f = vault / rel
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(text)
    return rel


@pytest.fixture()
def vault(tmp_path):
    d = tmp_path / "vault"
    shutil.copytree(FIX, d)
    return d


# ---------------------------------------------------------------- resolution


def test_effective_repo_resolves_node_ancestor_and_plan(vault, tmp_path):
    rel = write_plan(vault, CROSS.format(app=tmp_path / "app", pvc=tmp_path / "pvc", web=tmp_path / "web"))
    p = load_plan(vault, rel)
    assert effective_repo(p, "api") == str(tmp_path / "app")            # plan's frontmatter repo
    assert effective_repo(p, "calls-v15") == str(tmp_path / "pvc")      # inherited from the section
    assert effective_repo(p, "call-screen") == str(tmp_path / "web")    # the node's own beats the section's
    assert effective_repo(p, "root") == str(tmp_path / "app")
    assert effective_repo(p, "nope") == ""
    # a plan with no repo: at all has no effective repo
    q = load_plan(vault, write_plan(vault, NOREPO.format(pvc=tmp_path / "pvc"), "Projects/Cross/NoRepo.md"))
    assert effective_repo(q, "api") == ""
    assert effective_repo(q, "calls-v15") == str(tmp_path / "pvc")


# ---------------------------------------------------------------- no-anchors


def test_no_anchors_goes_away_for_cross_repo_leaves(vault, tmp_path):
    text = CROSS.format(app=tmp_path / "app", pvc=tmp_path / "pvc", web=tmp_path / "web")
    # the cross-repo leaves carry anchors, so the repo's no-anchors check must not fire for them
    rel = write_plan(vault, text + BARE_LEAF)
    codes = {(c["code"], c["node"]) for c in analyse(load_plan(vault, rel)).checks}
    assert ("no-anchors", "bare") in codes, "a leaf with no anchors still reads no-anchors"
    assert ("no-anchors", "calls-v15") not in codes, "a cross-repo leaf's code:: is its anchors"
    assert ("no-anchors", "call-screen") not in codes
    # without a plan repo the check never fires at all (unchanged behaviour)
    rel2 = write_plan(vault, text.replace("\nrepo: " + str(tmp_path / "app"), ""), "Projects/Cross/NoRepo.md")
    codes2 = {c["code"] for c in analyse(load_plan(vault, rel2)).checks}
    assert "no-anchors" not in codes2


# ---------------------------------------------------------------- clash checking


def test_cross_repo_leaves_are_clash_checked(vault, tmp_path):
    rel = write_plan(vault, CROSS.format(app=tmp_path / "app", pvc=tmp_path / "pvc", web=tmp_path / "web")
                     + SAME_NAME.format(web=tmp_path / "web"))
    a = analyse(load_plan(vault, rel))
    conf = {frozenset((c["a"], c["b"])): c for c in a.conflicts}
    # two leaves of the OTHER repo that touch the same path clash against each other
    c = conf.get(frozenset({"calls-v15", "live-ui"}))
    assert c and c["kind"] == "hard" and c["files"] == ["server/live.py"]
    # a hard clash keeps them out of one wave
    assert not any({"calls-v15", "live-ui"} <= set(w["nodes"]) for w in a.waves)
    # Known limitation (until anchors are repo-qualified in analysis, a follow-up node): a
    # cross-repo leaf and a plan-repo leaf that name the same RELATIVE path clash on the raw
    # path. Over-serializing, never under, so it is safe; it costs a wave when the names happen
    # to match across repos.
    assert conf.get(frozenset({"same-name", "api"}), {"kind": "hard"})["kind"] == "hard"


# ---------------------------------------------------------------- shared entry


def test_shared_entry_ignores_other_repo_anchors(vault, tmp_path):
    def text(owner_done: bool, other_done: bool) -> str:
        owner_status = "status:: done\n" if owner_done else ""   # no backslash inside an f-string expression (Python 3.11)
        other_status = "status:: done\n" if other_done else ""
        return f"""---
type: plan
repo: {tmp_path / 'app'}
preview: index.html
preview_root: web
---
# Cross plan
Goal.

## Own the entry
id:: owner
{owner_status}code:: web/index.html
accept:: it shows up

## Other repo
repo:: {tmp_path / 'pvc'}
### Screen there
id:: other
{other_status}code:: web/index.html
accept:: it shows up
"""
    # an open task in the PLAN repo owns the preview page
    entry, owned = shared_entry_context(load_plan(vault, write_plan(vault, text(False, True))))
    assert entry == "web/index.html" and owned == ["web/index.html"]
    # ... but an open task in ANOTHER repo cannot own it: same relative path, different repo
    entry, owned = shared_entry_context(load_plan(vault, write_plan(vault, text(True, False), "Projects/Cross/B.md")))
    assert entry == "web/index.html" and owned == []
    # with both open, the plan-repo owner covers it
    entry, owned = shared_entry_context(load_plan(vault, write_plan(vault, text(False, False), "Projects/Cross/C.md")))
    assert entry == "web/index.html" and owned == ["web/index.html"]


# ---------------------------------------------------------------- doctor


def test_doctor_checks_node_repos(vault, tmp_path, monkeypatch):
    from plangraph import registry
    pvc = tmp_path / "pvc"
    pvc.mkdir()                      # exists
    web = tmp_path / "webcall"       # missing
    text = f"""---
type: plan
repo: {tmp_path / 'app'}
---
# Cross plan
Goal.

## Voice
repo:: {pvc}
### A
id:: a
code:: server/a.py

## Voice again
repo:: {pvc}
### B
id:: b
code:: server/b.py

## Web call
repo:: {web}
### C
id:: c
code:: index.html
"""
    rel = write_plan(vault, text)
    monkeypatch.setattr(registry, "HERMES", tmp_path / "hermes")
    monkeypatch.setattr(registry, "repo_skills", lambda: set())
    monkeypatch.setattr(registry, "_pid_alive", lambda pid: False)
    items = {i["say"]: i for i in registry.doctor(rel, vault) if i["id"] == "repo"}
    assert f"The task repo {pvc} is there." in items                                   # deduped: one item for two sections
    assert f"The task repo {web} does not exist." in items
    assert items[f"The task repo {web} does not exist."]["state"] == "fix"
    assert "repo::" in items[f"The task repo {web} does not exist."]["fix"]


# ---------------------------------------------------------------- risk


def test_risk_reads_recent_changes_from_the_other_repo(tmp_path, monkeypatch):
    app = _fresh_repo(tmp_path, "app", {"src/app.py": "x = 1\n"})
    pvc = _fresh_repo(tmp_path, "pvc", {"server/live.py": "x = 1\n"})
    vault = tmp_path / "vault"
    rel = write_plan(vault, f"""---
type: plan
repo: {app}
---
# Cross plan
Goal.

## Voice live
id:: calls-v15
repo:: {pvc}
code:: server/live.py
size:: S
accept:: run: pytest -q
""")
    from plangraph import overlays, risk, service
    monkeypatch.setattr(service, "VAULT", vault)
    monkeypatch.setattr(overlays, "GRAPHIFY_CACHE", tmp_path / "gcache")
    # nothing has moved since the plan was written (both repos' only commit is ancient)
    r = risk.score(rel, "calls-v15")
    assert "owned code changed" not in r["notes"]["upstream"]
    # a commit lands in the OTHER repo after the plan was edited
    (pvc / "server" / "live.py").write_text("x = 2\n")
    _git(pvc, "add", "-A")
    _git(pvc, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "moved")
    r = risk.score(rel, "calls-v15")
    assert "owned code changed since the plan was edited" in r["notes"]["upstream"]
