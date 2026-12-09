"""Autonomy policy.

`decide(node, verification, review, meta) -> {tier, action, reasons, mode, would}`

    tier   T0 land      auto-accept (service.accept actor auto:policy)
           T1 digest    accepted provisionally, shown in the digest with one-click undo
           T2 you       the owner reviews (today's Changes / Accept)
           T3 stop      never auto; surfaced immediately
    action land | digest | you | stop | rework
    mode   off | shadow | auto  (meta `autonomy:`, default off; anything unrecognised is off and
           `reasons` says so: `unknown autonomy '<value>', treated as off`)
    would  what `action` would be in auto mode. In shadow and off, `action` is ALWAYS "you":
           the owner still decides everything and `would` is what gets journaled for evaluation.

Rules, strongest first (risk never overrides verification):
  - red verification, scope violation, tamper, regression, reviewer "block"      -> T3
    (read from the verify report's typed findings, `findings.of`: tamper is only an undeclared test edit, a
    deleted assertion or an added skip marker; a flaky red that passed on a rerun and files under `generated:`
    are not findings; `decide` also says `recheck: True` when a rerun alone could clear every finding)
  - owned file matches `protected:` globs, kind decision/gate/milestone           -> T3
  - reviewer "changes": action rework (tier T2) for the first `lead_rounds:` verdicts (default 2), then T3
    (prior rounds are counted from journaled `review.verdict` "changes" events). A red build whose only
    problem is failed checks may still be reworked when the reviewer diagnosed it (`review["diagnose"]`).
  - any `you:` accept line (only the owner can check it), or no machine-checkable criterion -> at most T2
    (`run:`, `test:`, `file:` and `screen:` all count as machine checks; a screen-only card is not owner work)
    (untyped prose lines are notes for the reviewer, not a floor, unless the plan sets `legacy_manual: true`)
  - the build changed an EXISTING test file (even where the verifier allowed it: its own tests, extended,
    suite green; or a rewrite the plan declared under `changes_tests::`) -> T2: a changed test is the
    owner's to read, because passing checks prove less when the checks moved (a test deletion or a
    weakened test is tamper and stops at T3 first; a brand-new test file the task owns does not hold the
    work - it cannot weaken what was already being checked). A file the verifier recorded as added only
    (`tamper.added_only`: no line of it deleted, no existing test changed or redefined, no skip marker)
    with the suite holding is the same case: nothing that was already checked moved (an import line
    that only gained names counts: the reason then says "added tests and widened an import"). -> T1, listed
  - risk floors (`node["risk"]["floors"]`) raise the tier; risk score <25 T0, 25-54 T1, >=55 T2
  - reviewer approved without running a probe -> T2, except a build that changed only documents
    (.md/.txt, nothing outside its files): there is nothing to run, so reading it counts -> at most T1
  - no risk score -> at most T1; no review verdict -> at most T1 (`review_required: false` lifts that)
  - 1 in 5 would-be T0 (deterministic hash of plan + node) is spot-checked -> T1
  - `ceiling: T1` in meta caps the best tier (trust ceiling until trust.py exists)

Inputs are tolerated when fields are missing. `node` is a service.view node dict (id, kind, code,
accept, risk?, plan?). The plan path comes from node["plan"], meta["plan"] or meta["path"]; without
it nothing is journaled and rework history is unknown (treated as zero prior rounds).
"""
from __future__ import annotations

import hashlib
import re

from . import findings as fnd
from . import journal
from .risk import HUMAN_KINDS, is_test_path, protected_hits, _protected_globs
from .verify import MACHINE_KINDS, legacy_manual, parse_accept

TIERS = ("T0", "T1", "T2", "T3")
ACTIONS = {"T0": "land", "T1": "digest", "T2": "you", "T3": "stop"}
MODES = ("off", "shadow", "auto")
SWITCH_VALUES = ("true", "false", "yes", "no", "1", "0")   # the values `autosend` / `commit_on_accept` read
FLOW_VALUES = ("lane",)                                    # the value `flow` reads (or the line absent)
LAND_VALUES = ("merge", "pr")                              # how landed work reaches the base branch (prland.py)
RISK_T0_BELOW = 25
RISK_T2_FROM = 55
SPOT_CHECK_EVERY = 5


