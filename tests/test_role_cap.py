"""The per-role send gate: a role's own cap, and the largest task it takes.

`factory._send_next` and `_send_beside` read the live role of every ready task (roles.role_for) beside
the role every card already out was sent on (factory.card_role, the snapshot its send froze):

- a ready task is skipped this tick when its role already has `role.parallel` cards in flight. Nothing
  is raised for the owner and no reason is journaled: the task is only waiting its turn, and the tick
  after one of those cards finishes sends it;
- a task whose size is above its role's max size is never sent. It is held with the reason the owner
  reads: `size M above role designer max S`;
- the plan's own `parallel:` cap still applies on top (factory.parallel_cap), and so does the plan's
  `max_size::` (analysis.send_refusals): the gate adds a cap, it does not replace either.

The adversarial case the plan names: a role with parallel 1 and two ready tasks sends one; the other is
skipped, not held, and goes out on the tick after the first finishes. Tasks of other roles are not
blocked by it.

The gate follows the `role::` line: a task that names no role is judged by the plan's own `parallel:`
and `max_size::`, exactly as it was before roles existed (the rule the plan check's role warnings
follow too). `role:: builder` is how a plan puts builder work under the builder row's own cap.
"""
import pytest

from plangraph import dispatch, factory, journal, roles, service, settings
from plangraph.model import load_plan

P = "Projects/Role/Plan.md"


def task(nid, **fields):
    """One task section: a heading, `id::`, `who:: builder` and the fields the test names."""
    lines = [f"## {nid}", f"id:: {nid}", "who:: builder"]
    lines += [f"{k}:: {v}" for k, v in fields.items()]
    lines += ["", "Do it.", ""]
    return "\n".join(lines)


def plan(*tasks, meta="parallel: 2"):
    return f"---\ntype: plan\nboard: game\nassignee: builder\n{meta}\n---\n# Roles\n\n" + "\n".join(tasks)


def rows(designer_parallel=1, designer_max="M", builder_parallel=1, builder_max="L"):
    """Settings > Roles: the builder plus a designer row."""
    settings.save_roles([
        {"name": "builder", "purpose": settings.BUILDER_PURPOSE,
         "carrier": {"kind": "hermes", "profile": "builder"},
         "parallel": builder_parallel, "max_size": builder_max},
        {"name": "designer", "purpose": "Designs the screens.",
         "carrier": {"kind": "hermes", "profile": "plangraph-designer"},
         "parallel": designer_parallel, "max_size": designer_max},
    ])


def builder_only():
    """The owner removes the designer row while its card runs."""
    settings.save_roles([{"name": "builder", "purpose": settings.BUILDER_PURPOSE,
                          "carrier": {"kind": "hermes", "profile": "builder"}}])


@pytest.fixture()
def env(tmp_path, monkeypatch):
    """This test's own vault and journal: a scratch copy, never the live vault."""
    v = tmp_path / "vault"
    (v / "Projects" / "Role").mkdir(parents=True)
    (v / ".plangraph-scratch").write_text("")
    monkeypatch.setattr(service, "VAULT", v)
    monkeypatch.setenv("PLANGRAPH_JOURNAL_DIR", str(tmp_path / "journal"))
    rows()

    def write(text):
        (v / P).write_text(text)

    return type("E", (), {"vault": v, "write": staticmethod(write)})


def snapshot(nid, card, name="designer", parallel=1, max_size="M"):
    """The `card.dispatched` entry a send writes: the role the card went out on, frozen (factory.card_role)."""
    profile = "builder" if name == "builder" else "plangraph-designer"
    journal.card_dispatched(P, nid, card, profile=profile,
                            sent_role=roles.Role(name=name, purpose="Designs the screens.",
                                                 carrier={"kind": "hermes", "profile": profile},
                                                 parallel=parallel, max_size=max_size))


