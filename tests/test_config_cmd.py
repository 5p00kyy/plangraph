from plangraph import cli, settings


def test_config_list_get_set_path(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("PLANGRAPH_CONFIG", str(tmp_path / "config.yaml"))
    monkeypatch.delenv("PLANGRAPH_PORT", raising=False)
    assert cli.main(["config", "path"]) == 0
    assert str(tmp_path / "config.yaml") in capsys.readouterr().out
    assert cli.main(["config"]) == 0
    out = capsys.readouterr().out
    assert "port" in out and "[default]" in out
    assert cli.main(["config", "set", "port", "8499"]) == 0
    assert "port = 8499" in capsys.readouterr().out
    assert cli.main(["config", "get", "port"]) == 0
    assert capsys.readouterr().out.strip() == "8499"
    assert settings.get("port") == 8499
    assert cli.main(["config", "set", "port", ""]) == 0     # empty resets to the default
    assert cli.main(["config", "get", "port"]) == 0
    assert capsys.readouterr().out.strip().endswith("8470")


def test_config_unknown_key_is_one_plain_line(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("PLANGRAPH_CONFIG", str(tmp_path / "config.yaml"))
    assert cli.main(["config", "get", "nope"]) == 1
    assert capsys.readouterr().out.startswith("ERROR:")
