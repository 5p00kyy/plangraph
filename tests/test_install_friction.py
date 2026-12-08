"""Friction a stranger hit installing from the README: the clone landing in the default plans folder,
`plangraph serve` ignoring PLANGRAPH_PORT, and a server that started without saying where."""
import pytest

from plangraph import __version__, cli, settings


def _clean_env(monkeypatch, tmp_path):
    for k in ("PLANGRAPH_PORT", "PLANGRAPH_HOST", "PLANGRAPH_TOKEN", "PLANGRAPH_VAULT"):
        monkeypatch.setenv(k, "")      # registers the original so the test's own changes are undone
        monkeypatch.delenv(k)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("PLANGRAPH_CONFIG", str(tmp_path / "cfg.yaml"))


@pytest.fixture
def serve(tmp_path, monkeypatch, capsys):
    """Run `plangraph serve ...` with uvicorn replaced; returns what uvicorn would have been given."""
    import uvicorn
    _clean_env(monkeypatch, tmp_path)
    got = {}
    monkeypatch.setattr(uvicorn, "run", lambda app, **kw: got.update(kw))

    def run(*argv):
        got.clear()
        assert cli.main(["serve", *argv]) == 0
        return dict(got)
    run.out = lambda: capsys.readouterr().out
    return run


def test_serve_uses_the_default_port(serve):
    assert serve()["port"] == 8470


def test_serve_honours_the_port_env_var(serve, monkeypatch):
    monkeypatch.setenv("PLANGRAPH_PORT", "8472")
    assert serve()["port"] == 8472


def test_serve_flag_beats_env_and_settings(serve, monkeypatch):
    settings.save({"port": 8480})
    monkeypatch.setenv("PLANGRAPH_PORT", "8472")
    assert serve("--port", "8471")["port"] == 8471


def test_serve_env_beats_settings_and_settings_beat_default(serve, monkeypatch):
    settings.save({"port": 8480})
    assert serve()["port"] == 8480
    monkeypatch.setenv("PLANGRAPH_PORT", "8472")
    assert serve()["port"] == 8472


def test_serve_honours_the_host_env_var(serve, monkeypatch):
    monkeypatch.setenv("PLANGRAPH_HOST", "0.0.0.0")
    monkeypatch.setenv("PLANGRAPH_TOKEN", "t")
    assert serve()["host"] == "0.0.0.0"


def test_serve_says_where_it_listens(serve, monkeypatch, tmp_path):
    serve("--port", "8471")
    out = serve.out().strip().splitlines()
    assert out == [f"plangraph {__version__} serving on http://127.0.0.1:8471 (plans folder: ~/plangraph)"]


def test_serve_line_names_a_chosen_plans_folder_and_host(serve, monkeypatch, tmp_path):
    monkeypatch.setenv("PLANGRAPH_VAULT", str(tmp_path / "notes"))
    monkeypatch.setenv("PLANGRAPH_HOST", "0.0.0.0")
    monkeypatch.setenv("PLANGRAPH_TOKEN", "t")
    serve()
    assert "serving on http://0.0.0.0:8470 (plans folder: ~/notes)" in serve.out()


# ---- a plangraph source checkout used as the plans folder --------------------------------------------------

@pytest.fixture
def home(tmp_path, monkeypatch):
    _clean_env(monkeypatch, tmp_path)
    monkeypatch.setattr(settings, "FIRST_RUN_SETUP", True)
    monkeypatch.setattr(settings, "_WARNED", set())
    return tmp_path


def _checkout(d, name="plangraph"):
    d.mkdir(parents=True, exist_ok=True)
    (d / "pyproject.toml").write_text(f'[project]\nname = "{name}"\nversion = "0.1.0"\n')
    (d / "README.md").write_text("# source\n")


def test_default_plans_folder_that_is_the_source_checkout_is_warned_about(home, capsys):
    _checkout(home / "plangraph")
    settings.ensure_plans_dir()
    err = capsys.readouterr().err
    assert "plangraph source checkout" in err and "Settings" in err and "PLANGRAPH_VAULT" in err
    assert str(home / "plangraph") not in err.replace("~/plangraph", "")   # the path is shown with ~
    assert not (home / "plangraph" / "first-plan.md").exists()           # the checkout is not written into


def test_the_warning_reaches_the_cli_without_touching_stdout(home, capsys):
    _checkout(home / "plangraph")
    cli.main(["list"])
    cap = capsys.readouterr()
    assert "source checkout" in cap.err and "source checkout" not in cap.out


def test_another_project_with_a_pyproject_is_not_flagged(home, capsys):
    _checkout(home / "plangraph", name="someone-elses-app")
    settings.ensure_plans_dir()
    assert capsys.readouterr().err == ""


def test_a_folder_the_user_chose_is_not_nagged_about(home, monkeypatch, capsys):
    _checkout(home / "src")
    monkeypatch.setenv("PLANGRAPH_VAULT", str(home / "src"))
    settings.ensure_plans_dir()
    assert capsys.readouterr().err == ""


def test_a_normal_first_run_is_silent_and_still_creates_the_example(home, capsys):
    d = settings.ensure_plans_dir()
    assert (d / "first-plan.md").is_file() and capsys.readouterr().err == ""


def test_the_warning_is_printed_once_per_process(home, capsys):
    _checkout(home / "plangraph")
    settings.ensure_plans_dir()
    settings.ensure_plans_dir()
    assert capsys.readouterr().err.count("source checkout") == 1
