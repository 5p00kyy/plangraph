"""XDG Base Directory support: one helper per kind, and every consumer follows it.

Precedence is the explicit PLANGRAPH_* variable, then $XDG_*_HOME (absolute values only), then the old default."""
from pathlib import Path

import pytest

from plangraph import agent, cifix, holdout, journal, paths, settings

KINDS = [  # helper, XDG variable, default under HOME
    (paths.config_dir, "XDG_CONFIG_HOME", ".config"),
    (paths.data_dir, "XDG_DATA_HOME", ".local/share"),
    (paths.state_dir, "XDG_STATE_HOME", ".local/state"),
    (paths.cache_dir, "XDG_CACHE_HOME", ".cache"),
]
ALL_XDG = [k[1] for k in KINDS]
OVERRIDES = ["PLANGRAPH_CONFIG", "PLANGRAPH_AGENT", "PLANGRAPH_JOURNAL_DIR", "PLANGRAPH_HOLDOUT_DIR", "PLANGRAPH_CI_WATCH_STATE"]


@pytest.fixture
def home(tmp_path, monkeypatch):
    h = tmp_path / "home"
    h.mkdir()
    monkeypatch.setenv("HOME", str(h))
    for v in ALL_XDG + OVERRIDES:
        monkeypatch.delenv(v, raising=False)
    return h


@pytest.mark.parametrize("fn,var,default", KINDS)
def test_default_without_xdg(home, fn, var, default):
    assert fn() == home / default / "plangraph"


@pytest.mark.parametrize("fn,var,default", KINDS)
def test_absolute_xdg_wins_over_default(home, tmp_path, monkeypatch, fn, var, default):
    monkeypatch.setenv(var, str(tmp_path / "x"))
    assert fn() == tmp_path / "x" / "plangraph"


@pytest.mark.parametrize("value", ["", "   ", "relative/dir", ".", "~/elsewhere", "../up"])
@pytest.mark.parametrize("fn,var,default", KINDS)
def test_empty_or_relative_xdg_is_ignored(home, monkeypatch, fn, var, default, value):
    monkeypatch.setenv(var, value)
    assert fn() == home / default / "plangraph"


@pytest.mark.parametrize("fn,var,default", KINDS)
def test_one_xdg_variable_moves_only_its_own_kind(home, tmp_path, monkeypatch, fn, var, default):
    monkeypatch.setenv(var, str(tmp_path / "x"))
    for other, ovar, odefault in KINDS:
        if ovar != var:
            assert other() == home / odefault / "plangraph"


def test_paths_follow_home_at_call_time(home, tmp_path, monkeypatch):
    other = tmp_path / "other"
    monkeypatch.setenv("HOME", str(other))
    assert paths.data_dir() == other / ".local/share/plangraph"


# ------------------------------------------------------------------------------------------ consumers --
def test_settings_file_moves_under_xdg_config_home(home, tmp_path, monkeypatch):
    assert settings.path() == home / ".config/plangraph/config.yaml"
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    assert settings.path() == tmp_path / "cfg/plangraph/config.yaml"
    monkeypatch.setenv("PLANGRAPH_CONFIG", str(tmp_path / "mine.yaml"))
    assert settings.path() == tmp_path / "mine.yaml"


def test_agent_config_moves_under_xdg_config_home(home, tmp_path, monkeypatch):
    assert agent.config_path() == home / ".config/plangraph/agent.yaml"
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    assert agent.config_path() == tmp_path / "cfg/plangraph/agent.yaml"
    (tmp_path / "cfg/plangraph").mkdir(parents=True)
    (tmp_path / "cfg/plangraph/agent.yaml").write_text("command: [echo, hi]\n")
    assert agent.config() is not None                  # config() reads the XDG file
    monkeypatch.setenv("PLANGRAPH_AGENT", str(tmp_path / "nope.yaml"))
    assert agent.config_path() == tmp_path / "nope.yaml" and agent.config() is None


def test_journal_moves_under_xdg_data_home(home, tmp_path, monkeypatch):
    assert journal.journal_dir() == home / ".local/share/plangraph/journal"
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    assert journal.journal_dir() == tmp_path / "data/plangraph/journal"
    monkeypatch.setenv("PLANGRAPH_JOURNAL_DIR", str(tmp_path / "j"))
    assert journal.journal_dir() == tmp_path / "j"


def test_holdouts_move_under_xdg_data_home(home, tmp_path, monkeypatch):
    assert holdout.dir_for() == home / ".local/share/plangraph/holdouts"
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    assert holdout.dir_for() == tmp_path / "data/plangraph/holdouts"
    monkeypatch.setenv("PLANGRAPH_HOLDOUT_DIR", str(tmp_path / "h"))
    assert holdout.dir_for() == tmp_path / "h"


def test_ci_watch_state_moves_under_xdg_state_home(home, tmp_path, monkeypatch):
    assert cifix.state_path() == home / ".local/state/plangraph/ci-watch.json"
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "st"))
    assert cifix.state_path() == tmp_path / "st/plangraph/ci-watch.json"
    cifix.save_state({"armed_at": 5.0})
    assert cifix.load_state() == {"armed_at": 5.0}
    assert (tmp_path / "st/plangraph/ci-watch.json").is_file()
    monkeypatch.setenv("PLANGRAPH_CI_WATCH_STATE", str(tmp_path / "w.json"))
    assert cifix.state_path() == tmp_path / "w.json"


def test_ci_watch_state_ignores_a_relative_xdg_state_home(home, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", "state")
    assert cifix.state_path() == home / ".local/state/plangraph/ci-watch.json"


def test_config_path_command_prints_the_resolved_path(home, tmp_path, monkeypatch, capsys):
    from plangraph import cli
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    assert cli.main(["config", "path"]) == 0
    assert capsys.readouterr().out.strip() == str(tmp_path / "cfg/plangraph/config.yaml")


def test_help_text_shows_the_xdg_form():
    s = settings.BY_KEY["advanced.journal_dir"]
    assert "$XDG_DATA_HOME/plangraph/journal" in s.help and "~/.local/share/plangraph/journal" in s.help
