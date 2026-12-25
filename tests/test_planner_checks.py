"""Unit tests for the planner health checks: prose-accept, ui-unseen, too-big,
late-playable, research-unused. Each check gets a failing and a passing inline plan."""
from plangraph.analysis import analyse, max_files_limit, send_problems
from plangraph.model import load_plan

import pytest


def load(tmp_path, text):
    v = tmp_path / "vault"
    v.mkdir(exist_ok=True)
    (v / "Plan.md").write_text(text)
    return analyse(load_plan(v, "Plan.md"))


def found(an, code):
    return [c for c in an.checks if c["code"] == code]


# ---- prose-accept -------------------------------------------------------------

def test_prose_accept_flagged(tmp_path):
    an = load(tmp_path, "# P\nGoal.\n\n## Alpha\ncode:: src/a.py\naccept:: feels right\n")
    hits = found(an, "prose-accept")
    assert len(hits) == 1 and hits[0]["node"] == "alpha"
    assert "Turn it into a run: or screen: line, or start it with you:" in hits[0]["msg"]


def test_typed_accept_lines_pass(tmp_path):
    an = load(tmp_path, "# P\nGoal.\n\n## Alpha\ncode:: src/a.py\n"
                        "accept:: run: pytest -q\naccept:: screen: no-bars @phone\n"
                        "accept:: you: pick the shade\naccept:: file: src/a.py\n")
    assert not found(an, "prose-accept")


def test_legacy_manual_skips_prose_accept(tmp_path):
    an = load(tmp_path, "---\nlegacy_manual: true\n---\n# P\nGoal.\n\n"
                        "## Alpha\ncode:: src/a.py\naccept:: feels right\n")
    assert not found(an, "prose-accept")


# ---- ui-unseen ----------------------------------------------------------------

def test_ui_file_without_screen_line_flagged(tmp_path):
    an = load(tmp_path, "---\npreview: index.html\n---\n# P\nGoal.\n\n"
                        "## Skin\ncode:: app.tsx, style.css\naccept:: run: node build.js\n")
    hits = found(an, "ui-unseen")
    assert len(hits) == 1 and hits[0]["node"] == "skin"
    assert "no screen: line" in hits[0]["msg"]


def test_ui_globs_recognised(tmp_path):
    an = load(tmp_path, "---\npreview: index.html\n---\n# P\nGoal.\n\n"
                        "## Draw\ncode:: src/main.js, src/render2d.js, game.canvas.js, view.svelte\n"
                        "accept:: run: node build.js\n")
    assert len(found(an, "ui-unseen")) == 1


def test_ui_task_with_screen_line_passes(tmp_path):
    an = load(tmp_path, "---\npreview: index.html\n---\n# P\nGoal.\n\n"
                        "## Skin\ncode:: app.jsx\naccept:: screen: fills-viewport\n")
    assert not found(an, "ui-unseen")


def test_ui_check_needs_preview(tmp_path):
    an = load(tmp_path, "# P\nGoal.\n\n## Skin\ncode:: app.jsx\naccept:: run: node build.js\n")
    assert not found(an, "ui-unseen")


def test_backend_file_not_ui(tmp_path):
    an = load(tmp_path, "---\npreview: index.html\n---\n# P\nGoal.\n\n"
                        "## API\ncode:: src/server.py\naccept:: run: pytest -q\n")
    assert not found(an, "ui-unseen")


# ---- too-big ------------------------------------------------------------------

def test_four_owned_files_flagged(tmp_path):
    an = load(tmp_path, "# P\nGoal.\n\n## Blob\n"
                        "code:: a.py, b.py, c.py, d.py\naccept:: run: pytest -q\n")
    hits = found(an, "too-big")
    assert len(hits) == 1 and hits[0]["node"] == "blob"


def test_three_owned_files_pass(tmp_path):
    an = load(tmp_path, "# P\nGoal.\n\n## Trim\n"
                        "code:: a.py, b.py, c.py\naccept:: run: pytest -q\n")
    assert not found(an, "too-big")


