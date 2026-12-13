"""A card carries the role it was sent on, as it was at send time.

`card.dispatched` gains `task_role` (the role's name -- the ledger groups by it; the entry's own `role` key
keeps meaning the run kind, 'review') and `role_snapshot` (`roles.to_dict` of the Role the send resolved).
`factory.card_role(rel, card)` reads the newest `card.dispatched` entry for a card and answers with that
snapshot, so nothing that acts on a running card reads the live rows: editing a role's profile in
Settings > Roles, or removing the role, never re-routes work already in flight.

The plan's three adversarial cases:
1. a card sent on 'designer' whose role's profile is then changed is reworked to the OLD profile;
2. a card whose role is removed while it runs still finishes and is reviewed normally;
3. a card with no snapshot (sent by an older version) is builder work.
"""
import pytest

from test_factory import APPROVE, Env, did

from plangraph import dispatch, factory, journal, roles, settings


def _cfg(path, text):
    path.mkdir(parents=True, exist_ok=True)
    (path / "config.yaml").write_text(text)


def rows(env, designer="plangraph-designer"):
    """Settings > Roles: the builder, plus the designer row unless `designer` is None (removed)."""
    out = [{"name": "builder", "purpose": settings.BUILDER_PURPOSE,
            "carrier": {"kind": "hermes", "profile": "builder"}}]
    if designer:
        out.append({"name": "designer", "purpose": "Designs the screens.",
                    "carrier": {"kind": "hermes", "profile": designer}})
    settings.save_roles(out)


def plan(env, role="designer"):
    """A one-task plan; no `card::` line, so the send is what makes the card."""
    (env.vault / env.plan).write_text(
        f"---\ntype: plan\nrepo: {env.repo}\nworkspace: dir:{env.repo}\nboard: game\nassignee: builder\n"
        f"commit_on_accept: true\nautonomy: auto\n---\n# Game\n\n## Ship\nid:: ship\n"
        + (f"role:: {role}\n" if role else "") + "code:: src/ship.py\naccept:: run: true\n")


def plan_assigned(env, assignee):
    """A builder plan whose own `assignee:` names a profile the builder row does not carry (Plan 0.4's shape)."""
    (env.vault / env.plan).write_text(
        f"---\ntype: plan\nrepo: {env.repo}\nworkspace: dir:{env.repo}\nboard: game\nassignee: {assignee}\n"
        f"commit_on_accept: true\nautonomy: auto\n---\n# Game\n\n## Ship\nid:: ship\n"
        f"code:: src/ship.py\naccept:: run: true\n")


@pytest.fixture()
def env(tmp_path, monkeypatch):
    e = Env(tmp_path, monkeypatch)
    for name in ("plangraph-designer", "plangraph-designer2", "alt-builder"):
        _cfg(tmp_path / "hermes" / "profiles" / name, "model: {default: d, provider: lan}\n")
    rows(e)
    return e


def send(env, role="designer"):
    """Send the plan's one task the way the factory does; returns its new card id."""
    plan(env, role)
    r = dispatch.dispatch(env.plan, "game", "builder", nodes=["ship"], dry_run=False, auto=True)
    assert not r["errors"] and len(r["created"]) == 1, r
    return r["created"][0]["card"]


def entry_of(env, card) -> dict:
    return {e["card"]: e for e in journal.read_entries(env.plan, kinds=["card.dispatched"])}.get(card, {})


def assignee_of(call) -> str:
    a = call["args"]
    return a[a.index("--assignee") + 1]


def carrier(role) -> str:
    return roles.carrier_profile(role)


# ------------------------------------------------------- the snapshot at send --


def test_a_sent_card_snapshots_the_role_it_went_out_on(env):
    card = send(env)
    e = entry_of(env, card)
    assert e["profile"] == "plangraph-designer"          # where the card really went
    assert e["task_role"] == "designer"                  # the role's name, for the ledger
    assert e["role_snapshot"]["name"] == "designer"
    assert e["role_snapshot"]["carrier"] == {"kind": "hermes", "profile": "plangraph-designer"}
    assert e["role_snapshot"]["purpose"] == "Designs the screens."
    got = factory.card_role(env.plan, card)
    assert (got.name, carrier(got)) == ("designer", "plangraph-designer")


def test_a_builder_card_snapshots_the_builder(env):
    """A card sent by this version records the builder explicitly, so the ledger sees it as it always did."""
    card = send(env, role="")
    e = entry_of(env, card)
    assert (e["task_role"], e["role_snapshot"]["name"]) == ("builder", "builder")
    assert carrier(factory.card_role(env.plan, card)) == "builder"


def test_a_review_card_records_no_build_role_snapshot(env):
    """The entry's own `role` key keeps meaning the run kind: a review card is not a role's build card.

    Even a review sent to the very profile the node's role is carried by (a self-review setup) is still a run,
    not a build: the run kind -- not a profile match -- is what says so.
    """
    card = send(env)
    for who in ("reviewer", "plangraph-designer"):
        r = dispatch.dispatch_review(env.plan, "ship", "game", assignee=who, builder_card=card,
                                     dry_run=False, hold=False)
        assert r.get("created"), r
        rc = r["created"]["card"]
        e = entry_of(env, rc)
        assert e["role"] == "review"                     # unchanged: the run kind
        assert e["profile"] == who
        assert e.get("task_role") is None and e.get("role_snapshot") is None
        assert factory.card_role(env.plan, rc).name == "builder"   # no snapshot: the builder, as for an old card


