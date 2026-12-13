"""Resolving a task's role: `role::` names a row of Settings > Roles, and a builder task builds on its profile.

role_for reads the node's `role::` stripped and lower-cased, so `role:: Designer ` finds the 'designer' row.
A name no row carries -- one the owner has since removed, or one that is not a build role at all (reviewer,
planner) -- gives the builder plus a plain-words warning, and the plan's own `builder:` frontmatter keeps the
last word over the builder's settings profile. agent_tasks.profile_for takes the role's carrier profile for
builder tasks only: a task whose who:: is you, agent or researcher ignores `role::`.

The parser is untouched: model.py already reads unknown fields generically, so a plan file carrying `role::`
is read by load_plan like any other field.
"""
import pytest

from plangraph import agent_tasks, settings
from plangraph.model import Node, load_plan
from plangraph.roles import BUILDER, Role, carrier_profile, role_for

PLAN = "Proj/Plan.md"
BODY = """# Proj

Move the home network to the new house without losing DNS.

## Sketch the screens
id:: sketch
who:: builder
role:: Designer 

Draw the new screens.

## Build it
id:: code
who:: builder

## Build the docs
id:: docs
who:: builder
role:: docs

## Look it up
id:: nbn
kind:: research
role:: designer

How long does a transfer take?

## Ask about it
id:: ask
who:: agent
role:: designer
"""


@pytest.fixture()
def cfg(tmp_path, monkeypatch):
    """This test's own settings file: save_roles writes here, never the host's."""
    p = tmp_path / "config.yaml"
    monkeypatch.setenv("PLANGRAPH_CONFIG", str(p))
    monkeypatch.delenv("PLANGRAPH_AGENT_PROFILE", raising=False)
    return p


def row(name="builder", profile="builder", **extra):
    d = {"name": name, "purpose": f"Does the {name} work.", "carrier": {"kind": "hermes", "profile": profile}}
    d.update(extra)
    return d


def roles_in_play():
    """The builder plus the two roles the plan's tasks name."""
    settings.save_roles([row("builder", profile="from-the-list"),
                         row("designer", profile="plangraph-designer"),
                         row("docs", profile="plangraph-docs")])


def named(name: str) -> Role:
    """settings.get_role, with the missing-row case failing the test instead of the attribute access."""
    r = settings.get_role(name)
    assert r is not None, name
    return r


def task(role=None, nid="t"):
    """A real Node, read through node.f('role') the way the engine reads it."""
    return Node(id=nid, title="Do it", level=2, file=PLAN, line=0, end=1, body_end=1,
                fields={"role": [role]} if role is not None else {})


def plan_in(root, builder=None):
    """A plan file with `role::` lines in it, loaded the way the engine loads one."""
    head = "---\ntype: plan\nproject: Proj\n" + (f"builder: {builder}\n" if builder else "") + "---\n"
    (root / "Proj").mkdir(exist_ok=True)
    (root / PLAN).write_text(head + BODY)
    return load_plan(root, PLAN)


# ---- role_for: what the plan's role:: names ---------------------------------------------------------

def test_a_task_with_no_role_is_built_by_the_builder(cfg):
    roles_in_play()
    role, warning = role_for({}, task())
    assert (role.name, warning) == (BUILDER, None)
    assert carrier_profile(role) == "from-the-list"          # the builder row of Settings > Roles


def test_a_known_role_resolves_to_that_row(cfg):
    roles_in_play()
    role, warning = role_for({}, task("docs"))
    assert (role.name, warning) == ("docs", None)
    assert carrier_profile(role) == "plangraph-docs"


def test_the_role_name_is_read_stripped_and_lower_cased(cfg):
    """The adversarial case: `role:: Designer ` (capital letter, trailing space) is the 'designer' row."""
    roles_in_play()
    role, warning = role_for({}, task("  Designer "))
    assert (role.name, warning) == ("designer", None)
    assert carrier_profile(role) == "plangraph-designer"


@pytest.mark.parametrize("written", ["", "   ", BUILDER, " Builder "])
def test_a_task_naming_no_role_other_than_the_builder_gets_the_builder(cfg, written):
    roles_in_play()
    role, warning = role_for({}, task(written))
    assert (role.name, warning) == (BUILDER, None)
    assert carrier_profile(role) == "from-the-list"


def test_role_for_reads_the_settings_live(cfg):
    roles_in_play()
    assert carrier_profile(role_for({}, task("designer"))[0]) == "plangraph-designer"
    settings.save_roles([row("builder", profile="from-the-list"), row("designer", profile="renamed")])
    assert carrier_profile(role_for({}, task("designer"))[0]) == "renamed"


def test_with_no_settings_at_all_the_builder_is_the_legacy_one(cfg):
    role, warning = role_for({}, task())
    assert (role.name, warning, carrier_profile(role)) == (BUILDER, None, "builder")


# ---- role_for: a name nobody has --------------------------------------------------------------------

def test_an_unknown_role_falls_back_to_the_builder_with_a_warning(cfg):
    roles_in_play()
    role, warning = role_for({}, task("ghost"))
    assert role == settings.get_role(BUILDER)
    assert warning == "unknown role 'ghost', built by the builder"


def test_a_removed_role_reads_as_unknown(cfg):
    """The adversarial case: the plan names a role the owner has since taken out of Settings > Roles."""
    roles_in_play()
    assert role_for({}, task("designer"))[1] is None
    settings.save_roles([row("builder", profile="from-the-list")])
    role, warning = role_for({}, task("designer"))
    assert role.name == BUILDER
    assert warning == "unknown role 'designer', built by the builder"


