"""An unlinked section is an island.

A top-level section (depth 2 under the plan root) with open work but no needs:: edge
between any of its nodes and any node outside it, in either direction, is an island:
its cards dispatch with no dependency on — or from — the rest of the plan.
`checks.island_problems` returns one warn per island section, naming the section and
suggesting `plangraph relink <plan> <section>`.

Exemptions (per brief): `island:: yes` on the section (a deliberate separate concern),
plans with a single top-level section, and sections with only done/dropped leaves.
Adversarial (per brief): a section whose only outside link is a done node's edge still
counts as linked — the edge exists, so the section is tied in, in either direction.
"""
from plangraph.checks import island_problems
from plangraph.model import load_plan


def make_plan(tmp_path, text):
    v = tmp_path / "vault"
    v.mkdir(exist_ok=True)
    (v / "Plan.md").write_text(text)
    return load_plan(v, "Plan.md")


# Three sections: Alpha and Beta are tied (Beta needs Alpha), Gamma touches nothing.
THREE = """
# P

## Alpha
status:: next

## Beta
needs:: alpha

## Gamma
status:: next
"""

# Two sections, no edge between them: both are islands, each judged on its own border.
TWO_FREE = """
# P

## Alpha
status:: next

## Beta
status:: next
"""

SINGLE = """
# P

## Alpha
status:: next
"""

# Alpha's only outside link is a DONE child's needs: the sections are still tied in.
DONE_LINK_IN = """
# P

## Alpha

### Paid
status:: done
needs:: beta

### Now
status:: next

## Beta
status:: next
"""

# The other direction: Beta's only outside link is a done node's needs pointing into Alpha.
DONE_LINK_OUT = """
# P

## Alpha
status:: next

## Beta
status:: next

### Done
status:: done
needs:: alpha
"""

# Alpha's leaves are all done/dropped (no open work): it never warns, even unlinked.
ALL_DONE = """
# P

## Alpha

### A1
status:: done

### A2
status:: dropped

## Beta
status:: next
"""

ALL_DONE_ALL = """
# P

## Alpha
status:: done

## Beta
status:: dropped
"""

# island:: yes exempts Alpha; Beta is still an island.
ISLAND_YES = """
# P

## Alpha
island:: yes
status:: next

## Beta
status:: next
"""

# island:: no is not an exemption: both sections are islands.
ISLAND_NO = """
# P

## Alpha
island:: no
status:: next

## Beta
status:: next
"""

# A link from the section node itself, and one from a deep child via wikilink: linked.
DEEP_LINK = """
# P

## Alpha
needs:: beta

### Work
status:: next

#### Dig
status:: next
needs:: [[#Beta]]

## Beta
status:: next
"""


# ---------------------------------------------------------------- the island warning

def test_unlinked_section_warns(tmp_path):
    got = island_problems(make_plan(tmp_path, THREE))
    assert [p["node"] for p in got] == ["gamma"]
    assert got[0]["code"] == "island"
    assert got[0]["severity"] == "warn"


def test_linked_sections_stay_quiet(tmp_path):
    # alpha and beta share an edge; only gamma is an island
    got = island_problems(make_plan(tmp_path, THREE))
    assert all(p["node"] not in ("alpha", "beta") for p in got)


def test_unlinked_pair_warns_twice(tmp_path):
    # no edge crosses either border, so both sections are islands
    got = island_problems(make_plan(tmp_path, TWO_FREE))
    assert [p["node"] for p in got] == ["alpha", "beta"]


def test_single_section_never_warns(tmp_path):
    assert island_problems(make_plan(tmp_path, SINGLE)) == []


def test_done_node_link_in_still_counts(tmp_path):
    # without the done Paid node's needs, both sections would warn
    got = island_problems(make_plan(tmp_path, DONE_LINK_IN))
    assert got == []


def test_done_node_link_out_still_counts(tmp_path):
    # the other direction: a done node OUTSIDE the section links into it
    got = island_problems(make_plan(tmp_path, DONE_LINK_OUT))
    assert got == []


def test_done_only_section_never_warns(tmp_path):
    # Alpha has no open leaves: quiet even though nothing links it
    got = island_problems(make_plan(tmp_path, ALL_DONE))
    assert [p["node"] for p in got] == ["beta"]


def test_all_done_plan_never_warns(tmp_path):
    assert island_problems(make_plan(tmp_path, ALL_DONE_ALL)) == []


def test_island_yes_exempts(tmp_path):
    got = island_problems(make_plan(tmp_path, ISLAND_YES))
    assert [p["node"] for p in got] == ["beta"]


def test_island_no_is_no_exemption(tmp_path):
    got = island_problems(make_plan(tmp_path, ISLAND_NO))
    assert [p["node"] for p in got] == ["alpha", "beta"]


def test_island_truthy_values_exempt(tmp_path):
    for val in ("true", "1", "YES"):
        text = f"# P\n\n## Alpha\nisland:: {val}\nstatus:: next\n\n## Beta\nstatus:: next\n"
        got = island_problems(make_plan(tmp_path, text))
        assert [p["node"] for p in got] == ["beta"], val


def test_link_from_section_node_and_deep_child_counts(tmp_path):
    # needs:: on the section heading itself, and a wikilink need two levels down
    assert island_problems(make_plan(tmp_path, DEEP_LINK)) == []


def test_message_names_section_and_suggests_relink(tmp_path):
    got = island_problems(make_plan(tmp_path, THREE))
    msg = got[0]["msg"]
    assert "Gamma" in msg            # names the section
    assert "plangraph relink" in msg  # suggests the fix
    assert "Plan.md" in msg          # the <plan> argument
    assert "gamma" in msg            # the <section> argument (the section id)
    assert "island:: yes" in msg      # offers the deliberate-separate-concern out
