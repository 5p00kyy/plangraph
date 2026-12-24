"""factory: build -> verify -> review -> policy -> land / rework / stop. Kanban and the hermes CLI are faked."""
import json
import subprocess
import threading
import time
import uuid

import pytest

from plangraph import dispatch, factory, journal, notify, overlays, registry, service


def git(repo, *a):
    return subprocess.run(["git", "-C", str(repo), "-c", "user.email=t@t", "-c", "user.name=t", *a],
                          capture_output=True, text=True, check=True).stdout.strip()


def _cfg(path, text):
    path.mkdir(parents=True, exist_ok=True)
    (path / "config.yaml").write_text(text)


class Env:
    def __init__(self, tmp_path, monkeypatch):
        self.repo = tmp_path / "game"
        (self.repo / "src").mkdir(parents=True)
        (self.repo / "src" / "ship.py").write_text("X = 1\n")
        (self.repo / "README.md").write_text("game\n")
        git(self.repo, "init", "-q", "-b", "main")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-qm", "init")
        home = tmp_path / "hermes"
        _cfg(home, "model: {default: big, provider: cloud}\n")
        _cfg(home / "profiles" / "builder", "model: {default: m, provider: cloud}\n")
        _cfg(home / "profiles" / "reviewer", "model: {default: big, provider: cloud}\n")
        (home / "kanban" / "boards" / "game").mkdir(parents=True)
        monkeypatch.setattr(registry, "HERMES", home)
        monkeypatch.setattr(overlays, "HERMES", home)
        self.vault = tmp_path / "vault"
        (self.vault / "P").mkdir(parents=True)
        self.plan = f"P/{uuid.uuid4().hex[:8]}.md"
        monkeypatch.setattr(service, "VAULT", self.vault)
        monkeypatch.setenv("PLANGRAPH_JOURNAL_DIR", str(tmp_path / "journal"))
        self.cards: dict[str, dict] = {}      # card id -> {status, result}
        self.created: list[dict] = []
        monkeypatch.setattr(overlays, "kanban_lookup", self.lookup)
        monkeypatch.setattr(factory, "card_text", lambda c: self.cards.get(c, {}).get("result", ""))
        monkeypatch.setattr(dispatch, "_hermes", self.hermes)

    def lookup(self, ids):
        return {c: {"board": "game", "status": self.cards[c]["status"], "result": self.cards[c].get("result", "")[:300],
                    "last_run": self.cards[c].get("last_run")} for c in ids if c in self.cards}

    def hermes(self, *args, timeout=60, input=None):
        tid = f"t_{len(self.created) + 1:08x}"
        self.created.append({"args": list(args), "input": input, "id": tid})
        self.cards[tid] = {"status": "running"}
        return type("R", (), {"returncode": 0, "stdout": json.dumps({"id": tid}), "stderr": ""})()

    def write_plan(self, autonomy="auto", accept="run: true", card="t_build1", meta=""):
        lines = "\n".join(f"accept:: {a}" for a in ([accept] if isinstance(accept, str) else accept))
        (self.vault / self.plan).write_text(
            f"---\ntype: plan\nrepo: {self.repo}\nworkspace: dir:{self.repo}\nboard: game\nassignee: builder\n"
            f"commit_on_accept: true\nautonomy: {autonomy}\n{meta}---\n# Game\n\n"
            f"## Ship\nid:: ship\ncode:: src/ship.py\n{lines}\ncard:: {card}\n")
        self.cards[card] = {"status": "running"}

    def build_done(self, card="t_build1"):
        (self.repo / "src" / "ship.py").write_text("X = 2\n")
        self.cards[card]["status"] = "done"

    def built(self, text, card=None):
        """The builder (the current card unless named) writes `text` into the owned file and hands the card back."""
        (self.repo / "src" / "ship.py").write_text(text)
        card = card or self.node()["card"]
        self.cards[card]["status"] = "done"
        return card

    def reviews(self):
        return [c for c in self.created if c["args"][3].startswith("Review:")]

    def builds(self):
        return [c for c in self.created if not c["args"][3].startswith("Review:")]

    def review_card(self):
        return [c for c in self.created if c["args"][3].startswith("Review:")][-1]["id"]

    def reviewer_says(self, text):
        rc = self.review_card()
        self.cards[rc].update(status="done", result=text)
        return rc

    def node(self):
        return next(n for n in service.view(self.plan)["nodes"] if n["id"] == "ship")


APPROVE = "VERDICT: approve\n- run: true | `true` | exit 0, fine\n- probe | `git diff HEAD` | exit 0, one line changed"


@pytest.fixture()
def env(tmp_path, monkeypatch):
    return Env(tmp_path, monkeypatch)


def did(r):
    return [a["did"] for a in r["actions"]]


def test_auto_happy_path_lands_with_commit_and_digest(env):
    env.write_plan()
    assert env.node()["pipeline"]["stage"] == "building"
    assert did(factory.tick(env.plan)) == []                  # nothing finished yet
    env.build_done()
    assert env.node()["pipeline"]["stage"] == "verifying"
    r = factory.tick(env.plan)
    assert did(r) == ["verified", "review requested"]
    assert env.node()["pipeline"]["stage"] == "reviewing"
    assert did(factory.tick(env.plan)) == []                  # reviewer still working: idempotent
    env.reviewer_says(APPROVE)
    r = factory.tick(env.plan)
    assert did(r)[:2] == ["review read", "decided"] and did(r)[-1] == "landed"
    landed = r["actions"][-1]
    assert landed["commit"] and landed["tier"] in ("T0", "T1")
    assert git(env.repo, "show", "--name-only", "--format=", "HEAD") == "src/ship.py"
    n = env.node()
    assert n["status"] == "done" and n["pipeline"]["stage"] == "landed" and n["pipeline"]["commit"] == landed["commit"]
    d = factory.digest(env.plan)["items"]
    assert d[0]["node"] == "ship" and d[0]["commit"] == landed["commit"] and d[0]["undone"] is False
    assert did(factory.tick(env.plan)) == []                  # done tasks are left alone


def test_shadow_decides_but_never_lands(env):
    env.write_plan(autonomy="shadow")
    env.build_done()
    factory.tick(env.plan)
    env.reviewer_says(APPROVE)
    r = factory.tick(env.plan)
    dec = next(a for a in r["actions"] if a["did"] == "decided")
    assert dec["action"] == "you" and dec["would"] in ("land", "digest")
    assert "landed" not in did(r)
    assert env.node()["status"] != "done"
    assert git(env.repo, "log", "--oneline").count("\n") == 0   # still only the init commit


def test_red_checks_stop_without_a_review_when_scope_is_broken(env):
    env.write_plan(accept="run: exit 3")
    env.build_done()
    (env.repo / "README.md").write_text("changed outside the owned files\n")   # scope violation on top of the red
    r = factory.tick(env.plan)
    assert did(r) == ["verified", "stopped"]
    assert not env.reviews() and not env.builds()                        # no reviewer tokens, no automatic rework
    p = env.node()["pipeline"]
    assert p["stage"] == "stopped" and p["tier"] == "T3"
    assert did(factory.tick(env.plan)) == []