def ready_nodes():
    """The plan's ready leaves, in plan order: what the wave-1 preview lists."""
    return [d["id"] for d in service.view(P, overlays=False)["nodes"]
            if d.get("ready") and not d.get("children")]


def fake_send(monkeypatch, sent, wave=None):
    """Stand in for dispatch.dispatch: the wave preview lists `wave`, a per-node preview lists the node it
    was asked about, and a real send records what went out."""
    def fake(rel, board, assignee, nodes=None, dry_run=True, hold=True, **kw):
        if dry_run:
            listed = list(nodes) if nodes else list(wave or [])
            return {"cards": [{"node": n, "skip": None} for n in listed], "errors": []}
        sent.extend(nodes)
        return {"created": [{"node": n, "card": f"t_{n}"} for n in nodes], "errors": []}
    monkeypatch.setattr(dispatch, "dispatch", fake)
    return sent


def load():
    return load_plan(service.VAULT, P)


def idle_reasons():
    entries = journal.read_entries(P, ["factory.idle"])
    return entries[-1]["reasons"] if entries else []


# ------------------------------------------------------- the role's own cap --

def test_a_full_role_sends_one_of_its_ready_tasks(env, monkeypatch):
    """The adversarial case: designer takes one at a time and two of its tasks are ready."""
    env.write(plan(task("desa", role="designer", code="src/a.py", accept="run: true"),
                   task("desb", role="designer", code="src/b.py", accept="run: true")))
    sent = fake_send(monkeypatch, [], wave=ready_nodes())
    acts = factory._send_next(P, load(), {})
    assert [a["node"] for a in acts] == ["desa"] and sent == ["desa"]
    # skipped, not held: nothing raised for the owner, no idle reason names it
    assert journal.read_entries(P, ["factory.raised"]) == []
    assert idle_reasons() == []


def test_the_skipped_task_goes_out_the_tick_after_the_first_finishes(env, monkeypatch):
    """The other half of the adversarial case: the second task waits its turn and is not held."""
    env.write(plan(task("desa", role="designer", code="src/a.py", accept="run: true", card="t_desa"),
                   task("desb", role="designer", code="src/b.py", accept="run: true")))
    snapshot("desa", "t_desa")
    sent = fake_send(monkeypatch, [])
    kan = {"t_desa": {"status": "running"}}
    assert factory._send_next(P, load(), kan) == [] and sent == []          # designer is full
    kan["t_desa"] = {"status": "done"}                                    # the first card is handed back
    assert [a["node"] for a in factory._send_next(P, load(), kan)] == ["desb"] and sent == ["desb"]


def test_a_card_waiting_for_its_worker_still_holds_its_roles_slot(env, monkeypatch):
    """A sent card counts from the send, not from the moment a worker claims it: the slot is already taken."""
    env.write(plan(task("desa", role="designer", code="src/a.py", accept="run: true", card="t_desa"),
                   task("desb", role="designer", code="src/b.py", accept="run: true")))
    snapshot("desa", "t_desa")
    sent = fake_send(monkeypatch, [])
    assert factory._send_next(P, load(), {"t_desa": {"status": "ready"}}) == [] and sent == []


def test_another_roles_task_is_not_blocked_by_a_full_role(env, monkeypatch):
    """A full designer role does not stop the builder: the ready check moves on to the next leaf."""
    env.write(plan(task("desa", role="designer", code="src/a.py", accept="run: true", card="t_desa"),
                   task("desb", role="designer", code="src/b.py", accept="run: true"),
                   task("bld", code="src/c.py", accept="run: true")))
    snapshot("desa", "t_desa")
    sent = fake_send(monkeypatch, [])
    acts = factory._send_next(P, load(), {"t_desa": {"status": "running"}})
    assert [a["node"] for a in acts] == ["bld"] and sent == ["bld"]


