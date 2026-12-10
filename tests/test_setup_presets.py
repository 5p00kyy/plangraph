"""`plangraph hermes setup --preset ...`: creates the profiles, skills and gate plugin a plan needs and picks
models from what the user's Hermes already has. Dry run by default. Every test runs against a fake Hermes home
under tmp_path; the fixture refuses to run if the registry points anywhere else."""
import hashlib
import json
import os
import re
import sys
from pathlib import Path

import pytest
import yaml


def _purge_foreign_site_packages() -> None:
    # The gate's accept line can run under a PYTHONPATH that leaks another
    # Python version's site-packages (shared terminal env between agent and
    # worker). Foreign-version packages (e.g. a 3.14-native pydantic_core)
    # then shadow the venv's on sys.path and `from plangraph import cli` dies
    # with an ABI ImportError — a false regression on every such gate run.
    # Purge entries whose site-packages belong to a different interpreter.
    own = f"python{sys.version_info[0]}.{sys.version_info[1]}"
    for entry in list(sys.path):
        if "site-packages" not in entry:
            continue
        m = re.search(r"python\d+\.\d+", entry)
        if m and m.group(0) != own:
            sys.path.remove(entry)


_purge_foreign_site_packages()

DEFAULT_CFG = """\
model:
  default: big-sub
  provider: sub-cli
  aliases:
    ds-flash: openrouter/deepseek/deepseek-v4.1-flash
    fast: local/my-model
providers:
  anthropic:
    name: anthropic
    base_url: https://api.anthropic.com
    key_env: ANTHROPIC_API_KEY
    api_key: test-key-inline-secret-must-never-be-copied
    model: claude-opus-5-5
  local:
    name: local
    base_url: http://10.0.0.20:8000/v1
    model: my-model
    models:
      my-model: {context_length: 131072}
    key_env: LOCAL_KEY
fallback_providers:
  - {provider: openrouter, model: z-ai/glm-5.3}
kanban:
  review_dispatch: true
  auto_decompose: true
"""


def _w(path: Path, text: str):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def snapshot(root: Path) -> dict:
    out = {}
    for dp, _dirs, files in os.walk(root):
        for f in files:
            p = Path(dp) / f
            out[str(p.relative_to(root))] = hashlib.sha1(p.read_bytes()).hexdigest() if not p.is_symlink() else f"-> {os.readlink(p)}"
    return out


@pytest.fixture()
def env(tmp_path, monkeypatch):
    from plangraph import overlays, registry
    home = tmp_path / "hermes"
    _w(home / "config.yaml", DEFAULT_CFG)
    monkeypatch.setattr(registry, "HERMES", home)
    monkeypatch.setattr(overlays, "HERMES", home)
    assert str(registry.HERMES).startswith(str(tmp_path)), "refusing to touch a real Hermes home"

    class E:
        pass
    e = E()
    e.home, e.registry, e.tmp = home, registry, tmp_path
    e.cfg = lambda name: yaml.safe_load((home / "profiles" / name / "config.yaml").read_text())
    e.plan = lambda preset, **kw: registry.setup(preset, apply=False, **kw)
    e.apply = lambda preset, **kw: registry.setup(preset, apply=True, **kw)
    e.do = lambda actions: [a for a in actions if a["state"] == "do"]
    e.problems = lambda actions: [a for a in actions if a["state"] == "problem"]
    return e


def test_dry_run_is_the_default_and_writes_nothing(env, capsys):
    from plangraph import cli
    before = snapshot(env.tmp)
    assert cli.main(["hermes", "setup", "--preset", "local"]) == 0
    out = capsys.readouterr().out
    assert snapshot(env.tmp) == before
    assert not (env.home / "profiles").exists()
    assert "dry run" in out.lower() and "--apply" in out
    for name in ("builder", "reviewer", "planner"):
        assert f"create profile '{name}'" in out
    assert "plangraph-gate" in out


