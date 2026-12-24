"""A plan whose `notify:` value is a real boolean False turns messaging off.

The frontmatter reader hands back text, but a plan's meta can carry a real boolean (a caller-built
meta, a store that keeps the parsed value). `notify.is_off` reads that bool as off, so the factory
must not blank it to None on the way to the off check: a real False sends nothing and journals
`factory.notify_skipped` once, exactly like the word `off`. A real True, a blank `notify:` line and
a missing key are not off, so they still fall through to the `notify.target` setting and then the
home channel. The fake `hermes` records every call, so a test can tell a send from the
home-channel lookup.
"""
import json
from types import SimpleNamespace

import pytest

from plangraph import factory, journal, notify, service, settings

PLAN = "P/real.md"
# What `hermes send --list --json` prints: telegram is the first platform with a discovered channel.
LIST_JSON = json.dumps({"platforms": {"discord": [], "telegram": [{"id": "42", "name": "owner"}]}})


@pytest.fixture
def hermes(monkeypatch):
    """Every `hermes send` call, recorded: `send --list --json` is answered with LIST_JSON and every
    other call succeeds. Nothing here can reach a real channel."""
    calls: list = []

    def fake(*args, timeout=120):
        calls.append(args)
        if args == ("send", "--list", "--json"):
            return SimpleNamespace(returncode=0, stdout=LIST_JSON, stderr="")
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(notify.registry, "_hermes", fake)
    return calls


@pytest.fixture
def env(tmp_path, monkeypatch):
    (tmp_path / "vault" / "P").mkdir(parents=True)
    monkeypatch.setattr(service, "VAULT", str(tmp_path / "vault"))
    monkeypatch.setenv("PLANGRAPH_JOURNAL_DIR", str(tmp_path / "journal"))
    return tmp_path


def _meta(monkeypatch, meta: dict):
    """The plan the factory reads: its frontmatter meta is exactly `meta` (no `notify` key when empty)."""
    monkeypatch.setattr(service, "load_plan", lambda *a, **kw: SimpleNamespace(meta=dict(meta)))


def _sends(calls: list) -> list:
    """Only the real sends: `send --list --json` is the home-channel lookup, not a message."""
    return [c for c in calls if c[:2] != ("send", "--list")]


def _skipped():
    return journal.read_entries(PLAN, kinds=["factory.notify_skipped"])


# --- a real False is off --------------------------------------------------------------------

def test_a_real_false_sends_nothing_and_journals_one_skipped_line(env, hermes, monkeypatch):
    _meta(monkeypatch, {"notify": False})
    factory._notify_owner(PLAN, "ship", "k", "why")
    assert hermes == []                                    # no send, not even the home-channel lookup
    got = _skipped()
    assert [e["key"] for e in got] == ["k"]
    assert got[0]["reason"] == "notify is off" and got[0]["node"] == "ship"
    assert not journal.read_entries(PLAN, kinds=["factory.notified"])


def test_a_real_false_skips_once_across_two_ticks(env, hermes, monkeypatch):
    _meta(monkeypatch, {"notify": False})
    factory._notify_owner(PLAN, "ship", "k", "why")
    factory._notify_owner(PLAN, "ship", "k", "why")
    assert hermes == []
    assert [e["key"] for e in _skipped()] == ["k"]


def test_a_real_false_ignores_the_setting_target(env, hermes, monkeypatch):
    """The setting is the default for a plan that says nothing; a real False is a value, so the
    setting lookup is skipped and the channel it names is never reached."""
    settings.save({"notify.target": "discord:#ops"})
    _meta(monkeypatch, {"notify": False})
    factory._notify_owner(PLAN, "ship", "k", "why")
    assert hermes == []
    assert [e["reason"] for e in _skipped()] == ["notify is off"]


def test_a_raised_card_with_a_real_false_is_never_sent(env, hermes, monkeypatch):
    """The same value through the raise path a stopped card takes."""
    _meta(monkeypatch, {"notify": False})
    n = SimpleNamespace(id="ship", title="Ship")
    evs = [{"kind": "blocked", "id": 9, "reason": "needs the owner's call"}]
    k = {"status": "blocked", "last_run": {"outcome": "scheduled"}}
    out = factory._lane_raise_stop(PLAN, n, "t_c1", evs, factory.Index(PLAN), k)
    assert out and out[0]["did"] == "raised"
    assert hermes == []
    assert [e["key"] for e in _skipped()] == ["raised:t_c1:9"]
    assert _skipped()[0]["reason"] == "notify is off"


# --- everything else falls through ----------------------------------------------------------

@pytest.mark.parametrize("meta", [{}, {"notify": None}, {"notify": True}, {"notify": ""}, {"notify": "  "}])
def test_a_value_that_is_not_off_falls_through_to_the_setting(env, hermes, monkeypatch, meta):
    """A missing key, None, a real True and a blank line all mean "nothing said here": the setting decides."""
    settings.save({"notify.target": "discord:#ops"})
    _meta(monkeypatch, meta)
    factory._notify_owner(PLAN, "ship", "k", "why")
    assert _sends(hermes) == [("send", "why — #/plan/P/real.md/ship", "-t", "discord:#ops")]
    assert _skipped() == []


@pytest.mark.parametrize("meta", [{}, {"notify": None}, {"notify": True}, {"notify": ""}])
def test_a_value_that_is_not_off_with_no_setting_is_the_home_channel(env, hermes, monkeypatch, meta):
    _meta(monkeypatch, meta)
    factory._notify_owner(PLAN, "ship", "k", "why")
    assert hermes == [("send", "--list", "--json"),
                      ("send", "why — #/plan/P/real.md/ship\n" + notify.NO_PLACE_SET, "-t", "telegram")]


# --- the words keep working ------------------------------------------------------------------

@pytest.mark.parametrize("word", ["off", "OFF", "Off", "none", "None", "false", "False", "FALSE"])
def test_the_off_words_in_a_plan_meta_still_send_nothing(env, hermes, monkeypatch, word):
    _meta(monkeypatch, {"notify": word})
    factory._notify_owner(PLAN, "ship", "k", "why")
    assert hermes == []
    assert [e["reason"] for e in _skipped()] == ["notify is off"]


def test_the_word_true_is_still_a_target(env, hermes, monkeypatch):
    """Only a real bool is a switch: the plan reader hands back text, and the text `true` names a channel."""
    _meta(monkeypatch, {"notify": "true"})
    factory._notify_owner(PLAN, "ship", "k", "why")
    assert _sends(hermes) == [("send", "why — #/plan/P/real.md/ship", "-t", "true")]
    assert _skipped() == []
