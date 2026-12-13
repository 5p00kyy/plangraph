"""`look:` accept lines: their own criterion kind, never prose, validated at plan-write time.

Covered (per brief): `look: <glob> [min N]` parses to a look criterion with the default pass mark
of 7 (d-look-pass); `min N` sets it; `look: shots/*.png min 11` is rejected, since the score is out
of 10; an absolute glob or one containing `..` is a `look-bad-glob` warning; a plan with a `look:`
line and no role that can see is a `look-no-vision` warning; and a `look:` line is never reported
as prose-accept.
"""
import subprocess

import pytest

from plangraph import service as svc, settings, verify
from plangraph.analysis import analyse
from plangraph.checks import validate_accept
from plangraph.model import load_plan
from plangraph.verify import (CRITERION_KINDS, LOOK_MIN_DEFAULT, LookSpec, lift_suggestions,
                              parse_accept, parse_look)


# ---- parsing ----------------------------------------------------------------

def _one(line: str):
    got = parse_accept([line])
    assert len(got) == 1
    return got[0]


def test_look_is_a_criterion_kind():
    assert "look" in CRITERION_KINDS
    c = _one("look: shots/*.png")
    assert (c.kind, c.cmd, c.target) == ("look", None, "shots/*.png")
    assert c.source_line == "look: shots/*.png" and c.lifted is False


def test_look_criterion_tolerates_prefix_case_and_spacing():
    c = _one("accept:: LOOK:  shots/board.png ")
    assert (c.kind, c.target) == ("look", "shots/board.png")


def test_parse_look_default_pass_mark_is_seven():
    assert LOOK_MIN_DEFAULT == 7
    assert parse_look("look: shots/*.png") == LookSpec("shots/*.png", LOOK_MIN_DEFAULT)


def test_parse_look_min_sets_the_pass_mark():
    assert parse_look("look: shots/*.png min 8") == LookSpec("shots/*.png", 8)
    assert parse_look("accept:: look: shots/*.png min 10").min_score == 10
    assert parse_look("look: shots/*.png min 0").min_score == 0     # 0 is on the scale
    # the glob is the glob: `min N` is not part of it
    assert parse_look("look: shots/*.png min 8").glob == "shots/*.png"


# ---- the adversarial case: a pass mark off the scale -------------------------

def test_min_above_the_scale_is_rejected():
    with pytest.raises(ValueError) as e:
        parse_look("look: shots/*.png min 11")
    assert "out of 10" in str(e.value)


def test_min_out_of_scale_is_a_plan_check_warning():
    got = [p for p in validate_accept(["look: shots/*.png min 11"]) if p["code"] == "look-bad-min"]
    assert len(got) == 1 and got[0]["kind"] == "look"
    assert "out of 10" in got[0]["msg"]


@pytest.mark.parametrize("bad", ["look: shots/*.png min abc", "look: shots/*.png min -1",
                                 "look: shots/*.png min", "look: shots/*.png min 7.5"])
def test_min_that_is_not_a_whole_number_is_rejected(bad):
    with pytest.raises(ValueError):
        parse_look(bad)


@pytest.mark.parametrize("bad", ["look: shots/*.png min 11", "look: /abs/x.png", "look:",
                                 "look: min 8", "look: shots/*.png min abc"])
def test_a_malformed_look_line_is_still_typed_not_prose(bad):
    """A `look:` line is a typed criterion whatever is wrong with it, so it never reads as a note."""
    assert _one(bad).kind == "look"


def test_a_missing_glob_is_rejected():
    with pytest.raises(ValueError):
        parse_look("look:")


def test_a_pass_mark_with_no_glob_is_rejected():
    """`look: min 8` names a pass mark but no glob, so it is refused like a bare `look:`."""
    with pytest.raises(ValueError) as e:
        parse_look("look: min 8")
    assert "needs a glob" in str(e.value)


def test_a_glob_that_merely_starts_with_min_stays_a_glob():
    """Only `min` followed by whitespace is the pass-mark clause: `min*.png` is a glob."""
    assert parse_look("look: min*.png") == LookSpec("min*.png", LOOK_MIN_DEFAULT)


# ---- plan check: prose, globs, vision ---------------------------------------

def _plan(tmp_path, accept_lines):
    body = "".join(f"accept:: {a}\n" for a in accept_lines)
    v = tmp_path / "vault"
    v.mkdir(exist_ok=True)
    (v / "Plan.md").write_text(f"# P\nGoal.\n\n## Ship\n{body}")
    return analyse(load_plan(v, "Plan.md"))