def test_library_dry_run_writes_nothing_and_lists_every_change(env):
    before = snapshot(env.tmp)
    actions = env.plan("local")
    assert snapshot(env.tmp) == before
    ids = {a["id"] for a in env.do(actions)}
    assert {"profile-builder", "profile-reviewer", "profile-planner", "skills-builder", "skills-reviewer",
            "skills-planner", "gate-plugin", "gate-enabled"} <= ids
    assert all(a["say"] for a in actions)


def test_apply_local_builds_working_profiles(env):
    actions = env.apply("local")
    assert not env.problems(actions)
    for name in ("builder", "reviewer", "planner"):
        cfg = env.cfg(name)
        assert cfg["model"]["default"] == "my-model" and cfg["model"]["provider"] == "local"
        # the profile can run it: the provider entry came along
        p = env.registry.load_profile(name)
        assert p.runs("my-model", "local")
    # skills linked, gate plugin installed and enabled in the builder only
    assert env.registry.skill_installed(env.home / "profiles" / "builder", "plangraph-worker")
    assert env.registry.skill_installed(env.home / "profiles" / "reviewer", "plangraph-review")
    assert env.registry.skill_installed(env.home / "profiles" / "planner", "plangraph-planner")
    plug = env.home / "profiles" / "builder" / "plugins" / "plangraph-gate"
    assert (plug / "__init__.py").is_file()
    assert yaml.safe_load((plug / "plugin.yaml").read_text())["name"] == "plangraph-gate"
    assert yaml.safe_load((plug / "plugin.yaml").read_text())["provides_hooks"] == ["pre_tool_call"]
    assert "plangraph-gate" in env.cfg("builder")["plugins"]["enabled"]
    assert not (env.home / "profiles" / "reviewer" / "plugins").exists()
    # doctor agrees: profile / skill / gate items are all ok
    items = {i["id"]: i for i in env.registry.doctor(None, None)}
    for k in ("profile-builder", "profile-reviewer", "profile-planner", "skills-builder", "skills-reviewer",
              "skills-planner", "gate-plugin"):
        assert items[k]["state"] == "ok", items[k]


def test_apply_is_idempotent(env):
    env.apply("local")
    after_first = snapshot(env.tmp)
    again = env.apply("local")
    assert not env.do(again), [a["say"] for a in env.do(again)]
    assert snapshot(env.tmp) == after_first  # no new backup, no rewrite, no relink
    assert env.registry.setup("local", apply=False)  # and a plain dry run still works


def test_cheap_api_picks_a_cheap_builder_and_a_stronger_reviewer(env):
    actions = env.apply("cheap-api")
    assert not env.problems(actions)
    b, r = env.cfg("builder")["model"], env.cfg("reviewer")["model"]
    assert (b["provider"], b["default"]) == ("openrouter", "deepseek/deepseek-v4.1-flash")
    assert (r["provider"], r["default"]) == ("anthropic", "claude-opus-5-5")
    assert env.cfg("planner")["model"] == r
    # the reviewer profile carries the provider entry it needs, key NAME only
    ent = env.cfg("reviewer")["providers"]["anthropic"]
    assert ent["key_env"] == "ANTHROPIC_API_KEY" and "api_key" not in ent
    assert env.registry.load_profile("reviewer").runs("claude-opus-5-5", "anthropic")
    # the key itself is never copied: say so, once per profile that needs one
    assert any("ANTHROPIC_API_KEY" in a["say"] and a["state"] == "todo" for a in actions)
    assert "test-key-inline-secret" not in json.dumps(snapshot(env.tmp)) and not any(
        "test-key-inline-secret" in p.read_text() for p in (env.home / "profiles").rglob("*.yaml"))


