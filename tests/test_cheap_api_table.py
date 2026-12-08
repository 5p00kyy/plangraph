"""`--preset cheap-api` picks from an explicit table, never the user's expensive default model."""
import pytest
import yaml

from plangraph import registry

STRANGER = """\
model:
  default: anthropic/claude-opus-4.6
  provider: openrouter
"""


@pytest.fixture
def hermes(tmp_path, monkeypatch):
    home = tmp_path / "hermes"; home.mkdir()
    monkeypatch.setattr(registry, "HERMES", home)
    def put(text):
        (home / "config.yaml").write_text(text)
    return home, put


def picks(cfg):
    p, notes, bad = registry._pick_models("cheap-api", yaml.safe_load(cfg))
    assert not bad, bad
    return p, notes


def test_stranger_with_an_expensive_openrouter_default_gets_cheap_builder_and_mid_reviewer():
    p, _ = picks(STRANGER)
    t = registry.CHEAP_API["openrouter"]
    assert (p["builder"]["provider"], p["builder"]["model"]) == ("openrouter", t["builder"])
    assert (p["reviewer"]["provider"], p["reviewer"]["model"]) == ("openrouter", t["reviewer"])
    assert p["planner"] == p["reviewer"]
    assert "opus" not in p["builder"]["model"] + p["reviewer"]["model"]


def test_table_is_cheap_builder_midpriced_reviewer_and_complete():
    for prov, t in registry.CHEAP_API.items():
        assert set(t) == {"builder", "reviewer"}, prov
        assert registry._CHEAP.search(t["builder"]), f"{prov}: builder {t['builder']} should be a small/fast model"
        assert not registry._CHEAP.search(t["reviewer"]) and "opus" not in t["reviewer"], prov
        assert t["builder"] != t["reviewer"]
        assert prov in registry._KNOWN_API_KEYS          # the setup can say which key it needs


def test_a_cheap_model_the_user_already_named_still_wins():
    p, _ = picks(STRANGER + "fallback_providers: [{provider: openrouter, model: google/gemini-2.5-flash-lite}]\n")
    assert p["builder"]["model"] == "google/gemini-2.5-flash-lite"
    assert p["reviewer"]["model"] == registry.CHEAP_API["openrouter"]["reviewer"]     # not the expensive default


def test_a_strong_model_the_user_listed_for_review_is_respected():
    cfg = STRANGER + "providers:\n  anthropic: {name: anthropic, key_env: K, model: claude-sonnet-5}\n"
    p, _ = picks(cfg)
    assert (p["reviewer"]["provider"], p["reviewer"]["model"]) == ("anthropic", "claude-sonnet-5")
    # the cheap model comes from the same provider's table row: one key covers both jobs
    assert (p["builder"]["provider"], p["builder"]["model"]) == ("anthropic", registry.CHEAP_API["anthropic"]["builder"])


def test_unknown_provider_keeps_the_old_heuristic_and_says_so():
    p, notes = picks("model: {default: big-model, provider: deepseek}\n")
    assert p["builder"]["model"] == "big-model" and notes and "looks cheap" in notes[0]


def test_setup_apply_writes_the_table_models(hermes, monkeypatch):
    home, put = hermes
    from plangraph import overlays
    monkeypatch.setattr(overlays, "HERMES", home)
    put(STRANGER)
    acts = registry.setup("cheap-api", apply=True)
    assert not [a for a in acts if a["state"] == "problem"]
    t = registry.CHEAP_API["openrouter"]
    cfg = lambda n: yaml.safe_load((home / "profiles" / n / "config.yaml").read_text())["model"]
    assert cfg("builder")["default"] == t["builder"] and cfg("reviewer")["default"] == t["reviewer"]
    assert any("OPENROUTER_API_KEY" in a["say"] for a in acts if a["state"] == "todo")


def test_every_role_default_is_a_profile_setup_creates():
    from plangraph import settings
    made = set(registry.SETUP_ROLES)
    for r in ("builder", "reviewer", "planner", "spec_writer", "researcher"):
        assert settings.BY_KEY[f"roles.{r}"].default in made, r
    assert settings.BY_KEY["roles.spec_writer"].default == "planner"