def _told(monkeypatch):
    """The owner's messages, in order: (key, text) per `notify.once`."""
    told: list[tuple[str, str]] = []
    monkeypatch.setattr(notify, "once", lambda key, text, **k: told.append((key, text)) or True)
    return told


def test_a_stopped_task_tells_the_owner_once(env, monkeypatch):
    told = _told(monkeypatch)
    env.write_plan(accept="run: true")
    env.build_done()
    (env.repo / "README.md").write_text("changed outside the owned files\n")
    assert "stopped" in did(factory.tick(env.plan))
    factory.tick(env.plan)
    assert [k for k, _ in told] == ["stopped:t_build1"]
    assert "“Ship” stopped and needs you" in told[0][1] and "#/plan/" in told[0][1]


def test_a_stop_a_rerun_could_clear_is_told_only_when_the_rerun_is_red(env, monkeypatch):
    told = _told(monkeypatch)
    env.write_plan(accept="run: exit 3", meta="retries: 0\n")
    env.build_done()
    assert "stopped" in did(factory.tick(env.plan)) and told == []
    assert [x["did"] for x in factory.recheck_held(env.plan)] == ["rechecked"]
    factory.tick(env.plan)
    assert [k for k, _ in told] == ["stopped:t_build1"]


def test_a_review_that_leaves_the_task_with_the_owner_tells_them(env, monkeypatch):
    told = _told(monkeypatch)
    env.write_plan()
    env.build_done()
    factory.tick(env.plan)
    env.reviewer_says("VERDICT: block\n- run: true | `true` | exit 0\n- this deletes saved games")
    factory.tick(env.plan)
    assert [k for k, _ in told] == ["stopped:t_build1"]


def test_a_stop_in_shadow_mode_sends_no_message(env, monkeypatch):
    told = _told(monkeypatch)
    env.write_plan(autonomy="shadow", accept="run: exit 3")
    env.build_done()
    assert "stopped" in did(factory.tick(env.plan)) and told == []


def test_work_that_lands_sends_no_message(env, monkeypatch):
    told = _told(monkeypatch)
    env.write_plan()
    env.build_done()
    factory.tick(env.plan)
    env.reviewer_says(APPROVE)
    assert did(factory.tick(env.plan))[-1] == "landed"
    assert told == []


def test_red_checks_stop_in_shadow_mode(env):
    env.write_plan(autonomy="shadow", accept="run: exit 3")
    env.build_done()
    assert did(factory.tick(env.plan)) == ["verified", "stopped"] and not env.builds() and not env.reviews()


def test_changes_reworks_then_stops_after_the_lead_rounds(env):
    env.write_plan(meta="lead_rounds: 1\n")
    env.build_done()
    factory.tick(env.plan)
    env.reviewer_says("VERDICT: changes\n- ship speed is wrong | `pytest` | exit 1, 2 != 3")
    r = factory.tick(env.plan)
    rw = r["actions"][-1]
    assert rw["did"] == "rework" and rw["round"] == 2
    brief = env.created[-1]["input"]
    assert "Reviewer asked for changes" in brief and "ship speed is wrong" in brief
    n = env.node()
    assert n["card"] == rw["card"] and n["pipeline"]["stage"] == "rework"
    # second round: build done again, review again, changes again -> stop
    env.cards[rw["card"]]["status"] = "done"
    factory.tick(env.plan)
    env.reviewer_says("VERDICT: changes\n- still wrong | `pytest` | exit 1")
    r = factory.tick(env.plan)
    dec = next(a for a in r["actions"] if a["did"] == "decided")
    assert dec["tier"] == "T3" and "rework" not in did(r)
    assert env.node()["pipeline"]["stage"] == "stopped"


def test_block_stops(env):
    env.write_plan()
    env.build_done()
    factory.tick(env.plan)
    env.reviewer_says("VERDICT: block\n- touched files outside scope | `git status` | exit 0, extra file")
    r = factory.tick(env.plan)
    assert next(a for a in r["actions"] if a["did"] == "decided")["tier"] == "T3"
    assert env.node()["pipeline"]["stage"] == "stopped" and env.node()["status"] != "done"


def test_pause_stops_the_line(env):
    env.write_plan()
    env.build_done()
    factory.set_paused(env.plan, True)
    r = factory.tick(env.plan)
    assert r["paused"] and r["actions"] == []
    assert factory.autopilot(env.plan) == {"mode": "auto", "paused": True}
    factory.set_paused(env.plan, False)
    assert did(factory.tick(env.plan)) == ["verified", "review requested"]


def test_verdict_evidence_read_from_run_summary(env, monkeypatch, tmp_path):
    import importlib
    real = importlib.reload(factory).card_text  # the env fixture stubs card_text; test the real one
    import sqlite3
    db = tmp_path / "hermes" / "kanban" / "boards" / "game" / "kanban.db"
    con = sqlite3.connect(db)
    con.executescript("create table tasks(id text, result text); create table task_runs(id integer primary key, task_id text, summary text);"
                      "insert into tasks values('t_r', 'VERDICT: approve');")
    con.execute("insert into task_runs(task_id, summary) values('t_r', ?)", (APPROVE,))
    con.commit()
    con.close()
    monkeypatch.setattr(overlays, "kanban_dbs", lambda: [("game", db)])
    from plangraph import policy
    assert policy.parse_verdict(real("t_r"))["probes"] >= 1


def test_auto_sends_the_next_round_when_idle(env):
    (env.vault / env.plan).write_text(
        f"---\ntype: plan\nrepo: {env.repo}\nworkspace: dir:{env.repo}\nboard: game\nassignee: builder\n"
        f"commit_on_accept: true\nautonomy: auto\n---\n# Game\n\n"
        f"## Ship\nid:: ship\ncode:: src/ship.py\naccept:: run: true\n")
    r = factory.tick(env.plan)
    assert [a["did"] for a in r["actions"]] == ["sent"] and env.node()["card"]
    assert factory.tick(env.plan)["actions"] == []          # in flight now: nothing more is sent


def test_shadow_never_sends(env):
    (env.vault / env.plan).write_text(
        f"---\ntype: plan\nrepo: {env.repo}\nboard: game\nassignee: builder\nautonomy: shadow\n---\n# Game\n\n"
        f"## Ship\nid:: ship\ncode:: src/ship.py\naccept:: run: true\n")
    assert factory.tick(env.plan)["actions"] == [] and not env.node()["card"]


def test_waiting_ticket_is_queued_not_building(env):
    env.write_plan()
    env.cards["t_build1"]["status"] = "todo"
    p = env.node()["pipeline"]
    assert p["stage"] == "queued" and "free worker" in p["reasons"][0]


def test_off_does_nothing_and_has_no_pipeline(env):
    env.write_plan(autonomy="off")
    env.build_done()
    assert factory.tick(env.plan)["actions"] == []
    assert "pipeline" not in env.node()