@pytest.mark.parametrize("name", ["reviewer", "reviewer_light", "planner", "spec_writer", "researcher"])
def test_a_fixed_role_is_not_a_role_a_task_can_be_built_by(cfg, name):
    """Only build roles are rows (the role decision), so these names are not rows and fall back."""
    roles_in_play()
    role, warning = role_for({}, task(name))
    assert role.name == BUILDER
    assert warning == f"unknown role '{name}', built by the builder"


def test_the_warning_names_the_role_the_way_it_was_resolved(cfg):
    roles_in_play()
    assert role_for({}, task("  Ghost  "))[1] == "unknown role 'ghost', built by the builder"


def test_a_settings_store_with_no_builder_row_still_gives_a_builder(cfg, monkeypatch):
    """roles.validate refuses a list without the builder, so this only guards a hand-broken store."""
    monkeypatch.setattr(settings, "get_role", lambda name: None)
    settings.save({"roles.builder": "legacy-builder"})
    role, warning = role_for({}, task())
    assert (role.name, warning, carrier_profile(role)) == (BUILDER, None, "legacy-builder")


# ---- role_for: the plan's own builder: frontmatter ---------------------------------------------------

def test_the_plan_frontmatter_still_decides_the_builders_profile(cfg):
    """The adversarial case: a plan whose frontmatter sets the builder to X still gets X for tasks with no role."""
    roles_in_play()
    role, warning = role_for({"builder": "from-the-plan"}, task())
    assert (role.name, warning) == (BUILDER, None)
    assert carrier_profile(role) == "from-the-plan"


def test_the_plan_frontmatter_keeps_the_builders_other_row_fields(cfg):
    roles_in_play()
    settings.save_roles([row("builder", profile="from-the-list", parallel=4, max_size="S",
                             vision=True, dollar_limit=2.5)])
    role = role_for({"builder": "from-the-plan"}, task())[0]
    assert carrier_profile(role) == "from-the-plan"
    assert (role.parallel, role.max_size, role.vision, role.dollar_limit) == (4, "S", True, 2.5)
    assert role.purpose == named(BUILDER).purpose


@pytest.mark.parametrize("meta", [{}, {"builder": ""}, {"builder": "   "}, {"builder": None}])
def test_a_plan_that_names_no_builder_leaves_the_builder_row_alone(cfg, meta):
    roles_in_play()
    assert carrier_profile(role_for(meta, task())[0]) == "from-the-list"


def test_the_plan_override_does_not_reach_a_role_the_owner_added(cfg):
    roles_in_play()
    assert carrier_profile(role_for({"builder": "from-the-plan"}, task("designer"))[0]) == "plangraph-designer"


# ---- agent_tasks.profile_for: a builder task builds on its role's profile ----------------------------

def test_a_builder_task_builds_on_its_roles_profile(cfg, tmp_path):
    roles_in_play()
    plan = plan_in(tmp_path)
    assert agent_tasks.profile_for(plan, "builder", plan.nodes["sketch"]) == "plangraph-designer"
    assert agent_tasks.profile_for(plan, "builder", plan.nodes["docs"]) == "plangraph-docs"
    assert agent_tasks.profile_for(plan, "builder", plan.nodes["code"]) == "from-the-list"


def test_the_plan_frontmatter_still_wins_for_the_builder(cfg, tmp_path):
    roles_in_play()
    plan = plan_in(tmp_path, builder="from-the-plan")
    assert agent_tasks.profile_for(plan, "builder", plan.nodes["code"]) == "from-the-plan"
    assert agent_tasks.profile_for(plan, "builder", plan.nodes["sketch"]) == "plangraph-designer"


def test_a_settings_file_from_the_previous_release_builds_with_its_builder(cfg, tmp_path):
    settings.save({"roles.builder": "legacy-builder"})
    plan = plan_in(tmp_path)
    assert agent_tasks.profile_for(plan, "builder", plan.nodes["code"]) == "legacy-builder"


def test_a_task_whose_who_is_not_the_builder_ignores_its_role(cfg, tmp_path):
    roles_in_play()
    plan = plan_in(tmp_path)
    ask, nbn = plan.nodes["ask"], plan.nodes["nbn"]
    assert agent_tasks.effective_who(plan, ask) == "agent"
    assert agent_tasks.effective_who(plan, nbn) == "researcher"
    assert agent_tasks.profile_for(plan, "agent", ask) == ""                        # not the designer
    assert agent_tasks.profile_for(plan, "researcher", nbn) == agent_tasks.RESEARCHER_DEFAULT


def test_a_builder_caller_with_no_node_keeps_the_profile_it_always_got(cfg, tmp_path):
    """Only a node brings `role::` in: the node-less callers are untouched."""
    roles_in_play()
    plan = plan_in(tmp_path)
    assert agent_tasks.profile_for(plan, "builder") == ""


def test_the_parser_needs_no_change_to_carry_a_role(cfg, tmp_path):
    roles_in_play()
    plan = plan_in(tmp_path)
    assert plan.nodes["sketch"].f("role").strip().lower() == "designer"     # read generically, like any field
    assert agent_tasks.profile_for(plan, "builder", plan.nodes["sketch"]) == "plangraph-designer"
