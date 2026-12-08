"""Generated paths (plan `generated:` frontmatter or the repo's `.plangraph/generated` file)
never clash: two tasks that both rebuild the same dist (plangraph/web_dist) used to hard-clash
into a single queue — an earlier run held home-shows-when-the-factory-last-checked
behind the plan switcher, which shares no source file. Now overlap on a listed generated path
is not a conflict of any kind; overlap on anything else still is."""
from plangraph.analysis import analyse, generated_paths
from plangraph.model import load_plan


def plan(tmp_path, meta=None, repo: str | None = None):
    """Two UI leaves that both touch plangraph/web_dist (they rebuild it) plus a non-UI leaf.

    `ui-app` and `ui-home` share no source file — only the generated dist — so before the fix
    they hard-clashed and dispatch sent them one at a time."""
    (tmp_path / "P").mkdir(exist_ok=True)
    fm = "type: plan\n"
    for key, val in (meta or {}).items():
        fm += f"{key}: {val}\n"
    (tmp_path / "P" / "a.md").write_text(
        "---\n" + fm + f"---\n# App\n\n## App screen\nid:: ui-app\n"
        "code:: web/src/App.tsx, plangraph/web_dist\n\n"
        "## Home screen\nid:: ui-home\n"
        "code:: web/src/components/Home.tsx, plangraph/web_dist\n\n"
        "## Engine\nid:: engine\n"
        "code:: src/engine.py\n")
    if repo is not None:
        g = tmp_path / "repo" / ".plangraph"
        g.mkdir(parents=True, exist_ok=True)
        (g / "generated").write_text(repo)
    return load_plan(tmp_path, "P/a.md")


def hard_conflicts(an):
    return [c for c in an.conflicts if c["kind"] == "hard"]


def test_ui_tasks_clash_on_the_built_dist_without_a_generated_list(tmp_path):
    p = plan(tmp_path)
    an = analyse(p)
    assert {"a": "ui-app", "b": "ui-home", "kind": "hard", "files": ["plangraph/web_dist"]} \
        in an.conflicts
    # dispatch would send them one at a time: only one of the two in the first wave
    w1 = set(an.waves[0]["nodes"])
    assert not ({"ui-app", "ui-home"} <= w1)
    assert len(an.waves) > 1


def test_generated_frontmatter_list_never_clashes(tmp_path):
    p = plan(tmp_path, meta={"generated": "plangraph/web_dist"})
    an = analyse(p)
    assert hard_conflicts(an) == []
    assert an.conflicts == []
    # both UI tasks share the first wave again
    assert set(an.waves[0]["nodes"]) >= {"ui-app", "ui-home"}
    assert len(an.waves) == 1


def test_generated_list_from_the_repo_file(tmp_path):
    p = plan(tmp_path, meta={"repo": str(tmp_path / "repo")},
             repo="# built assets, one path per line\nplangraph/web_dist\n\nweb/dist\n")
    an = analyse(p)
    assert hard_conflicts(an) == []
    assert set(an.waves[0]["nodes"]) >= {"ui-app", "ui-home"}
    assert len(an.waves) == 1


def test_generated_paths_helper_merges_and_dedupes(tmp_path):
    p = plan(tmp_path, meta={"generated": "plangraph/web_dist, ./plangraph/static/",
                            "repo": str(tmp_path / "repo")},
             repo="plangraph/web_dist\n# comment\n\nweb/dist\n")
    assert generated_paths(p) == ["plangraph/static", "plangraph/web_dist", "web/dist"]
    # a missing repo file falls back to the frontmatter list only
    p2 = plan(tmp_path, meta={"generated": "plangraph/web_dist", "repo": str(tmp_path / "nope")})
    assert generated_paths(p2) == ["plangraph/web_dist"]
    # an explicit repo argument selects the repo file to read; the plan's own frontmatter
    # list still applies, and both lists merge
    other = tmp_path / "other"
    (other / ".plangraph").mkdir(parents=True)
    (other / ".plangraph" / "generated").write_text("out/\n")
    assert generated_paths(p, repo=str(other)) == ["out", "plangraph/static", "plangraph/web_dist"]