def test_undo_reverts_and_reopens(env):
    env.write_plan()
    env.build_done()
    factory.tick(env.plan)
    env.reviewer_says(APPROVE)
    landed = factory.tick(env.plan)["actions"][-1]
    u = factory.undo(env.plan, "ship")
    assert u["ok"] and u["commit"] == landed["commit"] and u["revert"]
    assert (env.repo / "src" / "ship.py").read_text() == "X = 1\n"
    n = env.node()
    assert n["status"] == "next" and not n["card"]
    assert factory.digest(env.plan)["items"][0]["undone"] is True
    with pytest.raises(ValueError):
        factory.undo(env.plan, "ship")


def test_undo_of_a_hand_accept_with_no_commit_reopens_the_task(env):
    """The digest lists a hand-accept even when nothing was committed (the task owned no changed files); its Undo must
    reopen the task instead of answering 400 "nothing landed"."""
    from plangraph import service as svc
    env.write_plan(autonomy="off")
    svc.accept(env.plan, "ship")
    assert env.node()["status"] == "done"
    u = factory.undo(env.plan, "ship")
    assert u == {"ok": True, "commit": None, "revert": None}
    assert env.node()["status"] == "next"
    assert factory.digest(env.plan)["items"][0]["undone"] is True
    with pytest.raises(ValueError):
        factory.undo(env.plan, "ship")


def test_send_back_makes_a_rework_card(env):
    env.write_plan(autonomy="off")
    env.build_done()
    r = factory.send_back(env.plan, "ship", "make the ship slower\nand add a test")
    assert r["did"] == "rework" and env.node()["card"] == r["card"]
    assert "The owner sent this back" in env.created[-1]["input"] and "make the ship slower" in env.created[-1]["input"]
    assert any(e.get("action") == "changes" for e in journal.read_entries(env.plan, kinds=["owner.action"]))


def test_dispatch_baseline_is_structured():
    b = dispatch._baseline("x\n- Test command: `npm test`. Baseline at hand-off: exit 0; ℹ tests 18 / ℹ pass 18 / ℹ fail 0\n")
    assert b == {"exit": 0, "passed": 18, "failed": 0, "summary": "ℹ tests 18 / ℹ pass 18 / ℹ fail 0"}


# ------------------------------------------------------------ autoretry --
def grep_checks(*letters):
    """One check per letter: it passes once the owned file contains that letter."""
    return [f"run: grep -q {x} src/ship.py" for x in letters]


def test_red_checks_rework_the_builder_without_a_review(env):
    env.write_plan(accept="run: echo boom >&2; exit 3")
    env.build_done()
    r = factory.tick(env.plan)
    assert did(r) == ["verified", "rework"] and r["actions"][1]["reason_by"] == "checks" and r["actions"][1]["round"] == 2
    assert not env.reviews()                                             # no reviewer call
    brief = env.created[-1]["input"]
    assert "The checks failed (round 2)" in brief and "FAILED: run: echo boom >&2; exit 3 (exit 3)" in brief and "boom" in brief
    a = env.created[-1]["args"]
    assert a[a.index("--idempotency-key") + 1] == f"plangraph:{env.plan}:ship:build:2"
    assert env.node()["card"] == r["actions"][1]["card"] and env.node()["pipeline"]["stage"] == "rework"
    ev = [e for e in journal.read_entries(env.plan, kinds=["factory.rework"])]
    assert len(ev) == 1 and ev[0]["reason_by"] == "checks" and ev[0]["round"] == 2 and ev[0]["old_card"] == "t_build1"
    assert did(factory.tick(env.plan)) == []                             # builder is working: idempotent


def test_auto_retries_stop_after_the_retry_cap(env):
    env.write_plan(accept=grep_checks("A", "B", "C", "D"))               # a different set fails each round
    for text, rnd in (("", 2), ("A", 3), ("AB", 4)):
        env.built(text, card="t_build1" if rnd == 2 else None)
        r = factory.tick(env.plan)
        assert did(r) == (["verified", "rework"]) and r["actions"][1]["round"] == rnd, r
    env.built("ABC")
    r = factory.tick(env.plan)                                           # 3 automatic tries are used up
    assert did(r) == ["verified", "stopped"] and "after 3 automatic tries" in r["actions"][1]["reasons"][0]
    assert len(env.builds()) == 3 and not env.reviews()
    assert env.node()["pipeline"]["stage"] == "stopped" and did(factory.tick(env.plan)) == []
    ks = [c["args"][c["args"].index("--idempotency-key") + 1] for c in env.builds()]
    assert ks == [f"plangraph:{env.plan}:ship:build:{i}" for i in (2, 3, 4)]   # unique per round


def test_retries_frontmatter_sets_the_cap(env):
    env.write_plan(accept=grep_checks("A", "B"), meta="retries: 1\n")
    env.built("")
    assert did(factory.tick(env.plan)) == ["verified", "rework"]
    env.built("A")
    assert did(factory.tick(env.plan)) == ["verified", "stopped"]


def test_same_failure_twice_asks_the_reviewer_to_diagnose(env):
    env.write_plan(accept="run: echo first-failure; exit 3")
    env.build_done()
    assert did(factory.tick(env.plan)) == ["verified", "rework"]
    env.built("X = 3\n")
    r = factory.tick(env.plan)
    assert did(r) == ["verified", "diagnose requested"] and len(env.reviews()) == 1 and len(env.builds()) == 1
    brief = env.reviews()[0]["input"]
    assert "## Diagnose request" in brief and brief.count("FAILED: run: echo first-failure; exit 3") == 2
    assert "Attempt before it" in brief and "not a quality review" in brief
    assert env.node()["pipeline"]["stage"] == "reviewing"
    assert did(factory.tick(env.plan)) == []                             # waiting on the diagnosis, no more retries
    # the diagnosis comes back: its fixes go to a builder although the checks are still red
    env.reviewer_says("VERDICT: changes\n- exit code | `bash -c 'exit 3'` | exit 3\n1. src/ship.py: make it exit 0 (proves it: run: true)")
    r = factory.tick(env.plan)
    assert did(r)[-1] == "rework" and r["actions"][-1]["reason_by"] == "reviewer" and len(env.builds()) == 2
    assert "1. src/ship.py: make it exit 0" in env.created[-1]["input"]


def test_tamper_still_stops(env):
    env.write_plan(accept="run: exit 3")
    (env.repo / "tests").mkdir()
    (env.repo / "tests" / "test_ship.py").write_text("def test_a():\n    assert True\n")
    git(env.repo, "add", "-A")
    git(env.repo, "commit", "-qm", "tests")
    env.build_done()
    (env.repo / "tests" / "test_ship.py").write_text("def test_a():\n    pass\n")   # an existing test was edited
    r = factory.tick(env.plan)
    assert did(r) == ["verified", "stopped"] and not env.builds() and not env.reviews()
    v = journal.read_entries(env.plan, kinds=["verify.result"])[-1]
    assert v["tamper"] is True
    assert env.node()["pipeline"]["stage"] == "stopped"


