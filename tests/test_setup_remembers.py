"""`plangraph hermes setup --apply` remembers what it ran with (Settings `setup.*`), so `plangraph update` can run
setup again the same way. Every test runs against a fake Hermes home and a temp settings file."""
import pytest
import yaml

from tests.test_setup_presets import DEFAULT_CFG, _w, env  # noqa: F401  (env is the shared fake-Hermes fixture)


@pytest.fixture()
def cfg(env, monkeypatch):  # noqa: F811
    path = env.tmp / "plangraph.yaml"
    monkeypatch.setenv("PLANGRAPH_CONFIG", str(path))
    env.cfgfile = path
    return env


def test_nothing_remembered_before_any_setup(cfg):
    assert cfg.registry.last_setup() is None


def test_apply_remembers_preset_names_and_time(cfg):
    acts = cfg.apply("local")
    assert not cfg.problems(acts)
    last = cfg.registry.last_setup()
    assert last["preset"] == "local"
    assert last["names"] == {"builder": "builder", "reviewer": "reviewer", "planner": "planner"}
    assert last["at"][:2] == "20" and "T" in last["at"]
    # it lives in plangraph's own settings file as a hidden group, readable as nested YAML
    saved = yaml.safe_load(cfg.cfgfile.read_text())
    assert saved["setup"]["preset"] == "local"
    assert saved["setup"]["names"]["builder"] == "builder"


def test_dry_run_saves_nothing(cfg):
    cfg.plan("local")
    assert cfg.registry.last_setup() is None
    assert not cfg.cfgfile.exists()


def test_dry_run_after_an_apply_keeps_the_earlier_record(cfg):
    cfg.apply("local")
    first = cfg.registry.last_setup()
    cfg.plan("cheap-api", names={"builder": "other"})
    assert cfg.registry.last_setup() == first


def test_a_failed_setup_saves_nothing(cfg):
    acts = cfg.apply("local", names={"builder": "same", "reviewer": "same"})
    assert cfg.problems(acts)
    assert cfg.registry.last_setup() is None


def test_chosen_names_are_remembered(cfg):
    cfg.apply("local", names={"builder": "mybuild", "reviewer": "myreview", "planner": "myplan"})
    assert cfg.registry.last_setup()["names"] == {"builder": "mybuild", "reviewer": "myreview", "planner": "myplan"}


def test_overriding_one_role_keeps_the_others_from_the_earlier_run(cfg):
    cfg.apply("local", names={"builder": "b1", "reviewer": "r1", "planner": "p1"})
    # the CLI passes every role, defaulted ones under their own name: `--builder fastbuild` alone
    cfg.apply("local", names={"builder": "fastbuild", "reviewer": "reviewer", "planner": "planner"})
    assert cfg.registry.last_setup()["names"] == {"builder": "fastbuild", "reviewer": "r1", "planner": "p1"}


def test_override_through_the_cli_keeps_the_others(cfg, capsys):
    from plangraph import cli
    assert cli.main(["hermes", "setup", "--preset", "local", "--apply", "--reviewer", "crit"]) == 0
    assert cli.main(["hermes", "setup", "--preset", "local", "--apply", "--builder", "fastbuild"]) == 0
    capsys.readouterr()
    last = cfg.registry.last_setup()
    assert last["names"] == {"builder": "fastbuild", "reviewer": "crit", "planner": "planner"}
    assert last["preset"] == "local"


def test_an_identical_rerun_rewrites_nothing(cfg):
    cfg.apply("local")
    first = cfg.cfgfile.read_bytes()
    import time
    time.sleep(1.1)                                   # a rewrite would carry a new `setup.at`
    cfg.apply("local")
    assert cfg.cfgfile.read_bytes() == first


def test_a_later_preset_replaces_the_earlier_one(cfg):
    cfg.apply("local")
    cfg.apply("subscription")
    assert cfg.registry.last_setup()["preset"] == "subscription"


def test_setup_group_has_no_field_on_the_settings_screen(cfg):
    from plangraph import settings
    for key in ("setup.preset", "setup.names", "setup.at"):
        s = settings.BY_KEY[key]
        assert s.hidden and s.section == "setup"


def test_names_map_rejects_odd_names(cfg):
    from plangraph import settings
    with pytest.raises(ValueError):
        settings.save({"setup.names": {"builder": "bad name!"}})
    with pytest.raises(ValueError):
        settings.save({"setup.names": "not a table"})
    assert settings.save({"setup.names": '{"builder": "b"}'})["changed"]
    assert settings.get("setup.names") == {"builder": "b"}


def test_other_settings_survive_the_setup_record(cfg):
    from plangraph import settings
    settings.save({"limits.stall_minutes": 60})
    cfg.apply("local")
    assert settings.get("limits.stall_minutes") == 60
    assert cfg.registry.last_setup()["preset"] == "local"