# ------------------------------------------------------------------ verdict --
# a verdict line starts with `verdict` followed by a separator (`:`, `-`) or whitespace; `VERDICTS:` never matches
_VERDICT_HEAD = re.compile(r"(?i)^verdict(?:[^\w:]*[:\-]|[\s]+)")
_WORDS = {"approve": "approve", "approved": "approve", "approves": "approve", "lgtm": "approve",
          "changes": "changes", "change": "changes", "rework": "changes",
          "block": "block", "blocked": "block", "blocks": "block", "reject": "block", "rejected": "block"}
_COMMAND_LINE = re.compile(r"`[^`\n]+`|^\s*[-*]?\s*\$\s+\S|\bran\b|\bexit\s*\d|\bexit code\b", re.I)


def meta_int(meta: dict, key: str, default: int) -> int:
    """A whole-number frontmatter value (`retries: 3`); anything unreadable or negative gives the default."""
    try:
        v = int(str((meta or {}).get(key, "")).strip())
    except ValueError:
        return default
    return v if v >= 0 else default


def lead_rounds(meta: dict) -> int:
    """How many `changes` verdicts the lead may act on per task (`lead_rounds:`, default 2)."""
    return meta_int(meta, "lead_rounds", 2)


def unknown_meta_values(meta: dict) -> list[dict]:
    """The plan's frontmatter switches that name a value nobody reads — the Demoapp
    case: `autonomy: ask` was read as `off` by decide while `check` said Clean. Case and
    surrounding whitespace are tolerated (`Auto ` is `auto`); a blank value counts as absent,
    exactly like every reader of these switches. One entry per bad switch:
    {'field', 'value' (raw, stripped), 'allowed'} (see analysis.analyse `unknown-value`)."""
    out: list[dict] = []
    meta = meta or {}
    for field, allowed in (("autonomy", MODES), ("flow", FLOW_VALUES),
                           ("autosend", SWITCH_VALUES), ("commit_on_accept", SWITCH_VALUES), ("land", LAND_VALUES)):
        raw = str(meta.get(field) or "").strip()
        if raw and raw.lower() not in allowed:
            out.append({"field": field, "value": raw, "allowed": allowed})
    return out


def _strip_md(line: str) -> str:
    return re.sub(r"[*_`#>]+", " ", line).strip()


_ASK = re.compile(r"(?i)\b(required change|must|fix:|fix |broken|breaks|missing|fails?|doesn.t|does not|never)\b")


def ask_line(lines: list[str]) -> str:
    """The reviewer's actual request, not their first evidence line: the first line that asks for or names a
    problem, skipping bare headings like "Required change (src/main.js):"."""
    for i, l in enumerate(lines or []):
        if _ASK.search(l) and not _COMMAND_LINE.search(l):
            if l.rstrip().endswith(":") and i + 1 < len(lines):
                return lines[i + 1]
            return l
    return (lines or [""])[0]


_FIX_LINE = re.compile(r"^\s*(?:[-*•]\s*)?(\d+)[.)]\s+(\S.*?)\s*$")
_CRITERION_LINE = re.compile(r"\|[^|\n]*`[^`\n]+`[^|\n]*\|")   # `- <criterion> | `cmd` | exit 0, ...`
_ADD_CHECK = re.compile(r"^\s*(?:[-*•]\s*)?[*_`]*ADD-CHECK[*_`]*\s*:\s*(.+?)\s*$", re.I)
_PROBLEM = re.compile(r"^\s*(?:[-*•]\s*)?[*_`]*PROBLEM[*_`]*\s*:\s*(.+?)\s*$", re.I)
_ADD_KINDS = ("run", "screen")
MAX_ADD_CHECKS = 3


