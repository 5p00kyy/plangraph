"""plangraph says when the installed Hermes Agent is older than the one it is tested with
(`registry.HERMES_MIN`): one doctor row, a warning only, nothing refuses to start. The hermes subprocess
is stubbed in every test (the autouse `fake_hermes` stand-in is replaced per test); no test runs the real
`hermes`, and a missing or broken binary never raises."""
import subprocess

import pytest

from plangraph import overlays, registry


def _w(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


@pytest.fixture
def hermes_home(tmp_path, monkeypatch):
    """A minimal fake Hermes home so `doctor()` can run against it; nothing real is read. The version cache
    is cleared around every test: `hermes_version()` caches for the process, and an earlier test in the
    session may have filled it (the autouse `fake_hermes` answers `--version` with nothing)."""
    home = tmp_path / "hermes"
    _w(home / "config.yaml", "model: {default: m1, provider: cloud}\n")
    for name in ("builder", "reviewer", "planner"):
        _w(home / "profiles" / name / "config.yaml", "model: {default: m1, provider: cloud}\n")
    monkeypatch.setattr(registry, "HERMES", home)
    monkeypatch.setattr(overlays, "HERMES", home)
    registry._HERMES_VERSION.clear()
    yield home
    registry._HERMES_VERSION.clear()


def _stub_hermes(monkeypatch, out="", rc=0, error=None):
    """Replace the hermes seam with a recorder; returns the list of calls it saw."""
    calls: list[tuple] = []

    def fake(*args, timeout=120):
        calls.append(args)
        if error is not None:
            raise error
        return subprocess.CompletedProcess(args, rc, out, "")

    monkeypatch.setattr(registry, "_hermes", fake)
    return calls


def _doctor_items(monkeypatch, hermes_home, out="", rc=0, error=None):
    _stub_hermes(monkeypatch, out, rc, error)
    return {i["id"]: i for i in registry.doctor(None, None)}


def test_the_minimum_version_is_a_plain_constant():
    assert registry.HERMES_MIN == "1.0.0"


def test_hermes_version_parses_the_first_line_of_hermes_version(hermes_home, monkeypatch):
    _stub_hermes(monkeypatch, out="Hermes Agent v1.0.0 (2026.9.24) · stable · local 2e0157dd9307\n"
                                  "Install directory: /usr/local/lib/hermes-agent\n")
    assert registry.hermes_version() == "1.0.0"


@pytest.mark.parametrize("line, want", [
    ("Hermes Agent v1.2.3 (2026.1.1)", "1.2.3"),
    ("Hermes Agent 1.2.3", "1.2.3"),
    ("v1.2.3", "1.2.3"),
    ("hermes agent version 1.2.3", "1.2.3"),
    ("1.2", "1.2"),
])
def test_hermes_version_reads_the_version_out_of_what_looks_like_one(hermes_home, monkeypatch, line, want):
    _stub_hermes(monkeypatch, out=line + "\n")
    assert registry.hermes_version() == want


@pytest.mark.parametrize("out, rc", [
    ("", 0),                                        # the command answered, but said nothing
    ("usage: hermes [-h] {gateway,profile}", 0),    # help text, no version
    ("(2026.9.24) release notes", 0),               # a date, not a version
    ("Hermes Agent v1.0.0", 1),                     # failed even though the line looks right
])
def test_hermes_version_is_none_when_the_answer_holds_no_version(hermes_home, monkeypatch, out, rc):
    _stub_hermes(monkeypatch, out=out, rc=rc)
    assert registry.hermes_version() is None


@pytest.mark.parametrize("error", [
    FileNotFoundError(2, "No such file or directory"),        # no `hermes` on PATH at all
    subprocess.TimeoutExpired("--version", 15),               # the command never answered
])
def test_a_missing_or_stuck_hermes_binary_never_raises(hermes_home, monkeypatch, error):
    _stub_hermes(monkeypatch, error=error)
    assert registry.hermes_version() is None                  # and no exception escapes


def test_the_version_is_read_once_per_process(hermes_home, monkeypatch):
    calls = _stub_hermes(monkeypatch, out="Hermes Agent v1.0.0 (2026.9.24)\n")
    assert registry.hermes_version() == "1.0.0"
    assert registry.hermes_version() == "1.0.0"
    items = {i["id"]: i for i in registry.doctor(None, None)}
    assert items["hermes-version"]["state"] == "ok"
    assert calls.count(("--version",)) == 1                 # doctor used the cache, it did not ask again


def test_doctor_says_ok_when_hermes_is_new_enough(hermes_home, monkeypatch):
    items = _doctor_items(monkeypatch, hermes_home, out="Hermes Agent v1.0.0 (2026.9.24)\n")
    item = items["hermes-version"]
    assert item["state"] == "ok"
    assert item["fix"] == ""
    assert "1.0.0" in item["say"]


def test_a_newer_hermes_than_the_minimum_is_ok_too(hermes_home, monkeypatch):
    items = _doctor_items(monkeypatch, hermes_home, out="Hermes Agent v1.10.0 (2026.11.1)\n")
    assert items["hermes-version"]["state"] == "ok"


def test_doctor_warns_when_hermes_is_too_old(hermes_home, monkeypatch):
    items = _doctor_items(monkeypatch, hermes_home, out="Hermes Agent v0.9.0 (2026.8.1)\n")
    item = items["hermes-version"]
    assert item["state"] == "warn"                           # a warning only: nothing refuses to start
    assert item["say"] == (f"plangraph needs Hermes Agent {registry.HERMES_MIN} or newer; "
                           "this is 0.9.0: run hermes update")
    assert "hermes update" in item["fix"]


def test_doctor_warns_when_the_version_cannot_be_read(hermes_home, monkeypatch):
    items = _doctor_items(monkeypatch, hermes_home, error=FileNotFoundError(2, "No such file or directory"))
    item = items["hermes-version"]
    assert item["state"] == "warn"
    assert item["say"] == "could not read the Hermes version"
    assert item["fix"]                                       # every problem carries a fix hint


def test_doctor_warns_when_the_version_output_is_unexpected(hermes_home, monkeypatch):
    items = _doctor_items(monkeypatch, hermes_home, out="usage: hermes [-h]")
    item = items["hermes-version"]
    assert item["state"] == "warn"
    assert item["say"] == "could not read the Hermes version"


def test_the_version_row_is_said_even_when_hermes_is_not_installed(hermes_home, monkeypatch):
    monkeypatch.setattr(registry, "hermes_available", lambda: False)
    items = _doctor_items(monkeypatch, hermes_home, error=FileNotFoundError(2, "No such file or directory"))
    assert items["hermes"]["state"] == "fix"
    assert items["hermes-version"]["state"] == "warn"
    assert items["hermes-version"]["say"] == "could not read the Hermes version"


@pytest.mark.parametrize("have, want, at_least", [
    ("1.10.0", "1.9.0", True),      # numbers, not strings: as text "1.10.0" sorts before "1.9.0"
    ("1.9.0", "1.10.0", False),
    ("1.0.0", "1.0.0", True),       # the minimum itself is new enough
    ("1.0", "1.0.0", True),         # the same version written with fewer parts
    ("0.9.99", "1.0.0", False),
])
def test_versions_compare_as_numbers_not_strings(have, want, at_least):
    assert registry._version_at_least(have, want) is at_least


def test_quick_doctor_never_asks_hermes_for_the_version(hermes_home, monkeypatch):
    calls = _stub_hermes(monkeypatch, out="Hermes Agent v0.9.0 (2026.8.1)\n")
    registry._HERMES_VERSION.clear()                                   # cold cache: the command must not run
    items = {i["id"]: i for i in registry.doctor(None, None, quick=True)}
    item = items["hermes-version"]
    assert item["state"] == "ok" and "not checked in quick mode" in item["say"]
    assert calls == []                                                 # quick mode runs no hermes command


def test_quick_doctor_reads_a_version_cached_earlier(hermes_home, monkeypatch):
    calls = _stub_hermes(monkeypatch, out="Hermes Agent v0.9.0 (2026.8.1)\n")
    assert registry.hermes_version() == "0.9.0"                        # fills the cache with one call
    items = {i["id"]: i for i in registry.doctor(None, None, quick=True)}
    item = items["hermes-version"]
    assert item["state"] == "warn" and "this is 0.9.0" in item["say"]
    assert len(calls) == 1                                             # the quick read did not ask again