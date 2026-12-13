"""The billing kind of a profile, its fallbacks, and one session's own kind (billing-kind node).

`billing_for_profile` reads the profile's CONFIGURED primary provider from its config.yaml, never its
sessions; `fallbacks_for_profile` and `may_bill` say what the profile can spend; `session_kind` reads one
session's own columns so a fallback session is counted as what it was.

Adversarial cases pinned here: a subscription profile whose newest session ran on an OpenRouter fallback
is still 'subscription' (and may_bill is True); a profile with no config.yaml, or a config with no
provider, gives 'unknown' and no exception; a locked or absent state.db makes session_kind 'unknown'
rather than raising.
"""
import sqlite3
import struct
from pathlib import Path
from typing import cast

import pytest

from plangraph import billing, overlays, registry
from plangraph.roles import Role, validate

SUB = "model:\n  provider: claude-subscription\n  default: claude-x\n"
CODEX = "model:\n  provider: openai-codex\n  default: gpt-5-codex\n"
LOCALHOST = "model:\n  provider: llama-local\n  default: my-model\n  base_url: http://localhost:8080/v1\n"
LAN = "model:\n  provider: llama-lan\n  default: my-model\n  base_url: http://10.1.1.20:8080/v1\n"
PAID = "model:\n  provider: openrouter\n  default: deepseek/deepseek-v4.1-flash\n"
NO_PROVIDER = "model:\n  default: some-model\n"
FALLBACK = ("fallback_providers:\n  - provider: openrouter\n    model: deepseek/deepseek-v4.1-flash\n"
            "  - provider: claude-subscription\n    model: claude-x\n"
            "  - provider: llama-lan\n    model: my-model\n    base_url: http://10.1.1.20:8080/v1\n")


def _home(tmp_path, monkeypatch) -> Path:
    """A fake HERMES home both the overlays and the registry read (never the live ~/.hermes)."""
    home = tmp_path / "hermes"
    home.mkdir(exist_ok=True)
    monkeypatch.setattr(overlays, "HERMES", home)
    monkeypatch.setattr(registry, "HERMES", home)
    return home


def _config(home: Path, name: str, text: str) -> Path:
    d = home if name == "default" else home / "profiles" / name
    d.mkdir(parents=True, exist_ok=True)
    (d / "config.yaml").write_text(text, encoding="utf-8")
    return d


def _state_db(home: Path, profile: str, sessions: list[tuple], billing_cols: bool = True) -> Path:
    """A fake running profile's state.db. Each session: (id, model, input_tokens, output_tokens,
    cache_read_tokens, actual_cost_usd, estimated_cost_usd, billing_provider, billing_base_url,
    billing_mode). With billing_cols=False the table is an older Hermes one, without them."""
    db = home / "state.db" if profile == "default" else home / "profiles" / profile / "state.db"
    db.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(db)
    if billing_cols:
        con.execute("create table sessions (id text primary key, model text, input_tokens int,"
                    " output_tokens int, cache_read_tokens int, actual_cost_usd real,"
                    " estimated_cost_usd real, billing_provider text, billing_base_url text,"
                    " billing_mode text)")
        con.executemany("insert into sessions values (?,?,?,?,?,?,?,?,?,?)", sessions)
    else:
        con.execute("create table sessions (id text primary key, model text, input_tokens int)")
        con.executemany("insert into sessions values (?,?,?)", sessions)
    con.commit()
    con.close()
    return db


def _lock(db: Path):
    """Leave a hot rollback journal beside `db`: a reader opened `mode=ro` must roll it back, but
    cannot (read-only), so the db is effectively locked (the state while the writer is mid-transaction)."""
    data = db.read_bytes()
    cc = struct.unpack_from(">I", data, 24)[0]
    pgsz = struct.unpack_from(">I", data, 16)[0]
    npg = struct.unpack_from(">I", data, 28)[0]
    hdr = struct.pack(">IIIIIIIBBB4xI", 0xD8490A02, cc, npg, pgsz, 0, 4096, 512, 2, 0, 0, npg)
    (db.parent / (db.name + "-journal")).write_bytes(hdr + b"\x00" * (512 - len(hdr)))
    return db.parent / (db.name + "-journal")


# ------------------------------------------------------- billing_for_profile --