def parse_verdict(text: str, card: str = "", model: str = "") -> dict:
    """Parse a reviewer card result: the first line (within the first 12 non-blank lines) that starts
    with `VERDICT:` (case and markdown tolerant: `**VERDICT: approve**`, `> Verdict:`, a leading `#`),
    then one line per criterion.

    -> {"verdict": "approve|changes|block|unknown", "parsed": bool, "lines": [str], "probes": int,
        "fixes": [str], "add_checks": [str], "problem": str, "card": str, "model": str}. "unknown" (no such
    line, or a template echo such as `VERDICT: approve|changes|block`) must never be treated as approval.
    Preamble prose before the verdict line is skipped; only the first word after it counts, so
    `VERDICT: approve with one nit` is an approve and `VERDICT: approve or changes` keeps the first word.
    A bare verdict word as the very first line still counts. `probes`
    counts lines that show a command or its result; the brief requires at least one.
    `fixes` are the numbered `N. <file>: <change> (proves it: <check>)` lines of a `changes` verdict
    (criterion evidence lines are not fixes); `add_checks` are `ADD-CHECK: run: <cmd>` / `screen: <check>`
    lines, kept as `run: <cmd>` accept lines (max 3). Both are empty for other verdicts. A `changes`
    verdict with no numbered fixes keeps its plain `lines`, which the factory uses instead."""
    raw = [l for l in (text or "").splitlines()]
    non_blank = [(i, l) for i, l in enumerate(raw) if l.strip()]
    verdict, idx = "unknown", None
    for i, l in non_blank[:12]:
        cleaned = _strip_md(l)
        m = _VERDICT_HEAD.match(cleaned)
        if not m:
            continue
        after = cleaned[m.end():]
        w = re.sub(r"[^\w]", "", after.split(None, 1)[0] if after.strip() else "").lower()
        verdict = _WORDS.get(w, "unknown")
        idx = i
        break
    if verdict == "unknown" and non_blank:
        # only the first non-blank line may stand in for the verdict line when it is a bare word
        i, l = non_blank[0]
        bare = _strip_md(l).lower().strip(" :.-")
        if bare in _WORDS:
            verdict, idx = _WORDS[bare], i
    body = raw[idx + 1:] if idx is not None else raw
    add_checks: list[str] = []
    plain: list[str] = []
    problem = ""
    for l in body:
        pm = _PROBLEM.match(l)
        if pm:
            problem = problem or pm.group(1).strip()[:400]
            continue
        m = _ADD_CHECK.match(l)
        if m:
            spec = re.sub(r"^`+|`+$", "", m.group(1).strip()).strip()
            kind = spec.split(":", 1)[0].strip().lower()
            if kind in _ADD_KINDS and spec.split(":", 1)[1].strip() and len(spec) <= 300 and spec not in add_checks:
                add_checks.append(kind + ": " + spec.split(":", 1)[1].strip())
            continue
        plain.append(l)
    fixes = ([f"{m.group(1)}. {m.group(2)}" for l in plain if (m := _FIX_LINE.match(l)) and not _CRITERION_LINE.search(l)]
             if verdict == "changes" else [])
    rest = [re.sub(r"^\s*(?:[-*•]|\d+[.)])\s*", "", l).rstrip() for l in plain]
    lines = [l for l in rest if l.strip()]
    probes = sum(1 for l in lines if _COMMAND_LINE.search(l))
    return {"verdict": verdict, "parsed": verdict != "unknown", "lines": lines, "probes": probes,
            "fixes": fixes, "add_checks": add_checks[:MAX_ADD_CHECKS] if verdict == "changes" else [],
            "problem": problem, "card": card, "model": model}


# ------------------------------------------------------------------ helpers --
def _plan_of(node: dict, meta: dict) -> str:
    return str(node.get("plan") or meta.get("plan") or meta.get("path") or "")


def spot_check(plan: str, nid: str, every: int = SPOT_CHECK_EVERY) -> bool:
    """Deterministic 1-in-`every` pick for a plan + node (stable across runs and machines)."""
    h = hashlib.sha256(f"{plan}\0{nid}".encode()).digest()
    return int.from_bytes(h[:4], "big") % every == 0


def prior_changes(plan: str, nid: str, exclude_card: str = "") -> int:
    """Journaled `review.verdict` 'changes' events for this node, not counting the review being decided
    (matched by card id) in case the caller journaled it before calling decide. A lead the owner asked for
    (`from_owner`) is not a review round."""
    if not plan:
        return 0
    return sum(1 for e in journal.read_entries(plan, kinds=["review.verdict"])
               if e.get("node") == nid and e.get("verdict") == "changes" and not e.get("from_owner")
               and not (exclude_card and e.get("card") == exclude_card))


def _worse(a: str, b: str) -> str:
    return a if TIERS.index(a) >= TIERS.index(b) else b


