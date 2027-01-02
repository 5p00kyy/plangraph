"""Keep the whole test session out of the real plangraph journal, and out of the host's XDG settings."""
import os
from pathlib import Path

import pytest


@pytest.fixture(scope="session", autouse=True)
def _journal_to_tmp(tmp_path_factory):
    os.environ["PLANGRAPH_JOURNAL_DIR"] = str(tmp_path_factory.mktemp("plangraph-journal"))
    yield
    os.environ.pop("PLANGRAPH_JOURNAL_DIR", None)


@pytest.fixture(scope="session", autouse=True)
def _home_to_tmp_between_tests(tmp_path_factory):
    """A thread a test left running outlives that test's own environment. What it then writes (a shared plan's
    last check, say) has to land here, never in the real list of shared plans on this machine."""
    from plangraph import paths
    spare = tmp_path_factory.mktemp("plangraph-spare")
    real = paths._base
    home = Path.home()

    def base(var: str, default: tuple[str, ...]) -> Path:
        got = real(var, default)
        return spare.joinpath(*default) if got == home.joinpath(*default) else got
    paths._base = base
    yield
    paths._base = real


@pytest.fixture(autouse=True)
def _no_host_xdg(monkeypatch):
    """plangraph follows $XDG_*_HOME; a developer's own settings must not change what a test sees.
    tests/test_paths.py sets them per test."""
    for v in ("XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME", "XDG_CACHE_HOME"):
        monkeypatch.delenv(v, raising=False)


@pytest.fixture(autouse=True)
def _settings_to_tmp(tmp_path, monkeypatch):
    """No test may write the host's plangraph settings: `hermes setup --apply` saves `setup.*` there, and any test
    that applies setup without its own PLANGRAPH_CONFIG would otherwise rewrite ~/.config/plangraph/config.yaml.
    Tests that set PLANGRAPH_CONFIG (or delete it, as tests/test_paths.py does) still win."""
    monkeypatch.setenv("PLANGRAPH_CONFIG", str(tmp_path / "plangraph-settings.yaml"))


@pytest.fixture(autouse=True)
def _no_host_graphify_override(monkeypatch):
    """A developer's own $PLANGRAPH_GRAPHIFY must not change which graphify a test runs; tests that want one set it."""
    for v in ("PLANGRAPH_GRAPHIFY", "PLANGRAPH_REMOTE_GRAPHIFY"):
        monkeypatch.delenv(v, raising=False)


@pytest.fixture(autouse=True)
def _code_map_cache_to_tmp(tmp_path, monkeypatch):
    """No test may read or write the host's code-map cache. A map is kept under a key made from the repo's path, and
    pytest hands out the same temp paths again, so a map left by an older run was read as this run's repo and moved
    its risk score: the same safe task landed as "checked" on one machine and "watched" on another.
    Tests that point `overlays.GRAPHIFY_CACHE` somewhere themselves still win."""
    from plangraph import overlays
    monkeypatch.setattr(overlays, "GRAPHIFY_CACHE", tmp_path / "code-map-cache")


@pytest.fixture(autouse=True)
def _hermes_on_path(monkeypatch):
    """Tests that fake `dispatch._hermes` behave the same on a machine without Hermes installed.
    tests/test_no_hermes.py puts the missing command back for its own tests."""
    import shutil
    real = shutil.which
    monkeypatch.setattr(shutil, "which", lambda cmd, *a, **k: real(cmd, *a, **k) or ("/usr/bin/hermes" if cmd == "hermes" else None))


@pytest.fixture(autouse=True)
def _no_first_run_folder(monkeypatch):
    """Entry points create ~/plangraph on a first run; no test may do that in the real home.
    tests/test_plans_folder.py turns it back on with a temp HOME."""
    from plangraph import settings
    monkeypatch.setattr(settings, "FIRST_RUN_SETUP", False)