def test_a_role_row_with_room_lets_more_of_its_tasks_out(env, monkeypatch):
    """designer parallel 2: both of its ready tasks go out in one tick."""
    rows(designer_parallel=2)
    env.write(plan(task("desa", role="designer", code="src/a.py", accept="run: true"),
                   task("desb", role="designer", code="src/b.py", accept="run: true"), meta="parallel: 3"))
    sent = fake_send(monkeypatch, [], wave=ready_nodes())
    assert [a["node"] for a in factory._send_next(P, load(), {})] == ["desa", "desb"]
    assert sent == ["desa", "desb"]


def test_the_plans_own_cap_still_applies_on_top(env, monkeypatch):
    """`parallel: 1` in the plan: one card open at a time, whatever the role's own cap says."""
    rows(designer_parallel=4)
    env.write(plan(task("desa", role="designer", code="src/a.py", accept="run: true", card="t_desa"),
                   task("desb", role="designer", code="src/b.py", accept="run: true"), meta="parallel: 1"))
    snapshot("desa", "t_desa", parallel=4)
    sent = fake_send(monkeypatch, [])
    assert factory._send_next(P, load(), {"t_desa": {"status": "running"}}) == [] and sent == []


def test_the_load_counts_the_role_the_card_was_sent_on_not_the_live_row(env, monkeypatch):
    """The card keeps the role its send froze (factory.card_role): the owner removing 'designer' mid-flight
    must not turn the running card into builder work and hold a builder task back."""
    env.write(plan(task("desa", role="designer", code="src/a.py", accept="run: true", card="t_desa"),
                   task("bld", code="src/b.py", accept="run: true")))
    snapshot("desa", "t_desa")
    builder_only()                                    # the owner removes the designer row
    kan = {"t_desa": {"status": "running"}}
    assert factory.role_load(P, load(), kan) == {"designer": 1}
    sent = fake_send(monkeypatch, [])
    assert [a["node"] for a in factory._send_next(P, load(), kan)] == ["bld"] and sent == ["bld"]


def test_a_role_no_longer_in_settings_does_not_cap_anything(env, monkeypatch):
    """A task naming a role the owner removed is built by the builder: nothing of it is gated by a row
    that is gone (the plan check's unknown-role says so)."""
    env.write(plan(task("desa", role="designer", code="src/a.py", accept="run: true"),
                   task("desb", role="designer", code="src/b.py", accept="run: true")))
    builder_only()
    sent = fake_send(monkeypatch, [], wave=ready_nodes())
    assert [a["node"] for a in factory._send_next(P, load(), {})] == ["desa", "desb"]
    assert sent == ["desa", "desb"]


def test_a_task_with_no_role_line_is_judged_by_the_plans_own_caps(env, monkeypatch):
    """No `role::` anywhere: the builder row's parallel 1 does not cap a plan that asks for three."""
    rows(builder_parallel=1)
    env.write(plan(task("blda", code="src/a.py", accept="run: true"),
                   task("bldb", code="src/b.py", accept="run: true"),
                   task("bldc", code="src/c.py", accept="run: true"), meta="parallel: 3"))
    sent = fake_send(monkeypatch, [], wave=ready_nodes())
    assert [a["node"] for a in factory._send_next(P, load(), {})] == ["blda", "bldb", "bldc"]
    assert sent == ["blda", "bldb", "bldc"]


def test_an_explicit_builder_role_puts_builder_work_under_the_builders_row(env, monkeypatch):
    """`role:: builder` names the row, so the row's own parallel applies."""
    rows(builder_parallel=1)
    env.write(plan(task("blda", role="builder", code="src/a.py", accept="run: true"),
                   task("bldb", role="builder", code="src/b.py", accept="run: true"), meta="parallel: 3"))
    sent = fake_send(monkeypatch, [], wave=ready_nodes())
    assert [a["node"] for a in factory._send_next(P, load(), {})] == ["blda"] and sent == ["blda"]


# -------------------------------------------------------- the role's max size --

