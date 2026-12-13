"""Typed findings: what is wrong with a verify report, and who can clear it.

`of(report)` reads the facts a `verify.run` report carries and returns the OPEN problems as
`[{code, evidence, clearable_by}]`. Pure (no I/O), so verify, policy, replay and the factory read one answer
instead of each judging the same fields again (03-architecture P2: verify and policy disagreed about a declared
test edit).

    clearable_by   the cheapest step that can clear it: `recheck` (plain code reruns it, no model), `review`
                   (a reviewer can judge it), `owner` (a person must). Never a model name.

Tamper means ONLY an undeclared edit to an existing test (`tamper_undeclared_edit`), a deleted assertion or test
(`tamper_deleted_assertion`, `tamper_deleted_file`) or an added skip marker (`tamper_skip_marker`). A test edit the
plan declared (`changes_tests::`) is not tamper while the suite holds; when it does not hold the declaration lapses
(`declared_change_lapsed`), which a rerun can clear. A regression the verifier cleared as flaky
(`regression.flaky`) and a scope violation under a `generated:` glob are not findings at all.

`regression` is only a suite that really got worse. The plan's `test:` suite exiting 126/127 never ran a test (a card
worktree with no `.venv` is the everyday case): verify says so in the report and it is `suite_unstarted`, red but
never a regression. A card's own added lines that cite the plan are `plan_traces`: cleared by rewriting the comment
and rerunning the checks, so `recheck` like the other red-check findings, never the owner.

`restate(report, generated)` re-reads an OLD report under today's rules, so policy and replay
agree with what verify now writes.
"""
from __future__ import annotations

import fnmatch
import re

RECHECK, REVIEW, OWNER = "recheck", "review", "owner"
COUNT_DROPPED = "the passing count dropped"
_LAPSED = re.compile(r"^declared test change (\S+) lapsed: (.*)$")
_TEST_MSG = re.compile(r"^(deleted|modified) existing test file (\S+)(?: \((.*)\))?$")
_SKIP_MSG = re.compile(r"^added skip marker in (\S+)")
# lapse reasons a rerun can change; "no baseline" / "no green test run" cannot be fixed by running again
_LAPSE_RECHECKABLE = ("the test suite regressed", COUNT_DROPPED, "its own tests fail")

# The shell's "command not found" (127) and "found but not executable" (126) exits. verify marks a `run:` line and
# the plan's `test:` suite with these (`verify.COULD_NOT_START`): the command never ran, so the suite is red but no
# test got worse than the baseline. Kept here as a plain tuple so this module stays pure (verify imports it, not
# the other way round).
COULD_NOT_START = (126, 127)


# ------------------------------------------------------------- generated: globs --
def globs_of(*values) -> list[str]:
    """`generated:` values (comma and/or space separated strings, or lists of them) as a flat list of globs."""
    out: list[str] = []
    for v in values:
        for part in (v if isinstance(v, (list, tuple)) else [v]):
            for tok in str(part or "").replace(",", " ").split():
                tok = tok[2:] if tok.startswith("./") else tok
                if tok.rstrip("/") and tok not in out:
                    out.append(tok)
    return out


def match_generated(path: str, globs) -> bool:
    """True when `path` is generated: a listed path or folder (`plangraph/web_dist` covers what is under it) or an
    fnmatch glob (`src/*-types.ts`). A glob with no slash (`*.min.js`) also matches the file name anywhere."""
    p = path or ""
    p = p[2:] if p.startswith("./") else p
    for g in globs or ():
        g = str(g or "").strip()
        g = (g[2:] if g.startswith("./") else g).rstrip("/")
        if not g:
            continue
        if p == g or p.startswith(g + "/") or fnmatch.fnmatchcase(p, g):
            return True
        if "/" not in g and fnmatch.fnmatchcase(p.rsplit("/", 1)[-1], g):
            return True
    return False


