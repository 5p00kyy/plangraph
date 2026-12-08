"""Two tasks ordered through a chain of needs:: can't run at the same time, so sharing a file is no clash."""
from plangraph.analysis import analyse
from plangraph.model import load_plan

PLAN = """---
type: plan
---
# P

### A
id:: a
code:: page.css

### B
id:: b
needs:: a
code:: other.js

### C
id:: c
needs:: b
code:: page.css

### D
id:: d
code:: page.css
"""


def test_a_chain_orders_tasks_and_an_unordered_one_still_clashes(tmp_path):
    (tmp_path / "P.md").write_text(PLAN)
    an = analyse(load_plan(tmp_path, "P.md"))
    pairs = {frozenset((c["a"], c["b"])) for c in an.conflicts if c["kind"] == "hard"}
    assert frozenset(("a", "c")) not in pairs          # a -> b -> c
    assert frozenset(("a", "d")) in pairs and frozenset(("c", "d")) in pairs
