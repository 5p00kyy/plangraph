"""plangraph relink <plan> <section>: suggest links for a new or merged section.

The evidence is in the plan itself: rule 1 (hard) the target's `new::` creates a file the
leaf's `code::` names; rule 2 (soft) both name the same existing file and the target is
earlier in the critical path or already active; rule 3 the leaf's body names the target's id
or title. Inside-section links are the author's (never proposed), a link that would close a
cycle is dropped and reported (never proposed), rule 2 never targets done/dropped nodes, and a
link the leaf already has is never proposed. With --propose the ops go out as ONE proposal
(actor `relink`) through the proposals store — the plan file itself is never written.
"""
import json
import re
import sys

import pytest


def _purge_foreign_site_packages() -> None:
    # Same guard as the other CLI tests: a gate run can leak another Python version's
    # site-packages onto sys.path, and a foreign pydantic_core then shadows the venv's
    # with an ABI ImportError on `from plangraph import cli` — a false regression.
    own = f"python{sys.version_info[0]}.{sys.version_info[1]}"
    for entry in list(sys.path):
        if "site-packages" not in entry:
            continue
        m = re.search(r"python\d+\.\d+", entry)
        if m and m.group(0) != own:
            sys.path.remove(entry)


_purge_foreign_site_packages()

from plangraph import cli, journal, service  # noqa: E402
from plangraph.model import load_plan  # noqa: E402

PLAN = "relink.md"


@pytest.fixture()
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(service, "VAULT", tmp_path)
    monkeypatch.setenv("PLANGRAPH_JOURNAL_DIR", str(tmp_path / "journal"))
    journal.last_error = None
    return tmp_path


def write_plan(env, body):
    """Write the plan body (with the repo's files it names) into the scratch vault."""
    repo = env / "repo"
    (repo / "src").mkdir(parents=True)
    (repo / "src" / "engine.py").write_text("ENGINE = 1\n")
    (repo / "src" / "theme.ts").write_text("export const THEME = 1\n")
    (env / PLAN).write_text(body.replace("{repo}", str(repo)))
    return load_plan(service.VAULT, PLAN)


def run(capsys, *argv):
    code = cli.main(list(argv))
    cap = capsys.readouterr()
    assert "Traceback" not in cap.out + cap.err
    return code, cap.out.strip()


# ---- the rule plans ----------------------------------------------------------

RULE1 = """---
type: plan
repo: {repo}
---
# Relink

## Theme
id:: theme
new:: src/theme.ts

## Section
id:: section
### Leaf
id:: leaf
code:: src/theme.ts
"""

RULE2_CRITICAL = """---
type: plan
repo: {repo}
---
# Relink

## Setup
id:: setup
code:: src/engine.py

## Bridge
id:: bridge
needs:: setup
code:: src/engine.py

## Section
id:: section
### Leaf
id:: leaf
needs:: bridge
code:: src/engine.py
"""

RULE2_ACTIVE = """---
type: plan
repo: {repo}
---
# Relink

## Theme
id:: theme
status:: active
code:: src/theme.ts

## Section
id:: section
### Leaf
id:: leaf
code:: src/theme.ts
"""

RULE3 = """---
type: plan
repo: {repo}
---
# Relink

## Dark Mode
id:: dark-mode

## Section
id:: section
### Leaf
id:: leaf
Reuse the Dark Mode palette.
"""

RULE3_TITLE_INSIDE_A_WORD = """---
type: plan
repo: {repo}
---
# Relink

## API
id:: api

## Section
id:: section
### Leaf
id:: leaf
Do it rapidly.
"""

CYCLE = """---
type: plan
repo: {repo}
---
# Relink

## Theme
id:: theme
needs:: leaf

## Section
id:: section
### Leaf
id:: leaf
Reuse the Theme here.
"""

ANCESTOR_CYCLE = """---
type: plan
repo: {repo}
---
# Relink

## Base
id:: base
new:: src/theme.ts
### Section
id:: section
#### Leaf
id:: leaf
code:: src/theme.ts
"""

INSIDE = """---
type: plan
repo: {repo}
---
# Relink

## Other
id:: other
status:: active
code:: src/theme.ts

## Section
id:: section
### Leaf A
id:: leaf-a
code:: src/theme.ts
### Leaf B
id:: leaf-b
code:: src/theme.ts
"""