def _bad_verification(v: dict, generated=()) -> list[str]:
    """The owner-facing reasons a verify report is a hard stop: one line per open finding (`findings.of`), in the
    words the web and `needs` have always read. A declared test edit is not tamper, a flaky red that passed on a
    rerun and a scope hit under a `generated:` glob are not findings."""
    return fnd.reasons(v, fnd.of(v, generated))


_FINDING_REASON = re.compile(r"^(verification is red|scope violation|tamper|regression|typecheck is red|"
                             r"no risk score|no reviewer verdict yet|risk \d|reviewer approved)", re.I)


def only_finding_reasons(reasons: list[str]) -> bool:
    """A hold journaled before tool-44 (no `recheck` flag) whose every reason is a verify finding or plain
    bookkeeping: nothing in it needs a person, so a rerun may clear it."""
    return bool(reasons) and all(_FINDING_REASON.match(str(r)) for r in reasons)


def checks_only_red(v: dict | None) -> bool:
    """Red because checks failed (a criterion or the test suite), with no tamper and no scope violation:
    the one kind of red a builder can be sent back to fix without anyone looking first."""
    if not isinstance(v, dict) or v.get("ok") is not False:
        return False
    if (v.get("scope") or {}).get("ok") is False or (v.get("tamper") or {}).get("ok") is False:
        return False
    return any(c.get("ok") is False for c in v.get("criteria") or []) or (v.get("regression") or {}).get("ok") is False


def added_only_tests(v: dict | None) -> list[str]:
    """Existing test files this build only ADDED to, as the verifier recorded them (`tamper.added_only`):
    no line of the file deleted against the card's base, no test of the base changed, redefined or
    skipped. Only files the verifier let through as extended or declared count (a file in `tamper.files`
    is tamper whatever else is true of it). Empty for an old report without the field."""
    if not isinstance(v, dict):
        return []
    tamper = v.get("tamper") or {}
    through = set(tamper.get("extended") or []) | set(tamper.get("declared") or [])
    return sorted({p for p in tamper.get("added_only") or []
                   if isinstance(p, str) and p in through and p not in (tamper.get("files") or [])
                   and is_test_path(p)})


def added_widened_tests(v: dict | None) -> list[str]:
    """The files of `added_only_tests` that also gained names on an existing import line
    (`tamper.added_widened`), so the reason can say so."""
    wide = set(((v or {}).get("tamper") or {}).get("added_widened") or [] if isinstance(v, dict) else [])
    return [p for p in added_only_tests(v) if p in wide]


def changed_tests(v: dict | None) -> list[str]:
    """EXISTING test files this build changed, as the verifier recorded them against the card's base:
    the ones it let through in `tamper.extended` (a task adding to its own tests, suite green), the
    ones the plan declared the task would change in `tamper.declared` (a `changes_tests::` rewrite,
    suite holds) and the ones it did not let through in `tamper.files`. The verifier only ever lists
    test files that were in the base, so a brand-new test file the task owns - which only sits in
    `scope.owned_changed` - does not count and does not hold the work for the owner. Empty when the
    report is old or cannot tell."""
    if not isinstance(v, dict):
        return []
    found: list[str] = []
    tamper = v.get("tamper") or {}
    for src in (tamper.get("extended") or [], tamper.get("declared") or [], tamper.get("files") or []):
        for p in src:
            if isinstance(p, str) and p not in found and is_test_path(p):
                found.append(p)
    return sorted(found)


def failing_set(v: dict | None) -> tuple[str, ...]:
    """Which checks failed, as a sorted tuple (used to tell whether the same checks fail again)."""
    v = v or {}
    out = {str(c.get("source_line") or c.get("cmd") or c.get("kind")) for c in v.get("criteria") or [] if c.get("ok") is False}
    if (v.get("regression") or {}).get("ok") is False:
        out.add("(test suite)")
    return tuple(sorted(out))


DOC_SUFFIXES = (".md", ".mdx", ".txt", ".rst")


def tests_only(v: dict | None) -> bool:
    """True when every file the verified build changed is a test file (by path) and there is at least one.
    Used only to word the risk reason: the tests-only rule, not the score, decides such work. False when the
    report is old or can't tell (no changed-file list)."""
    if not isinstance(v, dict):
        return False
    sc = v.get("scope") or {}
    changed = list(sc.get("owned_changed") or []) + list(sc.get("outside") or [])
    return bool(changed) and all(isinstance(p, str) and is_test_path(p) for p in changed)