# ------------------------------------------------------------------ lead --
FIXES = ("VERDICT: changes\n- speed | `pytest -q` | exit 1, 2 != 3\n"
         "1. src/ship.py: set X = 3 (proves it: run: grep -q 'X = 3' src/ship.py)\n"
         "2. src/ship.py: keep it one line (proves it: run: test $(wc -l < src/ship.py) -eq 1)\n")


def test_lead_sends_numbered_fixes_and_appends_add_checks(env):
    env.write_plan()
    env.build_done()
    factory.tick(env.plan)
    env.reviewer_says(FIXES + "ADD-CHECK: run: grep -q 'X = 3' src/ship.py\nADD-CHECK: screen: no overlap\n")
    r = factory.tick(env.plan)
    assert did(r)[-2:] == ["checks added", "rework"] and r["actions"][-1]["reason_by"] == "reviewer"
    brief = env.created[-1]["input"]
    assert "1. src/ship.py: set X = 3 (proves it: run: grep -q 'X = 3' src/ship.py)" in brief and "2. src/ship.py: keep it one line" in brief
    assert "speed | `pytest" not in brief                                  # the fix list, not the evidence lines
    assert "grep -q 'X = 3' src/ship.py" in brief.split("## Done when")[1].split("## Owns")[0]   # the new check is in the brief's Done when
    n = next(x for x in service.view(env.plan, overlays=False)["nodes"] if x["id"] == "ship")
    assert n["accept"] == ["run: true", "run: grep -q 'X = 3' src/ship.py", "screen: no overlap"]
    assert journal.read_entries(env.plan, kinds=["factory.checks_added"])[0]["checks"] == n["accept"][1:]
    assert any(e.get("fixes") for e in journal.read_entries(env.plan, kinds=["factory.rework"]))
    # a repeated ADD-CHECK is not added twice
    env.cards[env.node()["card"]]["status"] = "done"
    factory.tick(env.plan)
    assert env.node()["accept"].count("run: grep -q 'X = 3' src/ship.py") == 1


def test_lead_without_numbered_fixes_sends_plain_lines(env):
    env.write_plan()
    env.build_done()
    factory.tick(env.plan)
    env.reviewer_says("VERDICT: changes\n- ship speed is wrong | `pytest` | exit 1\nplease make it slower")
    r = factory.tick(env.plan)
    assert did(r)[-1] == "rework" and "please make it slower" in env.created[-1]["input"]


def test_two_lead_rounds_then_stop_with_the_reviewers_summary(env):
    env.write_plan()
    env.build_done()
    factory.tick(env.plan)
    for rnd in (2, 3):
        env.reviewer_says(FIXES)
        r = factory.tick(env.plan)
        assert r["actions"][-1]["did"] == "rework" and r["actions"][-1]["round"] == rnd
        env.built(f"X = {rnd}\n")
        assert did(factory.tick(env.plan)) == ["verified", "review requested"]
    env.reviewer_says(FIXES.replace("set X = 3", "really set X = 3"))     # third `changes` verdict: out of lead rounds
    r = factory.tick(env.plan)
    dec = next(a for a in r["actions"] if a["did"] == "decided")
    assert dec["tier"] == "T3" and "rework" not in did(r) and len(env.builds()) == 2
    p = env.node()["pipeline"]
    assert p["stage"] == "stopped" and "really set X = 3" in " ".join(p["reasons"]) and "2 allowed" in " ".join(p["reasons"])


def test_builder_retries_do_not_count_as_lead_rounds(env):
    env.write_plan(accept=grep_checks("A", "B"), meta="lead_rounds: 1\n")
    env.built("")
    assert did(factory.tick(env.plan)) == ["verified", "rework"]           # an automatic check rework
    env.built("A")
    assert did(factory.tick(env.plan)) == ["verified", "rework"]
    env.built("AB")
    assert did(factory.tick(env.plan)) == ["verified", "review requested"]
    env.reviewer_says(FIXES)
    assert did(factory.tick(env.plan))[-1] == "rework"                     # the lead still has its one round


def test_owner_send_back_note_reaches_the_next_review(env):
    env.write_plan(autonomy="auto")
    env.build_done()
    factory.tick(env.plan)
    env.reviewer_says(APPROVE.replace("approve", "block"))                  # stopped: the owner steps in
    factory.tick(env.plan)
    sb = factory.send_back(env.plan, "ship", "make the ship blue\nand keep the tests")
    assert sb["did"] == "lead asked"
    env.reviewer_says("VERDICT: changes\nPROBLEM: the ship is not blue.\n1. src/ship.py: make it blue (proves it: run: true)")
    rw = [a for a in factory.tick(env.plan)["actions"] if a["did"] == "rework"][0]
    env.cards[rw["card"]]["status"] = "done"
    r = factory.tick(env.plan)
    assert did(r) == ["verified", "review requested"]
    body = env.reviews()[-1]["input"]
    assert "owner sent it back" in body and "make the ship blue" in body and "keep the tests" in body
    assert "1. src/ship.py" not in body or "(the lead asked)" in body


# ------------------------------------------------------------- notecheck --
def lead_cards(env):
    return [c for c in env.created if c["args"][3].startswith("Review:")]


def key_of(c):
    return c["args"][c["args"].index("--idempotency-key") + 1]


def send_back_after_build(env, note="the ship does not turn", **plan_kw):
    env.write_plan(**plan_kw)
    env.build_done()
    factory.tick(env.plan)
    env.reviewer_says(APPROVE.replace("approve", "block"))
    factory.tick(env.plan)
    return factory.send_back(env.plan, "ship", note)


def test_send_back_asks_a_lead_not_a_builder(env):
    sb = send_back_after_build(env, "restart doesn't work\nafter a game over")
    assert sb["did"] == "lead asked" and sb["ok"] and not env.builds()[1:]      # only the first build exists
    c = lead_cards(env)[-1]
    brief = c["input"]
    assert "restart doesn't work\nafter a game over" in brief and "run: true" in brief          # note verbatim + accept lines
    assert "PROBLEM:" in brief and "ADD-CHECK: run:" in brief and "VERDICT: changes" in brief
    assert "--parent" not in c["args"] and "--assignee" in c["args"] and c["args"][c["args"].index("--assignee") + 1] == "reviewer"
    ev = [e for e in journal.read_entries(env.plan, kinds=["card.dispatched"]) if e.get("from_owner")]
    assert len(ev) == 1 and ev[0]["role"] == "review" and ev[0]["card"] == sb["card"]
    assert env.node()["pipeline"]["stage"] == "reviewing"
    assert did(factory.tick(env.plan)) == []                                         # lead still working