DONE_TARGET = """---
type: plan
repo: {repo}
---
# Relink

## Old
id:: old
status:: done
code:: src/engine.py

## Section
id:: section
### Leaf
id:: leaf
code:: src/engine.py
"""

RULE1_DONE = """---
type: plan
repo: {repo}
---
# Relink

## Old
id:: old
status:: done
new:: src/theme.ts

## Section
id:: section
### Leaf
id:: leaf
code:: src/theme.ts
"""

ALREADY = """---
type: plan
repo: {repo}
---
# Relink

## Theme
id:: theme
status:: active
code:: src/theme.ts

## Section
id:: section
### Leaf
id:: leaf
needs:: theme
code:: src/theme.ts
"""


# ---- relink.suggest: the rules ------------------------------------------------


def test_rule1_hard_link_to_the_node_that_creates_the_file(env):
    plan = write_plan(env, RULE1)
    from plangraph import relink
    ops = relink.suggest(plan, "section")
    assert [(o["op"], o["from"], o["to"]) for o in ops] == [("link", "leaf", "theme")], ops
    assert re.match(r"rule 1 \(hard\).*src/theme\.ts", ops[0]["reason"]), ops[0]["reason"]


def test_rule1_still_proposed_for_a_done_target(env):
    # Only rule 2 is barred from done/dropped targets: the evidence that the target
    # creates a file the leaf names stands on its own.
    plan = write_plan(env, RULE1_DONE)
    from plangraph import relink
    assert relink.suggest(plan, "section")[0]["to"] == "old"


def test_rule2_earlier_in_the_critical_path(env):
    plan = write_plan(env, RULE2_CRITICAL)
    from plangraph import relink
    ops = relink.suggest(plan, "section")
    # leaf -> setup is suggested (setup is earlier in the critical path); the existing
    # leaf -> bridge edge is not re-proposed.
    assert [(o["from"], o["to"]) for o in ops] == [("leaf", "setup")], ops
    assert "rule 2 (soft)" in ops[0]["reason"]
    assert "src/engine.py" in ops[0]["reason"]
    assert "earlier in the critical path" in ops[0]["reason"]


def test_rule2_already_active(env):
    plan = write_plan(env, RULE2_ACTIVE)
    from plangraph import relink
    ops = relink.suggest(plan, "section")
    assert [(o["from"], o["to"]) for o in ops] == [("leaf", "theme")], ops
    assert "already active" in ops[0]["reason"]


def test_rule2_never_to_a_done_target(env):
    plan = write_plan(env, DONE_TARGET)
    from plangraph import relink
    assert relink.suggest(plan, "section") == []


def test_rule3_body_names_the_target(env):
    plan = write_plan(env, RULE3)
    from plangraph import relink
    ops = relink.suggest(plan, "section")
    assert [(o["from"], o["to"]) for o in ops] == [("leaf", "dark-mode")], ops
    assert "rule 3" in ops[0]["reason"]
    assert "Dark Mode" in ops[0]["reason"]


def test_rule3_title_inside_another_word_is_not_a_naming(env):
    # 'API' appears only inside 'rapidly': the body does not name the target, so no link.
    plan = write_plan(env, RULE3_TITLE_INSIDE_A_WORD)
    from plangraph import relink
    assert relink.suggest(plan, "section") == []


def test_no_evidence_no_links(env):
    body = """---
type: plan
repo: {repo}
---
# Relink

## Other
id:: other
code: src/engine.py

## Section
id:: section
### Leaf
id:: leaf
code:: src/theme.ts
"""
    plan = write_plan(env, body)
    from plangraph import relink
    assert relink.suggest(plan, "section") == []


# ---- the adversarial cases ----------------------------------------------------


def test_inside_section_sharing_a_file_gets_no_link_between_them(env):
    plan = write_plan(env, INSIDE)
    from plangraph import relink
    ops = relink.suggest(plan, "section")
    pairs = {(o["from"], o["to"]) for o in ops}
    # Both leaves link out to the active node that shares the file — and no link between
    # the two leaves themselves: inside-section links are the author's.
    assert pairs == {("leaf-a", "other"), ("leaf-b", "other")}, ops


