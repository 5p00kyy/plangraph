"""`plangraph update --check`: the newest release, how this install got here, and the one line it prints.

`plangraph update` itself: the steps it runs as stubbed subprocesses (update._run), the server it asks
as a stubbed GET (update._get_json), the poll clock as a stubbed sleep (update._sleep/_clock), and the
one confirmation as a stubbed input — no test touches the network or the real install.
"""
import json
import sys
import time
import types

import pytest

from plangraph import cli, registry, service, settings, update

WHEEL = "https://github.com/5p00kyy/plangraph/releases/download/v0.3.0/plangraph-0.3.0-py3-none-any.whl"


def release(tag="v0.3.0", prerelease=False):
    """A GitHub releases/latest payload: one source archive and one wheel among the assets."""
    return {"tag_name": tag,
            "published_at": "2026-12-11T09:00:00Z",
            "prerelease": prerelease,
            "assets": [
                {"name": "Source code (zip)", "browser_download_url": "https://example.invalid/x.zip"},
                {"name": f"{tag.lstrip('vV')}.tar.gz", "browser_download_url": "https://example.invalid/x.tar.gz"},
                {"name": "plangraph-0.3.0-py3-none-any.whl", "browser_download_url": WHEEL},
            ]}


class _FakeFetch:
    """Stands in for update._fetch: every call answers with `payload` (None = offline)."""

    def __init__(self, monkeypatch, payload=None):
        self.payload, self.calls = payload, []
        monkeypatch.setattr(update, "_fetch", self)

    def __call__(self, timeout=5):
        self.calls.append(timeout)
        return self.payload


@pytest.fixture()
def data_home(tmp_path, monkeypatch):
    """plangraph's data folder under a temp dir, so the cache never touches the real one."""
    home = tmp_path / "xdg"
    monkeypatch.setenv("XDG_DATA_HOME", str(home))
    return home / "plangraph"


@pytest.fixture()
def vault(tmp_path, monkeypatch):
    monkeypatch.setattr(service, "VAULT", tmp_path)
    (tmp_path / "p.md").write_text("---\ntype: plan\n---\n# P\n\n## One\nid:: one\n")
    return tmp_path


def _age_cache(data_home, hours):
    p = data_home / update.CACHE_NAME
    d = json.loads(p.read_text(encoding="utf-8"))
    d["cached_at"] = time.time() - hours * 3600
    p.write_text(json.dumps(d), encoding="utf-8")


def run(capsys, *argv):
    code = cli.main(list(argv))
    cap = capsys.readouterr()
    assert "Traceback" not in cap.out + cap.err
    return code, cap.out.strip()


def latest_or_fail():
    d = update.latest()
    assert d is not None, "latest() should have answered"
    return d


# ---- latest(): the answer, its shape, and the 24 h cache ----

def test_latest_reads_the_tag_the_wheel_and_the_published_date(data_home, monkeypatch):
    f = _FakeFetch(monkeypatch, release())
    d = latest_or_fail()
    assert d["tag"] == "v0.3.0"
    assert d["version"] == "0.3.0"                      # the tag without its v
    assert d["wheel_url"] == WHEEL                      # the .whl asset, not the source archives
    assert d["published"] == "2026-12-11T09:00:00Z"
    assert f.calls == [5]                               # the default timeout
    assert (data_home / update.CACHE_NAME).is_file()    # the answer is cached in the data folder


def test_the_cached_answer_last_24_hours(data_home, monkeypatch):
    f = _FakeFetch(monkeypatch, release())
    assert latest_or_fail()["tag"] == "v0.3.0"
    assert latest_or_fail()["tag"] == "v0.3.0"          # served from the cache, no second request
    assert len(f.calls) == 1
    _age_cache(data_home, 23)
    update.latest()
    assert len(f.calls) == 1                            # still inside the 24 h
    _age_cache(data_home, 25)
    update.latest()
    assert len(f.calls) == 2                            # stale: asked again, and re-cached


def test_a_corrupt_cache_is_no_cache(data_home, monkeypatch):
    data_home.mkdir(parents=True)
    (data_home / update.CACHE_NAME).write_text("{ not json", encoding="utf-8")
    f = _FakeFetch(monkeypatch, release())
    assert latest_or_fail()["tag"] == "v0.3.0"
    assert len(f.calls) == 1


