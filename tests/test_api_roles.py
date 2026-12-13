"""GET and PUT /api/roles: the roles a task can be built by, and what each one's profile costs.

The GET body is the `roles.list` rows (settings.all_roles) with each row's carrier profile
(roles.carrier_profile) and the billing facts of that Hermes profile (plangraph.billing): the role's own
override, the profile's kind, whether it may bill, and its read-only fallbacks. The PUT replaces the list
through settings.save_roles.

The plan node's two adversarial cases are pinned here: a PUT that drops the builder is a 400 that writes
nothing, and a GET after that failed PUT still lists the old roles. The rest pins the field set and where
each field comes from, the canonical list the file holds after a good PUT, a bad row anywhere writing
nothing, a body with no `roles` key never resetting the list, and a row whose carrier plangraph does not
build for still listing (roles.validate accepts it, carrier_profile refuses it -- a read answers, it does
not 500).
"""
import pytest
from fastapi.testclient import TestClient

from plangraph import api, billing, overlays, registry, settings

# Profile configs the billing reader classifies, the same shapes tests/test_billing.py uses.
SUB = "model:\n  provider: claude-subscription\n  default: claude-x\n"
PAID = "model:\n  provider: openrouter\n  default: deepseek/deepseek-v4.1-flash\n"
LOCAL = "model:\n  provider: llama-local\n  default: my-model\n  base_url: http://localhost:8080/v1\n"
PAID_FALLBACK = ("fallback_providers:\n  - provider: openrouter\n    model: deepseek/deepseek-v4.1-flash\n")

ROLE_KEYS = {"name", "purpose", "profile", "parallel", "max_size", "vision", "dollar_limit", "billing",
             "billing_kind", "may_bill", "fallbacks"}


def row(name="builder", purpose="Writes the code for each task.", profile="builder", **extra):
    d = {"name": name, "purpose": purpose, "carrier": {"kind": "hermes", "profile": profile}}
    d.update(extra)
    return d


@pytest.fixture()
def env(tmp_path, monkeypatch):
    """A fake Hermes home (the profile configs billing reads) and a scratch settings file, never the live ones."""
    home = tmp_path / "hermes"
    home.mkdir()
    monkeypatch.setattr(overlays, "HERMES", home)
    monkeypatch.setattr(registry, "HERMES", home)
    cfg = tmp_path / "config.yaml"
    monkeypatch.setenv("PLANGRAPH_CONFIG", str(cfg))
    monkeypatch.setenv("PLANGRAPH_HOST", "127.0.0.1")     # the write guard: loopback, so no token is needed
    monkeypatch.delenv("PLANGRAPH_TOKEN", raising=False)
    return type("E", (), {"home": home, "cfg": cfg})()


@pytest.fixture()
def client():
    return TestClient(api.app, client=("127.0.0.1", 50000))


def profile(env, name: str, text: str) -> None:
    d = env.home if name == "default" else env.home / "profiles" / name
    d.mkdir(parents=True, exist_ok=True)
    (d / "config.yaml").write_text(text, encoding="utf-8")


def roles_of(r) -> list[dict]:
    assert r.status_code == 200, r.text
    return r.json()["roles"]


# ------------------------------------------------------------------------------------ GET /api/roles --


def test_get_lists_the_builder_alone_when_no_list_is_saved(env, client):
    """A settings file with no `roles.list` stands for the builder alone, with the profile today's key names."""
    (builder,) = roles_of(client.get("/api/roles"))
    assert set(builder) == ROLE_KEYS
    assert builder["name"] == "builder"
    assert builder["profile"] == settings.role("builder") == "builder"
    assert builder["purpose"]
    assert (builder["parallel"], builder["max_size"], builder["vision"], builder["dollar_limit"]) == (1, "L", False, None)
    assert builder["billing"] == "auto"
    assert builder["billing_kind"] == billing.billing_for_profile("builder") == "unknown"    # no such profile here
    assert builder["may_bill"] is False and builder["fallbacks"] == []


def test_get_reports_each_rows_profile_and_what_it_bills(env, client):
    """profile is the carrier profile; billing_kind/may_bill/fallbacks are that profile's, read-only."""
    profile(env, "sub-pay", SUB + PAID_FALLBACK)
    profile(env, "paid", PAID)
    settings.save_roles([row(profile="sub-pay"),
                         row("docs", purpose="Writes the docs.", profile="paid",
                             parallel=4, max_size="S", vision=True, dollar_limit=2.5, billing="per_call")])
    builder, docs = roles_of(client.get("/api/roles"))

    assert (builder["profile"], builder["billing"]) == ("sub-pay", "auto")
    assert builder["billing_kind"] == "subscription"
    assert builder["may_bill"] is True                    # the paid fallback can cost money
    assert builder["fallbacks"] == [{"provider": "openrouter", "model": "deepseek/deepseek-v4.1-flash",
                                     "kind": "per_call"}]
    assert builder["dollar_limit"] is None

    assert (docs["profile"], docs["billing"], docs["billing_kind"], docs["may_bill"]) == ("paid", "per_call", "per_call", True)
    assert (docs["parallel"], docs["max_size"], docs["vision"], docs["dollar_limit"]) == (4, "S", True, 2.5)
    assert docs["fallbacks"] == []
    assert set(docs) == ROLE_KEYS