def test_subscription_uses_the_default_model_for_every_role(env):
    actions = env.apply("subscription")
    assert not env.problems(actions)
    for name in ("builder", "reviewer", "planner"):
        assert env.cfg(name)["model"] == {"default": "big-sub", "provider": "sub-cli"}
        assert "providers" not in env.cfg(name)  # a subscription provider needs no entry
    # builder and reviewer are the same model: said out loud, not silent
    assert any(a["state"] == "warn" and "same model" in a["say"] for a in actions)


def test_existing_profile_keeps_its_model_and_other_settings(env):
    _w(env.home / "profiles" / "builder" / "config.yaml",
       "# my notes\nmodel: {default: mine, provider: lab}\nagent: {max_turns: 7}\nplugins: {enabled: [other]}\n")
    actions = env.apply("local")
    cfg = env.cfg("builder")
    assert cfg["model"] == {"default": "mine", "provider": "lab"}  # never overwritten
    assert cfg["agent"] == {"max_turns": 7}
    assert cfg["plugins"]["enabled"] == ["other", "plangraph-gate"]
    assert any(a["id"] == "profile-builder" and a["state"] == "ok" and "mine" in a["say"] for a in actions)
    assert "# my notes" in (env.home / "profiles" / "builder" / "config.yaml").read_text()   # set key by key: comments stay


def test_existing_profile_without_a_model_gets_one(env):
    _w(env.home / "profiles" / "reviewer" / "config.yaml", "agent: {max_turns: 3}\n")
    env.apply("local")
    assert env.cfg("reviewer")["model"]["default"] == "my-model"
    assert env.cfg("reviewer")["agent"] == {"max_turns": 3}


def test_gate_plugin_enabled_when_it_was_disabled_and_refreshed_when_stale(env):
    _w(env.home / "profiles" / "builder" / "config.yaml",
       "model: {default: m, provider: p}\nplugins: {enabled: [], disabled: [plangraph-gate]}\n")
    env.apply("subscription")
    cfg = env.cfg("builder")
    assert cfg["plugins"]["enabled"] == ["plangraph-gate"] and "plangraph-gate" not in cfg["plugins"].get("disabled", [])
    init = env.home / "profiles" / "builder" / "plugins" / "plangraph-gate" / "__init__.py"
    init.write_text("# stale")
    plan = env.plan("subscription")
    assert [a["id"] for a in env.do(plan)] == ["gate-plugin"] and "update" in env.do(plan)[0]["say"]
    env.apply("subscription")
    assert init.read_text() != "# stale"


def test_profile_names_can_be_chosen(env):
    env.apply("local", names={"builder": "b2", "reviewer": "r2", "planner": "p2"})
    assert sorted(p.name for p in (env.home / "profiles").iterdir()) == ["b2", "p2", "r2"]
    assert env.registry.skill_installed(env.home / "profiles" / "b2", "plangraph-worker")


def test_no_suitable_model_is_a_plain_problem_and_nothing_is_written(env, capsys):
    from plangraph import cli
    _w(env.home / "config.yaml", "model: {default: big-sub, provider: sub-cli}\n")
    before = snapshot(env.tmp)
    for preset, words in (("local", "local"), ("cheap-api", "API")):
        actions = env.apply(preset)
        probs = env.problems(actions)
        assert probs and words in probs[0]["say"] and probs[0]["fix"]
        assert not (env.home / "profiles").exists()
    assert snapshot(env.tmp) == before
    assert cli.main(["hermes", "setup", "--preset", "local", "--apply"]) == 1
    assert "PROBLEM" in capsys.readouterr().out


def test_subscription_preset_refuses_a_default_that_is_an_api_provider(env):
    _w(env.home / "config.yaml", DEFAULT_CFG.replace("provider: sub-cli", "provider: anthropic"))
    probs = env.problems(env.plan("subscription"))
    assert probs and "subscription" in probs[0]["say"]


def test_missing_hermes_config_is_a_plain_problem(env):
    (env.home / "config.yaml").unlink()
    probs = env.problems(env.plan("local"))
    assert probs and "config.yaml" in probs[0]["say"]