def test_a_builder_card_freezes_the_profile_it_was_handed(env):
    """The plan's own `assignee:` is not always the builder row's carrier (a plan's assignee can name a different profile than the builder row).

    `dispatch.card_profile` hands builder work to the caller's assignee, so the snapshot must freeze the builder
    on that profile -- else the entry carries no snapshot at all and `card_role` reads the live row.
    """
    plan_assigned(env, "alt-builder")
    r = dispatch.dispatch(env.plan, "game", "alt-builder", nodes=["ship"], dry_run=False, auto=True)
    assert not r["errors"] and len(r["created"]) == 1, r
    card = r["created"][0]["card"]
    e = entry_of(env, card)
    assert e["profile"] == "alt-builder"                   # where the card really went
    assert e["task_role"] == "builder"
    assert e["role_snapshot"]["name"] == "builder"
    assert e["role_snapshot"]["carrier"] == {"kind": "hermes", "profile": "alt-builder"}
    got = factory.card_role(env.plan, card)
    assert (got.name, carrier(got)) == ("builder", "alt-builder")


def test_a_review_card_under_that_assignee_records_no_build_role(env):
    """The same odd-assignee setup: a review card is the reviewer's run, not a role's build, and gets no snapshot."""
    plan_assigned(env, "alt-builder")
    r = dispatch.dispatch(env.plan, "game", "alt-builder", nodes=["ship"], dry_run=False, auto=True)
    card = r["created"][0]["card"]
    rr = dispatch.dispatch_review(env.plan, "ship", "game", assignee="reviewer", builder_card=card,
                                  dry_run=False, hold=False)
    assert rr.get("created"), rr
    e = entry_of(env, rr["created"]["card"])
    assert e["role"] == "review"
    assert e.get("task_role") is None and e.get("role_snapshot") is None


# --------------------------------------------- case 1: the profile changes later --


def test_changing_a_roles_profile_does_not_move_a_running_card(env):
    """The adversarial case: designer's row now points at another profile; its card's rework still does not."""
    card = send(env)
    rows(env, designer="plangraph-designer2")            # the owner re-points designer in Settings > Roles
    assert factory.card_role(env.plan, card).name == "designer"
    assert carrier(factory.card_role(env.plan, card)) == "plangraph-designer"      # the OLD profile

    r = factory._rework(env.plan, "ship", ["1. src/ship.py: set X = 3"], reason_by="reviewer")
    assert r.get("did") == "rework", r
    assert assignee_of(env.created[-1]) == "plangraph-designer"                   # not ...-designer2
    e = entry_of(env, r["card"])
    assert e["task_role"] == "designer"
    assert e["role_snapshot"]["carrier"]["profile"] == "plangraph-designer"       # frozen, not the new row
    assert carrier(factory.card_role(env.plan, r["card"])) == "plangraph-designer"


# ------------------------------------------------- case 2: the role is removed --


def test_a_card_whose_role_was_removed_finishes_and_reviews_normally(env):
    """The adversarial case: 'designer' is gone from Settings, and its card still runs its whole path."""
    card = send(env)
    rows(env, designer=None)                             # the owner removes the role
    assert settings.get_role("designer") is None
    assert (factory.card_role(env.plan, card).name, carrier(factory.card_role(env.plan, card))) == \
        ("designer", "plangraph-designer")               # the card keeps the role it was sent on

    env.built("X = 2\n", card=card)                      # the worker hands the card back
    r = factory.tick(env.plan)
    assert did(r)[:2] == ["verified", "review requested"], r
    env.reviewer_says(APPROVE)
    r = factory.tick(env.plan)
    assert did(r)[-1] == "landed", r
    assert env.node()["status"] == "done"


# --------------------------------------------- case 3: a card from an older version --


def test_a_card_sent_by_an_older_version_is_builder_work(env):
    """No `role_snapshot` on the entry: the card is builder work, carried by the profile it was handed to."""
    plan(env)
    journal.emit("card.dispatched", env.plan, "dispatch", "ship", card="t_old0001", profile="builderfast")
    got = factory.card_role(env.plan, "t_old0001")
    assert got.name == "builder"
    assert carrier(got) == "builderfast"                 # the profile that card really went to


def test_a_card_with_no_entry_at_all_is_builder_work(env):
    plan(env)
    got = factory.card_role(env.plan, "t_never")
    assert got.name == "builder" and carrier(got) == "builder"


def test_a_builder_row_that_is_not_a_hermes_profile_does_not_raise(env):
    """A hand-broken store: card_role still answers with the builder instead of taking a reader down."""
    settings.save_roles([{"name": "builder", "purpose": settings.BUILDER_PURPOSE, "carrier": {"kind": "cli"}}])
    plan(env)
    got = factory.card_role(env.plan, "t_never")
    assert got.name == "builder"


def test_the_newest_dispatch_of_a_card_wins(env):
    """Kanban can hand back the same card id for a re-dispatch: the entry that came last is the card's role."""
    card = send(env)
    journal.emit("card.dispatched", env.plan, "dispatch", "ship", card=card, profile="builder")
    assert factory.card_role(env.plan, card).name == "builder"          # an older-style re-dispatch
    journal.card_dispatched(env.plan, "ship", card, profile="plangraph-designer",
                            sent_role=roles.Role(name="designer", purpose="Designs the screens.",
                                                 carrier={"kind": "hermes", "profile": "plangraph-designer"}))
    assert factory.card_role(env.plan, card).name == "designer"