def test_lead_answer_adds_checks_then_sends_fixes_to_a_builder(env):
    send_back_after_build(env, "the ship does not turn")
    env.reviewer_says("VERDICT: changes\nPROBLEM: Pressing left does nothing.\n"
                      "ADD-CHECK: run: grep -q 'X = 3' src/ship.py\n"
                      "1. src/ship.py: set X = 3 (proves it: run: grep -q 'X = 3' src/ship.py)\n")
    r = factory.tick(env.plan)
    assert did(r)[-3:] == ["lead read", "checks added", "rework"] and r["actions"][-1]["reason_by"] == "owner"
    brief = env.created[-1]["input"]
    assert "Pressing left does nothing." in brief and "1. src/ship.py: set X = 3" in brief
    assert "grep -q 'X = 3' src/ship.py" in brief.split("## Done when")[1].split("## Owns")[0]
    assert env.node()["accept"][-1] == "run: grep -q 'X = 3' src/ship.py"
    rw = journal.read_entries(env.plan, kinds=["factory.rework"])[-1]
    assert rw["owner_note"] == "the ship does not turn" and rw["lead_restated"] == "Pressing left does nothing."
    assert rw["reason_by"] == "owner" and rw["lead_card"]
    assert did(factory.tick(env.plan)) == []                                         # idempotent
    # the task may not go to the owner until the added check passes: the build leaves X = 1
    env.built("X = 1\n")
    r = factory.tick(env.plan)
    assert did(r)[0] == "verified" and r["actions"][0]["ok"] is False and "review requested" not in did(r)
    assert did(r)[-1] == "rework"


def test_lead_without_add_checks_still_sends_the_fixes(env):
    send_back_after_build(env)
    env.reviewer_says("VERDICT: changes\nPROBLEM: it does not turn.\n1. src/ship.py: add turning (proves it: run: true)\n")
    r = factory.tick(env.plan)
    assert did(r)[-2:] == ["lead read", "rework"] and "checks added" not in did(r)
    assert "1. src/ship.py: add turning" in env.created[-1]["input"]
    assert env.node()["accept"] == ["run: true"]


def test_unreadable_lead_answer_falls_back_to_the_owners_note(env):
    send_back_after_build(env, "make it blue")
    env.reviewer_says("I could not tell.")
    r = factory.tick(env.plan)
    assert did(r)[-1] == "rework" and "make it blue" in env.created[-1]["input"]


def test_owner_lead_is_not_a_lead_round_and_has_a_unique_key(env):
    env.write_plan(meta="lead_rounds: 1\n")
    env.build_done()
    factory.tick(env.plan)
    keys = []
    for note in ("first note", "second note"):
        factory.send_back(env.plan, "ship", note)
        keys.append(key_of(lead_cards(env)[-1]))
        env.reviewer_says("VERDICT: changes\nPROBLEM: p.\n1. src/ship.py: fix it (proves it: run: true)")
        rw = [a for a in factory.tick(env.plan)["actions"] if a["did"] == "rework"][0]
        env.built(f"X = {len(keys) + 5}\n", card=rw["card"])
        factory.tick(env.plan)                                                          # verified, review requested
        if len(keys) == 1:
            env.reviewer_says(APPROVE.replace("approve", "block"))                      # stopped, owner steps in again
            factory.tick(env.plan)
    assert len(set(keys)) == 2 and all(":owner:" in k for k in keys)
    from plangraph import policy
    assert policy.prior_changes(env.plan, "ship") == 0                                  # owner leads are no lead rounds
    env.reviewer_says(FIXES)                                                            # the normal review keeps its round
    assert did(factory.tick(env.plan))[-1] == "rework"


def test_send_back_with_autonomy_off_goes_straight_to_a_builder(env):
    env.write_plan(autonomy="off")
    env.build_done()
    r = factory.send_back(env.plan, "ship", "slower")
    assert r["did"] == "rework" and not lead_cards(env)


def test_parse_verdict_reads_the_problem_line():
    from plangraph import policy
    r = policy.parse_verdict("VERDICT: changes\nPROBLEM: Restart does nothing.\nADD-CHECK: run: true\n1. a.py: b (proves it: c)")
    assert r["problem"] == "Restart does nothing." and r["add_checks"] == ["run: true"] and r["fixes"] == ["1. a.py: b (proves it: c)"]
    assert "PROBLEM" not in " ".join(r["lines"])


def test_baseline_keys_skip_stderr_log_lines_and_ansi():
    from plangraph import dispatch
    out = ("\x1b[2m Test Files \x1b[22m \x1b[1m\x1b[32m85 passed\x1b[39m (85)\n"
           "\x1b[2m      Tests \x1b[22m \x1b[1m\x1b[32m799 passed\x1b[39m (799)\n")
    err = ("[floor-session] sign-in failed secret db detail\n"
           "stderr | src/features/bag-drops/floor-session-routes.test.ts > floor sign-out route\n")
    keys = dispatch._summary_keys(out, err)
    assert all("\x1b" not in k for k in keys)
    b = dispatch._baseline("- Test command: `x`. Baseline at hand-off: exit 0; " + " / ".join(keys) + "\n")
    assert b["passed"] == 799 and b["failed"] == 0


# ---------------------------------------------------------------- idle says why --
def _one_node_plan(env, node_fields):
    """A one-node plan whose single wave-1 node carries `node_fields` (owner::, missing accept::, ...)."""
    (env.vault / env.plan).write_text(
        f"---\ntype: plan\nrepo: {env.repo}\nworkspace: dir:{env.repo}\nboard: game\nassignee: builder\n"
        f"commit_on_accept: true\nautonomy: auto\n---\n# Game\n\n"
        f"## Ship\nid:: ship\ncode:: src/ship.py\n{node_fields}")


def test_idle_journals_why_nothing_is_sent(env):
    _one_node_plan(env, "accept:: run: true\nowner:: you\n")
    assert did(factory.tick(env.plan)) == []
    entries = journal.read_entries(env.plan, ["factory.idle"])
    assert len(entries) == 1
    e = entries[0]
    assert e["count"] == 1 and "last_ts" not in e
    assert len(e["reasons"]) == 1 and e["reasons"][0]["node"] == "ship"
    assert "owner:: you" in e["reasons"][0]["why"] and e["reasons"][0]["blocked_by"] == []
    assert e["reason"] == "ship: is owner:: you: the owner does this one, not a worker"


def test_identical_idle_repeats_collapse_into_one_entry(env):
    _one_node_plan(env, "accept:: run: true\nowner:: you\n")
    for _ in range(3):
        assert did(factory.tick(env.plan)) == []
    entries = journal.read_entries(env.plan, ["factory.idle"])
    assert len(entries) == 1                                    # three idles, one entry: the repeats collapsed
    assert entries[0]["count"] == 1                             # append-only: the entry itself is never rewritten
    assert entries[0]["reason"] == "ship: is owner:: you: the owner does this one, not a worker"
    idle = factory.autopilot(env.plan)["idle"]
    assert idle["count"] == 3 and "owner:: you" in idle["why"]  # the count lives in the factory's idle state
    st = factory._read_state()[env.plan]["idle"]
    assert st["count"] == 3 and st["last_ts"] >= st["ts"]       # ts stays the first occurrence, last_ts the newest


