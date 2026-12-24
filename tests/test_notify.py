"""One message per stuck card: notify.once sends through hermes send and journals factory.notified;
the same key again sends nothing and returns False. A missing or failing hermes never fails the
tick: it journals factory.notify_failed once per key. The factory hooks tell the owner with the
#/plan/<path>/<node> link; a plan's notify: frontmatter names the target, else the home channel -
resolved through `hermes send --list --json`, because the real `hermes send` exits 2 without a -t.
Every send argv asserted below therefore carries -t."""
import json
import subprocess
from types import SimpleNamespace

import pytest

from plangraph import factory, journal, notify, service

PLAN = "P/notify.md"
# What `hermes send --list --json` prints: telegram is the first platform with a discovered
# channel; discord and email are configured but have none.
LIST_JSON = json.dumps({"platforms": {"discord": [], "telegram": [{"id": "42", "name": "owner"}],
                                      "email": []}})


@pytest.fixture
def hermes(monkeypatch):
    """`hermes send` calls, recorded. `send --list --json` is answered with LIST_JSON; every other
    call succeeds. Replaces the conftest fake for these tests so failure modes can be injected;
    nothing here can reach a real channel."""
    calls: list = []
    lists: list = []

    def fake(*args, timeout=120):
        if args == ("send", "--list", "--json"):
            lists.append(args)
            return SimpleNamespace(returncode=0, stdout=LIST_JSON, stderr="")
        calls.append(args)
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(notify.registry, "_hermes", fake)
    return SimpleNamespace(calls=calls, lists=lists)


@pytest.fixture
def env(tmp_path, monkeypatch):
    (tmp_path / "vault" / "P").mkdir(parents=True)
    monkeypatch.setattr(service, "VAULT", str(tmp_path / "vault"))
    monkeypatch.setenv("PLANGRAPH_JOURNAL_DIR", str(tmp_path / "journal"))
    return SimpleNamespace(tmp_path=tmp_path)


def _plan(env, front="---\ntype: plan\n---\n# G\n\n## Ship\nid:: ship\n"):
    (env.tmp_path / "vault" / "P" / "notify.md").write_text(front)


# --- notify.once ---------------------------------------------------------------------------

def test_sends_once_and_journals(env, hermes):
    assert notify.once("k1", "Ship is held for you", plan=PLAN, node="ship") is True
    assert hermes.lists == [("send", "--list", "--json")]
    # No `notify:` frontmatter: the home channel resolves to the first platform with channels.
    assert hermes.calls == [("send", "Ship is held for you", "-t", "telegram")]
    got = journal.read_entries(PLAN, kinds=["factory.notified"])
    assert [e["key"] for e in got] == ["k1"]
    assert got[0]["node"] == "ship" and got[0]["target"] == "telegram"


def test_same_key_sends_nothing(env, hermes):
    assert notify.once("k1", "x", plan=PLAN) is True
    assert notify.once("k1", "x again", plan=PLAN) is False
    assert hermes.calls == [("send", "x", "-t", "telegram")]
    assert len(hermes.lists) == 1  # the seen key short-circuits before even resolving the target
    assert len(journal.read_entries(PLAN, kinds=["factory.notified"])) == 1


def test_other_keys_send(env, hermes):
    assert notify.once("k1", "x", plan=PLAN) is True
    assert notify.once("k2", "y", plan=PLAN) is True
    assert len(hermes.calls) == 2


def test_empty_key_sends_nothing(env, hermes):
    assert notify.once("", "x", plan=PLAN) is False
    assert hermes.calls == [] and hermes.lists == []


def test_target_names_the_channel(env, hermes):
    notify.once("k1", "x", plan=PLAN, target="telegram:-1001234567890")
    assert hermes.calls == [("send", "x", "-t", "telegram:-1001234567890")]
    assert hermes.lists == []  # a named target needs no home-channel resolution


def test_no_platforms_configured_never_sends(env, monkeypatch):
    """A host with no channels - what `hermes send --list --json` prints for an unconfigured
    profile (`{"platforms": {}}`): nothing resolves, so no send is attempted (the real CLI exits 2
    on a send with no -t) and the failure is journaled with a clear error."""
    sends: list = []

    def fake(*args, timeout=120):
        if args != ("send", "--list", "--json"):
            sends.append(args)
        return SimpleNamespace(returncode=0, stdout='{"platforms": {}}', stderr="")

    monkeypatch.setattr(notify.registry, "_hermes", fake)
    assert notify.once("k1", "x", plan=PLAN) is False
    assert sends == []
    failed = journal.read_entries(PLAN, kinds=["factory.notify_failed"])
    assert [e["key"] for e in failed] == ["k1"]
    assert "home channel" in failed[0]["error"]


def test_missing_hermes_never_fails_the_tick(env, monkeypatch):
    def gone(*args, timeout=120):
        raise FileNotFoundError(2, "No such file or directory: 'hermes'")

    monkeypatch.setattr(notify.registry, "_hermes", gone)
    assert notify.once("k1", "x", plan=PLAN, node="ship") is False
    assert notify.once("k1", "x", plan=PLAN) is False        # tried again, still out
    failed = journal.read_entries(PLAN, kinds=["factory.notify_failed"])
    assert [e["key"] for e in failed] == ["k1"]              # journaled once per key
    assert "FileNotFoundError" in failed[0]["error"]
    assert not journal.read_entries(PLAN, kinds=["factory.notified"])


def test_failing_list_journals_once_without_sending(env, monkeypatch):
    class R:
        returncode, stdout, stderr = 1, "", "gateway down"

    monkeypatch.setattr(notify.registry, "_hermes", lambda *a, timeout=120: R())
    assert notify.once("k1", "x", plan=PLAN) is False
    assert notify.once("k1", "x", plan=PLAN) is False
    failed = journal.read_entries(PLAN, kinds=["factory.notify_failed"])
    assert [e["key"] for e in failed] == ["k1"]
    assert "gateway down" in failed[0]["error"]


