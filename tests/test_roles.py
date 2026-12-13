"""The role registry: settings rows become validated Role objects, or ValueError names the bad row.

The two adversarial cases the plan node names are pinned here: two rows with the same name make
validate raise naming the second one, and a carrier that is not a Hermes profile makes
carrier_profile raise instead of handing back a profile. The rest of the file pins the validation
rules (name shape, the who:: words, builder presence, parallel, dollar_limit, max_size, vision), the
first-bad-row naming, that a role is frozen, and the card-snapshot round trip.
"""
from dataclasses import FrozenInstanceError

import pytest

from plangraph.roles import Role, carrier_profile, from_dict, to_dict, validate

HERMES = {"kind": "hermes", "profile": "plangraph-builder"}


def row(name="builder", purpose="Builds code in a repo through the factory.", carrier=None, **extra):
    d = {"name": name, "purpose": purpose, "carrier": dict(carrier) if carrier else dict(HERMES)}
    d.update(extra)
    return d


def with_builder(*others):
    return [row("builder"), *others]


# ---- the happy path --------------------------------------------------------------


def test_valid_rows_become_roles_with_the_documented_defaults():
    roles = validate(with_builder(row("docs", purpose="Writes the docs.", parallel=4,
                                      max_size="S", vision=True, dollar_limit=2.5)))
    builder, docs = roles
    assert builder.name == "builder"
    assert (builder.parallel, builder.max_size, builder.vision, builder.dollar_limit) == (1, "L", False, None)
    assert (docs.name, docs.purpose, docs.parallel, docs.max_size, docs.vision, docs.dollar_limit) == \
        ("docs", "Writes the docs.", 4, "S", True, 2.5)
    assert carrier_profile(docs) == "plangraph-builder"


def test_roles_come_back_in_the_row_order():
    roles = validate(with_builder(row("alpha"), row("beta")))
    assert [r.name for r in roles] == ["builder", "alpha", "beta"]


def test_builder_alone_is_a_valid_registry():
    assert [r.name for r in validate([row("builder")])] == ["builder"]


def test_a_role_is_frozen():
    role = validate([row("builder")])[0]
    with pytest.raises(FrozenInstanceError):
        role.name = "other"  # type: ignore[invalid-assignment]


def test_validate_copies_the_carrier_so_a_later_row_edit_cannot_change_the_role():
    r = row("docs", purpose="Writes the docs.")
    roles = validate(with_builder(r))
    r["carrier"]["kind"] = "openclaw"     # the settings row changes after validation
    assert roles[1].carrier["kind"] == "hermes"
    assert carrier_profile(roles[1]) == "plangraph-builder"


# ---- adversarial: duplicate names name the second row -----------------------------


def test_two_rows_with_the_same_name_raise_naming_the_second():
    rows = [row("builder"), row("alpha"), row("alpha")]
    with pytest.raises(ValueError) as excinfo:
        validate(rows)
    msg = str(excinfo.value)
    assert "row 3" in msg, msg        # the second of the two is named
    assert "alpha" in msg, msg
    assert "row 2" in msg, msg        # and where the first was seen


def test_the_error_names_the_first_bad_row_only():
    rows = [row("builder"), row("alpha"), row("beta", parallel=99), row("gamma", dollar_limit=0)]
    with pytest.raises(ValueError) as excinfo:
        validate(rows)
    msg = str(excinfo.value)
    assert "row 3" in msg and "beta" in msg, msg
    assert "gamma" not in msg, msg


# ---- adversarial: a carrier that is not hermes raises in carrier_profile ----------


def test_a_carrier_that_is_not_hermes_raises_instead_of_returning_a_profile():
    role = Role(name="ghost", purpose="Runs elsewhere.", carrier={"kind": "openclaw", "profile": "ghost-1"})
    with pytest.raises(ValueError) as excinfo:
        carrier_profile(role)
    assert "openclaw" in str(excinfo.value)


def test_a_row_with_a_foreign_carrier_passes_validation_and_raises_at_carrier_profile():
    roles = validate(with_builder(row("ghost", carrier={"kind": "claude-code", "profile": "ghost"})))
    assert roles[1].name == "ghost"          # validate does not police the carrier kind
    with pytest.raises(ValueError):
        carrier_profile(roles[1])


def test_carrier_profile_returns_the_hermes_profile():
    role = Role(name="builder", purpose="x", carrier={"kind": "hermes", "profile": "plangraph-builder"})
    assert carrier_profile(role) == "plangraph-builder"


def test_a_hermes_carrier_without_a_profile_raises():
    with pytest.raises(ValueError):
        carrier_profile(Role(name="x", purpose="x", carrier={"kind": "hermes"}))


# ---- the name rules ----------------------------------------------------------------