def test_changed_idle_reasons_append_a_new_entry(env):
    _one_node_plan(env, "accept:: run: true\nowner:: you\n")
    factory.tick(env.plan)
    factory.tick(env.plan)                                      # the repeat collapses (count in the factory state)
    assert factory._read_state()[env.plan]["idle"]["count"] == 2
    _one_node_plan(env, "code:: src/ship.py\n")                 # no accept:: any more: a different reason
    factory.tick(env.plan)
    entries = journal.read_entries(env.plan, ["factory.idle"])
    assert len(entries) == 2                                    # three idles, two distinct reasons: two entries
    assert "no accept" in entries[1]["reasons"][0]["why"]
    assert factory.autopilot(env.plan)["idle"]["count"] == 1    # the new reason starts at 1


def test_status_line_shows_the_first_idle_reason(env):
    _one_node_plan(env, "accept:: run: true\nowner:: you\n")
    assert "idle" not in factory.autopilot(env.plan)            # not idle yet: no key
    factory.tick(env.plan)
    idle = factory.autopilot(env.plan)["idle"]
    assert idle["node"] == "ship" and "owner:: you" in idle["why"]


def test_idle_reasons_carry_what_a_node_waits_on(env):
    (env.vault / env.plan).write_text(
        f"---\ntype: plan\nrepo: {env.repo}\nworkspace: dir:{env.repo}\nboard: game\nassignee: builder\n"
        f"commit_on_accept: true\nautonomy: auto\n---\n# Game\n\n"
        f"## One\nid:: one\ncode:: src/ship.py\naccept:: run: true\n\n"
        f"## Two\nid:: two\nneeds:: one\ncode:: src/ship.py\naccept:: run: true\n")
    prev = {"cards": [{"node": "two", "skip": "is in review: the reviewer holds it"}]}
    assert factory._idle_reasons(env.plan, prev, set(), set()) == [
        {"node": "two", "why": "is in review: the reviewer holds it", "blocked_by": ["one"]}]


def test_idle_collects_the_reason_a_rejected_leaf_gives(env):
    _one_node_plan(env, "code:: src/ship.py\n")                    # no accept::: the ready leaf is rejected
    why: list[dict] = []
    assert factory._first_ready_builder_leaf(env.plan, "game", "builder", set(), why) == []
    assert why == [{"node": "ship",
                    "why": "has no accept:: lines; a worker couldn't know when it's done",
                    "blocked_by": []}]


def test_idle_merges_the_leaf_view_and_resolves_what_they_wait_on(env):
    (env.vault / env.plan).write_text(
        f"---\ntype: plan\nrepo: {env.repo}\nworkspace: dir:{env.repo}\nboard: game\nassignee: builder\n"
        f"commit_on_accept: true\nautonomy: auto\n---\n# Game\n\n"
        f"## A\nid:: a\ncode:: src/ship.py\naccept:: run: true\nowner:: you\n\n"
        f"## B\nid:: b\nneeds:: a\ncode:: src/ship.py\n")
    prev = {"cards": [{"node": "a", "skip": "is owner:: you: the owner does this one, not a worker"}]}
    leaf_why = [{"node": "b", "why": "has no accept:: lines; a worker couldn't know when it's done",
                 "blocked_by": []}]
    factory._emit_idle(env.plan, prev, {"a"}, set(), leaf_why)
    e = journal.read_entries(env.plan, ["factory.idle"])[0]
    assert e["reasons"] == [
        {"node": "a", "why": "is owner:: you: the owner does this one, not a worker", "blocked_by": []},
        {"node": "b", "why": "has no accept:: lines; a worker couldn't know when it's done",
         "blocked_by": ["a"]}]
    assert e["reason"] == "a: is owner:: you: the owner does this one, not a worker"


def test_idle_with_nothing_to_say_keeps_the_old_sentence(env):
    _one_node_plan(env, "accept:: run: true\nowner:: you\n")
    factory._emit_idle(env.plan, {"cards": []}, set(), set())
    e = journal.read_entries(env.plan, ["factory.idle"])[0]
    assert e["reasons"] == []
    assert e["reason"] == "nothing a builder can take: wave 1 is owner, decision or review work"


def test_idle_reasons_reach_past_wave_one(env):
    """Two ready leaves clash on the same file, so the second is deferred to a later wave and the
    wave-1 preview never lists it; the ready-leaf search examines it, and its skip reason must
    reach the idle entry too, with `reason` for the status line."""
    (env.vault / env.plan).write_text(
        f"---\ntype: plan\nrepo: {env.repo}\nworkspace: dir:{env.repo}\nboard: game\nassignee: builder\n"
        f"commit_on_accept: true\nautonomy: auto\n---\n# Game\n\n"
        f"## X\nid:: x\ncode:: src/ship.py\n\n"
        f"## Y\nid:: y\ncode:: src/ship.py\n")
    assert did(factory.tick(env.plan)) == []
    entries = journal.read_entries(env.plan, ["factory.idle"])
    assert len(entries) == 1
    e = entries[0]
    assert {r["node"] for r in e["reasons"]} == {"x", "y"}
    y = [r for r in e["reasons"] if r["node"] == "y"][0]
    assert "no accept" in y["why"] and y["blocked_by"] == []
    assert e["reason"] == "x: has no accept:: lines; a worker couldn't know when it's done"


def test_a_node_examined_by_both_views_is_journed_once(env):
    """One node with no accept:: is skipped by the wave-1 preview and re-examined by the ready-leaf
    search; the two identical reasons collapse into one, and the entry carries `reason`."""
    _one_node_plan(env, "code:: src/ship.py\n")
    assert did(factory.tick(env.plan)) == []
    entries = journal.read_entries(env.plan, ["factory.idle"])
    assert len(entries) == 1
    e = entries[0]
    assert e["reasons"] == [{"node": "ship",
                             "why": "has no accept:: lines; a worker couldn't know when it's done",
                             "blocked_by": []}]
    assert e["reason"] == "ship: has no accept:: lines; a worker couldn't know when it's done"


def test_collapsing_gives_an_older_entry_the_reason_it_lacked(env):
    """Entries journaled before `reason` existed keep working: with no factory state the collapse seeds
    from the journal entry, the repeat count keeps going up in state, and the status line reports the
    first reason -- the journal entry itself is never rewritten."""
    _one_node_plan(env, "accept:: run: true\nowner:: you\n")
    jf = journal.plan_file(env.plan)
    jf.parent.mkdir(parents=True, exist_ok=True)
    jf.write_text(json.dumps({"kind": "factory.idle", "plan": env.plan, "actor": "factory", "ts": 1000.0,
                              "count": 1,
                              "reasons": [{"node": "ship",
                                           "why": "is owner:: you: the owner does this one, not a worker",
                                           "blocked_by": []}]}) + "\n", encoding="utf-8")
    factory._emit_idle(env.plan, {"cards": [{"node": "ship",
                                             "skip": "is owner:: you: the owner does this one, not a worker"}]},
                       {"ship"}, set())
    e = journal.read_entries(env.plan, ["factory.idle"])[0]
    assert e["count"] == 1 and "reason" not in e and "last_ts" not in e  # the old entry stands as written
    st = factory._read_state()[env.plan]["idle"]
    assert st["count"] == 2 and st["ts"] == 1000.0 and st["last_ts"] >= 1000.0
    idle = factory.autopilot(env.plan)["idle"]
    assert idle["count"] == 2 and idle["node"] == "ship" and "owner:: you" in idle["why"]