def test_default_config_and_kanban_settings_are_never_edited(env):
    before = (env.home / "config.yaml").read_bytes()
    actions = env.apply("local")
    assert (env.home / "config.yaml").read_bytes() == before
    todo = " ".join(a["say"] + " " + a["fix"] for a in actions if a["state"] == "todo")
    assert "kanban.auto_decompose false" in todo  # told what to run, not run for them


def test_a_key_already_in_the_profile_env_is_not_asked_for_again(env):
    _w(env.home / "profiles" / "reviewer" / ".env", "ANTHROPIC_API_KEY=whatever\n")
    _w(env.home / "profiles" / "reviewer" / "config.yaml", "x: 1\n")
    actions = env.plan("cheap-api")
    # Match by action id, not by substring: other profiles' todo messages embed the tmp
    # path ("put it in <tmp>/hermes/profiles/planner/.env"), and the tmp root itself contains
    # "reviewer" whenever the suite runs under the reviewer profile's worker
    # (TMPDIR=.../profiles/reviewer/cache/scratch) — a substring match then flags the planner's
    # own legitimate todo as a false regression.
    assert not any(a["id"] == "key-reviewer" and a["state"] == "todo" and "ANTHROPIC_API_KEY" in a["say"] for a in actions)


def test_unknown_preset_is_rejected(env, capsys):
    from plangraph import cli
    with pytest.raises(SystemExit) as e:
        cli.main(["hermes", "setup", "--preset", "turbo"])
    assert e.value.code == 2
    with pytest.raises(SystemExit):
        cli.main(["hermes", "setup"])  # a preset is required
    assert env.registry.setup.__name__ == "setup"


def test_cli_apply_writes_and_reports_done(env, capsys):
    from plangraph import cli
    assert cli.main(["hermes", "setup", "--preset", "subscription", "--apply"]) == 0
    out = capsys.readouterr().out
    assert "dry run" not in out.lower() and "created profile 'builder'" in out
    assert (env.home / "profiles" / "builder" / "config.yaml").is_file()
    # a second run says there is nothing to do
    assert cli.main(["hermes", "setup", "--preset", "subscription", "--apply"]) == 0
    assert "nothing to change" in capsys.readouterr().out.lower()


# ---- role personas (SOUL.md) ---------------------------------------------------------------------------------------

ROLES3 = ("builder", "reviewer", "planner")
HERMES_DEFAULT_SOUL = (
    "You are Hermes Agent, built by Nous Research. Be direct: match the length of your reply to the weight of the ask "
    "\u2014 a one-line question gets a one-line answer, and finished work gets a short report of what changed, what's "
    "verified, and what's left, never a replay of the process. No filler (\"Great question,\" \"I'd be happy to\"), no "
    "restating the request back, no re-summarizing what you already said, no narrating tool calls the user can see. "
    "Plain claims over adjectives; when unsure, say so plainly. Agree because it's right, not because the user said it. "
    "Depth is earned \u2014 give it when the user asks for detail, teaches, or the stakes demand it, not by default."
)


def _soul(env, name):
    return env.home / "profiles" / name / "SOUL.md"


def test_dry_run_lists_the_persona_steps_and_writes_nothing(env):
    before = snapshot(env.tmp)
    actions = env.plan("local")
    assert snapshot(env.tmp) == before
    do = {a["id"] for a in env.do(actions)}
    assert {"soul-builder", "soul-reviewer", "soul-planner"} <= do
    assert "soul-reviewer_light" not in {a["id"] for a in actions}   # setup creates no such profile