def test_too_big_message_with_no_limit_set_is_unchanged(tmp_path):
    an = load(tmp_path, "# P\nGoal.\n\n## Blob\n"
                        "code:: a.py, b.py, c.py, d.py\naccept:: run: pytest -q\n")
    hits = found(an, "too-big")
    assert [h["msg"] for h in hits] == [
        "This task touches 4 files. A builder handles 3 at most in one go: split it into smaller tasks."]


def test_plan_max_files_raises_the_warning_threshold(tmp_path):
    text = ("---\nmax_files: 4\n---\n# P\nGoal.\n\n## Fits\n"
            "code:: a.py, b.py, c.py, d.py\naccept:: run: pytest -q\n\n"
            "## Blob\ncode:: a.py, b.py, c.py, d.py, e.py\naccept:: run: pytest -q\n")
    hits = found(load(tmp_path, text), "too-big")
    assert [h["node"] for h in hits] == ["blob"]
    assert "A builder handles 4 at most in one go" in hits[0]["msg"]


def test_plan_max_files_lowers_the_warning_threshold(tmp_path):
    an = load(tmp_path, "---\nmax_files: 2\n---\n# P\nGoal.\n\n## Trim\n"
                        "code:: a.py, b.py, c.py\naccept:: run: pytest -q\n")
    hits = found(an, "too-big")
    assert len(hits) == 1
    assert "A builder handles 2 at most in one go" in hits[0]["msg"]


def test_node_max_files_overrides_the_plan_limit_in_check_and_send(tmp_path):
    text = ("---\nmax_files: 5\n---\n# P\nGoal.\n\n## Small\n"
            "code:: a.py, b.py, c.py\nmax_files:: 2\naccept:: run: pytest -q\n\n"
            "## Fine\ncode:: a.py, b.py, c.py\naccept:: run: pytest -q\n")
    hits = found(load(tmp_path, text), "too-big")
    assert [h["node"] for h in hits] == ["small"]
    assert "A builder handles 2 at most in one go" in hits[0]["msg"]
    plan = load_plan(tmp_path / "vault", "Plan.md")
    assert max_files_limit(plan, plan.nodes["small"]) == 2
    assert send_problems(plan, "small") == [
        "Too big for one builder sitting: split it first (owns 3 files; the limit is 2)"]
    assert send_problems(plan, "fine") == []


@pytest.mark.parametrize("value", ["many", "0"])
def test_bad_max_files_falls_back_to_three_in_check_and_send(tmp_path, value):
    text = (f"---\nmax_files: {value}\n---\n# P\nGoal.\n\n## Blob\n"
            "code:: a.py, b.py, c.py, d.py\naccept:: run: pytest -q\n\n"
            "## Trim\ncode:: a.py, b.py, c.py\naccept:: run: pytest -q\n")
    an = load(tmp_path, text)
    hits = found(an, "too-big")
    assert [h["node"] for h in hits] == ["blob"]
    assert "A builder handles 3 at most in one go" in hits[0]["msg"]
    plan = load_plan(tmp_path / "vault", "Plan.md")
    assert max_files_limit(plan, plan.nodes["blob"]) == 3
    assert send_problems(plan, "blob") == [
        "Too big for one builder sitting: split it first (owns 4 files; the limit is 3)"]
    assert send_problems(plan, "trim") == []


# ---- late-playable ------------------------------------------------------------

# File order is deliberately not dependency order: D is written first.
LATE = ("---\npreview: index.html\n---\n# P\nGoal.\n\n"
        "## Polish\nneeds:: first-playable\naccept:: run: pytest -q\n\n"
        "## Shell\naccept:: run: pytest -q\n\n"
        "## Assets\nneeds:: shell\naccept:: run: pytest -q\n\n"
        "## Wire\nneeds:: assets\naccept:: run: pytest -q\n\n"
        "## First playable\nkind:: milestone\nneeds:: wire\nowner:: you\n")


def test_nothing_playable_early_flagged(tmp_path):
    an = load(tmp_path, LATE)
    hits = found(an, "late-playable")
    assert len(hits) == 1
    assert hits[0]["msg"] == "nothing to try until task 4"
    assert hits[0]["node"] == "first-playable"