class FakeHermes:
    """Stands in for the `hermes` CLI inside plangraph.registry. Records every call; `skills opt-in --sync`
    seeds the bundled skills the way Hermes does; `gateway status` prints what a fresh install prints."""
    FRESH = ("✗ Gateway is not running\n\nTo start:\n  hermes gateway run      # Run in foreground\n"
             "  hermes gateway install  # Install as user service\n")
    STOPPED = "✗ user gateway service is stopped\n  Run: hermes gateway start\n"
    BUNDLED = ("hermes-agent", "devops/sdlc-review")

    def __init__(self, registry):
        self.registry, self.calls, self.gateway_status, self.fail_sync = registry, [], self.FRESH, False
        self.fail_config_set = False

    def __call__(self, *args, timeout=120):
        import subprocess
        self.calls.append(args)
        out, rc = "", 0
        if args[:2] == ("gateway", "status"):
            out = self.gateway_status
        elif len(args) == 6 and args[0] == "-p" and args[2:4] == ("config", "set"):
            # `hermes -p NAME config set KEY VALUE`: sets one key (a stand-in: the real one keeps the file's comments)
            import yaml
            cfgp = self.registry.HERMES / "profiles" / args[1] / "config.yaml"
            if self.fail_config_set or not cfgp.is_file():
                return subprocess.CompletedProcess(args, 1, "", "boom")
            data = yaml.safe_load(cfgp.read_text()) or {}
            node = data
            *path, last = args[4].split(".")
            for part in path:
                node = node.setdefault(part, {})
            node[last] = yaml.safe_load(args[5])
            old = cfgp.read_text()
            keep = "".join(ln + "\n" for ln in old.splitlines() if ln.lstrip().startswith("#"))   # as the real one keeps them
            cfgp.write_text(keep + yaml.safe_dump(data, sort_keys=False))
        elif len(args) == 5 and args[0] == "-p" and args[2:] == ("skills", "opt-in", "--sync"):
            if self.fail_sync or not (self.registry.HERMES / "profiles" / args[1] / "config.yaml").is_file():
                return subprocess.CompletedProcess(args, 1, "", "boom")   # real hermes: no such profile
            for rel in self.BUNDLED:
                d = self.registry.HERMES / "profiles" / args[1] / "skills" / rel
                d.mkdir(parents=True, exist_ok=True)
                (d / "SKILL.md").write_text(f"---\nname: {d.name}\ndescription: x\n---\n")
        return subprocess.CompletedProcess(args, rc, out, "")


@pytest.fixture(autouse=True)
def fake_hermes(monkeypatch):
    """No test may run the real `hermes` through plangraph.registry (it would read or write a real Hermes home)."""
    from plangraph import registry
    fake = FakeHermes(registry)
    monkeypatch.setattr(registry, "_hermes", fake)
    registry._GATEWAY_FIX.clear()       # the kept answer of `hermes gateway status` must not outlive a test
    registry._SERVICE_UP.clear()
    return fake


@pytest.fixture(autouse=True)
def _no_real_gateway(monkeypatch):
    """No test may ask the real Hermes gateway for an attach ticket (`hermes gateway attach`), and what plangraph kept
    about the gateway must not outlive a test. A test that wants an answering gateway fakes `_gateway_call`."""
    from plangraph import agent_config, hermes_gateway

    real = hermes_gateway.grant

    def refuse(cmd=None):
        if cmd is None:         # the default command is the real `hermes`; a test that names its own command is its own fake
            raise hermes_gateway.GatewayError("no gateway in tests")
        return real(cmd)
    monkeypatch.setattr(hermes_gateway, "grant", refuse)
    agent_config._CACHE.clear()
    agent_config._WAITING.clear()


@pytest.fixture(autouse=True)
def _git_identity_set(monkeypatch):
    """The doctor asks git who the builder commits as; a test box may have no identity. Tests of that check override this."""
    from plangraph import registry
    real = registry._git_config
    monkeypatch.setattr(registry, "_git_config", lambda key, repo=None: "Test User" if key == "user.name" else "test@example.com")
    return real   # the real reader, for the test that checks it


@pytest.fixture()
def own_group_server(tmp_path):
    """A command that starts a server in a process group of its own, as Playwright does, and then hangs.
    `.cmd` runs it; `.stopped()` says whether the server went away (and ends it when it did not)."""
    import signal
    import subprocess
    import sys
    import time
    from types import SimpleNamespace
    script, pidfile = tmp_path / "own_group_server.py", tmp_path / "server.pid"
    script.write_text(
        "import subprocess, sys, time\n"
        "p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'], start_new_session=True,\n"
        "                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)\n"
        f"open({str(pidfile)!r}, 'w').write(str(p.pid))\n"
        "time.sleep(60)\n")

    def stopped() -> bool:
        pid = int(pidfile.read_text())
        for _ in range(50):
            state = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True).stdout.strip()
            if not state or state.startswith("Z"):
                return True
            time.sleep(0.1)
        os.kill(pid, signal.SIGKILL)
        return False

    return SimpleNamespace(cmd=[sys.executable, str(script)], pidfile=pidfile, stopped=stopped)


def pytest_configure(config):
    config.addinivalue_line("markers", "live: needs a live Hermes Agent or a headless Chromium; CI deselects these (-m 'not live')")


def pytest_collection_modifyitems(config, items):
    """Tests that skip themselves without a headless Chromium carry the `live` marker, so CI can deselect them by name."""
    for item in items:
        sk = item.get_closest_marker("skipif")
        if sk and "Chromium" in str(sk.kwargs.get("reason", "")):
            item.add_marker(pytest.mark.live)