# ------------------------------------------------------------------------ facts --
def green_unmeasured(regression: dict | None) -> bool:
    """The suite ran fully green but the baseline carries no counts (exit 127: the tool could not run on HEAD).
    No passing count can be compared, so 'the count dropped' is not evidence of anything."""
    rg = regression or {}
    now, base = rg.get("now") or {}, rg.get("baseline") or {}
    return (rg.get("ok") is True and now.get("exit") == 0 and not now.get("failed")
            and base.get("passed") is None and base.get("failed") is None)


def suite_unstarted(regression: dict | None) -> bool:
    """The plan's `test:` suite never ran (exit 126/127 - a card worktree with no `.venv` is the everyday case), so
    a red `regression` is not a regression: no test got worse than the baseline because no test ran. Read the facts
    verify writes (`regression.could_not_start`, the command's own first line, and `regression.now.exit`), never the
    summary's wording."""
    rg = regression or {}
    return bool(rg.get("could_not_start")) or (rg.get("now") or {}).get("exit") in COULD_NOT_START


def restate(report: dict | None, generated=()) -> dict | None:
    """The report under today's rules. Returns the same object when nothing changes."""
    if not isinstance(report, dict):
        return report
    gen = globs_of(list(generated or ()), report.get("generated") or [])
    sc, tp = report.get("scope") or {}, report.get("tamper") or {}
    changed: list[str] = []
    new_sc, new_tp = sc, tp
    if sc.get("ok") is False and gen and sc.get("outside"):
        keep = [p for p in sc["outside"] if not match_generated(p, gen)]
        if len(keep) != len(sc["outside"]):
            new_sc = {**sc, "outside": keep, "ok": not keep,
                      "generated": sorted(set(sc.get("generated") or []) | (set(sc["outside"]) - set(keep)))}
            changed.append("generated")
    if tp.get("ok") is False and green_unmeasured(report.get("regression")):
        lifted = [m.group(1) for w in tp.get("why") or [] if (m := _LAPSED.match(str(w))) and m.group(2) == COUNT_DROPPED]
        if lifted:
            files = [f for f in tp.get("files") or [] if f not in lifted]
            why = [w for w in tp.get("why") or [] if not ((m := _LAPSED.match(str(w))) and m.group(1) in lifted
                                                           and m.group(2) == COUNT_DROPPED)]
            new_tp = {**tp, "files": files, "why": why, "ok": not files,
                      "declared": sorted(set(tp.get("declared") or []) | set(lifted)),
                      "note": (str(tp.get("note")) + "; " if tp.get("note") else "")
                      + "declared test change (" + ", ".join(lifted) + "): suite green, baseline had no counts"}
            changed.append("declared")
    if not changed:
        return report
    out = {**report, "scope": new_sc, "tamper": new_tp, "restated": changed}
    crit_ok = all(c.get("ok") for c in report.get("criteria") or [] if isinstance(c, dict) and c.get("ok") is not None)
    out["ok"] = bool(crit_ok and new_sc.get("ok", True) is not False and new_tp.get("ok", True) is not False
                     and (report.get("confinement") or {}).get("ok", True) is not False
                     and (report.get("regression") or {}).get("ok") is not False
                     and (report.get("typecheck") or {}).get("ok", True) is not False)
    return out


def _f(code: str, evidence: dict, by: str) -> dict:
    return {"code": code, "evidence": evidence, "clearable_by": by}


