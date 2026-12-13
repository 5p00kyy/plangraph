"""Two gaps in the plan checker this card closes.

1. A `look:` accept line is machine-checkable: `plangraph.look` scores the screenshots, so
   `analysis._MACHINE_KINDS` (the dispatch preflight floor) and `verify.MACHINE_KINDS` (the
   same floor for risk.py and policy.py) count it, and both typed-line regexes in
   analysis.py recognise it. A task whose only accept line is `look: shots/*.png` is
   therefore no longer refused as `no-machine-check`.
2. `analysis.analyse` warns (`desc-file-unowned`) when a task's description names a repo
   file its `code::` does not cover. Repo-backed plans only, like `accept-foreign-file`:
   a description often names a file just to read it, so it is a question, never a stop —
   dispatch still sends the task.
"""
import json

import pytest

from plangraph import analysis, checks, dispatch, overlays, registry, service, verify
from plangraph.analysis import (TYPED_ACCEPT_RE, _TYPED_ACCEPT_RE, analyse,
                                owner_acts_in_text, send_refusals)
from plangraph.model import load_plan

P = "Projects/Big/Plan.md"
LOOK_ONLY = "## Judge the shots\nid:: shots\ncode:: web/src/app.js\naccept:: look: shots/*.png\n"


def plan_at(tmp_path, body, repo=None, meta=""):
    """A plan file in its own vault-shaped dir; `repo` becomes the frontmatter `repo:`."""
    (tmp_path / "P").mkdir(exist_ok=True)
    head = "---\ntype: plan\n" + (f"repo: {repo}\n" if repo else "") + meta
    (tmp_path / "P" / "a.md").write_text(head + "---\n# A\n\n" + body)
    return load_plan(tmp_path, "P/a.md")


def repo_with(tmp_path, *files):
    """A repo dir under tmp_path holding each named file (created empty-ish, so it exists)."""
    root = tmp_path / "repo"
    for f in files:
        p = root / f
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("x\n")
    return root


# ---- 1. a look: line counts as machine-checkable --------------------------------

def test_only_a_look_line_is_machine_checkable(tmp_path):
    p = plan_at(tmp_path, LOOK_ONLY)
    assert send_refusals(p, "shots") == []
    assert analysis.send_problems(p, "shots") == []


def test_verify_machine_kinds_counts_look():
    assert "look" in verify.MACHINE_KINDS and "look" in analysis._MACHINE_KINDS
    assert [c.kind for c in verify.parse_accept(["look: shots/*.png"])] == ["look"]


@pytest.mark.parametrize("line", ["look: shots/*.png", "look: shots/*.png min 8", "Look: a.png"])
def test_typed_accept_regexes_recognise_look(line):
    assert TYPED_ACCEPT_RE.match(line)
    assert _TYPED_ACCEPT_RE.match(line)


def test_a_look_line_is_a_check_not_owner_instructions(tmp_path):
    """_TYPED_ACCEPT_RE skips typed lines when looking for "the owner does this" words."""
    p = plan_at(tmp_path, "## Shots\nid:: shots\ncode:: web/src/app.js\n"
                          "accept:: look: shots/*.png you must contact the client\n")
    assert owner_acts_in_text(p.nodes["shots"]) == ""


def test_a_look_line_alone_does_not_read_as_prose_accept(tmp_path):
    p = plan_at(tmp_path, LOOK_ONLY)
    codes = [c["code"] for c in analyse(p).checks if c["node"] == "shots"]
    assert "prose-accept" not in codes and "no-acceptance" not in codes


# ---- 2. a description naming a repo file outside code:: --------------------------

def desc_checks(plan):
    return [c for c in analyse(plan).checks if c["code"] == "desc-file-unowned"]