def test_latest_passes_its_timeout_to_the_request(data_home, monkeypatch):
    f = _FakeFetch(monkeypatch, release())
    update.latest(timeout=0.5)
    assert f.calls == [0.5]


def test_offline_returns_none_and_caches_nothing(data_home, monkeypatch):
    _FakeFetch(monkeypatch, None)
    assert update.latest() is None
    assert not (data_home / update.CACHE_NAME).exists()


@pytest.mark.parametrize("payload", [
    {"assets": []},                                     # no tag_name at all
    {"tag_name": "   "},                                # a blank tag
    [release()],                                        # a list, not one release
    "v0.3.0",                                           # not an object
])
def test_malformed_answers_return_none(data_home, monkeypatch, payload):
    _FakeFetch(monkeypatch, payload)
    assert update.latest() is None


def test_latest_never_raises_even_when_the_fetch_does(data_home, monkeypatch):
    def boom(timeout=5):
        raise RuntimeError("the stub went bad")
    monkeypatch.setattr(update, "_fetch", boom)
    assert update.latest() is None


def test_a_release_without_a_wheel_still_answers(data_home, monkeypatch):
    payload = release()
    payload["assets"] = [{"name": "plangraph-0.3.0.tar.gz", "browser_download_url": "https://example.invalid/x.tar.gz"}]
    _FakeFetch(monkeypatch, payload)
    d = latest_or_fail()
    assert d["tag"] == "v0.3.0" and d["wheel_url"] is None


# ---- _fetch itself: the real request, stubbed at urlopen ----

class _Resp:
    def __init__(self, body):
        self._body = body

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def test_fetch_returns_none_when_offline_or_rate_limited(monkeypatch):
    import urllib.error
    import urllib.request

    def offline(req, timeout=None):
        raise urllib.error.URLError("no route to host")

    def rate_limited(req, timeout=None):
        import email.message
        hdrs = email.message.Message()
        hdrs["Retry-After"] = "60"
        raise urllib.error.HTTPError(req.full_url, 403, "rate limited", hdrs, None)

    monkeypatch.setattr(urllib.request, "urlopen", offline)
    assert update._fetch(1) is None
    monkeypatch.setattr(urllib.request, "urlopen", rate_limited)
    assert update._fetch(1) is None


def test_fetch_returns_none_on_a_malformed_body(monkeypatch):
    import urllib.request
    monkeypatch.setattr(urllib.request, "urlopen", lambda req, timeout=None: _Resp(b"not json"))
    assert update._fetch(1) is None
    monkeypatch.setattr(urllib.request, "urlopen",
                        lambda req, timeout=None: _Resp(json.dumps(release()).encode()))
    assert update._fetch(1)["tag_name"] == "v0.3.0"


# ---- how_installed(): pipx, source, pip, unknown ----

def test_how_installed_sees_a_pipx_venv(monkeypatch):
    monkeypatch.setattr(sys, "prefix", "/srv/u/.local/share/pipx/venvs/plangraph")
    assert update.how_installed() == "pipx"


def test_a_venv_that_is_not_pipx_is_not_pipx(monkeypatch):
    monkeypatch.setattr(sys, "prefix", "/opt/venvs/plangraph")
    monkeypatch.setattr(registry, "_is_checkout", lambda: False)
    monkeypatch.setattr("importlib.metadata.version", lambda name: "0.2.0")
    assert update.how_installed() == "pip"


def test_how_installed_sees_a_source_checkout(monkeypatch):
    monkeypatch.setattr(sys, "prefix", "/opt/venvs/plangraph")
    monkeypatch.setattr(registry, "_is_checkout", lambda: True)
    assert update.how_installed() == "source"


def test_how_installed_sees_a_plain_pip_install(monkeypatch):
    monkeypatch.setattr(sys, "prefix", "/usr/local/lib/python3.12/site-packages")
    monkeypatch.setattr(registry, "_is_checkout", lambda: False)
    monkeypatch.setattr("importlib.metadata.version", lambda name: "0.2.0")
    assert update.how_installed() == "pip"