def test_a_task_above_its_roles_max_size_is_held_with_the_reason(env, monkeypatch):
    """The reason the owner reads, exactly: `size M above role designer max S`."""
    rows(designer_max="S")
    env.write(plan(task("des", role="designer", size="M", code="src/a.py", accept="run: true"), meta="parallel: 1"))
    sent = fake_send(monkeypatch, [], wave=ready_nodes())
    assert factory._send_next(P, load(), {}) == [] and sent == []
    assert idle_reasons() == [{"node": "des", "why": "size M above role designer max S", "blocked_by": []}]


def test_a_held_task_is_held_on_every_later_tick(env, monkeypatch):
    """Held, not skipped: the owner has to act (split it, or raise the role's max size)."""
    rows(designer_max="S")
    env.write(plan(task("des", role="designer", size="M", code="src/a.py", accept="run: true"), meta="parallel: 1"))
    sent = fake_send(monkeypatch, [], wave=ready_nodes())
    assert factory._send_next(P, load(), {}) == []
    assert factory._send_next(P, load(), {}) == [] and sent == []
    assert journal.read_entries(P, ["factory.raised"]) == []       # held in the idle report, not raised


def test_the_reason_names_the_size_and_the_roles_max_size(env, monkeypatch):
    """L against a role taking M: the plan's own `max_size: L` lets it through to the role gate."""
    rows(designer_max="M")
    env.write(plan(task("des", role="designer", size="L", code="src/a.py", accept="run: true"),
                   meta="parallel: 1\nmax_size: L"))
    fake_send(monkeypatch, [], wave=ready_nodes())
    assert factory._send_next(P, load(), {}) == []
    assert idle_reasons()[0]["why"] == "size L above role designer max M"


def test_a_size_the_role_takes_is_sent(env, monkeypatch):
    """The boundary: a role taking M takes an M task."""
    rows(designer_max="M")
    env.write(plan(task("des", role="designer", size="M", code="src/a.py", accept="run: true"), meta="parallel: 1"))
    sent = fake_send(monkeypatch, [], wave=ready_nodes())
    assert [a["node"] for a in factory._send_next(P, load(), {})] == ["des"] and sent == ["des"]


def test_a_task_below_the_roles_max_size_is_sent(env, monkeypatch):
    """XS sits below S on the repo's one size scale (analysis.SIZE_ORDER)."""
    rows(designer_max="S")
    env.write(plan(task("des", role="designer", size="XS", code="src/a.py", accept="run: true"), meta="parallel: 1"))
    sent = fake_send(monkeypatch, [], wave=ready_nodes())
    assert [a["node"] for a in factory._send_next(P, load(), {})] == ["des"] and sent == ["des"]


def test_a_task_with_no_size_line_is_not_held(env, monkeypatch):
    """Nothing to compare against: a task naming no size:: is never held for its role's max size."""
    rows(designer_max="S")
    env.write(plan(task("des", role="designer", code="src/a.py", accept="run: true"), meta="parallel: 1"))
    sent = fake_send(monkeypatch, [], wave=ready_nodes())
    assert [a["node"] for a in factory._send_next(P, load(), {})] == ["des"] and sent == ["des"]


def test_a_task_with_no_role_line_keeps_the_plans_own_size_limits(env, monkeypatch):
    """The builder row takes S; a plan with no `role::` lines is judged by its own `max_size::` (M here),
    exactly as it was before roles existed."""
    rows(builder_max="S")
    env.write(plan(task("bld", size="M", code="src/a.py", accept="run: true"), meta="parallel: 1"))
    sent = fake_send(monkeypatch, [], wave=ready_nodes())
    assert [a["node"] for a in factory._send_next(P, load(), {})] == ["bld"] and sent == ["bld"]


