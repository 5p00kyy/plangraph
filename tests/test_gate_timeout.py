"""The gate fits inside Hermes's hook timeout (plugins.hook_callback_timeout, default 30 s, max 600).

Setup writes 600 into the builder profile, doctor flags a builder with less, and the gate clamps its
own subprocess limit to just under what the profile config says so it vetoes in plain words before
Hermes does. Everything runs on a temp HERMES_HOME; no real profile is read.
"""
import yaml
import pytest

from tests.test_doctor import env as doctor_env, _w, P  # noqa: F401  (fixture re-export)
from tests.test_gate_plugin import env as gate_env, load_plugin  # noqa: F401
from tests.test_setup_presets import env as setup_env  # noqa: F401

KEY = "plugins.hook_callback_timeout"


# ---- the gate reads the hook timeout and clamps itself --------------------------------------------

@pytest.fixture()
def gate(tmp_path, monkeypatch):
    home = tmp_path / "hh"
    home.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.delenv("PLANGRAPH_GATE_TIMEOUT", raising=False)
    mod = load_plugin()
    mod.set = lambda text: (home / "config.yaml").write_text(text)
    return mod


def test_default_is_30_without_config(gate):
    assert gate._hook_timeout() == 30.0
    assert gate._timeout() == 25.0                       # 900 clamped to just under 30


@pytest.mark.parametrize("text,want", [
    ("plugins:\n  hook_callback_timeout: 600\n", 600.0),
    ("plugins:\n  enabled: [a]\n  hook_callback_timeout: 120\n", 120.0),
    ("plugins:\n  hook_callback_timeout: 5000\n", 600.0),     # Hermes clamps to 600
    ("plugins:\n  hook_callback_timeout: -3\n", 30.0),
    ("plugins:\n  hook_callback_timeout: soon\n", 30.0),
    ("plugins:\n  enabled: [a]\n", 30.0),
    ("model: x\n", 30.0),
    ("::: not yaml [", 30.0),
    ("plugins:\n  hook_callback_timeout: 0\n", float("inf")),   # Hermes: threaded path disabled
])
def test_reads_the_profile_config(gate, text, want):
    gate.set(text)
    assert gate._hook_timeout() == want


def test_timeout_is_a_little_under_the_hook_timeout(gate):
    gate.set("plugins:\n  hook_callback_timeout: 600\n")
    assert gate._timeout() == 595.0
    gate.set("plugins:\n  hook_callback_timeout: 120\n")
    assert gate._timeout() == 115.0


def test_a_lower_gate_timeout_is_kept(gate, monkeypatch):
    gate.set("plugins:\n  hook_callback_timeout: 600\n")
    monkeypatch.setenv("PLANGRAPH_GATE_TIMEOUT", "60")
    assert gate._timeout() == 60.0
    monkeypatch.setenv("PLANGRAPH_GATE_TIMEOUT", "junk")
    assert gate._timeout() == 595.0


def test_tiny_hook_timeout_still_leaves_room(gate):
    gate.set("plugins:\n  hook_callback_timeout: 2\n")
    assert 1.0 <= gate._timeout() < 2.0


def test_regex_fallback_without_yaml(gate, monkeypatch):
    import builtins
    real = builtins.__import__

    def no_yaml(name, *a, **k):
        if name == "yaml":
            raise ImportError("no yaml")
        return real(name, *a, **k)
    monkeypatch.setattr(builtins, "__import__", no_yaml)
    gate.set("model: x\nplugins:\n  enabled: [plangraph-gate]\n  hook_callback_timeout: 200  # sec\nkanban:\n  hook_callback_timeout: 7\n")
    assert gate._hook_timeout() == 200.0
    gate.set("model: x\nkanban:\n  hook_callback_timeout: 7\n")
    assert gate._hook_timeout() == 30.0


def test_module_imports_nothing_from_plangraph_or_hermes_at_top_level():
    import ast
    from tests.test_gate_plugin import PLUGIN
    tree = ast.parse(PLUGIN.read_text())
    top = [n for n in tree.body if isinstance(n, (ast.Import, ast.ImportFrom))]
    names = {a.name.split(".")[0] for n in top for a in n.names} | {n.module.split(".")[0] for n in top if isinstance(n, ast.ImportFrom) and n.module}
    assert not names & {"plangraph", "hermes_cli", "agent", "yaml"}


def test_overrun_returns_the_gates_own_plain_veto(gate_env, monkeypatch):
    gate_env.write_plan(accept=("run: sleep 30",))
    gate_env.card()
    (gate_env.tmp / "hh").mkdir()
    (gate_env.tmp / "hh" / "config.yaml").write_text("plugins:\n  hook_callback_timeout: 2\n")
    monkeypatch.setenv("HERMES_HOME", str(gate_env.tmp / "hh"))
    out = gate_env.call("kanban_request_review", summary="done")
    assert out["action"] == "block"
    assert "took longer than Hermes allows plugins (2 s)" in out["message"]
    assert "plugins.hook_callback_timeout" in out["message"] and "builder profile" in out["message"]