def test_failing_send_journals_once(env, monkeypatch):
    def fake(*args, timeout=120):
        if args == ("send", "--list", "--json"):
            return SimpleNamespace(returncode=0, stdout=LIST_JSON, stderr="")
        return SimpleNamespace(returncode=1, stdout="", stderr="gateway down")

    monkeypatch.setattr(notify.registry, "_hermes", fake)
    assert notify.once("k1", "x", plan=PLAN) is False
    assert notify.once("k1", "x", plan=PLAN) is False
    failed = journal.read_entries(PLAN, kinds=["factory.notify_failed"])
    assert [e["key"] for e in failed] == ["k1"]
    assert "gateway down" in failed[0]["error"]


def test_timeout_never_fails_the_tick(env, monkeypatch):
    def slow(*args, timeout=120):
        raise subprocess.TimeoutExpired(cmd="hermes", timeout=timeout)

    monkeypatch.setattr(notify.registry, "_hermes", slow)
    assert notify.once("k1", "x", plan=PLAN) is False
    assert len(journal.read_entries(PLAN, kinds=["factory.notify_failed"])) == 1


def test_recovers_after_a_failure(env, monkeypatch):
    lists: list = []

    def flaky(*args, timeout=120):
        if args == ("send", "--list", "--json"):
            lists.append(args)
            first = len(lists) == 1
            return SimpleNamespace(returncode=1 if first else 0,
                                   stdout="" if first else LIST_JSON,
                                   stderr="gateway down" if first else "")
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(notify.registry, "_hermes", flaky)
    assert notify.once("k1", "x", plan=PLAN) is False
    assert notify.once("k1", "x", plan=PLAN) is True
    assert [e["key"] for e in journal.read_entries(PLAN, kinds=["factory.notified"])] == ["k1"]


# --- the factory hook ---------------------------------------------------------------------

def test_hook_sends_the_plan_link(env, hermes):
    _plan(env)
    factory._notify_owner(PLAN, "ship", "raised:t_c1:9", "plangraph: Ship is held for you (blocked)")
    assert hermes.calls == [("send",
                            "plangraph: Ship is held for you (blocked) — #/plan/P/notify.md/ship\n"
                            + notify.NO_PLACE_SET,
                            "-t", "telegram")]
    assert [e["key"] for e in journal.read_entries(PLAN, kinds=["factory.notified"])] == ["raised:t_c1:9"]


def test_only_the_first_message_says_no_place_is_set(env, hermes):
    """Nobody picked a place, so the owner did not expect the message here: the first one says where to change
    that, and the ones after it stay short."""
    _plan(env)
    factory._notify_owner(PLAN, "ship", "k1", "why")
    factory._notify_owner(PLAN, "ship", "k2", "why again")
    first, second = (c[1] for c in hermes.calls)
    assert first.endswith(notify.NO_PLACE_SET) and "Settings > General" in first
    assert second == "why again — #/plan/P/notify.md/ship"


def test_hook_uses_the_notify_frontmatter(env, hermes):
    _plan(env, "---\ntype: plan\nnotify: telegram:42\n---\n# G\n\n## Ship\nid:: ship\n")
    factory._notify_owner(PLAN, "ship", "k", "why")
    assert hermes.calls == [("send", "why — #/plan/P/notify.md/ship", "-t", "telegram:42")]
    assert hermes.lists == []


def test_hook_never_raises_on_a_dead_plan(env, hermes, monkeypatch):
    def boom(*a, **kw):
        raise OSError("vault unreadable")

    monkeypatch.setattr(service, "load_plan", boom)
    factory._notify_owner(PLAN, "ship", "k", "why")       # home channel, no crash
    assert hermes.calls == [("send", "why — #/plan/P/notify.md/ship\n" + notify.NO_PLACE_SET, "-t", "telegram")]


# --- the three places the factory tells the owner ------------------------------------------

def test_lane_raise_stop_tells_the_owner(env, hermes):
    _plan(env)
    n = SimpleNamespace(id="ship", title="Ship")
    ix = factory.Index(PLAN)
    evs = [{"kind": "blocked", "id": 9, "reason": "needs the owner's call"}]
    k = {"status": "blocked", "last_run": {"outcome": "scheduled"}}   # held, not queued-at-creation
    out = factory._lane_raise_stop(PLAN, n, "t_c1", evs, ix, k)
    assert out, "the stop was raised"
    assert len(hermes.calls) == 1
    assert "-t" in hermes.calls[0]
    msg = hermes.calls[0][1]
    assert "Ship" in msg and "#/plan/P/notify.md/ship" in msg and "needs the owner's call" in msg
    assert [e["key"] for e in journal.read_entries(PLAN, kinds=["factory.notified"])] == ["raised:t_c1:9"]


def test_lane_pr_closed_tells_the_owner(env, hermes, monkeypatch):
    from plangraph import prland
    _plan(env)
    monkeypatch.setattr(
        prland, "status",
        lambda *a, **kw: {"state": "CLOSED", "pending": False, "failed": [], "merge_state": "UNKNOWN"})
    plan = service.load_plan(service.VAULT, PLAN)
    out = factory._lane_pr(PLAN, plan, SimpleNamespace(id="ship", title="Ship"), "t_c1",
                           {"pr": 7}, 5, factory.Index(PLAN), "")
    assert out and out["did"] == "land failed"
    assert [e["key"] for e in journal.read_entries(PLAN, kinds=["factory.notified"])] == ["pr:7:closed"]
    assert "closed without merging" in hermes.calls[0][1]