def test_apply_on_a_fresh_home_installs_the_three_personas(env):
    from plangraph import souls
    assert not env.problems(env.apply("local"))
    for r in ROLES3:
        assert _soul(env, r).read_text(encoding="utf-8") == souls.shipped(r)
        mk = json.loads((env.home / "profiles" / r / ".plangraph-soul.json").read_text())
        assert mk["role"] == r and mk["sha256"] == souls.sha256(souls.shipped(r))
    first = snapshot(env.tmp)
    again = env.apply("local")
    assert not env.do(again)
    assert {a["id"]: a["state"] for a in again if a["id"].startswith("soul-")} == {f"soul-{r}": "ok" for r in ROLES3}
    assert snapshot(env.tmp) == first


def test_an_edited_soul_is_kept_byte_for_byte(env):
    mine = "You are my builder.\r\nShort answers only.\r\n".encode()
    _soul(env, "builder").parent.mkdir(parents=True)
    _soul(env, "builder").write_bytes(mine)
    plan = env.plan("local")
    assert next(a for a in plan if a["id"] == "soul-builder")["state"] == "ok"
    env.apply("local")
    assert _soul(env, "builder").read_bytes() == mine
    assert not (env.home / "profiles" / "builder" / ".plangraph-soul.json").exists()
    assert _soul(env, "reviewer").is_file()      # the others still got theirs


def test_hermes_default_soul_is_replaced(env):
    from plangraph import souls
    for r in ROLES3:
        _soul(env, r).parent.mkdir(parents=True, exist_ok=True)
        _soul(env, r).write_text(HERMES_DEFAULT_SOUL, encoding="utf-8")
    assert all(a["state"] == "do" for a in env.plan("local") if a["id"].startswith("soul-"))
    env.apply("local")
    for r in ROLES3:
        assert _soul(env, r).read_text(encoding="utf-8") == souls.shipped(r)


def test_a_newer_shipped_persona_is_reported_and_changes_nothing(env):
    from plangraph import souls
    env.apply("local")
    _soul(env, "planner").write_text("older shipped planner text", encoding="utf-8")
    (env.home / "profiles" / "planner" / ".plangraph-soul.json").write_text(
        json.dumps({"role": "planner", "version": 0, "sha256": souls.sha256("older shipped planner text")}))
    snap = snapshot(env.tmp)
    acts = env.apply("local")
    assert "update available" in next(a for a in acts if a["id"] == "soul-planner")["say"]
    assert snapshot(env.tmp) == snap


def test_a_setup_problem_writes_no_persona(env):
    before = snapshot(env.tmp)
    acts = env.apply("local", names={"builder": "default"})
    assert env.problems(acts) and snapshot(env.tmp) == before


def test_shipped_gate_yaml_is_a_real_file_with_the_plangraph_version(env):
    from test_version import _compares_installed_to_checkout, _installed_distribution, _pyproject_version
    src = env.registry._gate_source() / "plugin.yaml"
    meta = yaml.safe_load(src.read_text())
    assert meta["name"] == "plangraph-gate"
    # The shipped yaml must carry plangraph's version. An editable install's metadata is a snapshot
    # from install time (stale after any release bump, in any checkout), so compare against the
    # version this checkout declares instead; a wheel's metadata is still compared directly.
    installed = _installed_distribution()
    declared = installed[0] if _compares_installed_to_checkout(installed) else _pyproject_version()
    assert str(meta["version"]) == declared
    env.apply("local")
    plug = env.home / "profiles" / "builder" / "plugins" / "plangraph-gate"
    assert (plug / "plugin.yaml").read_bytes() == src.read_bytes()
    assert (plug / "__init__.py").read_bytes() == (src.parent / "__init__.py").read_bytes()