def test_description_naming_a_repo_file_outside_code_warns(tmp_path):
    repo = repo_with(tmp_path, "plangraph/hermes_assets/souls/manifest.json",
                     "docs/plan-format.md", "README.md", "CHANGELOG.md")
    p = plan_at(tmp_path, """## Plan check
id:: check
code:: docs/plan-format.md
code:: README.md
code:: CHANGELOG.md
accept:: run: true

The souls manifest at plangraph/hermes_assets/souls/manifest.json says what each role is.
""", repo=repo)
    got = desc_checks(p)
    assert len(got) == 1
    c = got[0]
    assert c["node"] == "check" and c["severity"] == "warn"
    assert "plangraph/hermes_assets/souls/manifest.json" in c["msg"]
    assert c["msg"].startswith("does this task change plangraph/hermes_assets/souls/manifest.json? it is not in code::")
    assert "code::" in c["msg"]
    # a question, never a stop: the floor dispatch preflights on refuses nothing
    assert send_refusals(p, "check") == []


def test_a_file_in_code_or_missing_from_the_repo_is_not_flagged(tmp_path):
    repo = repo_with(tmp_path, "plangraph/analysis.py")
    p = plan_at(tmp_path, """## Fix
id:: fix
code:: plangraph/analysis.py
accept:: run: true

The check lives in plangraph/analysis.py; add tests/test_new_check.py beside it.
""", repo=repo)
    assert desc_checks(p) == []


def test_a_directory_anchor_covers_files_inside_it(tmp_path):
    repo = repo_with(tmp_path, "plangraph/checks.py")
    p = plan_at(tmp_path, """## Check
id:: c
code:: plangraph/
accept:: run: true

plangraph/checks.py is the file to read.
""", repo=repo)
    assert desc_checks(p) == []


def test_a_section_code_line_covers_its_leaf(tmp_path):
    repo = repo_with(tmp_path, "web/src/app.js")
    p = plan_at(tmp_path, """## Page
id:: page
code:: web/src/

### Draw it
id:: draw
accept:: run: true

web/src/app.js draws the page.
""", repo=repo)
    assert desc_checks(p) == []


def test_globs_absolute_paths_and_commands_are_not_files(tmp_path):
    repo = repo_with(tmp_path, "plangraph/look.py")
    p = plan_at(tmp_path, """## Shots
id:: s
code:: plangraph/look.py
accept:: run: true

Score shots/*.png with /usr/bin/python3 -m plangraph.look, see https://x.test/a.py.
""", repo=repo)
    assert desc_checks(p) == []


def test_every_unowned_file_is_named_in_one_warning(tmp_path):
    repo = repo_with(tmp_path, "a.py", "b.py", "c.py", "d.py")
    p = plan_at(tmp_path, """## Fix
id:: fix
code:: a.py
accept:: run: true

Change b.py, c.py and d.py too.
""", repo=repo)
    got = desc_checks(p)
    assert len(got) == 1
    for f in ("b.py", "c.py", "d.py"):
        assert f in got[0]["msg"]


def test_a_plan_without_a_repo_is_not_flagged(tmp_path):
    repo_with(tmp_path, "plangraph/analysis.py")   # the file exists on disk, but no repo: names it
    p = plan_at(tmp_path, "## Fix\nid:: fix\ncode:: a.py\naccept:: run: true\n\n"
                          "Change plangraph/analysis.py.\n")
    assert desc_checks(p) == []


def test_a_research_note_naming_a_file_is_not_flagged(tmp_path):
    repo = repo_with(tmp_path, "docs/plan-format.md")
    p = plan_at(tmp_path, """## Read the format
id:: read
kind:: research
accept:: run: true

docs/plan-format.md is the thing to read.
""", repo=repo)
    assert desc_checks(p) == []


# ---- a `repo::` lane stats its own files -----------------------------------------

def repo_at(tmp_path, name, *files):
    """A repo dir called `name` under tmp_path holding each named file."""
    root = tmp_path / name
    root.mkdir(parents=True, exist_ok=True)
    for f in files:
        p = root / f
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("x\n")
    return root