def test_non_generated_overlap_still_clashes(tmp_path):
    # both UI leaves also edit the same source file: generated does not excuse that
    d = tmp_path / "P"
    d.mkdir(exist_ok=True)
    (d / "a.md").write_text(
        "---\ntype: plan\ngenerated: plangraph/web_dist\n---\n# App\n\n## App screen\nid:: ui-app\n"
        "code:: web/src/App.tsx, plangraph/web_dist, src/shared.py\n\n"
        "## Home screen\nid:: ui-home\n"
        "code:: web/src/components/Home.tsx, plangraph/web_dist, src/shared.py\n")
    an = analyse(load_plan(tmp_path, "P/a.md"))
    assert {"a": "ui-app", "b": "ui-home", "kind": "hard", "files": ["src/shared.py"]} \
        in an.conflicts


def test_generated_directory_covers_everything_under_it(tmp_path):
    d = tmp_path / "P"
    d.mkdir(exist_ok=True)
    (d / "a.md").write_text(
        "---\ntype: plan\ngenerated: plangraph/web_dist\n---\n# App\n\n## Bundle\nid:: bundle\n"
        "code:: plangraph/web_dist/assets\n\n## App screen\nid:: ui-app\n"
        "code:: web/src/App.tsx, plangraph/web_dist\n")
    an = analyse(load_plan(tmp_path, "P/a.md"))
    # one anchor nests inside the other generated directory: no clash
    assert an.conflicts == []
    assert set(an.waves[0]["nodes"]) == {"bundle", "ui-app"}


def test_generated_files_do_not_make_soft_conflicts(tmp_path):
    d = tmp_path / "P"
    d.mkdir(exist_ok=True)
    (d / "a.md").write_text(
        "---\ntype: plan\ngenerated: plangraph/web_dist\n---\n# App\n\n## Screen A\nid:: a\n"
        "code:: src/a.py, plangraph/web_dist\n\n## Screen B\nid:: b\n"
        "code:: src/b.py\n")
    p = load_plan(tmp_path, "P/a.md")
    neigh = {"a": set(), "b": {"src/a.py", "plangraph/web_dist"}}
    an = analyse(p, code_neighbours=lambda anchors: neigh["b"] if "src/b.py" in anchors else neigh["a"])
    soft = [c for c in an.conflicts if c["kind"] == "soft"]
    assert soft == [{"a": "a", "b": "b", "kind": "soft", "files": ["src/a.py"]}]
    # without the generated list the dist would show up in the soft files too
    (d / "a.md").write_text((d / "a.md").read_text().replace("generated: plangraph/web_dist\n", ""))
    p2 = load_plan(tmp_path, "P/a.md")
    an2 = analyse(p2, code_neighbours=lambda anchors: neigh["b"] if "src/b.py" in anchors else neigh["a"])
    soft2 = [c for c in an2.conflicts if c["kind"] == "soft"]
    assert soft2 == [{"a": "a", "b": "b", "kind": "soft", "files": ["plangraph/web_dist", "src/a.py"]}]


def test_two_active_tasks_sharing_only_generated_code_do_not_live_collide(tmp_path):
    d = tmp_path / "P"
    d.mkdir(exist_ok=True)
    (d / "a.md").write_text(
        "---\ntype: plan\n---\n# App\n\n## App screen\nid:: ui-app\nstatus:: active\n"
        "code:: web/src/App.tsx, plangraph/web_dist\n\n"
        "## Home screen\nid:: ui-home\nstatus:: active\n"
        "code:: web/src/components/Home.tsx, plangraph/web_dist\n")
    an = analyse(load_plan(tmp_path, "P/a.md"))
    assert any(c["code"] == "live-collision" for c in an.checks), "baseline: two active on the same dist"
    (d / "a.md").write_text((d / "a.md").read_text().replace("---\ntype: plan\n---",
                                                             "---\ntype: plan\ngenerated: plangraph/web_dist\n---"))
    an2 = analyse(load_plan(tmp_path, "P/a.md"))
    assert not any(c["code"] == "live-collision" for c in an2.checks)