def docs_only(v: dict | None) -> bool:
    """True when the verified build changed only documents (Markdown, plain text) and nothing outside its
    owned files. A reviewer can't run a probe against prose, so a probe-less approval of a docs-only card is
    a real review, not a skipped one. False when the report is old or can't tell (no changed-file list)."""
    if not isinstance(v, dict) or v.get("ok") is not True:
        return False
    sc = v.get("scope") or {}
    changed = list(sc.get("owned_changed") or []) + list(sc.get("outside") or [])
    return bool(changed) and sc.get("ok") is not False and all(
        isinstance(p, str) and p.lower().endswith(DOC_SUFFIXES) for p in changed)


# ------------------------------------------------------------------ decide --
def decide(node: dict, verification: dict | None, review: dict | None, meta: dict, *, record: bool = True) -> dict:
    node, meta = node or {}, meta or {}
    nid = str(node.get("id") or "")
    plan = _plan_of(node, meta)
    reasons: list[str] = []
    # an unrecognised mode still falls back to `off` (the owner decides everything), but says so:
    # a silently-off plan looked live while nothing landed
    raw_autonomy = str(meta.get("autonomy") or "").strip()
    mode = raw_autonomy.lower()
    if not raw_autonomy:
        mode = "off"
    elif mode not in MODES:
        mode = "off"
        reasons.append(f"unknown autonomy '{raw_autonomy}', treated as off")
    tier = "T0"            # worst-wins; each rule only moves it down
    action_override: str | None = None

    # T2 holds a stronger machine step can clear before the owner sees them (the escalation ladder):
    # any other T2 or T3 reason means a person is needed, and `escalate` stays None.
    escalatable: dict[str, str] = {}   # reason -> step that can clear it ("review_retry" | "heavy_review")
    owner_held: list[str] = []
    finding_held: list[str] = []

    def floor(t: str, why: str, step: str = "", finding: bool = False):
        nonlocal tier
        tier = _worse(tier, t)
        reasons.append(why)
        if t in ("T2", "T3"):
            if finding:
                finding_held.append(why)   # a fact a rerun may clear: tracked apart from the owner-only reasons
            elif step:
                escalatable[why] = step
            else:
                owner_held.append(why)

    # --- hard stops: verification ---
    v = verification if isinstance(verification, dict) else None
    rv0 = review if isinstance(review, dict) else None
    # a lead that diagnosed failing checks may send the builder back; any other red stays a hard stop
    diagnosed = bool(rv0 and rv0.get("diagnose") and str(rv0.get("verdict") or "").lower() == "changes" and checks_only_red(v))
    gen = fnd.globs_of(meta.get("generated"))
    v = fnd.restate(v, gen) if v is not None else None   # an old report under today's rules (declared edits, generated)
    fs = fnd.of(v, gen, fnd.declared_of((node.get("fields") or {}).get("changes_tests"))) if v is not None else []
    if v is None:
        floor("T2", "no verification result yet")
    elif diagnosed:
        reasons.append("checks are red; the reviewer diagnosed them")
    else:
        for why in fnd.reasons(v, fs):
            floor("T3", why, finding=True)
    if v is not None and fnd.flaky_note(v):
        reasons.append(fnd.flaky_note(v))       # facts the owner may want, never a floor

    # --- floors: protected files, human kinds, accept criteria ---
    kind = str(node.get("kind") or "task")
    if kind in HUMAN_KINDS:
        floor("T3", f"kind {kind} is a human decision")
    prot = protected_hits(_protected_globs(meta), [str(c) for c in node.get("code") or []])
    if prot:
        floor("T3", "owns protected file(s): " + ", ".join(prot))
    crit = parse_accept(node.get("accept") or [])
    legacy = legacy_manual(meta)
    manual = [c for c in crit if c.kind == "you" or (legacy and c.kind == "manual")] or [m for m in (v or {}).get("manual") or []]
    if manual:
        floor("T2", "only a person can check part of this" if len(manual) == 1 else f"only a person can check {len(manual)} parts of this")
    notes = [] if legacy else [c for c in crit if c.kind == "manual"]
    if notes:   # prose nobody runs: the reviewer is told to judge it, the owner is not asked
        reasons.append(f"{len(notes)} accept line{'s' * (len(notes) != 1)} no machine runs (a note for the reviewer)")
    if not any(c.kind in MACHINE_KINDS for c in crit) and kind not in HUMAN_KINDS:
        floor("T2", "nothing here a machine can check")
    # a build that moved a test that was already there is the owner's to read, even when the verifier let
    # the edit through (its own test file, extended, suite green): green checks prove less when the checks
    # themselves moved. A brand-new test file the task writes itself proves something was checked before;
    # it does not hold the work. Neither does a pure addition to an existing test file (`tamper.added_only`:
    # no line deleted, no existing test changed or redefined, no skip marker) while the suite holds: every
    # check that was there before is still there, byte for byte, and still passes, so green proves what it
    # proved before and the new tests only add to it. It lands into the digest with its reason; a file
    # that is not added-only, or a suite that does not hold, keeps the owner in the loop as before.
    tests_changed = changed_tests(v)
    suite_ok = ((v or {}).get("regression") or {}).get("ok") is True
    pure_add = added_only_tests(v) if suite_ok else []
    tests_only_lands = False    # the tests-only rule is what lets this build land, whatever its risk score
    if pure_add and ((v or {}).get("tamper") or {}).get("ok") is not False:
        tests_changed = [t for t in tests_changed if t not in pure_add]
        wide = added_widened_tests(v)
        plain = [p for p in pure_add if p not in wide]
        tests_only_lands = tests_only(v)
        # "tests only" only when the build changed nothing but tests (#22); a build that also changed code says
        # what happened to the test file without implying the rest of the change was tests too
        plain_text = ("added tests only, no existing line changed: " if tests_only_lands
                      else "tests extended without changing an existing line: ")
        for files, text in ((plain, plain_text),
                            (wide, "added tests and widened an import, no existing test changed: ")):
            if files:
                floor("T1", text + ", ".join(files[:3])
                      + (f" and {len(files) - 3} more" if len(files) > 3 else ""))
    if tests_changed and ((v or {}).get("tamper") or {}).get("ok") is not False:
        names = ", ".join(tests_changed[:3])
        more = f" and {len(tests_changed) - 3} more" if len(tests_changed) > 3 else ""
        declared = set(((v or {}).get("tamper") or {}).get("declared") or [])
        all_declared = bool(declared) and all(t in declared for t in tests_changed)
        suite_holds = ((v or {}).get("regression") or {}).get("ok") is True
        if all_declared and suite_holds:
            # the plan said these tests would change (SWE-bench's fail-to-pass) and every other test still
            # passes: the change was asked for, so it lands into the digest with undo. Whether the reviewer
            # really ran something is judged by the review rule below, which escalates a probe-less approval
            #.
            floor("T1", "declared test change (the plan named it), full suite holds: " + names + more)
        else:
            floor("T2", ("declared test change (the plan named it): " if all_declared else "changed tests: ")
                  + names + more)

    # --- escalation context: which stronger reviewer this review already was ---
    rv_e = review if isinstance(review, dict) else {}
    heavy_profile = str(meta.get("reviewer_heavy") or "").strip()
    heavy_reviewed = bool(rv_e.get("heavy")) and str(rv_e.get("verdict") or "").lower() == "approve" \
        and (rv_e.get("probes") or 0) > 0

    # --- risk ---
    risk = node.get("risk") if isinstance(node.get("risk"), dict) else None
    if risk is None:
        floor("T1", "no risk score")
    else:
        for f in risk.get("floors") or []:
            if f.get("tier") in ("T2", "T3"):
                floor(f["tier"], str(f.get("why") or "risk floor"))
        try:
            s = float(risk.get("score"))
        except (TypeError, ValueError):
            floor("T1", "risk score unreadable")
        else:
            if s >= RISK_T2_FROM:
                if heavy_reviewed:
                    # the senior reviewer read it and ran checks: risk alone no longer needs a person
                    floor("T1", f"risk {s:g} (>= {RISK_T2_FROM}), the senior reviewer approved after running checks")
                else:
                    floor("T2", f"risk {s:g} (>= {RISK_T2_FROM})", step="heavy_review" if heavy_profile else "")
            elif s >= RISK_T0_BELOW:
                # the tests-only rule already holds this at T1 (a landing into the digest, no Accept): say so,
                # so a score over the line does not read as a miss. The tier is the same either way.
                floor("T1", f"risk {s:g}, but tests-only work lands without Accept" if tests_only_lands
                      else f"risk {s:g} (>= {RISK_T0_BELOW})")
            else:
                reasons.append(f"risk {s:g} (< {RISK_T0_BELOW})")

    # --- review ---
    rv = review if isinstance(review, dict) else None
    verdict = str((rv or {}).get("verdict") or "").lower()
    if rv is None:
        if str(meta.get("review_required", "true")).strip().lower() not in ("false", "no", "0"):
            floor("T1", "no reviewer verdict yet")
    elif verdict == "approve":
        if rv.get("probes") == 0 and docs_only(v):
            # nothing to run against prose: reading it is the review. Lands, shown in the digest with undo.
            floor("T1", "reviewer read it (documents only, nothing to run)")
        elif rv.get("probes") == 0:
            # first time: the same reviewer is asked once to run the checks (or the senior reviewer, when risk
            # also needs one); a second probe-less approval is the owner's
            again = bool(rv.get("retried") or rv.get("heavy"))
            floor("T2", "reviewer approved without running a probe" + (" (asked twice)" if again else ""),
                  step="" if again else "review_retry")
        else:
            reasons.append("reviewer approved")
    elif verdict == "block":
        floor("T3", "reviewer blocked: " + (ask_line(rv.get("lines") or [])[:120] or "see review"))
    elif verdict == "changes":
        prior = prior_changes(plan, nid, exclude_card=str(rv.get("card") or ""))
        limit = lead_rounds(meta)
        ask = (ask_line(rv.get("fixes") or rv.get("lines") or [])[:120] or "see review")
        if prior >= limit:
            floor("T3", f"reviewer asked for changes again (round {prior + 1}, {limit} allowed): {ask}")
        else:
            floor("T2", "reviewer asked for changes: " + ask)
            action_override = "rework"
    else:
        # unknown (or missing) verdict: the reviewer's answer had no usable VERDICT: line
        floor("T2", "the reviewer's answer had no verdict line" if verdict == "unknown"
              else f"reviewer verdict unreadable ({verdict or 'none'})")

    # --- trust ceiling ---
    ceil = str(meta.get("ceiling") or "").strip().upper()
    if ceil in TIERS and TIERS.index(ceil) > TIERS.index(tier):
        floor(ceil, f"trust ceiling {ceil}")

    # --- audit sampling: otherwise-T0 work is censored unless some of it is looked at ---
    if tier == "T0" and spot_check(plan or "?", nid):
        tier = "T1"
        reasons.append(f"audit sample: 1 in {SPOT_CHECK_EVERY} would-be T0 goes to the digest")

    would = action_override if (action_override and tier != "T3") else ACTIONS[tier]
    # a T2 hold whose every reason a stronger machine step can clear climbs to that step instead of the owner
    escalate = None
    if tier == "T2" and escalatable and not owner_held and would == "you":
        escalate = "heavy_review" if "heavy_review" in escalatable.values() else "review_retry"
    action = would if mode == "auto" else "you"
    # a hold whose only cause is a finding a rerun can clear (red checks, a red suite, a lapsed declaration): the
    # runner's recheck reruns it and a newer verify re-decides the card (no model, no person)
    recheck = bool(finding_held and not owner_held and not escalatable and fs and fnd.machine_clearable(fs)
                   and tier in ("T2", "T3") and would in ("you", "stop"))
    out = {"tier": tier, "action": action, "reasons": reasons, "mode": mode, "would": would, "escalate": escalate,
           "findings": fs, "recheck": recheck}
    if record and plan:
        journal.decision_made(plan, nid, tier=tier, action=action, mode=mode, would=would, reasons=reasons,
                              risk=(risk or {}).get("score"), verdict=verdict or None,
                              **({"escalate": escalate} if escalate else {}),
                              **({"findings": [{"code": f["code"], "clearable_by": f["clearable_by"]} for f in fs]}
                                 if fs else {}),
                              **({"recheck": True} if recheck else {}))
    return out
