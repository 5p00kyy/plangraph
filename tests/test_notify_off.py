"""Turning the factory's messages off: a plan's `notify: off` - or the `notify.target` setting - sends nothing
and journals `factory.notify_skipped` once per key, the same once-per-key memory `notify.once` uses.

The plan's own `notify:` line still wins over the setting, the setting is the default target for every plan that
names none, and an empty setting leaves the home channel as it was. The fake `hermes` here records every call, so
a test can assert that `hermes send` was never reached at all.
"""
import json
from types import SimpleNamespace

import pytest

from plangraph import factory, journal, notify, service, settings

PLAN = "P/off.md"
# What `hermes send --list --json` prints: telegram is the first platform with a discovered channel.
LIST_JSON = json.dumps({"platforms": {"discord": [], "telegram": [{"id": "42", "name": "owner"}]}})

NO_NOTIFY = "---\ntype: plan\n---\n# G\n\n## Ship\nid:: ship\n"


@pytest.fixture
def hermes(monkeypatch):
    """Every `hermes send` call, recorded: `send --list --json` is answered with LIST_JSON and every other call
    succeeds, so a test can tell a send from the home-channel lookup. Nothing here can reach a real channel."""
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


def _plan(env, front=NO_NOTIFY):
    (env / "vault" / "P" / "off.md").write_text(front)


def _sends(calls: list) -> list:
    """Only the real sends: `send --list --json` is the home-channel lookup, not a message."""
    return [c for c in calls if c[:2] != ("send", "--list")]


def _skipped():
    return journal.read_entries(PLAN, kinds=["factory.notify_skipped"])


def _front(notify_line: str) -> str:
    return f"---\ntype: plan\nnotify: {notify_line}\n---\n# G\n\n## Ship\nid:: ship\n"


# --- notify.is_off -------------------------------------------------------------------------

@pytest.mark.parametrize("v", ["off", "OFF", " Off ", "none", "None", "false", "False", False])
def test_is_off_reads_the_words_and_a_real_yaml_false(v):
    assert notify.is_off(v)


@pytest.mark.parametrize("v", [None, "", "telegram", "telegram:42", "discord:#ops", True, "on", "no"])
def test_is_off_leaves_everything_else_alone(v):
    """None and True are not off: nothing said here is not 'no messages', and neither is any other target."""
    assert not notify.is_off(v)


# --- notify.skipped ------------------------------------------------------------------------

def test_skipped_journals_once_per_key(env):
    assert notify.skipped("k1", PLAN, "ship", "notify is off") is True
    assert notify.skipped("k1", PLAN, "ship", "notify is off") is False      # the same key again: nothing
    assert notify.skipped("k2", PLAN, "ship", "notify is off") is True       # a new key: one more line
    assert notify.skipped("", PLAN, "ship", "notify is off") is False        # no key: nothing to remember
    got = _skipped()
    assert [e["key"] for e in got] == ["k1", "k2"]
    assert all(e["reason"] == "notify is off" and e["node"] == "ship" for e in got)


# --- the plan says off ---------------------------------------------------------------------

def test_a_stuck_task_with_notify_off_is_never_sent_and_journaled_once(env, hermes):
    """Two ticks over the same stuck card: `hermes send` is never called and exactly one
    factory.notify_skipped line is written."""
    _plan(env, _front("off"))
    n = SimpleNamespace(id="ship", title="Ship")
    evs = [{"kind": "blocked", "id": 9, "reason": "needs the owner's call"}]
    k = {"status": "blocked", "last_run": {"outcome": "scheduled"}}          # held, not queued-at-creation
    first = factory._lane_raise_stop(PLAN, n, "t_c1", evs, factory.Index(PLAN), k)
    second = factory._lane_raise_stop(PLAN, n, "t_c1", evs, factory.Index(PLAN), k)
    assert first and first[0]["did"] == "raised"
    assert second == []                                    # the raise is journaled: nothing new to tell
    assert _sends(hermes) == []                            # `hermes send` was never called
    got = _skipped()
    assert [e["key"] for e in got] == ["raised:t_c1:9"]
    assert got[0]["reason"] == "notify is off" and got[0]["node"] == "ship"
    assert not journal.read_entries(PLAN, kinds=["factory.notified"])