def test_how_installed_says_unknown_when_nothing_is_known(monkeypatch):
    from importlib.metadata import PackageNotFoundError

    def missing(name):
        raise PackageNotFoundError(name)

    monkeypatch.setattr(sys, "prefix", "/opt/venvs/plangraph")
    monkeypatch.setattr(registry, "_is_checkout", lambda: False)
    monkeypatch.setattr("importlib.metadata.version", missing)
    assert update.how_installed() == "unknown"


# ---- is_newer: the offer decision, adversarial cases included ----

@pytest.mark.parametrize("tag,flag,current,expected", [
    ("v0.3.0", False, "0.2.1", True),
    ("0.3.0", False, "0.2.1", True),                    # a tag without its v
    ("v10.0.0", False, "9.9.9", True),                  # numbers, not letters
    ("v0.2.1", False, "0.2.1", False),                  # the same version
    ("v0.2.0", False, "0.2.1", False),                  # a tag older than the running version
    ("v0.3.0rc1", False, "0.2.1", False),               # a pre-release tag
    ("v0.3.0-beta.1", False, "0.2.1", False),
    ("v0.3.0", True, "0.2.1", False),                   # the payload's own prerelease flag
    ("summer-sale", False, "0.2.1", False),             # not a version at all
    ("v0.3", False, "0.3.0", False),                    # 0.3 and 0.3.0 are the same version
    ("v0.3.0", False, "0.3.0rc1", True),                # running a test version: its release is newer
    ("v0.3.0", False, "0.3.0rc1+g0a1b2c3", True),       # ... also when it was built from main
    ("v0.3.0", False, "0.3.0+g0a1b2c3", False),         # main after the release: nothing to offer
    ("v0.2.9", False, "0.3.0rc1", False),               # an older release is never offered to it
    ("v0.4.0", False, "0.3.0rc1", True),                # ... but a newer stable is offered
])
def test_is_newer(tag, flag, current, expected):
    assert update.is_newer({"tag": tag, "prerelease": flag}, current) is expected


def test_is_newer_with_nothing_to_offer():
    assert update.is_newer(None, "0.2.1") is False
    assert update.is_newer({}, "0.2.1") is False


# ---- plangraph update --check: one line, both ways ----

def test_update_check_offers_a_newer_release(vault, data_home, capsys, monkeypatch):
    _FakeFetch(monkeypatch, release())
    monkeypatch.setattr("plangraph.__version__", "0.2.1")
    monkeypatch.setattr(update, "how_installed", lambda: "pipx")
    code, out = run(capsys, "update", "--check")
    assert code == 0
    assert out == "0.2.1 -> 0.3.0 (pipx): plangraph update"
    assert "\n" not in out
    assert (data_home / update.CACHE_NAME).is_file()    # the answer went into the data folder


@pytest.mark.parametrize("payload", [
    release(tag="v0.2.1"),                             # the same version
    release(tag="v0.1.9"),                             # a tag older than the running version
    release(tag="v0.3.0rc1"),                          # a pre-release
    release(tag="v0.3.0", prerelease=True),            # the payload says pre-release
    None,                                              # offline
])
def test_update_check_says_up_to_date(vault, data_home, capsys, monkeypatch, payload):
    _FakeFetch(monkeypatch, payload)
    monkeypatch.setattr("plangraph.__version__", "0.2.1")
    code, out = run(capsys, "update", "--check")
    assert code == 0
    assert out == "up to date"


def test_update_without_check_says_what_it_needs(vault, data_home, capsys, monkeypatch):
    # the old contract (a bare `update` refusing without --check) is replaced below by the run tests:
    # a bare `plangraph update` now updates. Kept here as the offline branch of the new contract.
    _FakeFetch(monkeypatch, None)
    monkeypatch.setattr(update, "how_installed", lambda: "pipx")
    code, out = run(capsys, "update", "--yes")
    assert code == 1
    assert out.startswith("ERROR: ") and "\n" not in out and "nothing changed" in out


# ---- plangraph update: the run, its steps, its confirmation, its failures -----------------------------------

class _FakeResult:
    """What a stubbed subprocess reports: returncode, stdout, stderr."""

    def __init__(self, returncode=0, stdout="", stderr=""):
        self.returncode, self.stdout, self.stderr = returncode, stdout, stderr