def _tamper_findings(tp: dict) -> list[dict]:
    items = tp.get("items")
    if not isinstance(items, list):      # an older report: read the same facts back from the wording
        items = []
        for w in (str(x) for x in tp.get("why") or []):
            if m := _LAPSED.match(w):
                items.append({"file": m.group(1), "code": "declared_change_lapsed", "why": w, "reason": m.group(2)})
            elif m := _SKIP_MSG.match(w):
                items.append({"file": m.group(1), "code": "tamper_skip_marker", "why": w})
            elif m := _TEST_MSG.match(w):
                code = ("tamper_deleted_file" if m.group(1) == "deleted"
                        else "tamper_deleted_assertion" if "removed" in (m.group(3) or "") else "tamper_undeclared_edit")
                items.append({"file": m.group(2), "code": code, "why": w})
            else:
                items.append({"file": "", "code": "tamper_other", "why": w})
    if not items and tp.get("files"):
        items = [{"file": f, "code": "tamper_undeclared_edit", "why": ""} for f in tp["files"]]
    out: dict[str, dict] = {}
    for it in items:
        code = it.get("code") or "tamper_other"
        by = (RECHECK if it.get("reason") in _LAPSE_RECHECKABLE else OWNER) if code == "declared_change_lapsed" else OWNER
        b = out.setdefault(code, _f(code, {"files": [], "why": []}, by))
        if it.get("file") and it["file"] not in b["evidence"]["files"]:
            b["evidence"]["files"].append(it["file"])
        if it.get("why"):
            b["evidence"]["why"].append(it["why"])
        if by == OWNER:
            b["clearable_by"] = OWNER     # one person-only reason makes the whole finding the owner's
    if not out:
        out["tamper_other"] = _f("tamper_other", {"files": [], "why": []}, OWNER)
    return list(out.values())


def declared_of(*values) -> list[str]:
    """`changes_tests::` values (comma / semicolon separated strings or lists of them) as normalised anchors."""
    out: list[str] = []
    for v in values:
        for part in (v if isinstance(v, (list, tuple)) else [v]):
            for tok in re.split(r"[,;]+", str(part or "")):
                tok = re.split(r"::|#", tok.strip(), maxsplit=1)[0].strip()
                tok = (tok[2:] if tok.startswith("./") else tok).rstrip("/")
                if tok and tok not in out:
                    out.append(tok)
    return out


def of(report: dict | None, generated=(), declared=()) -> list[dict]:
    """Open findings of one verify report; `[]` when it is clean (or every problem was cleared, see the module
    doc). `generated`: `generated:` globs the report may predate. `declared`: the node's CURRENT `changes_tests`
    anchors - an undeclared edit to a file the plan names now is one a recheck clears (the verifier reads the
    declaration afresh), so it is `recheck`, not `owner`."""
    report = restate(report, generated)
    if not isinstance(report, dict):
        return []
    out: list[dict] = []
    raw = False
    bad = [c for c in report.get("criteria") or [] if isinstance(c, dict) and c.get("ok") is False]
    if bad:
        raw = True
        out.append(_f("check_red", {"checks": [str(c.get("source_line") or c.get("cmd") or c.get("kind"))[:160] for c in bad[:6]],
                                     "exit": [c.get("exit") for c in bad[:6]]}, RECHECK))
    sc = report.get("scope") or {}
    if sc.get("ok") is False:
        raw = True
        out.append(_f("scope_outside", {"files": list(sc.get("outside") or []),
                                         **({"note": sc["note"]} if sc.get("note") else {})}, OWNER))
    tp = report.get("tamper") or {}
    if tp.get("ok") is False:
        raw = True
        for f in _tamper_findings(tp):
            files = f["evidence"].get("files") or []
            if (f["code"] == "tamper_undeclared_edit" and files and declared
                    and all(any(x == a or x.startswith(a + "/") for a in declared) for x in files)):
                f = {**f, "clearable_by": RECHECK, "evidence": {**f["evidence"], "declared_since": True}}
            out.append(f)
    tr = report.get("traces") or {}
    if tr.get("ok") is False:
        # the card's own added lines cite the plan (verify's `traces`): rewriting the comment and rerunning the
        # checks clears it, so a plain recheck, never the owner
        raw = True
        out.append(_f("plan_traces", {"files": list(tr.get("files") or []), "count": tr.get("count")}, RECHECK))
    rg = report.get("regression") or {}
    if rg.get("ok") is False and not rg.get("flaky"):
        raw = True
        now = rg.get("now") or {}
        if suite_unstarted(rg):
            # the suite never ran: red, but nothing got worse than the baseline, so it is not a regression
            out.append(_f("suite_unstarted", {"could_not_start": str(rg.get("could_not_start") or "")[:200],
                                              "exit": now.get("exit")}, RECHECK))
        else:
            out.append(_f("regression", {"failing": list(now.get("failing") or []), "now": now.get("failed"),
                                         "baseline": (rg.get("baseline") or {}).get("failed")}, RECHECK))
    cf = report.get("confinement") or {}
    if cf.get("ok") is False:
        raw = True
        out.append(_f("live_checkout_changed", {"files": list(cf.get("files") or [])[:10]}, OWNER))
    tc = report.get("typecheck") or {}
    if tc.get("ok") is False:
        raw = True
        out.append(_f("typecheck_red", {"cmd": tc.get("cmd"), "exit": tc.get("exit")}, RECHECK))
    ci = report.get("ci") or {}
    if ci and not ci.get("skipped") and ci.get("ok") is False:
        raw = True
        out.append(_f("ci_red", {"cmd": ci.get("cmd"), "step": (ci.get("failed") or {}).get("cmd"),
                                 "error": ci.get("error")}, RECHECK))
    if not raw and report.get("ok") is not True and not report.get("restated"):
        # red with no fact that explains it: a verify that could not run, or a hand-made stub report
        s = str(report.get("summary") or "")
        out.append(_f("verify_failed", {"summary": s[:200]}, RECHECK if "could not verify" in s else OWNER))
    return out