def test_a_cycle_closer_is_dropped_and_reported_not_proposed(env):
    plan = write_plan(env, CYCLE)
    from plangraph import relink
    ops, dropped = relink.examine(plan, "section")
    assert ops == []
    assert [(d["from"], d["to"]) for d in dropped] == [("leaf", "theme")], dropped
    assert "would close a cycle" in dropped[0]["why"]
    # Theme already waits on Leaf (needs:: leaf): the reverse link would loop the needs
    # graph, and the plan's own ops guard would refuse to write it.


def test_a_cycle_closer_on_its_own_branch_is_dropped_too(env):
    # Base sits above the section (section and leaf are its descendants): the link
    # leaf -> base would loop the plan's own branch, and ops' link op would refuse to write it.
    plan = write_plan(env, ANCESTOR_CYCLE)
    from plangraph import relink
    ops, dropped = relink.examine(plan, "section")
    assert ops == []
    assert [(d["from"], d["to"]) for d in dropped] == [("leaf", "base")], dropped
    assert "ancestor" in dropped[0]["why"]


def test_an_already_present_link_is_never_proposed(env):
    plan = write_plan(env, ALREADY)
    from plangraph import relink
    assert relink.suggest(plan, "section") == []
    assert (env / PLAN).read_text().count("needs::") == 1


def test_unknown_section_raises(env):
    write_plan(env, RULE1)
    from plangraph import relink
    plan = load_plan(service.VAULT, PLAN)
    with pytest.raises(ValueError):
        relink.examine(plan, "nope")


# ---- the CLI ------------------------------------------------------------------


def test_relink_prints_the_links_and_writes_nothing(env, capsys):
    write_plan(env, RULE1)
    before = (env / PLAN).read_text()
    code, out = run(capsys, "relink", PLAN, "section")
    assert code == 0
    assert out.startswith("link: leaf -> theme"), out
    assert "rule 1 (hard)" in out
    assert "src/theme.ts" in out
    assert (env / PLAN).read_text() == before
    assert not (env / "journal" / f"{re.sub(r'[^a-z0-9]+', '-', PLAN.lower())}").exists()


def test_relink_json(env, capsys):
    write_plan(env, RULE1)
    code, out = run(capsys, "relink", PLAN, "section", "--json")
    assert code == 0
    d = json.loads(out)
    assert d["section"] == "section"
    assert d["ops"] == [{"op": "link", "from": "leaf", "to": "theme", "reason": d["ops"][0]["reason"]}]
    assert d["dropped"] == []
    assert d["proposal"] is None


def test_relink_cycle_prints_the_drop(env, capsys):
    write_plan(env, CYCLE)
    code, out = run(capsys, "relink", PLAN, "section")
    assert code == 0
    assert "link:" not in out
    assert "dropped: leaf -> theme" in out
    assert "would close a cycle" in out


def test_relink_propose_stores_one_proposal_and_leaves_the_plan_untouched(env, capsys):
    write_plan(env, RULE1)
    before = (env / PLAN).read_text()
    code, out = run(capsys, "relink", PLAN, "section", "--propose")
    assert code == 0
    assert "proposal p1:" in out, out
    assert (env / PLAN).read_text() == before
    store = env / "journal" / "relink-md.proposals.json"
    d = json.loads(store.read_text())
    assert len(d["items"]) == 1
    p = d["items"][0]
    assert p["plan"] == PLAN
    assert p["actor"] == "relink"
    assert p["status"] == "open"
    assert [(o["op"], o["from"], o["to"]) for o in p["ops"]] == [("link", "leaf", "theme")]
    assert "needs:: theme" in p["diff"]


def test_relink_propose_with_nothing_to_propose(env, capsys):
    write_plan(env, DONE_TARGET)
    code, out = run(capsys, "relink", PLAN, "section", "--propose")
    assert code == 0
    assert "nothing to propose" in out
    assert not (env / "journal" / "relink-md.proposals.json").exists()


def test_relink_unknown_section_is_an_error(env, capsys):
    code, out = run(capsys, "relink", PLAN, "nope")
    assert code == 1
    assert "ERROR" in out


def test_relink_missing_plan_is_an_error(env, capsys):
    code, out = run(capsys, "relink", "missing.md", "section")
    assert code == 1
    assert "ERROR" in out