@pytest.mark.parametrize("name, text, want", [
    ("sub", SUB, "subscription"),            # the name says subscription
    ("codex", CODEX, "subscription"),        # the one subscription provider that does not
    ("localhost", LOCALHOST, "local"),       # a localhost address
    ("lan", LAN, "local"),                   # a private address
    ("paid", PAID, "per_call"),              # anything else that names a provider
])
def test_billing_for_profile_classifies_the_configured_provider(tmp_path, monkeypatch, name, text, want):
    home = _home(tmp_path, monkeypatch)
    _config(home, name, text)
    assert billing.billing_for_profile(name) == want


def test_the_default_profile_reads_the_hermes_root_config(tmp_path, monkeypatch):
    home = _home(tmp_path, monkeypatch)
    _config(home, "default", LOCALHOST)
    assert billing.billing_for_profile("default") == "local"


@pytest.mark.parametrize("url, want", [
    ("http://localhost:8080/v1", "local"),
    ("http://127.0.0.1:8080/v1", "local"),
    ("http://[::1]:8080/v1", "local"),
    ("http://10.0.0.5:8080/v1", "local"),
    ("http://172.16.4.4:8080/v1", "local"),
    ("http://gpu-box.local:8080/v1", "local"),
    ("https://openrouter.ai/api/v1", "per_call"),
    ("", "per_call"),                        # no address at all is still a named, paid provider
])
def test_a_named_provider_is_local_when_its_address_is(tmp_path, monkeypatch, url, want):
    home = _home(tmp_path, monkeypatch)
    _config(home, "p", f"model:\n  provider: some-model\n  default: m\n  base_url: {url}\n")
    assert billing.billing_for_profile("p") == want


@pytest.mark.parametrize("block, want", [
    # a custom provider takes its address from its own custom_providers entry, not from model.base_url
    ("custom_providers:\n  - name: my-server\n    base_url: http://127.0.0.1:9000/v1\n", "local"),
    ("custom_providers:\n  my-server:\n    base_url: http://gpu.lan:9000/v1\n", "local"),
    ("custom_providers:\n  - name: my-server\n    base_url: https://api.example.com/v1\n", "per_call"),
])
def test_a_custom_provider_takes_its_address_from_custom_providers(tmp_path, monkeypatch, block, want):
    home = _home(tmp_path, monkeypatch)
    _config(home, "c", f"model:\n  provider: custom:my-server\n  default: m\n{block}")
    assert billing.billing_for_profile("c") == want


def test_a_custom_provider_with_no_entry_falls_back_to_the_model_address(tmp_path, monkeypatch):
    home = _home(tmp_path, monkeypatch)
    _config(home, "c", "model:\n  provider: custom:ghost\n  default: m\n  base_url: http://localhost:9/v1\n")
    assert billing.billing_for_profile("c") == "local"
    _config(home, "d", "model:\n  provider: custom:ghost\n  default: m\n")
    assert billing.billing_for_profile("d") == "per_call"     # named, and nothing says it is local


# ------------------------------------------------------------- the unknowns --

def test_no_config_no_provider_and_no_profile_are_unknown(tmp_path, monkeypatch):
    home = _home(tmp_path, monkeypatch)
    _config(home, "noprovider", NO_PROVIDER)
    _config(home, "broken", "- just\n- a list\n")            # a config that is not a mapping
    _config(home, "unreadable", "{not: valid: yaml:\n")
    for name in ("noprovider", "broken", "unreadable", "ghost", ""):
        assert billing.billing_for_profile(name) == "unknown", name


def test_an_unusable_profile_name_never_reads_outside_the_hermes_home(tmp_path, monkeypatch):
    home = _home(tmp_path, monkeypatch)
    outside = tmp_path / "profiles"
    outside.mkdir()
    (outside / "evil").mkdir()
    (outside / "evil" / "config.yaml").write_text(PAID, encoding="utf-8")
    for name in ("../evil", "a/b", ".", ".."):
        assert billing.billing_for_profile(name) == "unknown", name
    assert billing.billing_for_profile(cast(str, None)) == "unknown"   # no name at all


def test_unknown_means_no_fallbacks_and_no_dollars(tmp_path, monkeypatch):
    _home(tmp_path, monkeypatch)
    assert billing.fallbacks_for_profile("ghost") == []
    assert billing.may_bill("ghost") is False
    assert billing.billing_for_profile("ghost") == "unknown"


# ------------------------------------------------------- fallbacks and cost --

def test_fallbacks_come_back_in_order_with_their_kind(tmp_path, monkeypatch):
    home = _home(tmp_path, monkeypatch)
    _config(home, "b", SUB + FALLBACK)
    assert billing.fallbacks_for_profile("b") == [
        {"provider": "openrouter", "model": "deepseek/deepseek-v4.1-flash", "kind": "per_call"},
        {"provider": "claude-subscription", "model": "claude-x", "kind": "subscription"},
        {"provider": "llama-lan", "model": "my-model", "kind": "local"},
    ]