def reasons(report: dict | None, fs: list[dict]) -> list[str]:
    """The owner-facing lines for these findings, in the words policy has always used (`needs.stop_reason` and the
    web still read them): verification is red, scope violation, tamper, added lines that cite the plan, a suite that
    could not start, regression."""
    if not fs:
        return []
    by: dict[str, list[dict]] = {}
    for f in fs:
        by.setdefault(f["code"], []).append(f)
    out: list[str] = []
    if isinstance(report, dict) and report.get("ok") is not True:
        checks = [c for f in by.get("check_red", []) for c in f["evidence"].get("checks", [])]
        out.append("verification is red" + (": " + "; ".join(c[:80] for c in checks[:3]) if checks else ""))
    for f in by.get("scope_outside", []):
        out.append("scope violation: changed " + ", ".join((f["evidence"].get("files") or [])[:4]) + " outside the owned files")
    tamper = [f for f in fs if f["code"].startswith("tamper_") or f["code"] == "declared_change_lapsed"]
    if tamper:
        files: list[str] = []
        for f in tamper:
            files += [x for x in f["evidence"].get("files") or [] if x not in files]
        out.append("tamper: " + (", ".join(files) or "checks were weakened"))
    if "plan_traces" in by:
        files = [x for f in by["plan_traces"] for x in (f["evidence"].get("files") or [])]
        out.append("added lines cite the plan" + (": " + ", ".join(files[:4]) if files else ""))
    if "suite_unstarted" in by:
        why = next((str(f["evidence"].get("could_not_start") or "") for f in by["suite_unstarted"]), "")
        out.append("the test suite could not start" + (": " + why[:120] if why else ""))
    if "regression" in by:
        out.append("regression: tests got worse than the baseline")
    for f in by.get("typecheck_red", []):
        out.append("typecheck is red")
    for f in by.get("ci_red", []):
        out.append("CI check is red" + (": " + str(f["evidence"]["step"])[:80] if f["evidence"].get("step") else ""))
    for f in by.get("live_checkout_changed", []):
        out.append("changed the live checkout: " + ", ".join((f["evidence"].get("files") or [])[:3]))
    return out


def machine_clearable(fs: list[dict]) -> bool:
    """Every open finding is one plain code can clear by running the checks again."""
    return bool(fs) and all(f.get("clearable_by") == RECHECK for f in fs)


def flaky_note(report: dict | None) -> str:
    """One owner-facing line when verify cleared a red outside the task as flaky (`regression.flaky`), else ''."""
    rg = (report or {}).get("regression") if isinstance(report, dict) else None
    if not isinstance(rg, dict) or not rg.get("flaky"):
        return ""
    files = [str(f) for f in (rg.get("flaky_files") or (rg["flaky"] or {}).get("failing") or [])]
    return ("a test outside this task failed, then passed on a rerun (flaky, not a regression)"
            + (": " + ", ".join(files[:3]) if files else ""))
