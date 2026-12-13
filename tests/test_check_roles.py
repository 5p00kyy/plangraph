"""The plan check's role warnings: a `role::` line naming a role the plan can't honour.

`checks.role_problems` reads every open build task's `role::` through roles.role_for -- the same
reader the send uses -- and reports one warning per task:

- `unknown-role` (the node, the role name as resolved): the name is no row of Settings > Roles
  (the owner removed it, or it is one of the fixed settings like reviewer), so the task is built
  by the builder instead, and the message says so in roles.role_for's own words;
- `role-too-big` (the node, the task's size::, the role's max size): the size sits above the max
  size of the role the task names, on the repo's one size scale XS < S < M < L < XL.

A plan with no `role::` lines produces exactly the check output it produced before roles existed:
the stored pre-change output of `analysis.analyse` for the roleless fixture below is what the plan
check still gives (the adversarial case in the brief). The other adversarial case: a role removed
from settings after the plan was written reads as unknown-role.

Only a task that writes a `role::` line is judged, and only for kinds the engine builds (a
decision, gate, milestone or research task is nobody's builder work).
"""
import pytest

from plangraph import analysis, settings
from plangraph.checks import role_problems
from plangraph.model import load_plan


def make_plan(tmp_path, text):
    v = tmp_path / "vault"
    v.mkdir(exist_ok=True)
    (v / "Plan.md").write_text(text)
    return load_plan(v, "Plan.md")


@pytest.fixture()
def cfg(tmp_path, monkeypatch):
    """This test's own settings file: save_roles writes here, never the host's."""
    p = tmp_path / "config.yaml"
    monkeypatch.setenv("PLANGRAPH_CONFIG", str(p))
    monkeypatch.delenv("PLANGRAPH_AGENT_PROFILE", raising=False)
    return p


def row(name="builder", profile="builder", **extra):
    d = {"name": name, "purpose": f"Does the {name} work.",
         "carrier": {"kind": "hermes", "profile": profile}}
    d.update(extra)
    return d


def roles_in_play():
    """The builder plus a 'designer' row: the builder takes up to L, designer up to M."""
    settings.save_roles([row("builder"), row("designer", profile="plangraph-designer", max_size="M")])


def plan_of(tmp_path, body):
    """A plan whose body is `body`, so a test can state the sections it cares about."""
    return make_plan(tmp_path, "---\ntype: plan\nproject: Demo\n---\n# P\n\n" + body)


def task(nid="t", **fields):
    """One task section: a heading, `id::`, `who:: builder` and the fields the test names."""
    lines = [f"## {nid.title()}", f"id:: {nid}", "who:: builder"]
    lines += [f"{k}:: {v}" for k, v in fields.items()]
    lines += ["", "Do it.", ""]
    return "\n".join(lines)


def canonical(checks):
    """A check list as plain tuples: what the owner reads, independent of dict identity."""
    return [(c["code"], c["severity"], c["node"], c["msg"]) for c in checks]


# ---------------------------------------------------------------- a plan with no roles
# No `role::` line anywhere: the plan the check must leave exactly as it was. The tasks carry
# sizes (M and L) and the kinds that already have checks, so a role warning leaking onto a
# roleless task would show up here.
ROLELESS = """---
type: plan
project: Demo
---
# Demo

## Sketch
id:: sketch
size:: M
who:: builder

Draw it.

## Build it
id:: build
size:: L
needs:: sketch
who:: builder
accept:: run: true

Write the code.

## Note it
id:: note
size:: S
who:: builder
accept:: the docs read well

## Choose it
id:: choose
kind:: decision
size:: S
accept:: you: pick one

Option A or B.
"""

# What `analysis.analyse` said about ROLELESS before the role checks existed, captured at the
# branch's base commit (8679cec). A plan with no `role::` lines still prints exactly this.
STORED_CHECKS = [
    ("no-acceptance", "warn", "sketch",
     "No accept:: line. A worker can't know when it's done."),
    ("oversized", "warn", "build",
     "Size L task: too big for one builder. Split it into smaller tasks before sending it."),
    ("heavy-critical", "warn", "build",
     "Large node on the critical path: splitting it shortens the whole plan."),
    ("prose-accept", "warn", "note",
     "'the docs read well' is only a note: no test or script can check it. Turn it into a run: or "
     "screen: line, or start it with you: if you will check it yourself."),
    ("decision-unowned", "warn", "choose",
     "Decision without owner:: nobody is on the hook to make it."),
]