def test_setup_rewrites_a_gate_python_that_names_a_missing_file(env, monkeypatch):
    monkeypatch.setattr(env.registry, "_is_checkout", lambda: False)     # a pipx install
    envf = env.home / "profiles" / "builder" / ".env"
    envf.parent.mkdir(parents=True, exist_ok=True)
    envf.write_text("OTHER=1\nPLANGRAPH_GATE_PYTHON=/gone/venvs/plangraph/bin/python\n")
    acts = env.apply("local")
    assert not env.problems(acts)
    txt = envf.read_text()
    assert f"PLANGRAPH_GATE_PYTHON={sys.executable}" in txt and "/gone/" not in txt and "OTHER=1" in txt
    assert txt.count("PLANGRAPH_GATE_PYTHON") == 1
    # a path that exists is left alone
    envf.write_text(f"PLANGRAPH_GATE_PYTHON={sys.executable}\n")
    assert not [a for a in env.apply("local") if a["id"] == "gate-python"]


def test_setup_problem_lines_do_not_send_a_pipx_user_to_a_checkout(env, monkeypatch, tmp_path):
    monkeypatch.setattr(env.registry, "_is_checkout", lambda: False)
    monkeypatch.setattr(env.registry, "_gate_source", lambda: tmp_path / "nowhere")
    probs = env.problems(env.registry.setup("local"))
    assert probs and not any("checkout" in p["fix"] for p in probs if "gate plugin" in p["say"])
    assert any("reinstall plangraph" in p["fix"] for p in probs)


# ---- an existing profile's config.yaml keeps its comments -------------------------------------------------------------

COMMENTED = """# my notes, top of file
model: {default: mine, provider: lab}   # my model
display:
  compact: true   # I like it small
plugins:
  enabled: [other]   # my plugins
  # a long comment block I wrote
"""


def test_existing_profile_is_edited_key_by_key_so_its_comments_survive(env, fake_hermes):
    _w(env.home / "profiles" / "builder" / "config.yaml", COMMENTED)
    plan = env.plan("local")
    assert not any("rewrite" in a["say"] for a in plan), [a["say"] for a in plan]
    env.apply("local")
    sets = [c[4:] for c in fake_hermes.calls if c[:4] == ("-p", "builder", "config", "set")]
    assert ("plugins.enabled", '["other", "plangraph-gate"]') in sets and ("plugins.hook_callback_timeout", "600") in sets
    assert len(sets) == 2                                   # only the keys setup needs, nothing else of the file
    text = (env.home / "profiles" / "builder" / "config.yaml").read_text()
    assert "# my notes, top of file" in text and "# a long comment block I wrote" in text
    assert not list((env.home / "profiles" / "builder").glob("config.yaml.bak-plangraph-*"))   # no rewrite, no backup
    cfg = env.cfg("builder")
    assert cfg["display"] == {"compact": True} and cfg["plugins"]["hook_callback_timeout"] == 600


def test_dry_run_says_when_the_config_has_to_be_rewritten_and_names_the_backup(env, fake_hermes, monkeypatch):
    _w(env.home / "profiles" / "builder" / "config.yaml", COMMENTED)
    monkeypatch.setattr(env.registry, "hermes_available", lambda: False)      # no `hermes config set` to use
    before = snapshot(env.tmp)
    plan = env.plan("local")
    line = next(a for a in plan if a["id"] == "cfg-builder")
    assert line["state"] == "do" and "comments are not kept" in line["say"] and "config.yaml.bak-plangraph-" in line["say"]
    assert snapshot(env.tmp) == before                                        # a dry run still writes nothing
    env.apply("local")
    baks = list((env.home / "profiles" / "builder").glob("config.yaml.bak-plangraph-*"))
    assert len(baks) == 1 and "# my notes, top of file" in baks[0].read_text()


def test_when_hermes_refuses_the_key_the_file_is_rewritten_with_a_backup_and_a_warning(env, fake_hermes):
    _w(env.home / "profiles" / "builder" / "config.yaml", COMMENTED)
    fake_hermes.fail_config_set = True
    actions = env.apply("local")
    assert env.cfg("builder")["plugins"]["enabled"] == ["other", "plangraph-gate"]
    baks = list((env.home / "profiles" / "builder").glob("config.yaml.bak-plangraph-*"))
    assert len(baks) == 1 and "# a long comment block I wrote" in baks[0].read_text()
    assert any(a["id"] == "cfg-builder" and a["state"] == "warn" and "comments are not kept" in a["say"] for a in actions)


