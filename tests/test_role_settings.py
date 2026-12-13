"""Roles in settings: the `roles.list` rows, and the legacy keys a file with no rows stands for.

`roles.list` is the one setting whose value is a list of objects. It holds the roles a task can be built by --
the builder plus the roles the owner adds -- and settings.py is where the store and the registry meet: the key
is registered in SCHEMA, its rules are roles.validate's, and all_roles()/get_role()/save_roles() read and write
it. planner, reviewer, quick reviewer, plan writer and researcher are NOT rows (the role-registry decision);
they stay the fixed `roles.*` keys.

The two adversarial cases the plan node names are pinned here: a list saved without the builder raises and the
settings file is byte-identical afterwards, and a settings file with no `roles.list` gives a builder whose
profile equals today's settings.role('builder'). The rest of the file pins the schema entry, the live (never
cached) read, the legacy fallback, the name lookup, the canonical row written to the file, and the plain-data
rule that keeps the file writable.
"""
import pytest
import yaml

from plangraph import settings
from plangraph.roles import to_dict, validate


def row(name="builder", purpose="Writes the code for each task.", profile="builder", **extra):
    d = {"name": name, "purpose": purpose, "carrier": {"kind": "hermes", "profile": profile}}
    d.update(extra)
    return d


@pytest.fixture
def cfg(tmp_path, monkeypatch):
    p = tmp_path / "config.yaml"
    monkeypatch.setenv("PLANGRAPH_CONFIG", str(p))
    return p


def named(name: str):
    """get_role, with the missing-role case failing the test instead of the attribute access."""
    r = settings.get_role(name)
    assert r is not None, name
    return r


# ---- the schema entry ----------------------------------------------------------------------------


def test_roles_list_is_a_registered_setting(cfg):
    s = settings.BY_KEY["roles.list"]
    assert s.type == "roles" and s.section == "roles"
    assert s.default == []
    assert s.label and len(s.help) > 15
    assert s.hidden                 # the roles table in Settings > Who does what is its field, not a text box


def test_settings_save_accepts_the_roles_list_key(cfg):
    r = settings.save({"roles.list": [row(), row("docs", purpose="Writes the docs.", profile="plangraph-docs")]})
    assert [c["key"] for c in r["changed"]] == ["roles.list"]
    assert [x["name"] for x in settings.get("roles.list")] == ["builder", "docs"]


def test_a_roles_list_typed_as_text_is_read_as_json(cfg):
    """`plangraph config set roles.list '[...]'` hands coerce a string, as it does for a map setting."""
    settings.save({"roles.list": '[{"name": "builder", "purpose": "p", '
                                 '"carrier": {"kind": "hermes", "profile": "b"}}]'})
    assert [x["name"] for x in settings.get("roles.list")] == ["builder"]


@pytest.mark.parametrize("bad", ["not a list", {"name": "builder"}, 3])
def test_a_value_that_is_not_a_list_of_rows_is_refused(cfg, bad):
    with pytest.raises(ValueError, match="list of role rows"):
        settings.save({"roles.list": bad})


# ---- all_roles: the legacy fallback ----------------------------------------------------------------


def test_a_file_with_no_roles_list_gives_the_builder_today_settings_role_reads(cfg):
    """The adversarial case: a settings file written by the previous release reads unchanged."""
    cfg.write_text("roles:\n  builder: plangraph-builder\n")
    assert settings.role("builder") == "plangraph-builder"
    (builder,) = settings.all_roles()
    assert builder.name == "builder"
    assert builder.carrier == {"kind": "hermes", "profile": settings.role("builder")}
    assert (builder.parallel, builder.max_size, builder.vision, builder.dollar_limit) == (1, "L", False, None)
    assert builder.purpose


def test_with_no_settings_file_at_all_the_builder_is_the_default_one(cfg):
    (builder,) = settings.all_roles()
    assert builder.carrier["profile"] == settings.role("builder") == "builder"


def test_only_build_roles_are_rows(cfg):
    """The other built-ins stay fixed keys (the role-registry decision), not rows."""
    assert [r.name for r in settings.all_roles()] == ["builder"]
    for key in ("roles.reviewer", "roles.reviewer_light", "roles.planner", "roles.spec_writer", "roles.researcher"):
        assert settings.BY_KEY[key].type == "str"
    assert "roles.list" not in {r.name for r in settings.all_roles()}


def test_the_default_list_is_a_copy_so_a_reader_cannot_change_the_schema(cfg):
    got = settings.get("roles.list")
    assert got == []
    got.append(row("docs", profile="d"))
    assert settings.get("roles.list") == []
    assert [r.name for r in settings.all_roles()] == ["builder"]


