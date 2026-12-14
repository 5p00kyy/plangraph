"""The factory never commits a leftover build that is older than the base branch's.

A card's copy carries built output (the plan's `generated:` paths, a web bundle for example): the landing check
runs the plan's `rebuild:` there, so a card that changed no web source still holds a build of the older source.
When the base branch rebuilt the same path after the card was cut, committing the copy's version put the older
build on top and the landing undid the newer one - seen in a pull request that reverted a bundle the base had
rebuilt half an hour earlier.

What this file proves, with a real temporary git repository, a real base branch and a real card worktree:

- the base rebuilt the generated path after the branch point and the copy holds a different uncommitted
  version: nothing is committed for that path, the base's newer build survives the landing, and one
  `factory.stale_leftover_restored` line names the path;
- the same when the copy's rebuild replaced the bundle with a new untracked file name;
- the base did not touch the path: the copy's version is committed and lands, as before, and nothing is
  journalled;
- the path is in the task's `code::`: the copy's version is committed and lands, as before;
- a dirty path that is not a `generated:` path is left alone (the landing commit never stages it);
- the task changed a build input of the generated path (the web sources under `web/`, whether the change sits
  uncommitted in the copy or is already committed on the branch): its own build is its work, so it is committed
  as before and the landing rebuilds the merged tree - nothing is restored, and the shipped bundle matches the
  source that landed;
- the mapping is narrow: a task that changed only a Python file still has its leftover restored even though the
  generated path is the built web app.

The landing runs through `factory._land` (the old, non-lane flow) and, for the first two cases and the
build-input case, through `factory._lane_land`: the step that commits a card's leftovers, `_commit_owned_retry`,
is shared by both.
"""
import subprocess

import pytest

from plangraph import factory, journal, service


def git(repo, *a):
    return subprocess.run(["git", "-C", str(repo), "-c", "user.email=t@t", "-c", "user.name=t", *a],
                          capture_output=True, text=True, check=True).stdout.strip()


PLAN = """---
type: plan
repo: {repo}
workspace: worktrees:main
commit_on_accept: true
autonomy: auto
generated: {gen}
{rebuild}---
# Game

## Ship
id:: ship
code:: {code}
accept:: run: true
worktree:: {wt}
"""

# The web shape: the built app is the plan's generated path and the plan's `rebuild:` builds it from the sources
# under web/. The plan never lists it in `code::`.
WEB_REBUILD = "cat web/src/ui.txt web/src/other.txt > plangraph/web_dist/bundle.js"
WEB_FILES = {"web/src/ui.txt": "ui 1\n", "web/src/other.txt": "other 1\n", "src/tool.py": "T = 1\n"}


class StaleEnv:
    """A repo with a tracked generated path (`generated:`), a base branch, and a card worktree cut from it
    holding the builder's uncommitted work - the shape the landing commit runs against. `files` replaces the
    repo's starting contents; without it the repo starts with `src/ship.py`, `README.md` and the generated
    bundle, whose starting bytes are `bundle`."""

    def __init__(self, tmp_path, monkeypatch, code="src/ship.py", bundle="built 1\n", gen="dist",
                 rebuild="", files=None):
        for k, v in {"GIT_AUTHOR_NAME": "t", "GIT_COMMITTER_NAME": "t",
                     "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_EMAIL": "t@t"}.items():
            monkeypatch.setenv(k, v)
        monkeypatch.setenv("PLANGRAPH_JOURNAL_DIR", str(tmp_path / "journal"))
        self.gen = gen
        self.repo = tmp_path / "game"
        content = files if files is not None else {"src/ship.py": "X = 1\n", "README.md": "game\n",
                                                  f"{gen}/bundle.js": bundle}
        for rel, text in content.items():
            p = self.repo / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(text)
        git(self.repo, "init", "-q", "-b", "main")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-qm", "init")
        self.wt = tmp_path / "wt-ship"
        git(self.repo, "worktree", "add", "-q", "-b", "plangraph/t1/ship", self.wt, "main")
        self.vault = tmp_path / "vault"
        (self.vault / "P").mkdir(parents=True)
        self.plan = "P/Plan.md"
        (self.vault / self.plan).write_text(
            PLAN.format(repo=self.repo, wt=self.wt, code=code, gen=gen,
                        rebuild=f"rebuild: {rebuild}\n" if rebuild else ""))
        monkeypatch.setattr(service, "VAULT", self.vault)

    def base_commits(self, path, text, message="base moved on"):
        """A commit on the base branch after this card was cut: the base branch is now ahead of the card's."""
        p = self.repo / path
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-qm", message)

    def build(self):
        """The builder's uncommitted work: the owned file, plus the build its landing check left in the copy."""
        (self.wt / "src" / "ship.py").write_text("X = 2\n")
        (self.wt / self.gen / "bundle.js").write_text("built 2\n")

    def land(self, lane=False):
        d, rep = {"tier": "T0", "action": "land", "reasons": []}, {"summary": "s"}
        if not lane:
            return factory._land(self.plan, "ship", "t_1", d, rep, {"verdict": "approve"})
        n = service.load_plan(self.vault, self.plan).nodes["ship"]
        return factory._lane_land(self.plan, n, "t_1", d, rep, 1, str(self.wt))

    def status(self):
        return service.load_plan(self.vault, self.plan).nodes["ship"].status

    def restored(self):
        return journal.read_entries(self.plan, ["factory.stale_leftover_restored"])

    def committed_paths(self):
        """The files the landing committed on the card's branch: the merge's second parent is that commit."""
        return sorted(git(self.repo, "show", "--name-only", "--format=", "HEAD^2").split())