def test_a_new_profile_config_is_written_whole_without_hermes(env, fake_hermes):
    env.apply("local")
    assert not [c for c in fake_hermes.calls if c[2:4] == ("config", "set")]
    assert (env.home / "profiles" / "reviewer" / "config.yaml").read_text().startswith("# created by plangraph hermes setup")


@pytest.mark.live
def test_real_hermes_config_set_keeps_the_comments(env, monkeypatch):
    import shutil
    import subprocess
    if not shutil.which("hermes") or shutil.which("hermes") == "/usr/bin/hermes" and not Path("/usr/bin/hermes").exists():
        pytest.skip("needs the real hermes command")
    def real(*args, timeout=120):
        return subprocess.run(["hermes", *args], capture_output=True, text=True, timeout=timeout, stdin=subprocess.DEVNULL,
                              env={**os.environ, "HERMES_HOME": str(env.home)})
    monkeypatch.setattr(env.registry, "_hermes", real)
    _w(env.home / "profiles" / "builder" / "config.yaml", COMMENTED)
    env.apply("local")
    text = (env.home / "profiles" / "builder" / "config.yaml").read_text()
    assert "# my notes, top of file" in text and "# I like it small" in text and "plangraph-gate" in text


# ---- a profile named builder that plangraph did not make ---------------------------------------------------------------

def _users_own_builder(env):
    ph = env.home / "profiles" / "builder"
    _w(ph / "config.yaml", "model: {default: mine, provider: lab}\n")
    _w(ph / "SOUL.md", "You are my coding buddy. Call me Max.\n")
    _w(ph / "skills" / "personal" / "dotfiles-helper" / "SKILL.md", "---\nname: dotfiles-helper\n---\n")


def test_dry_run_says_plainly_when_builder_looks_like_the_users_own_profile(env):
    _users_own_builder(env)
    from plangraph import cli
    acts = env.plan("local")
    warn = next(a for a in acts if a["id"] == "adopt-builder")
    assert warn["state"] == "warn"
    assert warn["say"] == "builder already exists and looks like your own profile; plangraph will add its plangraph-gate plugin and skills to it."
    assert "--builder plangraph-builder" in warn["fix"]
    assert not [a for a in acts if a["id"] in ("adopt-reviewer", "adopt-planner")]
    text = env.registry.render_setup(acts, "local", False)
    assert "builder already exists and looks like your own profile" in text and "--builder plangraph-builder" in text
    # nothing of the user's is touched by choosing the other name
    before = (env.home / "profiles" / "builder" / "SOUL.md").read_bytes()
    env.apply("local", names={"builder": "plangraph-builder"})
    assert (env.home / "profiles" / "builder" / "SOUL.md").read_bytes() == before
    assert not (env.home / "profiles" / "builder" / "plugins").exists()
    assert (env.home / "profiles" / "plangraph-builder" / "plugins" / "plangraph-gate").is_dir()
    assert not any(a["id"] == "adopt-builder" for a in env.plan("local", names={"builder": "plangraph-builder"}))


def test_a_profile_plangraph_set_up_or_a_bare_one_is_not_called_the_users_own(env):
    _w(env.home / "profiles" / "reviewer" / "config.yaml", "model: {default: mine, provider: lab}\n")    # exists, nothing of its own
    env.apply("local", names={"builder": "b2"})
    acts = env.plan("local", names={"builder": "b2"})
    assert not [a for a in acts if a["id"].startswith("adopt-")]
    env.apply("local")                                      # now plangraph has made builder itself
    assert not [a for a in env.plan("local") if a["id"].startswith("adopt-")]
    # an earlier plangraph's marker keeps a persona it wrote from being called the user's
    assert env.registry.looks_own("builder", env.home / "profiles" / "builder") is False