class _FakeRunner:
    """Stands in for update._run: records every argv, answers from the first `answers` entry whose
    prefix matches, and falls back to `default`. No test touches the real install."""

    def __init__(self, monkeypatch, answers=None, default=None):
        self.calls, self.answers = [], list(answers or [])
        self.default = default if default is not None else _FakeResult()
        monkeypatch.setattr(update, "_run", self)

    def __call__(self, argv, timeout=300):
        self.calls.append(list(argv))
        for match, result in self.answers:
            if list(argv)[:len(match)] == list(match):
                return result
        return self.default


class _FakeServer:
    """Stands in for update._get_json: every call answers with `payload` (None = nothing listening)."""

    def __init__(self, monkeypatch, payload=None):
        self.calls, self.payload = [], payload
        monkeypatch.setattr(update, "_get_json", self)

    def __call__(self, url, timeout=5):
        self.calls.append(url)
        return self.payload


class _ScriptedServer:
    """Stands in for update._get_json: answers from `script` in order, the last entry repeating. Models
    a server that is not up yet and then comes up — what a `Type=simple` restart looks like."""

    def __init__(self, monkeypatch, script):
        self.calls, self.script = [], list(script)
        monkeypatch.setattr(update, "_get_json", self)

    def __call__(self, url, timeout=5):
        self.calls.append(url)
        return self.script[min(len(self.calls) - 1, len(self.script) - 1)]


def _no_real_wait(monkeypatch):
    """The poll clock for tests that run the deadline out: every _sleep advances it, so the bounded
    deadline passes without real time. The check still polls; only the waiting is stubbed."""
    clock = [0.0]
    monkeypatch.setattr(update, "_clock", lambda: clock[0])
    monkeypatch.setattr(update, "_sleep", lambda s: clock.__setitem__(0, clock[0] + s))


DOCTOR_CLEAN = json.dumps([{"id": "hermes", "state": "ok", "say": "Hermes Agent is installed.", "fix": ""}])
LAST_SETUP = {"preset": "local", "names": {"builder": "fb", "reviewer": "rv", "planner": "pl"},
              "at": "2026-12-01T00:00:00"}
UNIT_LINE = "plangraph.service\tenabled\t\n"


@pytest.fixture()
def upd(vault, data_home, monkeypatch):
    """A pipx install of 0.2.1 with 0.3.0 out: every external call stubbed, the server answering the new
    version, doctor clean, the last setup remembered, the unit present. Tests flip one stub at a time."""
    monkeypatch.setattr("plangraph.__version__", "0.2.1")
    monkeypatch.setattr(update, "how_installed", lambda: "pipx")
    _FakeFetch(monkeypatch, release())
    monkeypatch.setenv("PLANGRAPH_VAULT", str(vault))
    monkeypatch.delenv("PLANGRAPH_HOST", raising=False)
    monkeypatch.delenv("PLANGRAPH_PORT", raising=False)
    monkeypatch.setattr(registry, "last_setup", lambda: dict(LAST_SETUP))
    server = _FakeServer(monkeypatch, {"version": "0.3.0", "build": "b"})
    runner = _FakeRunner(monkeypatch, answers=[(["systemctl", "--user", "list-unit-files"],
                                                _FakeResult(0, UNIT_LINE))],
                         default=_FakeResult(0, DOCTOR_CLEAN))
    return types.SimpleNamespace(runner=runner, server=server, vault=vault)


def test_pipx_update_runs_the_steps_in_order_and_says_what_it_found(upd, capsys):
    code, out = run(capsys, "update", "--yes")
    assert code == 0
    assert [c[:3] for c in upd.runner.calls] == [
        ["pipx", "install", "--force"],
        ["plangraph", "hermes", "setup"],
        ["systemctl", "--user", "list-unit-files"],
        ["systemctl", "--user", "restart"],
        ["plangraph", "hermes", "doctor"],
    ]
    assert upd.runner.calls[1] == ["plangraph", "hermes", "setup", "--preset", "local", "--apply",
                                   "--builder", "fb", "--reviewer", "rv", "--planner", "pl"]
    assert out.startswith("0.2.1 -> 0.3.0 (pipx)")
    assert "installed 0.3.0 (pipx install --force)" in out
    assert "hermes setup re-applied (preset local)" in out
    assert "restarted plangraph.service" in out
    assert "server: plangraph 0.3.0 at http://127.0.0.1:8470/api/version" in out
    assert f"plans folder: {upd.vault} (Settings), still there" in out
    assert "hermes doctor: clean" in out