def test_fallbacks_written_as_provider_slash_model_strings(tmp_path, monkeypatch):
    home = _home(tmp_path, monkeypatch)
    _config(home, "b", SUB + "fallback_providers:\n  - openrouter/deepseek/deepseek-v4.1-flash\n")
    assert billing.fallbacks_for_profile("b") == [
        {"provider": "openrouter", "model": "deepseek/deepseek-v4.1-flash", "kind": "per_call"}]


def test_a_fallback_with_no_model_is_still_counted(tmp_path, monkeypatch):
    home = _home(tmp_path, monkeypatch)
    _config(home, "b", SUB + "fallback_providers:\n  - provider: openrouter\n")
    assert billing.fallbacks_for_profile("b") == [{"provider": "openrouter", "model": "", "kind": "per_call"}]


@pytest.mark.parametrize("block", ["", "fallback_providers: []\n", "fallback_providers: nonsense\n",
                                  "fallback_providers:\n  - 7\n  - {}\n"])
def test_a_missing_or_empty_fallback_list_is_empty(tmp_path, monkeypatch, block):
    home = _home(tmp_path, monkeypatch)
    _config(home, "b", SUB + block)
    assert billing.fallbacks_for_profile("b") == []


def test_may_bill_is_true_for_a_paid_fallback_on_a_subscription_profile(tmp_path, monkeypatch):
    home = _home(tmp_path, monkeypatch)
    _config(home, "sub_only", SUB)
    _config(home, "sub_paid_fb", SUB + "fallback_providers:\n  - provider: openrouter\n    model: x\n")
    _config(home, "local", LOCALHOST)
    _config(home, "paid", PAID)
    assert billing.may_bill("sub_only") is False
    assert billing.may_bill("local") is False
    assert billing.may_bill("paid") is True
    assert billing.may_bill("sub_paid_fb") is True


def test_a_subscription_profile_that_fell_back_once_is_still_subscription(tmp_path, monkeypatch):
    """The adversarial case: the kind comes from the config, and the fallback session is its own kind."""
    home = _home(tmp_path, monkeypatch)
    _config(home, "builder", SUB + "fallback_providers:\n  - provider: openrouter\n    model: deepseek/x\n")
    _state_db(home, "builder", [
        ("s1", "claude-x", 10, 20, 0, None, 0.4, "claude-subscription", "", "subscription_included"),
        ("s2", "deepseek/x", 10, 20, 0, 0.7, None, "openrouter", "", None),      # the newest one
    ])
    assert billing.billing_for_profile("builder") == "subscription"    # configured, not from its sessions
    assert billing.may_bill("builder") is True                        # the paid fallback can cost money
    assert billing.session_kind_for("builder", "s2") == "per_call"    # and that session counts as paid
    assert billing.session_kind_for("builder", "s1") == "subscription"


# ------------------------------------------------------------- session_kind --

@pytest.mark.parametrize("row, want", [
    ({"billing_mode": "subscription_included"}, "subscription"),
    ({"billing_mode": "subscription_included", "billing_provider": "openrouter"}, "subscription"),
    ({"billing_provider": "claude-subscription"}, "subscription"),
    ({"billing_provider": "openai-codex"}, "subscription"),
    ({"billing_provider": "llama", "billing_base_url": "http://127.0.0.1:8080/v1"}, "local"),
    ({"billing_provider": "llama", "billing_base_url": "http://10.1.2.3:8080/v1"}, "local"),
    ({"billing_provider": "openrouter"}, "per_call"),
    ({"billing_provider": "openrouter", "billing_base_url": "https://openrouter.ai/api/v1"}, "per_call"),
    ({}, "unknown"),
    ({"billing_mode": "something_else"}, "unknown"),
    ({"billing_provider": None, "billing_mode": None, "billing_base_url": None}, "unknown"),
    (None, "unknown"),
])
def test_session_kind_classifies_one_session_from_its_own_columns(row, want):
    assert billing.session_kind(row) == want


def test_session_kind_takes_a_sqlite_row(tmp_path):
    db = tmp_path / "state.db"
    con = sqlite3.connect(db)
    con.row_factory = sqlite3.Row
    con.execute("create table sessions (id text, billing_provider text, billing_base_url text,"
                " billing_mode text)")
    con.execute("insert into sessions values ('s1', 'llama', 'http://10.1.1.9:8080/v1', null)")
    con.commit()
    row = con.execute("select * from sessions where id='s1'").fetchone()
    con.close()
    assert billing.session_kind(row) == "local"