def test_playable_within_first_three_passes(tmp_path):
    an = load(tmp_path, LATE.replace("## Assets\nneeds:: shell\naccept:: run: pytest -q",
                                     "## Assets\nneeds:: shell\naccept:: screen: fills-viewport"))
    assert not found(an, "late-playable")


def test_you_line_counts_as_playable(tmp_path):
    an = load(tmp_path, LATE.replace("## Wire\nneeds:: assets\naccept:: run: pytest -q",
                                     "## Wire\nneeds:: assets\naccept:: you: try it on the phone"))
    assert not found(an, "late-playable")


def test_never_playable_flagged(tmp_path):
    an = load(tmp_path, "---\npreview: index.html\n---\n# P\nGoal.\n\n"
                        "## A\naccept:: run: pytest -q\n\n## B\nneeds:: a\naccept:: run: pytest -q\n\n"
                        "## C\nneeds:: b\naccept:: run: pytest -q\n\n## D\nneeds:: c\naccept:: run: pytest -q\n")
    assert found(an, "late-playable")


# ---- research-unused ----------------------------------------------------------

def test_done_research_without_finding_flagged(tmp_path):
    an = load(tmp_path, "# P\nGoal.\n\n## Spike\nkind:: research\nstatus:: done\n\n"
                        "## Use\nneeds:: spike\naccept:: run: pytest -q\n")
    hits = found(an, "research-unused")
    assert len(hits) == 1 and "no finding::" in hits[0]["msg"]


def test_research_with_finding_and_dependent_passes(tmp_path):
    an = load(tmp_path, "# P\nGoal.\n\n## Spike\nkind:: research\nstatus:: done\n"
                        "finding:: option B fits\n\n"
                        "## Use\nneeds:: spike\naccept:: run: pytest -q\n")
    assert not found(an, "research-unused")


def test_research_with_no_dependents_flagged(tmp_path):
    an = load(tmp_path, "# P\nGoal.\n\n## Spike\nkind:: research\naccept:: run: pytest -q\n\n"
                        "## Work\naccept:: run: pytest -q\n")
    hits = found(an, "research-unused")
    assert len(hits) == 1 and "nothing needs its findings" in hits[0]["msg"]


def test_research_with_dependent_passes(tmp_path):
    an = load(tmp_path, "# P\nGoal.\n\n## Spike\nkind:: research\naccept:: run: pytest -q\n\n"
                        "## Use\nneeds:: spike\naccept:: run: pytest -q\n")
    assert not found(an, "research-unused")


def test_done_work_does_not_count_against_first_playable(tmp_path):
    # Finished tasks at the front of a plan were taking the "first three buildable" slots.
    an = load(tmp_path, "---\npreview: index.html\n---\n# P\nGoal.\n\n"
                        "## Old A\nstatus:: done\n\n## Old B\nstatus:: done\n\n## Old C\nstatus:: done\n\n"
                        "## New\nneeds:: old-a\naccept:: you: try it\n")
    assert not found(an, "late-playable")


def test_oversized_not_flagged_once_dispatched(tmp_path):
    # "Split before dispatch" is noise for a leaf already running on a branch.
    an = load(tmp_path, "# P\nGoal.\n\n## Big\nsize:: L\nstatus:: active\nbranch:: big\naccept:: run: pytest -q\n")
    assert not found(an, "oversized")


def test_same_branch_is_not_a_live_collision(tmp_path):
    # Two findings fixed together on one branch share a file; that is one piece of work, not a collision.
    body = "code:: a.py\nstatus:: active\nbranch:: fix\naccept:: run: pytest -q\n"
    an = load(tmp_path, "# P\nGoal.\n\n## One\n" + body + "\n## Two\n" + body)
    assert not found(an, "live-collision")
    an = load(tmp_path, "# P\nGoal.\n\n## One\n" + body + "\n## Two\n" + body.replace("branch:: fix", "branch:: other"))
    assert found(an, "live-collision")