def _hits(an, code):
    return [c for c in an.checks if c["code"] == code]


def _vision_role(name="builder"):
    return {"name": name, "purpose": "Writes the code for each task.",
            "carrier": {"kind": "hermes", "profile": name}, "vision": True}


def test_a_look_line_is_never_prose_accept(tmp_path):
    an = _plan(tmp_path, ["look: shots/*.png"])
    assert _hits(an, "prose-accept") == []
    # sanity: the same plan with a real note does flag one, so the assertion above has teeth
    assert _hits(_plan(tmp_path, ["the board looks right"]), "prose-accept")


def test_a_look_line_without_a_vision_role_warns(tmp_path):
    got = _hits(_plan(tmp_path, ["look: shots/*.png"]), "look-no-vision")
    assert len(got) == 1 and got[0]["node"] == "ship" and got[0]["severity"] == "warn"
    assert "vision" in got[0]["msg"]


def test_a_vision_role_clears_the_warning(tmp_path):
    settings.save({"roles.list": [_vision_role()]})
    an = _plan(tmp_path, ["look: shots/*.png"])
    assert _hits(an, "look-no-vision") == [] and _hits(an, "look-bad-glob") == []


def test_absolute_glob_is_flagged():
    got = [p for p in validate_accept(["look: /tmp/shots/*.png"]) if p["code"] == "look-bad-glob"]
    assert len(got) == 1 and "/tmp/shots/*.png" in got[0]["msg"]


def test_a_bare_look_reports_the_glob_problem_once():
    """A line with no glob is one problem, not two: parse_look says it, the glob rule stays quiet."""
    got = [p for p in validate_accept(["look:"]) if p["code"] == "look-bad-glob"]
    assert len(got) == 1 and "needs a glob" in got[0]["msg"]


def test_a_pass_mark_with_no_glob_is_a_plan_check_warning():
    got = [p for p in validate_accept(["look: min 8"]) if p["code"] == "look-bad-glob"]
    assert len(got) == 1 and got[0]["kind"] == "look"
    assert "needs a glob" in got[0]["msg"]


@pytest.mark.parametrize("bad", ["look: ../shots/*.png", "look: shots/../out/*.png", "look: ~/shots/*.png"])
def test_glob_that_leaves_the_worktree_is_flagged(bad):
    got = [p for p in validate_accept([bad]) if p["code"] == "look-bad-glob"]
    assert len(got) == 1, bad
    assert bad.split("look:")[1].strip() in got[0]["msg"]


def test_a_clean_look_line_is_quiet_with_a_vision_role(tmp_path):
    settings.save({"roles.list": [_vision_role()]})
    assert validate_accept(["look: shots/*.png min 8"]) == []
    assert validate_accept(["accept:: look: shots/*.png"]) == []


def test_a_clean_look_line_still_warns_without_vision():
    assert [p["code"] for p in validate_accept(["look: shots/*.png"])] == ["look-no-vision"]


def test_the_problem_names_the_line_as_written():
    got = validate_accept(["accept:: look: /abs/*.png"])
    assert got and got[0]["line"] == "accept:: look: /abs/*.png" and got[0]["kind"] == "look"


def test_lift_suggestions_leave_look_lines_alone():
    assert lift_suggestions(["look: shots/*.png", "look: shots/*.png min 8"]) == []


# ---- the verifier keeps a look criterion typed ------------------------------
LOOK_PLAN = """---
type: plan
repo: {repo}
---
# P
Goal.

## Look
id:: look
card:: t_look
code:: a.py
accept:: look: shots/*.png min 8
"""


def _git(d, *a):
    return subprocess.run(["git", "-C", str(d), "-c", "user.email=t@example.com",
                           "-c", "user.name=t", *a], capture_output=True, text=True, check=True).stdout


def test_verify_reports_a_look_criterion_typed(tmp_path, monkeypatch):
    vault = tmp_path / "vault"
    vault.mkdir()
    (vault / ".plangraph-scratch").write_text("")
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    (repo / "a.py").write_text("x = 1\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "init")
    (vault / "P.md").write_text(LOOK_PLAN.format(repo=repo))
    monkeypatch.setattr(svc, "VAULT", vault)

    r = verify.run("P.md", "look", journal_result=False)
    assert [c["kind"] for c in r["criteria"]] == ["look"]
    assert r["criteria"][0]["ok"] is None                     # verify neither runs nor waives it
    assert r["criteria"][0]["source_line"] == "look: shots/*.png min 8"
    assert r["notes"] == [] and r["manual"] == []             # not a note, not an owner check
    assert r["ok"] is True, r["summary"]