@pytest.mark.parametrize("lane", [False, True], ids=["old-flow", "lane"])
def test_a_leftover_build_the_base_has_redone_is_restored_not_committed(tmp_path, monkeypatch, lane):
    """The base rebuilt the generated path after the branch point and the copy holds a different version: the
    landing restores the path from the card's branch, so nothing is committed for it and the base's newer build
    survives, and one journal line names it."""
    e = StaleEnv(tmp_path, monkeypatch)
    e.base_commits("dist/bundle.js", "built 3\n", "rebuild")
    e.build()
    r = e.land(lane)
    assert r["did"] == "landed" and e.status() == "done", r
    assert (e.repo / "src" / "ship.py").read_text() == "X = 2\n"          # the task's own work landed
    assert (e.repo / "dist" / "bundle.js").read_text() == "built 3\n"     # the base's newer build was not undone
    assert e.committed_paths() == ["src/ship.py"]                         # nothing was committed for the path
    entries = e.restored()
    assert len(entries) == 1 and entries[0]["files"] == ["dist/bundle.js"], entries
    assert entries[0]["card"] == "t_1" and entries[0]["node"] == "ship" and entries[0]["base"] == "main"
    assert not e.wt.exists()                                              # landed: the copy is gone


@pytest.mark.parametrize("lane", [False, True], ids=["old-flow", "lane"])
def test_a_rebuilt_file_the_base_has_added_since_is_restored_too(tmp_path, monkeypatch, lane):
    """The base's rebuild added a generated path after the branch point and the copy holds its own untracked
    version of that path: the copy's version is removed (the base's comes with the merge) and not committed."""
    e = StaleEnv(tmp_path, monkeypatch)
    e.base_commits("dist/manifest.json", "{}\n", "rebuild")
    (e.wt / "src" / "ship.py").write_text("X = 2\n")
    (e.wt / "dist" / "manifest.json").write_text("stale build\n")      # untracked in the copy
    r = e.land(lane)
    assert r["did"] == "landed" and e.status() == "done", r
    assert (e.repo / "dist" / "manifest.json").read_text() == "{}\n"   # the base's file, not the copy's
    assert e.committed_paths() == ["src/ship.py"]
    entries = e.restored()
    assert len(entries) == 1 and entries[0]["files"] == ["dist/manifest.json"], entries


def test_a_leftover_the_base_has_not_touched_is_committed_as_before(tmp_path, monkeypatch):
    """The base moved on but not on the built path: the copy's version is committed and lands, as it did
    before, and nothing is journalled."""
    e = StaleEnv(tmp_path, monkeypatch)
    e.base_commits("README.md", "docs\n")
    e.build()
    r = e.land()
    assert r["did"] == "landed" and e.status() == "done", r
    assert (e.repo / "dist" / "bundle.js").read_text() == "built 2\n"     # today's behaviour: it lands
    assert e.committed_paths() == ["dist/bundle.js", "src/ship.py"]
    assert e.restored() == []


def test_a_leftover_in_a_path_the_task_owns_is_committed_as_before(tmp_path, monkeypatch):
    """The path is in the task's `code::`: its build is the task's own work, so it is committed and lands even
    though the base changed the same path, and nothing is journalled."""
    e = StaleEnv(tmp_path, monkeypatch, code="src/ship.py, dist/bundle.js",
                 bundle="// built\na=1\nb=2\n")
    e.base_commits("dist/bundle.js", "// built by base\na=1\nb=2\n", "rebuild")
    (e.wt / "src" / "ship.py").write_text("X = 2\n")
    (e.wt / "dist" / "bundle.js").write_text("// built\na=1\nb=9\n")
    r = e.land()
    assert r["did"] == "landed" and e.status() == "done", r
    assert (e.repo / "dist" / "bundle.js").read_text() == "// built by base\na=1\nb=9\n"   # both changes landed
    assert e.committed_paths() == ["dist/bundle.js", "src/ship.py"]
    assert e.restored() == []


def test_a_dirty_file_that_is_not_generated_is_left_alone(tmp_path, monkeypatch):
    """A dirty path that is not a `generated:` path is never staged by the landing commit, so it is not ours to
    put back: the guard leaves it dirty even when the base changed the same path, and journals nothing."""
    e = StaleEnv(tmp_path, monkeypatch)
    e.base_commits("README.md", "base\n")
    (e.wt / "README.md").write_text("someone else's work\n")
    assert factory._restore_stale_leftovers(e.plan, "ship", "t_1") == []
    assert e.restored() == []
    assert (e.wt / "README.md").read_text() == "someone else's work\n"
    assert "README.md" in git(e.wt, "diff", "--name-only")        # still dirty, uncommitted, untouched