# ---- no-stretch-no-canvas -----------------------------------------------------

def test_no_stretch_on_a_task_that_only_owns_html_and_css_is_flagged(tmp_path):
    an = load(tmp_path, "---\npreview: index.html\n---\n# P\nGoal.\n\n"
                        "## Shell\ncode:: index.html, styles.css\naccept:: screen: no-stretch @phone\n")
    hits = found(an, "no-stretch-no-canvas")
    assert len(hits) == 1 and hits[0]["node"] == "shell" and hits[0]["severity"] == "warn"
    assert "canvas" in hits[0]["msg"] and "no-stretch" in hits[0]["msg"]


def test_no_stretch_on_a_canvas_task_or_with_other_checks_is_fine(tmp_path):
    an = load(tmp_path, "---\npreview: index.html\n---\n# P\nGoal.\n\n"
                        "## Draw\ncode:: src/main.js, game.canvas.js\naccept:: screen: no-stretch\n\n"
                        "## Skin\ncode:: index.html, styles.css\naccept:: screen: no-bars\n")
    assert not found(an, "no-stretch-no-canvas")


# ---- screen-needs-asset -------------------------------------------------------
import os


def _site(tmp_path, html, plan_body, extra=""):
    repo = tmp_path / "site"
    repo.mkdir(exist_ok=True)
    if html is not None:
        (repo / "index.html").write_text(html)
    return load(tmp_path, f"---\nrepo: {repo}\npreview: index.html\n{extra}---\n# P\nGoal.\n\n" + plan_body)


PAGE = '<!doctype html><link rel="stylesheet" href="styles.css"><script src="js/app.js"></script><form id="f"></form>'
STYLE = "## Styling\nid:: styling\ncode:: styles.css\naccept:: run: true\n\n"
FORM = ("## Form\nid:: form\ncode:: js/app.js, index.html\n{needs}accept:: screen: element-visible #f\n")


def test_screen_task_that_does_not_need_the_owner_of_a_linked_stylesheet_is_warned(tmp_path):
    an = _site(tmp_path, PAGE, STYLE + FORM.format(needs=""))
    hits = found(an, "screen-needs-asset")
    assert len(hits) == 1 and hits[0]["node"] == "form" and hits[0]["severity"] == "warn"
    assert "styles.css" in hits[0]["msg"] and "styling" in hits[0]["msg"] and "needs" in hits[0]["msg"]


def test_screen_task_that_needs_the_owner_directly_or_through_another_is_fine(tmp_path):
    assert not found(_site(tmp_path, PAGE, STYLE + FORM.format(needs="needs:: styling\n")), "screen-needs-asset")


def test_screen_needs_asset_follows_needs_through_a_chain(tmp_path):
    body = (STYLE + "## Mid\nid:: mid\ncode:: mid.txt\nneeds:: styling\naccept:: run: true\n\n"
            + FORM.format(needs="needs:: mid\n"))
    assert not found(_site(tmp_path, PAGE, body), "screen-needs-asset")


def test_screen_needs_asset_ignores_unlinked_files_and_tasks_without_screen_lines(tmp_path):
    other = "## Docs\nid:: docs\ncode:: print.css\naccept:: run: true\n\n"       # not linked by the page
    assert not found(_site(tmp_path, PAGE, other + FORM.format(needs="needs:: styling\n") + STYLE), "screen-needs-asset")
    no_screen = FORM.format(needs="").replace("screen: element-visible #f", "run: true")
    assert not found(_site(tmp_path, PAGE, STYLE + no_screen), "screen-needs-asset")


def test_screen_needs_asset_ignores_a_finished_owner_and_a_page_it_cannot_read(tmp_path):
    done = STYLE.replace("id:: styling\n", "id:: styling\nstatus:: done\n")
    assert not found(_site(tmp_path, PAGE, done + FORM.format(needs="")), "screen-needs-asset")
    (tmp_path / "site" / "index.html").unlink()      # the page is not in the repo (yet): nothing to read
    assert not found(_site(tmp_path, None, STYLE + FORM.format(needs="")), "screen-needs-asset")