def test_a_plan_with_no_roles_produces_the_checks_it_always_did(cfg, tmp_path):
    """The brief's adversarial case, against the fixture's stored pre-change output."""
    roles_in_play()
    plan = make_plan(tmp_path, ROLELESS)
    assert canonical(analysis.analyse(plan).checks) == STORED_CHECKS
    assert role_problems(plan) == []


def test_a_plan_with_no_roles_is_not_judged_by_the_builders_own_size(cfg, tmp_path):
    """A builder row taking only S does not judge a plan that names no role: today's limits hold."""
    settings.save_roles([row("builder", max_size="S")])
    plan = make_plan(tmp_path, ROLELESS)          # holds an L task
    assert canonical(analysis.analyse(plan).checks) == STORED_CHECKS
    assert role_problems(plan) == []


def test_a_task_with_no_role_line_is_never_judged(cfg, tmp_path):
    """Even an XL task: with no `role::` line it keeps today's plan-level size limits."""
    settings.save_roles([row("builder", max_size="S")])
    assert role_problems(plan_of(tmp_path, task("t", size="XL"))) == []


# ---------------------------------------------------------------- unknown-role

def test_an_unknown_role_says_the_builder_builds_it(cfg, tmp_path):
    roles_in_play()
    got = role_problems(plan_of(tmp_path, task("sketch", size="S", role="ghost")))
    assert [p["code"] for p in got] == ["unknown-role"]
    assert got[0]["node"] == "sketch"
    assert got[0]["severity"] == "warn"
    assert "unknown role 'ghost'" in got[0]["msg"]
    assert "built by the builder" in got[0]["msg"]      # what happens instead, in role_for's words


def test_a_role_removed_from_settings_reads_as_unknown(cfg, tmp_path):
    """The brief's other adversarial case: the plan was written while the role existed."""
    roles_in_play()
    plan = plan_of(tmp_path, task("sketch", size="S", role="designer"))
    assert role_problems(plan) == []                    # the role is there: the plan is fine
    settings.save_roles([row("builder")])               # the owner removes it from Settings > Roles
    got = role_problems(plan)
    assert [p["code"] for p in got] == ["unknown-role"]
    assert "unknown role 'designer'" in got[0]["msg"]
    assert "built by the builder" in got[0]["msg"]


def test_a_role_that_is_there_is_quiet(cfg, tmp_path):
    roles_in_play()
    assert role_problems(plan_of(tmp_path, task("t", size="S", role="designer"))) == []


def test_the_role_name_is_read_stripped_and_lower_cased(cfg, tmp_path):
    """`role:: Designer ` finds the 'designer' row: the check reads the name as role_for does."""
    roles_in_play()
    assert role_problems(plan_of(tmp_path, task("t", size="M", role=" Designer "))) == []


@pytest.mark.parametrize("name", ["reviewer", "reviewer_light", "planner", "spec_writer"])
def test_a_fixed_role_name_is_not_a_role_a_task_can_be_built_by(cfg, tmp_path, name):
    """Only build roles are rows (the role decision), so a fixed name reads as unknown."""
    roles_in_play()
    got = role_problems(plan_of(tmp_path, task("t", size="S", role=name)))
    assert [p["code"] for p in got] == ["unknown-role"]
    assert f"unknown role '{name}'" in got[0]["msg"]


def test_an_unknown_role_is_not_also_judged_on_size(cfg, tmp_path):
    """One warning per task: the size is judged once the role exists."""
    roles_in_play()
    got = role_problems(plan_of(tmp_path, task("t", size="XL", role="ghost")))
    assert [p["code"] for p in got] == ["unknown-role"]


# ---------------------------------------------------------------- role-too-big