def test_the_one_confirmation_runs_the_update_when_answered_yes(upd, capsys, monkeypatch):
    asked = []
    monkeypatch.setattr("builtins.input", lambda: (asked.append(1), "y")[1])
    code, out = run(capsys, "update")
    assert code == 0
    assert len(asked) == 1                            # exactly one confirmation
    assert "Update 0.2.1 -> 0.3.0 via pipx? [y/N]" in out
    assert any(c[0] == "pipx" for c in upd.runner.calls)


def test_a_no_to_the_confirmation_changes_nothing(upd, capsys, monkeypatch):
    monkeypatch.setattr("builtins.input", lambda: "n")
    code, out = run(capsys, "update")
    assert code == 0
    assert "nothing changed: 0.2.1 stays installed" in out
    assert upd.runner.calls == []


def test_no_terminal_to_ask_changes_nothing(upd, capsys, monkeypatch):
    def eof():
        raise EOFError
    monkeypatch.setattr("builtins.input", eof)
    code, out = run(capsys, "update")
    assert code == 0
    assert "nothing changed: 0.2.1 stays installed" in out
    assert upd.runner.calls == []


def test_up_to_date_runs_nothing(upd, capsys, monkeypatch):
    _FakeFetch(monkeypatch, release(tag="v0.2.1"))
    code, out = run(capsys, "update", "--yes")
    assert code == 0
    assert out.startswith("up to date")
    assert upd.runner.calls == []


@pytest.mark.parametrize("mode,expect", [
    ("source", ["git pull", "pipx install --force ."]),
    ("pip", ["python -m pip install --upgrade " + WHEEL]),
    ("unknown", ["python -m pip install --upgrade " + WHEEL]),
])
def test_other_installs_print_the_exact_commands_instead_of_running(upd, capsys, monkeypatch, mode, expect):
    monkeypatch.setattr(update, "how_installed", lambda: mode)
    code, out = run(capsys, "update", "--yes")
    assert code == 0
    assert f"(0.2.1 -> 0.3.0 ({mode}))" in out or f"({mode})" in out
    for line in expect:
        assert line in out
    assert upd.runner.calls == []


def test_a_failed_reinstall_stops_before_setup_and_restart_and_says_the_old_version(upd, capsys, monkeypatch):
    runner = _FakeRunner(monkeypatch, answers=[(["pipx"], _FakeResult(1, "", "Connection reset by peer"))],
                         default=_FakeResult(0, DOCTOR_CLEAN))
    code, out = run(capsys, "update", "--yes")
    assert code == 1
    assert out.startswith("ERROR: ")
    assert "0.2.1 is still installed" in out
    assert "setup and restart were not run" in out
    assert [c[:2] for c in runner.calls] == [["pipx", "install"]]


def test_a_release_without_a_wheel_is_said_plainly(upd, capsys, monkeypatch):
    payload = release()
    payload["assets"] = [{"name": "x.tar.gz", "browser_download_url": "https://example.invalid/x.tar.gz"}]
    _FakeFetch(monkeypatch, payload)
    code, out = run(capsys, "update", "--yes")
    assert code == 1
    assert "no wheel asset" in out and "stays installed" in out
    assert upd.runner.calls == []


def test_a_failed_setup_is_said_and_the_restart_still_runs(upd, capsys, monkeypatch):
    _FakeRunner(monkeypatch, answers=[
        (["plangraph", "hermes", "setup"], _FakeResult(1, "", "boom")),
        (["systemctl", "--user", "list-unit-files"], _FakeResult(0, UNIT_LINE)),
    ], default=_FakeResult(0, DOCTOR_CLEAN))
    code, out = run(capsys, "update", "--yes")
    assert code == 1
    assert "plangraph hermes setup failed (exit 1)" in out
    assert "restarted plangraph.service" in out