@pytest.mark.parametrize("lane", [False, True], ids=["old-flow", "lane"])
def test_a_card_that_changed_build_inputs_keeps_its_own_build(tmp_path, monkeypatch, lane):
    """The card changed web source, so its own build of the generated path is its work: the base rebuilt the
    same path after the branch point, but nothing is restored. The copy's build is committed as before, and the
    landing rebuilds it on the merged tree, so the shipped bundle carries the source that landed. Nothing is
    journalled - restoring here would leave the merge with no conflict to rebuild from and ship a stale build."""
    e = StaleEnv(tmp_path, monkeypatch, code="web/src/ui.txt", gen="plangraph/web_dist", rebuild=WEB_REBUILD,
                 files=dict(WEB_FILES, **{"plangraph/web_dist/bundle.js": "ui 1\nother 1\n"}))
    e.base_commits("web/src/other.txt", "other 2\n", "rebuild on the base")
    e.base_commits("plangraph/web_dist/bundle.js", "ui 1\nother 2\n", "rebuild on the base")
    (e.wt / "web" / "src" / "ui.txt").write_text("ui 2\n")
    (e.wt / "plangraph" / "web_dist" / "bundle.js").write_text("ui 2\nother 1\n")   # the card's own build
    r = e.land(lane)
    assert r["did"] == "landed" and e.status() == "done", r
    assert (e.repo / "web" / "src" / "ui.txt").read_text() == "ui 2\n"              # the card's source landed
    assert (e.repo / "plangraph" / "web_dist" / "bundle.js").read_text() == "ui 2\nother 2\n"
    assert "plangraph/web_dist/bundle.js" in e.committed_paths()                    # its own build was committed
    assert e.restored() == []                                                      # nothing was put back


def test_a_build_input_the_card_committed_on_its_branch_counts_too(tmp_path, monkeypatch):
    """The card's web source change is committed on its branch rather than left in the copy. That counts as a
    build input too, so the copy's uncommitted rebuild is committed as before and nothing is restored: the
    builder commits its work sometimes, and reading only the copy would miss this."""
    e = StaleEnv(tmp_path, monkeypatch, code="web/src/ui.txt", gen="plangraph/web_dist", rebuild=WEB_REBUILD,
                 files=dict(WEB_FILES, **{"plangraph/web_dist/bundle.js": "ui 1\nother 1\n"}))
    e.base_commits("web/src/other.txt", "other 2\n", "rebuild on the base")
    e.base_commits("plangraph/web_dist/bundle.js", "ui 1\nother 2\n", "rebuild on the base")
    (e.wt / "web" / "src" / "ui.txt").write_text("ui 2\n")
    git(e.wt, "add", "web/src/ui.txt")
    git(e.wt, "commit", "-qm", "the card's web change")
    (e.wt / "plangraph" / "web_dist" / "bundle.js").write_text("ui 2\nother 1\n")   # left uncommitted
    r = e.land()
    assert r["did"] == "landed" and e.status() == "done", r
    assert (e.repo / "web" / "src" / "ui.txt").read_text() == "ui 2\n"
    assert (e.repo / "plangraph" / "web_dist" / "bundle.js").read_text() == "ui 2\nother 2\n"
    assert "plangraph/web_dist/bundle.js" in e.committed_paths()
    assert e.restored() == []


def test_a_card_that_changed_only_python_still_has_its_leftover_restored(tmp_path, monkeypatch):
    """The build-input mapping is narrow: this card changed no file under `web/`, only a Python one, so its
    copy's leftover build of the generated web app is still restored from its branch - the path the base redid
    is not committed, the base's newer build survives, and one journal line names it."""
    e = StaleEnv(tmp_path, monkeypatch, code="src/tool.py", gen="plangraph/web_dist", rebuild=WEB_REBUILD,
                 files=dict(WEB_FILES, **{"plangraph/web_dist/bundle.js": "ui 1\nother 1\n"}))
    e.base_commits("web/src/other.txt", "other 2\n", "rebuild on the base")
    e.base_commits("plangraph/web_dist/bundle.js", "ui 1\nother 2\n", "rebuild on the base")
    (e.wt / "src" / "tool.py").write_text("T = 2\n")
    (e.wt / "plangraph" / "web_dist" / "bundle.js").write_text("ui 1\nother 1\nbuilt 2\n")  # the copy's build
    r = e.land()
    assert r["did"] == "landed" and e.status() == "done", r
    assert (e.repo / "src" / "tool.py").read_text() == "T = 2\n"
    assert (e.repo / "plangraph" / "web_dist" / "bundle.js").read_text() == "ui 1\nother 2\n"
    assert e.committed_paths() == ["src/tool.py"]                                  # nothing for the path
    entries = e.restored()
    assert len(entries) == 1 and entries[0]["files"] == ["plangraph/web_dist/bundle.js"], entries