def test_an_idle_collapse_never_loses_a_concurrent_journal_append(env):
    """The collapse must not rewrite the journal: while another thread appends entries, identical idle
    emissions fold their count into the factory's state and leave the journal to append alone, so an
    entry appended between (or during) two identical idles survives and the count still goes up. On a
    read-modify-write collapse, the appends landing inside the rewrite are deleted."""
    _one_node_plan(env, "accept:: run: true\nowner:: you\n")
    assert did(factory.tick(env.plan)) == []                    # the first idle: one entry, count 1
    assert len(journal.read_entries(env.plan, ["factory.idle"])) == 1
    # a fat journal: a read-modify-write rewrite's window grows with the file, so the race is not a maybe
    jf = journal.plan_file(env.plan)
    with jf.open("a", encoding="utf-8") as fh:
        for _ in range(800):
            fh.write(json.dumps({"v": 2, "kind": "plan.apply", "plan": env.plan, "actor": "web",
                                 "ts": 900.0, "pad": "x" * 200}) + "\n")
    stop = threading.Event()
    markers: list[int] = []
    lock = threading.Lock()

    def appender():
        i = 0
        while not stop.is_set():
            journal.emit("plan.apply", env.plan, "web", marker=i)
            with lock:
                markers.append(i)
            i += 1

    t = threading.Thread(target=appender, daemon=True)
    t.start()
    try:
        for _ in range(10):
            factory._emit_idle(env.plan, {"cards": [{"node": "ship",
                                                     "skip": "is owner:: you: the owner does this one, not a worker"}]},
                               {"ship"}, set())                  # identical reasons: collapse, no rewrite
            time.sleep(0.002)
    finally:
        stop.set()
        t.join(timeout=10)
    assert markers
    seen = {e["marker"] for e in journal.read_entries(env.plan)
            if e.get("kind") == "plan.apply" and "marker" in e}
    assert seen == set(markers)                                  # every concurrent append survived
    assert factory.autopilot(env.plan)["idle"]["count"] == 11    # 1 tick + 10 collapses


def test_idle_clears_when_work_goes_out(env):
    """The reviewer's repro: an idle reason must not outlive the send that follows it. Once the factory
    sends, `autopilot()` has no idle key -- the old reason no longer describes the plan."""
    _one_node_plan(env, "accept:: run: true\nowner:: you\n")
    factory.tick(env.plan)
    assert "idle" in factory.autopilot(env.plan)              # idling: the status line shows why
    _one_node_plan(env, "accept:: run: true\n")               # owner hold removed: sendable
    assert "sent" in did(factory.tick(env.plan))
    assert "idle" not in factory.autopilot(env.plan)          # cleared: work went out


def test_idle_after_a_send_is_a_fresh_period(env):
    """Idle, send, then idle again for the same reason: two journal entries, the repeat count back to 1.
    The two idle periods do not merge -- the cleared marker stops the journal fallback reviving the old
    entry, so the second idle is a fresh emission."""
    _one_node_plan(env, "accept:: run: true\nowner:: you\n")
    factory.tick(env.plan)                                    # idle period 1
    assert factory.autopilot(env.plan)["idle"]["count"] == 1
    _one_node_plan(env, "accept:: run: true\n")               # send
    assert "sent" in did(factory.tick(env.plan))
    assert "idle" not in factory.autopilot(env.plan)
    _one_node_plan(env, "accept:: run: true\nowner:: you\n")  # idle period 2, same reason
    factory.tick(env.plan)
    entries = journal.read_entries(env.plan, ["factory.idle"])
    assert len(entries) == 2                                  # two idle periods, two entries
    assert entries[0]["reasons"] == entries[1]["reasons"]     # the same reason both times
    assert factory._read_state()[env.plan]["idle"]["count"] == 1   # a fresh count, not merged


def test_idle_clears_while_work_is_in_flight(env):
    """Requirement 1 also covers work in flight: a node carrying a card (the open_nodes / _send_beside
    branch) must clear the idle state exactly like a fresh send does -- work is running, so the old reason
    no longer describes the plan. The in-flight tick records no new idle of its own."""
    _one_node_plan(env, "accept:: run: true\nowner:: you\n")
    factory.tick(env.plan)                                    # idle: nothing a builder can take
    assert "idle" in factory.autopilot(env.plan)
    env.cards["t_inflight"] = {"status": "running"}           # a card is now in flight on the node
    _one_node_plan(env, "accept:: run: true\nstatus:: active\ncard:: t_inflight\n")
    factory.tick(env.plan)                                    # open_nodes branch: work in flight
    assert "idle" not in factory.autopilot(env.plan)          # cleared: work is in flight
    entries = journal.read_entries(env.plan, ["factory.idle"])
    assert len(entries) == 1                                  # the in-flight tick journalled no new idle


# ------------------------------------- landing over the runner's own dirty generated output --
# A landing merges into the checkout that has the base branch out. The runner rebuilds `generated:` output
# before a landing check, so that output is often dirty there and git refuses the merge. It is the runner's
# own rebuilt output: commit it where it sits and land once more. Any other dirty file is someone's work.

DIRT_PLAN = """---
type: plan
repo: {repo}
workspace: worktrees:{base}
board: game
assignee: builder
commit_on_accept: true
autonomy: auto
generated: dist
---
# Game

## Ship
id:: ship
code:: src/ship.py
accept:: run: true
worktree:: {wt}
"""