def test_no_setup_remembered_is_said_and_skipped(upd, capsys, monkeypatch):
    monkeypatch.setattr(registry, "last_setup", lambda: None)
    code, out = run(capsys, "update", "--yes")
    assert code == 0
    assert "nothing remembered on this machine (never applied); skipped" in out
    assert not any(c[:3] == ["plangraph", "hermes", "setup"] for c in upd.runner.calls)


def test_a_missing_unit_is_said_plainly(upd, capsys, monkeypatch):
    runner = _FakeRunner(monkeypatch, answers=[(["systemctl", "--user", "list-unit-files"], _FakeResult(0, ""))],
                         default=_FakeResult(0, DOCTOR_CLEAN))
    code, out = run(capsys, "update", "--yes")
    assert code == 0
    assert "no plangraph.service unit" in out and "restart it by hand" in out
    assert not any("restart" in c for c in runner.calls)


def test_systemctl_missing_is_said_plainly(upd, capsys, monkeypatch):
    def no_systemctl(argv, timeout=300):
        if argv[0] == "systemctl":
            raise FileNotFoundError(2, "No such file or directory: 'systemctl'")
        return _FakeResult(0, DOCTOR_CLEAN)
    monkeypatch.setattr(update, "_run", no_systemctl)
    code, out = run(capsys, "update", "--yes")
    assert code == 0
    assert "systemctl is not on PATH" in out


def test_a_server_still_on_the_old_version_is_a_finding(upd, capsys, monkeypatch):
    server = _FakeServer(monkeypatch, {"version": "0.2.1", "build": "b"})
    _no_real_wait(monkeypatch)                        # the restart poll runs its deadline out on the stubbed clock
    code, out = run(capsys, "update", "--yes")
    assert code == 1
    assert "server: still 0.2.1" in out
    assert len(server.calls) > 1                       # polled until the deadline, not a single probe


def test_a_server_that_is_not_answering_is_a_finding(upd, capsys, monkeypatch):
    server = _FakeServer(monkeypatch, None)
    _no_real_wait(monkeypatch)                         # the restart poll runs its deadline out on the stubbed clock
    code, out = run(capsys, "update", "--yes")
    assert code == 1
    assert "nothing answering" in out
    assert len(server.calls) > 1


def test_a_restarted_server_that_takes_its_time_is_waited_for(upd, capsys, monkeypatch):
    # A `Type=simple` unit: `systemctl restart` returns before the server listens (~1 s measured on this
    # host), so the check must poll for the new version, not call a successful update a failure.
    server = _ScriptedServer(monkeypatch, [None,
                                           {"version": "0.2.1", "build": "b"},
                                           {"version": "0.3.0", "build": "b"}])
    slept = []
    monkeypatch.setattr(update, "_sleep", slept.append)
    code, out = run(capsys, "update", "--yes")
    assert code == 0
    assert "server: plangraph 0.3.0 at http://127.0.0.1:8470/api/version" in out
    assert len(server.calls) == 3                      # it waited through the not-yet-up answers
    assert slept == [update.POLL_INTERVAL_SECONDS] * 2


def test_a_gone_plans_folder_is_a_finding(upd, capsys, monkeypatch):
    monkeypatch.setenv("PLANGRAPH_VAULT", str(upd.vault / "gone"))
    code, out = run(capsys, "update", "--yes")
    assert code == 1
    assert "is gone (Settings still names it)" in out


def test_a_doctor_that_is_not_clean_is_said_with_its_first_fix(upd, capsys, monkeypatch):
    doctor = json.dumps([{"id": "hermes", "state": "fix",
                          "say": "Hermes Agent is not installed, so nothing can run tasks.",
                          "fix": "install Hermes Agent"}])
    _FakeRunner(monkeypatch, answers=[
        (["systemctl", "--user", "list-unit-files"], _FakeResult(0, UNIT_LINE)),
        (["plangraph", "hermes", "doctor"], _FakeResult(1, doctor, "")),
    ], default=_FakeResult(0, DOCTOR_CLEAN))
    code, out = run(capsys, "update", "--yes")
    assert code == 1
    assert "hermes doctor: not clean — Hermes Agent is not installed" in out