def test_session_kind_never_raises_on_junk():
    for junk in ("a string", 7, ["a", "list"], object()):
        assert billing.session_kind(junk) == "unknown"


def test_session_kind_reads_the_session_row_from_the_profile_db(tmp_path, monkeypatch):
    home = _home(tmp_path, monkeypatch)
    _state_db(home, "default", [("s1", "m", 1, 2, 0, None, 0.5, "openrouter", "", None)])
    _state_db(home, "builder", [("s2", "m", 1, 2, 0, None, 0.5, "llama", "http://127.0.0.1:9/v1", None)])
    assert billing.session_kind_for("default", "s1") == "per_call"
    assert billing.session_kind_for("builder", "s2") == "local"
    assert billing.session_kind_for("default", "nope") == "unknown"     # no such session
    assert billing.session_kind_for("ghost", "s1") == "unknown"         # profile with no state.db
    assert billing.session_kind_for("builder", "") == "unknown"         # no session id
    assert billing.session_kind_for("", "s1") == "unknown"              # no profile
    assert billing.session_kind_for("../profiles/builder", "s2") == "unknown"   # no path traversal


def test_an_older_state_db_without_the_billing_columns_is_unknown(tmp_path, monkeypatch):
    home = _home(tmp_path, monkeypatch)
    _state_db(home, "default", [("s1", "m", 1)], billing_cols=False)
    assert billing.session_kind_for("default", "s1") == "unknown"


def test_an_unusable_profile_name_is_unknown_not_an_exception(tmp_path, monkeypatch):
    _home(tmp_path, monkeypatch)
    for name in ("a\x00b", "a/b", "..", ""):
        assert billing.session_kind_for(name, "s1") == "unknown", repr(name)


def test_a_locked_or_absent_state_db_is_unknown_not_an_exception(tmp_path, monkeypatch):
    home = _home(tmp_path, monkeypatch)
    assert billing.session_kind_for("default", "s1") == "unknown"        # no db at all
    db = _state_db(home, "default", [("s1", "m", 1, 2, 0, None, 0.5, "openrouter", "", None)])
    assert billing.session_kind_for("default", "s1") == "per_call"
    _lock(db)                                                            # the writer is mid-transaction
    assert billing.session_kind_for("default", "s1") == "unknown"
    assert billing.session_row("default", "s1") is None


def test_session_row_returns_the_whole_row(tmp_path, monkeypatch):
    home = _home(tmp_path, monkeypatch)
    _state_db(home, "default", [("s1", "m", 1, 2, 0, None, 0.5, "openrouter", "u", "per_call")])
    row = billing.session_row("default", "s1")
    assert row is not None
    assert row["billing_provider"] == "openrouter" and row["billing_mode"] == "per_call"
    assert row["model"] == "m"


# ------------------------------------------------------------- the role field --

def test_a_role_defaults_to_auto_billing():
    assert Role(name="x", purpose="p", carrier={"kind": "hermes", "profile": "p"}).billing == "auto"


def test_validate_carries_the_billing_override(tmp_path, monkeypatch):
    home = _home(tmp_path, monkeypatch)
    _config(home, "sub-profile", SUB)
    rows = [{"name": "builder", "purpose": "p", "carrier": {"kind": "hermes", "profile": "sub-profile"}},
            {"name": "docs", "purpose": "p", "carrier": {"kind": "hermes", "profile": "ghost"},
             "billing": "local"}]
    builder, docs = validate(rows)
    assert builder.billing == "auto"
    assert billing.billing_for_role(builder) == "subscription"    # auto takes the carrier profile's kind
    assert billing.billing_for_role(docs) == "local"              # the override wins


@pytest.mark.parametrize("bad", ["Subscription", "auto ", "free", "", None, 3])
def test_validate_rejects_a_billing_that_is_not_one_of_the_four(bad):
    rows = [{"name": "builder", "purpose": "p", "carrier": {"kind": "hermes", "profile": "p"},
             "billing": bad}]
    with pytest.raises(ValueError) as excinfo:
        validate(rows)
    assert "billing" in str(excinfo.value)


def test_billing_for_role_is_unknown_for_a_carrier_plangraph_does_not_build_for():
    role = Role(name="ghost", purpose="p", carrier={"kind": "openclaw", "profile": "g"})
    assert billing.billing_for_role(role) == "unknown"