def test_a_held_task_does_not_stop_another_roles_task(env, monkeypatch):
    """The held task is left out of the tick, not a stop: the rest of the wave still goes."""
    rows(designer_max="S")
    env.write(plan(task("des", role="designer", size="M", code="src/a.py", accept="run: true"),
                   task("bld", code="src/b.py", accept="run: true")))
    sent = fake_send(monkeypatch, [], wave=ready_nodes())
    assert [a["node"] for a in factory._send_next(P, load(), {})] == ["bld"] and sent == ["bld"]
    assert [r["node"] for r in idle_reasons()] == []      # something went out: no idle report


# ------------------------------------------- the ready check (_first_ready_builder_leaf) --

def test_the_ready_check_passes_over_a_full_roles_leaf(env, monkeypatch):
    """`_first_ready_builder_leaf` is the ready check: a full role's leaf is skipped and the search moves
    on to the next ready leaf."""
    env.write(plan(task("desa", role="designer", code="src/a.py", accept="run: true", card="t_desa"),
                   task("desb", role="designer", code="src/b.py", accept="run: true"),
                   task("bld", code="src/c.py", accept="run: true")))
    snapshot("desa", "t_desa")
    fake_send(monkeypatch, [])
    kan = {"t_desa": {"status": "running"}}
    assert factory._first_ready_builder_leaf(P, "game", "builder", {"desa"}, plan=load(), kan=kan) == ["bld"]
    # without the plan there is no gate: the same call takes the full role's leaf, as it did before roles
    assert factory._first_ready_builder_leaf(P, "game", "builder", {"desa"}) == ["desb"]


def test_the_ready_check_holds_a_leaf_above_its_roles_size(env, monkeypatch):
    """A leaf the wave-1 preview never listed is gated too: the reason lands in the idle report."""
    rows(designer_max="S")
    env.write(plan(task("des", role="designer", size="M", code="src/a.py", accept="run: true"), meta="parallel: 1"))
    sent = fake_send(monkeypatch, [], wave=[])            # the wave-1 preview listed nothing
    why: list[dict] = []
    assert factory._first_ready_builder_leaf(P, "game", "builder", set(), why, plan=load(), kan={}) == []
    assert why == [{"node": "des", "why": "size M above role designer max S"}]
    assert factory._send_next(P, load(), {}) == [] and sent == []
    assert idle_reasons()[0]["why"] == "size M above role designer max S"


def test_the_ready_check_leaves_a_leaf_its_role_takes(env, monkeypatch):
    """The happy path through the same check: nothing is held, nothing is skipped."""
    env.write(plan(task("des", role="designer", code="src/a.py", accept="run: true"), meta="parallel: 1"))
    fake_send(monkeypatch, [])
    assert factory._first_ready_builder_leaf(P, "game", "builder", set(), plan=load(), kan={}) == ["des"]


# ------------------------------------------------------------------- the reader --

def test_the_load_counts_only_cards_that_are_still_in_flight(env, monkeypatch):
    """A card handed back (done/review) or blocked has no worker on it: it takes no slot of its role."""
    env.write(plan(task("desa", role="designer", code="src/a.py", accept="run: true", card="t_desa"),
                   task("desb", role="designer", code="src/b.py", accept="run: true", card="t_desb"),
                   task("desc", role="designer", code="src/c.py", accept="run: true", card="t_desc"),
                   task("desd", role="designer", code="src/d.py", accept="run: true", card="t_desd"),
                   meta="parallel: 4"))
    for nid, card in (("desa", "t_desa"), ("desb", "t_desb"), ("desc", "t_desc"), ("desd", "t_desd")):
        snapshot(nid, card)
    kan = {"t_desa": {"status": "running"}, "t_desb": {"status": "done"},
           "t_desc": {"status": "blocked"}, "t_desd": {"status": "review"}}
    assert factory.role_load(P, load(), kan) == {"designer": 1}


def test_the_load_is_empty_with_no_cards(env, monkeypatch):
    env.write(plan(task("des", role="designer", code="src/a.py", accept="run: true")))
    assert factory.role_load(P, load(), {}) == {}