def test_explicit_gate_timeout_overrun_keeps_the_plain_timed_out_message(gate_env, monkeypatch):
    gate_env.write_plan(accept=("run: sleep 30",))
    gate_env.card()
    (gate_env.tmp / "hh").mkdir()
    (gate_env.tmp / "hh" / "config.yaml").write_text("plugins:\n  hook_callback_timeout: 600\n")
    monkeypatch.setenv("HERMES_HOME", str(gate_env.tmp / "hh"))
    monkeypatch.setenv("PLANGRAPH_GATE_TIMEOUT", "1")
    out = gate_env.call("kanban_request_review", summary="done")
    assert out["action"] == "block" and "timed out after 1s" in out["message"]


# ---- doctor ----------------------------------------------------------------------------------------

def _builder_cfg(e, extra):
    _w(e.home / "profiles" / "builder" / "config.yaml",
       "model: {default: m1, provider: cloud}\nplugins:\n  enabled: [plangraph-gate]\n" + extra)


@pytest.mark.parametrize("extra", ["", "  hook_callback_timeout: 30\n", "  hook_callback_timeout: 599\n",
                                   "  hook_callback_timeout: -1\n", "  hook_callback_timeout: soon\n"])
def test_doctor_flags_a_too_low_or_missing_timeout(doctor_env, extra):
    _builder_cfg(doctor_env, extra)
    i = doctor_env.run()["gate-timeout"]
    assert i["state"] == "fix" and KEY in i["fix"] and "builder" in i["fix"] and "600" in i["fix"]


def test_doctor_accepts_600_or_disabled_timeout(doctor_env):
    for extra in ("  hook_callback_timeout: 600\n", "  hook_callback_timeout: 900\n", "  hook_callback_timeout: 0\n"):
        _builder_cfg(doctor_env, extra)
        i = doctor_env.run()["gate-timeout"]
        assert i["state"] == "ok" and i["fix"] == ""


def test_doctor_warns_only_for_the_old_flow(doctor_env):
    _builder_cfg(doctor_env, "")
    doctor_env.plan.write_text(doctor_env.plan.read_text().replace("flow: lane\n", ""))
    assert doctor_env.run()["gate-timeout"]["state"] == "warn"


def test_doctor_says_nothing_extra_when_the_gate_is_not_installed(doctor_env):
    import shutil
    shutil.rmtree(doctor_env.home / "profiles" / "builder" / "plugins")
    assert "gate-timeout" not in doctor_env.run()


# ---- setup -----------------------------------------------------------------------------------------

def test_setup_dry_run_shows_it_and_writes_nothing(setup_env):
    from tests.test_setup_presets import snapshot
    before = snapshot(setup_env.tmp)
    acts = {a["id"]: a for a in setup_env.plan("local")}
    assert snapshot(setup_env.tmp) == before
    assert acts["gate-timeout"]["state"] == "do" and KEY in acts["gate-timeout"]["say"] and "600" in acts["gate-timeout"]["say"]


def test_setup_apply_writes_600_into_the_builder_only(setup_env):
    setup_env.apply("local")
    b = setup_env.cfg("builder")
    assert b["plugins"]["hook_callback_timeout"] == 600 and "plangraph-gate" in b["plugins"]["enabled"]
    assert "hook_callback_timeout" not in (setup_env.cfg("reviewer").get("plugins") or {})


def test_setup_is_idempotent(setup_env):
    from tests.test_setup_presets import snapshot
    setup_env.apply("local")
    after = snapshot(setup_env.tmp)
    acts = {a["id"]: a for a in setup_env.apply("local")}
    assert acts["gate-timeout"]["state"] == "ok"
    assert not setup_env.do(list(acts.values()))
    assert snapshot(setup_env.tmp) == after


@pytest.mark.parametrize("have,kept", [("900", 900), ("600", 600), ("0", 0)])
def test_setup_keeps_an_existing_higher_value(setup_env, have, kept):
    from tests.test_setup_presets import _w as w
    w(setup_env.home / "profiles" / "builder" / "config.yaml",
      f"model: {{default: m, provider: p}}\nplugins: {{enabled: [other], hook_callback_timeout: {have}}}\n")
    setup_env.apply("local")
    p = setup_env.cfg("builder")["plugins"]
    assert p["hook_callback_timeout"] == kept and p["enabled"] == ["other", "plangraph-gate"]


@pytest.mark.parametrize("have", ["30", "100", "-1", "soon"])
def test_setup_raises_a_lower_or_bad_value(setup_env, have):
    from tests.test_setup_presets import _w as w
    w(setup_env.home / "profiles" / "builder" / "config.yaml",
      f"model: {{default: m, provider: p}}\nplugins: {{enabled: [plangraph-gate], hook_callback_timeout: {have}}}\n")
    acts = {a["id"]: a for a in setup_env.plan("local")}
    assert acts["gate-timeout"]["state"] == "do"
    setup_env.apply("local")
    assert setup_env.cfg("builder")["plugins"]["hook_callback_timeout"] == 600