@pytest.mark.parametrize("bad", ["Builder", "9 lives", "-start", "a" * 33, "under_score", "with space", "", None])
def test_names_outside_the_pattern_raise(bad):
    with pytest.raises(ValueError) as excinfo:
        validate(with_builder(row(bad)))
    assert "row 2" in str(excinfo.value)


def test_a_32_character_name_is_allowed():
    name = "a" + "b" * 31
    assert validate(with_builder(row(name)))[1].name == name


@pytest.mark.parametrize("word", ["you", "agent", "researcher"])
def test_who_words_are_not_role_names(word):
    with pytest.raises(ValueError) as excinfo:
        validate(with_builder(row(word)))
    msg = str(excinfo.value)
    assert word in msg and "row 2" in msg, msg


def test_a_row_without_a_name_raises():
    r = row("x")
    del r["name"]
    with pytest.raises(ValueError) as excinfo:
        validate(with_builder(r))
    assert "name is required" in str(excinfo.value)


# ---- builder is always present ------------------------------------------------------


@pytest.mark.parametrize("rows", [[], [row("alpha")], [row("alpha"), row("beta")]])
def test_a_list_without_builder_raises(rows):
    with pytest.raises(ValueError) as excinfo:
        validate(rows)
    assert "builder" in str(excinfo.value)


# ---- parallel, dollar_limit, max_size, vision, purpose, shape -----------------------


@pytest.mark.parametrize("bad", [0, 33, -1, "4", 2.0, True, None])
def test_parallel_outside_1_to_32_raises(bad):
    with pytest.raises(ValueError) as excinfo:
        validate(with_builder(row("x", parallel=bad)))
    assert "parallel" in str(excinfo.value)


@pytest.mark.parametrize("ok", [1, 32])
def test_parallel_at_the_edges_is_allowed(ok):
    assert validate(with_builder(row("x", parallel=ok)))[1].parallel == ok


# NaN fails every comparison (and json.loads produces it), and an infinite limit is just no
# limit, which None already says: both must be rejected, not stored.
@pytest.mark.parametrize("bad", [0, -1, -0.5, "5", True, float("nan"), float("inf")])
def test_dollar_limit_must_be_above_0_or_none(bad):
    with pytest.raises(ValueError) as excinfo:
        validate(with_builder(row("x", dollar_limit=bad)))
    assert "dollar_limit" in str(excinfo.value)


def test_dollar_limit_none_is_allowed():
    assert validate(with_builder(row("x", dollar_limit=None)))[1].dollar_limit is None


@pytest.mark.parametrize("bad", ["xl", "XL", "medium", ""])
def test_max_size_must_be_s_m_or_l(bad):
    with pytest.raises(ValueError) as excinfo:
        validate(with_builder(row("x", max_size=bad)))
    assert "max_size" in str(excinfo.value)


def test_vision_must_be_a_boolean():
    with pytest.raises(ValueError) as excinfo:
        validate(with_builder(row("x", vision="yes")))
    assert "vision" in str(excinfo.value)


def test_a_row_without_a_purpose_raises():
    r = row("x")
    del r["purpose"]
    with pytest.raises(ValueError) as excinfo:
        validate(with_builder(r))
    assert "purpose" in str(excinfo.value)


def test_a_row_that_is_not_a_dict_raises():
    with pytest.raises(ValueError) as excinfo:
        validate([row("builder"), "docs"])  # type: ignore[invalid-argument-type]
    assert "row 2" in str(excinfo.value)


def test_a_row_without_a_carrier_raises():
    r = row("x")
    del r["carrier"]
    with pytest.raises(ValueError) as excinfo:
        validate(with_builder(r))
    assert "carrier" in str(excinfo.value)


# ---- card snapshots ------------------------------------------------------------------


def test_to_dict_and_from_dict_round_trip_for_a_card_snapshot():
    role = validate(with_builder(row("docs", purpose="Writes docs.", parallel=2,
                                     max_size="M", vision=True, dollar_limit=10.0)))[1]
    snap = to_dict(role)
    assert set(snap) == {"name", "purpose", "carrier", "parallel", "max_size", "vision", "dollar_limit"}
    assert from_dict(snap) == role
    snap["carrier"]["profile"] = "changed"     # the snapshot is a copy, not the role's own carrier
    assert role.carrier["profile"] != "changed"


def test_from_dict_fills_the_optional_fields_from_the_role_defaults():
    role = from_dict({"name": "x", "purpose": "p", "carrier": dict(HERMES)})
    assert (role.parallel, role.max_size, role.vision, role.dollar_limit) == (1, "L", False, None)


def test_from_dict_copies_the_carrier_it_is_given():
    d = {"name": "x", "purpose": "p", "carrier": dict(HERMES)}
    role = from_dict(d)
    d["carrier"]["kind"] = "openclaw"     # the snapshot changes after from_dict
    assert role.carrier["kind"] == "hermes"