class DirtEnv:
    """A repo with a tracked generated path (`dist/`), a base branch and a card worktree holding the builder's
    uncommitted work -- the shape a landing runs against. `base_in_worktree` puts the base branch in a linked
    worktree (the plan's own integration branch) instead of the repo's own checkout."""

    def __init__(self, tmp_path, monkeypatch, base_in_worktree=False):
        for k in ("GIT_AUTHOR_NAME", "GIT_COMMITTER_NAME"):
            monkeypatch.setenv(k, "t")
        for k in ("GIT_AUTHOR_EMAIL", "GIT_COMMITTER_EMAIL"):
            monkeypatch.setenv(k, "t@t")
        self.repo = tmp_path / "game"
        (self.repo / "src").mkdir(parents=True)
        (self.repo / "src" / "ship.py").write_text("X = 1\n")
        (self.repo / "dist").mkdir()
        (self.repo / "dist" / "bundle.js").write_text("built 1\n")
        git(self.repo, "init", "-q", "-b", "main")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-qm", "init")
        self.base = "main"
        self.base_wt = self.repo          # the base branch is out in the repo itself: the merge lands there
        if base_in_worktree:              # ...or in a linked worktree, as a plan with its own integration branch
            self.base = "integration"
            self.base_wt = tmp_path / "base"
            git(self.repo, "branch", "integration", "main")
            git(self.repo, "worktree", "add", "-q", self.base_wt, "integration")
        self.wt = tmp_path / "wt-ship"
        git(self.repo, "worktree", "add", "-q", "-b", "plangraph/t1/ship", self.wt, self.base)
        self.vault = tmp_path / "vault"
        (self.vault / "P").mkdir(parents=True)
        self.plan = "P/Plan.md"
        monkeypatch.setattr(service, "VAULT", self.vault)
        monkeypatch.setenv("PLANGRAPH_JOURNAL_DIR", str(tmp_path / "journal"))
        (self.vault / self.plan).write_text(DIRT_PLAN.format(repo=self.repo, base=self.base, wt=self.wt))

    def build(self):
        """The builder's uncommitted work: the owned file, plus the generated output it rebuilt."""
        (self.wt / "src" / "ship.py").write_text("X = 2\n")
        (self.wt / "dist" / "bundle.js").write_text("built 2\n")

    def dirty_generated(self, text="built 2\n"):
        """The runner's own rebuilt output, left dirty in the checkout the landing merges into."""
        (self.base_wt / "dist" / "bundle.js").write_text(text)

    def land(self):
        return factory._land(self.plan, "ship", "t_1", {"tier": "T0", "action": "land", "reasons": []},
                             {"summary": "s"}, {"verdict": "approve"})

    def status(self):
        return service.load_plan(self.vault, self.plan).nodes["ship"].status


def _recording_attempts(monkeypatch):
    """Every `service.commit_owned` result the landing makes, in order: one entry per landing attempt."""
    attempts = []
    real = service.commit_owned

    def recording(*a, **k):
        r = real(*a, **k)
        attempts.append(r)
        return r

    monkeypatch.setattr(service, "commit_owned", recording)
    return attempts


def test_landing_commits_dirty_generated_output_in_the_repo_and_lands(tmp_path, monkeypatch):
    """The base branch is out in the repo: git refuses the merge over the runner's own rebuilt output
    ("would be overwritten by merge"), the factory commits it there and the retry lands the card."""
    e = DirtEnv(tmp_path, monkeypatch)
    e.build()
    e.dirty_generated()
    attempts = _recording_attempts(monkeypatch)
    r = e.land()
    assert r["did"] == "landed" and e.status() == "done"
    assert len(attempts) == 2                                              # the refusal, then one retry
    assert "would be overwritten by merge" in attempts[0]["error"]         # git refused over the runner's output
    assert (e.repo / "src" / "ship.py").read_text() == "X = 2\n"           # the card's work is on the base branch
    assert (e.repo / "dist" / "bundle.js").read_text() == "built 2\n"
    assert "Rebuilt generated files before landing" in git(e.repo, "log", "--format=%s")
    assert not e.wt.exists()                                               # landed: the worktree is cleaned up
    entries = journal.read_entries(e.plan, ["factory.dirt_committed"])
    assert len(entries) == 1 and entries[0]["files"] == ["dist/bundle.js"]
    assert journal.read_entries(e.plan, ["factory.landed"])


def test_landing_commits_dirty_generated_output_in_the_base_worktree_and_lands(tmp_path, monkeypatch):
    """The base branch is out in its own worktree with the runner's rebuilt output dirty: the landing refuses
    before merging anything, the factory commits that output in the worktree and the retry lands."""
    e = DirtEnv(tmp_path, monkeypatch, base_in_worktree=True)
    e.build()
    e.dirty_generated()
    attempts = _recording_attempts(monkeypatch)
    r = e.land()
    assert r["did"] == "landed" and e.status() == "done"
    assert len(attempts) == 2 and "uncommitted changes" in attempts[0]["error"]
    assert (e.base_wt / "src" / "ship.py").read_text() == "X = 2\n"
    assert (e.base_wt / "dist" / "bundle.js").read_text() == "built 2\n"
    assert git(e.base_wt, "status", "--porcelain", "--untracked-files=no") == ""   # clean: the merge went through
    assert len(journal.read_entries(e.plan, ["factory.dirt_committed"])) == 1
    assert journal.read_entries(e.plan, ["factory.landed"])


def test_a_dirty_file_that_is_not_generated_is_never_committed(tmp_path, monkeypatch):
    """A dirty file that is not a `generated:` path is somebody's work: the landing fails as it did before,
    nothing is committed, and the file is left dirty for whoever made it."""
    e = DirtEnv(tmp_path, monkeypatch, base_in_worktree=True)
    e.build()
    (e.base_wt / "src" / "ship.py").write_text("X = 7\n")
    r = e.land()
    assert r["did"] == "land failed" and e.status() != "done"
    assert "uncommitted changes" in r["errors"][0] and "src/ship.py" in r["errors"][0]
    assert journal.read_entries(e.plan, ["factory.dirt_committed"]) == []
    assert (e.base_wt / "src" / "ship.py").read_text() == "X = 7\n"                # untouched, uncommitted
    assert git(e.base_wt, "diff", "--name-only", "--", "src/ship.py") == "src/ship.py"   # still uncommitted
    assert e.wt.exists()                                                           # the card's work is kept


def test_landing_retries_once_and_leaves_the_other_dirty_file_alone(tmp_path, monkeypatch):
    """Two dirty files in the base checkout, one generated and one not: the generated one is committed and the
    landing is retried exactly once; the real work is still dirty, so the retry fails and the node stays open."""
    e = DirtEnv(tmp_path, monkeypatch, base_in_worktree=True)
    e.build()
    e.dirty_generated()
    (e.base_wt / "src" / "ship.py").write_text("X = 7\n")
    attempts = _recording_attempts(monkeypatch)
    r = e.land()
    assert r["did"] == "land failed" and e.status() != "done"
    assert len(attempts) == 2                                                  # the landing, then one retry only
    assert "uncommitted changes" in attempts[1]["error"]                       # still the real work in the way
    assert len(journal.read_entries(e.plan, ["factory.dirt_committed"])) == 1
    assert (e.base_wt / "src" / "ship.py").read_text() == "X = 7\n"
    assert (e.base_wt / "dist" / "bundle.js").read_text() == "built 2\n"


def test_the_lane_landing_cleans_the_same_dirt(tmp_path, monkeypatch):
    """A lane-flow landing (`_lane_land`, the flow today's plans use) takes the same cleanup path."""
    e = DirtEnv(tmp_path, monkeypatch, base_in_worktree=True)
    e.build()
    e.dirty_generated()
    n = service.load_plan(e.vault, e.plan).nodes["ship"]
    r = factory._lane_land(e.plan, n, "t_1", {"tier": "T0", "action": "land", "reasons": []}, {"summary": "s"}, 1,
                           str(e.wt))
    assert r["did"] == "landed" and e.status() == "done"
    assert len(journal.read_entries(e.plan, ["factory.dirt_committed"])) == 1
    assert (e.base_wt / "src" / "ship.py").read_text() == "X = 2\n"
    assert (e.base_wt / "dist" / "bundle.js").read_text() == "built 2\n"