def test_get_follows_a_role_saved_while_the_app_runs(env, client):
    """No cache: the next read shows a list saved after the first one."""
    assert [r["name"] for r in roles_of(client.get("/api/roles"))] == ["builder"]
    settings.save_roles([row(profile="paid"), row("docs", purpose="Writes the docs.", profile="paid")])
    assert [r["name"] for r in roles_of(client.get("/api/roles"))] == ["builder", "docs"]


def test_a_row_whose_carrier_plangraph_does_not_build_for_still_lists(env, client):
    """roles.validate accepts a foreign carrier and roles.carrier_profile refuses it: the read answers."""
    profile(env, "paid", PAID)
    settings.save_roles([row(profile="paid"),
                         {"name": "docs", "purpose": "Writes the docs.",
                          "carrier": {"kind": "openclaw", "profile": "g"}}])
    builder, docs = roles_of(client.get("/api/roles"))
    assert builder["profile"] == "paid" and builder["billing_kind"] == "per_call"
    assert (docs["profile"], docs["billing_kind"], docs["may_bill"], docs["fallbacks"]) == ("", "unknown", False, [])


# ------------------------------------------------------------------------------------ PUT /api/roles --


def test_put_saves_the_list_and_answers_with_the_get_body(env, client):
    profile(env, "paid", PAID)
    r = client.put("/api/roles", json={"roles": [row(profile="paid"),
                                                 row("docs", purpose="Writes the docs.", profile="paid")]})
    assert r.status_code == 200, r.text
    assert r.json() == client.get("/api/roles").json()
    assert [x["name"] for x in r.json()["roles"]] == ["builder", "docs"]
    assert [x["name"] for x in settings.get("roles.list")] == ["builder", "docs"]


def test_a_put_that_drops_the_builder_is_a_400_and_writes_nothing(env, client):
    """The plan node's adversarial case: nothing is saved, and a GET still lists the old roles."""
    profile(env, "paid", PAID)
    settings.save_roles([row(profile="paid"), row("docs", purpose="Writes the docs.", profile="paid")])
    before_file = env.cfg.read_bytes()
    before_body = client.get("/api/roles").json()

    r = client.put("/api/roles", json={"roles": [row("docs", purpose="Writes the docs.", profile="paid")]})
    assert r.status_code == 400, r.text
    assert "builder" in r.json()["error"]
    assert env.cfg.read_bytes() == before_file                    # the settings file is untouched
    assert client.get("/api/roles").json() == before_body         # and the old roles are still listed


@pytest.mark.parametrize("bad", [
    [row(profile="paid"), row("docs", purpose="Writes the docs.", profile="paid", parallel=99)],
    [row(profile="paid"), row("docs", purpose="Writes the docs.", profile="paid", billing="free")],
    [row(profile="paid"), "docs"],
    {"builder": True},
])
def test_a_bad_list_is_a_400_with_the_plain_sentence_and_writes_nothing(env, client, bad):
    profile(env, "paid", PAID)
    settings.save_roles([row(profile="paid")])
    before_file = env.cfg.read_bytes()

    r = client.put("/api/roles", json={"roles": bad})
    assert r.status_code == 400, r.text
    assert r.json()["error"]
    assert env.cfg.read_bytes() == before_file
    assert [x["name"] for x in settings.get("roles.list")] == ["builder"]


@pytest.mark.parametrize("body", [{}, {"role": []}, [], {"roles": None}, {"roles": ""}, {"roles": "builder"}])
def test_a_body_without_a_roles_list_is_refused_and_never_resets_the_list(env, client, body):
    """settings.save reads None (and "" for a non-str setting) as 'back to the default', so a missing or
    non-list `roles` must never reach it: null and "" would wipe the list and still answer 200."""
    settings.save_roles([row(profile="paid"), row("docs", purpose="Writes the docs.", profile="paid")])
    before_file = env.cfg.read_bytes()

    r = client.put("/api/roles", json=body)
    assert r.status_code == 400, r.text
    assert r.json()["error"]
    assert env.cfg.read_bytes() == before_file
    assert [x["name"] for x in settings.get("roles.list")] == ["builder", "docs"]


def test_the_rows_the_get_hands_out_are_the_rows_a_put_takes_back(env, client):
    """What the screen loads is what it saves: profile goes back as the carrier profile it came from."""
    profile(env, "paid", PAID)
    profile(env, "local", LOCAL)
    settings.save_roles([row(profile="paid"),
                         row("docs", purpose="Writes the docs.", profile="local",
                             parallel=2, max_size="M", vision=True, dollar_limit=1.5, billing="local")])
    body = client.get("/api/roles").json()
    rows = [{"name": r["name"], "purpose": r["purpose"],
             "carrier": {"kind": "hermes", "profile": r["profile"]},
             "parallel": r["parallel"], "max_size": r["max_size"], "vision": r["vision"],
             "dollar_limit": r["dollar_limit"], "billing": r["billing"]} for r in body["roles"]]

    r = client.put("/api/roles", json={"roles": rows})
    assert r.status_code == 200, r.text
    assert r.json() == body