def test_the_same_key_skips_once_across_two_ticks(env, hermes):
    """The notify step of two ticks: one line, and not even the home-channel lookup runs."""
    _plan(env, _front("off"))
    factory._notify_owner(PLAN, "ship", "k", "why")
    factory._notify_owner(PLAN, "ship", "k", "why")
    assert hermes == []
    assert [e["key"] for e in _skipped()] == ["k"]


@pytest.mark.parametrize("word", ["off", "OFF", "Off", "none", "None", "false", "FALSE", '"off"', "true"])
def test_every_off_word_in_a_plan_sends_nothing(env, hermes, word):
    """A plan's frontmatter is read by the tiny YAML-subset reader, so every word arrives as text; only the off
    words turn messaging off (`true` is a target, not a switch)."""
    _plan(env, _front(word))
    factory._notify_owner(PLAN, "ship", "k", "why")
    if word == "true":
        assert hermes == [("send", "why — #/plan/P/off.md/ship", "-t", "true")]
        assert _skipped() == []
    else:
        assert hermes == []
        assert [e["key"] for e in _skipped()] == ["k"]


# --- the plan wins over the setting --------------------------------------------------------

def test_the_plan_notify_line_wins_over_the_setting(env, hermes):
    settings.save({"notify.target": "off"})
    _plan(env, _front("telegram"))
    factory._notify_owner(PLAN, "ship", "k", "why")
    assert hermes == [("send", "why — #/plan/P/off.md/ship", "-t", "telegram")]
    assert _skipped() == []


# --- the setting is the default for every plan ---------------------------------------------

def test_the_setting_is_the_default_target_for_every_plan(env, hermes):
    settings.save({"notify.target": "discord:#ops"})
    _plan(env)                                             # no notify: line at all
    factory._notify_owner(PLAN, "ship", "k", "why")
    assert hermes == [("send", "why — #/plan/P/off.md/ship", "-t", "discord:#ops")]


def test_the_setting_can_turn_messages_off(env, hermes):
    settings.save({"notify.target": "off"})
    _plan(env)
    factory._notify_owner(PLAN, "ship", "k", "why")
    assert hermes == []
    assert [e["reason"] for e in _skipped()] == ["notify is off"]


def test_a_blank_notify_line_falls_through_to_the_setting(env, hermes):
    settings.save({"notify.target": "discord:#ops"})
    _plan(env, "---\ntype: plan\nnotify:\n---\n# G\n\n## Ship\nid:: ship\n")
    factory._notify_owner(PLAN, "ship", "k", "why")
    assert hermes == [("send", "why — #/plan/P/off.md/ship", "-t", "discord:#ops")]


def test_no_notify_line_and_no_setting_is_the_home_channel(env, hermes):
    """Today's behaviour is kept: nothing set anywhere means the home channel."""
    _plan(env)
    factory._notify_owner(PLAN, "ship", "k", "why")
    assert hermes == [("send", "--list", "--json"),
                      ("send", "why — #/plan/P/off.md/ship\n" + notify.NO_PLACE_SET, "-t", "telegram")]


def test_an_unreadable_plan_still_uses_the_setting(env, hermes, monkeypatch):
    settings.save({"notify.target": "discord:#ops"})

    def boom(*a, **kw):
        raise OSError("vault unreadable")

    monkeypatch.setattr(service, "load_plan", boom)
    factory._notify_owner(PLAN, "ship", "k", "why")
    assert hermes == [("send", "why — #/plan/P/off.md/ship", "-t", "discord:#ops")]


# --- the setting itself --------------------------------------------------------------------

def test_the_setting_is_registered_for_the_settings_screen():
    s = settings.BY_KEY["notify.target"]
    assert (s.section, s.label, s.type, s.default) == ("general", "Where the factory messages you", "str", "")
    assert s.section in settings.SECTIONS                 # the Settings screen groups by section
    assert s.help and len(s.help) > 15
    assert settings.get("notify.target") == ""            # default: the home channel


def test_the_setting_round_trips_through_the_settings_file(env):
    settings.save({"notify.target": "discord:#ops"})
    assert settings.get("notify.target") == "discord:#ops"
    settings.save({"notify.target": ""})
    assert settings.get("notify.target") == ""