@pytest.mark.parametrize("size,code", [("S", None), ("M", None), ("L", "role-too-big"),
                                       ("XL", "role-too-big")])
def test_the_size_is_compared_with_the_roles_max_size(cfg, tmp_path, size, code):
    """designer takes up to M: M is fine, L and XL are above it, S is below."""
    roles_in_play()
    got = role_problems(plan_of(tmp_path, task("t", size=size, role="designer")))
    assert [p["code"] for p in got] == ([code] if code else [])


def test_a_size_below_the_roles_max_size_is_quiet(cfg, tmp_path):
    """XS sits below S on the repo's size scale (model.SIZE_WEIGHT), so a role taking S takes it."""
    settings.save_roles([row("builder"), row("small", max_size="S")])
    assert role_problems(plan_of(tmp_path, task("t", size="XS", role="small"))) == []


def test_the_size_warning_names_the_size_and_the_roles_max_size(cfg, tmp_path):
    roles_in_play()
    got = role_problems(plan_of(tmp_path, task("t", size="L", role="designer")))
    assert [p["code"] for p in got] == ["role-too-big"]
    assert "size L" in got[0]["msg"]
    assert "max size M" in got[0]["msg"]
    assert "designer" in got[0]["msg"]


def test_a_task_with_no_size_line_is_quiet(cfg, tmp_path):
    """Nothing to compare: a task that names no size:: gets no size warning."""
    settings.save_roles([row("builder"), row("small", max_size="S")])
    assert role_problems(plan_of(tmp_path, task("t", role="small"))) == []


# ---------------------------------------------------------------- which nodes are judged

def test_finished_work_is_not_judged(cfg, tmp_path):
    roles_in_play()
    body = task("shipped", size="XL", role="ghost", status="done")
    assert role_problems(plan_of(tmp_path, body)) == []


def test_a_section_is_not_judged(cfg, tmp_path):
    """Only leaves: a section carrying `role::` says nothing about one task's build."""
    roles_in_play()
    body = ("## Group\nid:: group\nrole:: ghost\nsize:: XL\n\n"
            "### Do it\nid:: t\nwho:: builder\nsize:: XL\nrole:: ghost\naccept:: run: true\n\n"
            "Do it.\n")
    assert [p["node"] for p in role_problems(plan_of(tmp_path, body))] == ["t"]


@pytest.mark.parametrize("kind", ["decision", "gate", "milestone", "research"])
def test_a_kind_the_engine_never_builds_is_not_judged(cfg, tmp_path, kind):
    """A decision is the owner's and a research task the researcher's: no builder, no role."""
    roles_in_play()
    got = role_problems(plan_of(tmp_path, task("t", kind=kind, size="XL", role="ghost")))
    assert got == []


# ---------------------------------------------------------------- the shape of the answer

def test_the_warning_has_the_shape_the_other_checks_use(cfg, tmp_path):
    roles_in_play()
    got = role_problems(plan_of(tmp_path, task("t", size="XL", role="ghost")))
    assert set(got[0]) == {"code", "severity", "node", "msg"}


def test_one_node_can_be_judged_by_id(cfg, tmp_path):
    """Dispatch preflight's shape: `role_problems(plan, nid)` judges one task."""
    roles_in_play()
    plan = plan_of(tmp_path, task("a", size="S", role="ghost") + "\n" + task("b", size="S", role="ghost"))
    assert [p["node"] for p in role_problems(plan)] == ["a", "b"]
    assert [p["node"] for p in role_problems(plan, "b")] == ["b"]
    assert role_problems(plan, "nope") == []


def test_a_broken_settings_store_does_not_take_the_plan_check_down(cfg, tmp_path, monkeypatch):
    """roles.validate refuses a bad row; the check says nothing instead of raising."""
    roles_in_play()

    def boom(name):
        raise ValueError("row 2 'designer': max_size must be one of 'S', 'M' or 'L', got 'huge'")

    monkeypatch.setattr(settings, "get_role", boom)
    assert role_problems(plan_of(tmp_path, task("t", size="S", role="designer"))) == []
    assert role_problems(plan_of(tmp_path, task("t", size="S", role="ghost"))) == []