def test_a_roles_list_in_a_hand_edited_file_that_is_invalid_reads_as_unset(cfg):
    """Every other setting reads a value it cannot use as its default; this one falls back to the legacy keys."""
    cfg.write_text("roles:\n  list:\n    - name: docs\n      purpose: Writes the docs.\n"
                   "      carrier: {kind: hermes, profile: d}\n")
    assert [r.name for r in settings.all_roles()] == ["builder"]        # that list has no builder
    e = {x["key"]: x for x in settings.effective()}
    assert e["roles.list"]["value"] == [] and e["roles.list"]["source"] == "default"


# ---- all_roles: live, and get_role ------------------------------------------------------------------


def test_all_roles_reads_live_and_the_legacy_key_stops_deciding(cfg):
    settings.save({"roles.builder": "legacy-builder"})
    settings.save_roles([row(profile="from-the-list"), row("docs", purpose="Writes the docs.", profile="d")])
    assert [r.name for r in settings.all_roles()] == ["builder", "docs"]      # no cache, no restart
    assert settings.all_roles()[0].carrier["profile"] == "from-the-list"
    assert settings.role("builder") == "legacy-builder"                       # the fixed key keeps its behaviour
    assert settings.role("builder", {"builder": "from-the-plan"}) == "from-the-plan"


def test_get_role_ignores_case_and_whitespace(cfg):
    settings.save_roles([row(), row("docs", purpose="Writes the docs.", profile="d")])
    for q in ("docs", " DOCS ", "Docs"):
        assert named(q).name == "docs"
    assert named("builder").name == "builder"
    assert settings.get_role("reviewer") is None
    assert settings.get_role("") is None


# ---- save_roles -------------------------------------------------------------------------------------


def test_save_roles_writes_the_list_and_returns_none(cfg):
    assert settings.save_roles([row(), row("docs", purpose="Writes the docs.", profile="d")]) is None
    d = yaml.safe_load(cfg.read_text())
    assert [r["name"] for r in d["roles"]["list"]] == ["builder", "docs"]
    assert named("docs").carrier["profile"] == "d"


def test_a_row_round_trips_through_the_file_with_its_optional_fields_filled(cfg):
    rows = [row(), row("docs", purpose="Writes the docs.", profile="plangraph-docs",
                       parallel=4, max_size="S", vision=True, dollar_limit=2.5)]
    settings.save_roles(rows)
    assert settings.get("roles.list") == [to_dict(r) for r in validate(rows)]    # one canonical row shape
    docs = named("docs")
    assert (docs.parallel, docs.max_size, docs.vision, docs.dollar_limit) == (4, "S", True, 2.5)


def test_saving_a_list_without_builder_raises_and_leaves_the_file_byte_identical(cfg):
    """The adversarial case: the builder is always there, so the list is refused and nothing is written."""
    settings.save_roles([row(), row("docs", purpose="Writes the docs.", profile="d")])
    before = cfg.read_bytes()
    with pytest.raises(ValueError, match="builder"):
        settings.save_roles([row("docs", purpose="Writes the docs.", profile="d")])
    assert cfg.read_bytes() == before
    assert [r.name for r in settings.all_roles()] == ["builder", "docs"]


@pytest.mark.parametrize("bad", [
    [row(), row("docs", purpose="Writes the docs.", profile="d", parallel=99)],
    [row(), row("Docs", purpose="Writes the docs.", profile="d")],
    [row(), row("agent", purpose="Writes the docs.", profile="d")],
    [row(), row("docs", purpose="Writes the docs.", profile="d", dollar_limit=0)],
    [row(), "docs"],
])
def test_a_bad_row_anywhere_writes_nothing(cfg, bad):
    settings.save_roles([row()])
    before = cfg.read_bytes()
    with pytest.raises(ValueError):
        settings.save_roles(bad)
    assert cfg.read_bytes() == before


def test_save_roles_refuses_a_row_that_is_not_plain_data(cfg):
    """The file holds text, numbers, true/false, lists and tables: a row carrying anything else is refused
    here, with the file untouched, rather than when the file is written."""
    settings.save_roles([row()])
    before = cfg.read_bytes()
    weird = row("docs", purpose="Writes the docs.", profile="d",
                carrier={"kind": "hermes", "profile": "d", "tags": {"a", "b"}})
    with pytest.raises(ValueError, match="plain"):
        settings.save_roles([row(), weird])
    assert cfg.read_bytes() == before


def test_clearing_roles_list_goes_back_to_the_legacy_keys(cfg):
    settings.save_roles([row(), row("docs", purpose="Writes the docs.", profile="d")])
    settings.save({"roles.list": None})
    assert "roles" not in (yaml.safe_load(cfg.read_text()) or {})
    assert [r.name for r in settings.all_roles()] == ["builder"]