def two_lane_plan(tmp_path, order, owner="a"):
    """Two `repo::` lanes whose descriptions both name x/f.py; only lane `owner` has the file.

    `order` is the order the two lanes are written in, so the same plan can be read either way
    round. A plan-wide `repo:` names lane A's dir; each lane's own `repo::` wins for its leaves.
    """
    dirs = {k: repo_at(tmp_path, f"repo{k.upper()}", *(("x/f.py",) if k == owner else ()))
            for k in ("a", "b")}
    lanes = {k: f"## In {k.upper()}\nid:: {k}\nrepo:: {dirs[k]}\ncode:: y.py\n"
                "accept:: run: true\n\nChange x/f.py.\n" for k in ("a", "b")}
    return plan_at(tmp_path, "".join(lanes[k] for k in order), repo=dirs["a"])


@pytest.mark.parametrize("order", [("a", "b"), ("b", "a")])
@pytest.mark.parametrize("owner", ["a", "b"])
def test_a_repo_lane_does_not_answer_for_another_lane(tmp_path, order, owner):
    """The isfile cache is keyed by (repo, token): only the lane that actually has x/f.py
    warns, whichever lane is read first. Keyed by token alone the first lane's answer was
    reused — a false warn on the lane without the file, or the real warn lost."""
    p = two_lane_plan(tmp_path, order, owner=owner)
    got = desc_checks(p)
    assert {c["node"] for c in got} == {owner}
    assert "x/f.py" in got[0]["msg"]


# ---- dispatch still sends a task this warning fires on --------------------------

@pytest.fixture()
def env(tmp_path, monkeypatch):
    home = tmp_path / "hermes"
    for d, cfg in ((home, "model: {default: big, provider: cloud}\n"),
                   (home / "profiles" / "builder", "model: {default: m, provider: lan}\n")):
        d.mkdir(parents=True, exist_ok=True)
        (d / "config.yaml").write_text(cfg)
    (home / "kanban" / "boards" / "b").mkdir(parents=True)
    v = tmp_path / "vault"
    (v / "Projects" / "Big").mkdir(parents=True)
    monkeypatch.setattr(registry, "HERMES", home)
    monkeypatch.setattr(overlays, "HERMES", home)
    monkeypatch.setattr(service, "VAULT", v)
    monkeypatch.setenv("PLANGRAPH_JOURNAL_DIR", str(tmp_path / "j"))
    calls = []

    def fake(*args, timeout=60, input=None):
        calls.append(list(args))
        return type("R", (), {"returncode": 0, "stdout": json.dumps({"id": f"t_{len(calls):08x}"}),
                              "stderr": ""})()

    monkeypatch.setattr(dispatch, "_hermes", fake)
    return type("E", (), {"calls": calls, "vault": v})


def test_dispatch_sends_a_look_only_task_and_one_the_desc_warning_names(env, tmp_path, monkeypatch):
    # Not the floor under test: with no vision role in this env, checks.validate_accept adds its
    # own `look-no-vision` refusal for any look: line. Give it a vision role so the preflight
    # below is about the machine-check floor only.
    monkeypatch.setattr(checks, "_look_vision", lambda: True)
    repo = tmp_path / "repo"
    (repo / "plangraph").mkdir(parents=True)
    (repo / "plangraph" / "look.py").write_text("x\n")
    (env.vault / P).write_text(
        "---\ntype: plan\nboard: b\nassignee: builder\nautonomy: auto\n"
        f"repo: {repo}\n---\n# Big plan\n\n"
        "## Judge the shots\nid:: shots\ncode:: web/src/app.js\naccept:: look: shots/*.png\n\n"
        "## Fix the scorer\nid:: fix\ncode:: plangraph/verify.py\naccept:: run: true\n\n"
        "The scorer in plangraph/look.py is what this changes.\n")
    plan = load_plan(service.VAULT, P)
    assert "desc-file-unowned" in [c["code"] for c in analyse(plan).checks if c["node"] == "fix"]
    out = dispatch.dispatch(P, "b", "builder", nodes=["shots", "fix"], dry_run=False)
    assert out["errors"] == []
    assert {c["node"] for c in out["created"]} == {"shots", "fix"}
