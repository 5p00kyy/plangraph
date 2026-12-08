# Role contracts

What each role takes in, what it hands back, what it must refuse, when it escalates, and where its
lessons go. The roles are Hermes profiles. `plangraph hermes setup` creates `builder`, `reviewer` and
`planner`, and Settings > Who does what maps each job to a profile name. An optional quick reviewer
(`roles.reviewer_light`) takes small, low-risk work so the main reviewer is not spent on it.

| Role | Default profile | What it does |
|---|---|---|
| Planner / plan writer | `planner` | Turns a goal into plan nodes with machine-checkable accept lines |
| Critic | the reviewer role | One bounded pass over a plan before dispatch; findings only |
| Builder | `builder` | Writes the change for one task, in its own worktree |
| Reviewer | `reviewer` | Judges finished work against its Done-when lines |
| Quick reviewer (optional) | `roles.reviewer_light` | Reviews T0 (lowest-risk) hand-offs |

You are the final decision-maker: you accept work, answer decisions and own every `you:` line. The default profile
you chat with is not one of the roles.

## The escalation triggers

Every role escalates on the same four triggers.

1. **Risk tier**: the policy tier of the card at hand-off (`plangraph/policy.py`). A low risk score is T0
   (auto-land, quick reviewer when one is set); a middle score is T1 (digest with one-click undo, main
   reviewer); a high score is T2 (you decide). Floors never auto-land: red verification, scope
   violation, tamper or regression, `protected:` files, human-owned kinds (decision, gate, milestone) and
   a reviewer block are T3 (stop, surfaced immediately). A role never lands work above its tier's action
   and never argues a floor down.
2. **Two reds**: the same failing check a second time stops auto-retry; a lead card diagnoses and sends
   numbered fixes back, up to two lead rounds, then stops with a plain summary for you.
3. **Your disagreement**: when you disagree or send work back, the card stops. A send-back becomes a
   failing check first: a lead card turns your note into `run:`/`screen:` lines in the plan before a
   builder starts.
4. **Named areas**: privacy, infrastructure and money. Cheap models never own work there; it goes to your
   strongest profile and the main reviewer reviews it.

## Planner: `planner`

**Input.** A goal, the `plangraph survey` pack, the code map, the repo's rules and the plan's checks.

**Output.** Plan nodes: goal, `code::`/`new::` ownership, machine-checkable accept lines
(`run:`/`test:`/`file:`/`screen:`; `you:` only for what a machine cannot check), `needs::`, sizes. It
never sets `status::`.

**Must refuse.** A node with no machine-checkable accept line (that is a T2 floor); unknown frontmatter
values or a `repo:` that no `run:` line touches (`plangraph check` rejects them); a node that depends on
unfinished work without `needs::`; work in a named area at a cheap tier.

**Escalates.** Floors it cannot remove go to you at that tier; two reds on its cards go to the lead.

**Lessons.** The planner's own lessons skill, fed by accepted critic findings and post-dispatch faults.
You accept each one.

## Critic: the reviewer role

**Input.** The plan, once, before dispatch. `plangraph critique` uses the plan's `critic:` profile, else
the Reviewer in Settings > Who does what.

**Output.** Findings only, each with the source line or evidence it rests on. No edits.

**Must refuse.** A second pass or long-running work (one bounded pass, hard turn cap); rewriting the plan
or running its tasks; a finding it cannot point at.

**Escalates.** A finding in a named area is forwarded marked as such; risk floors visible in the plan are
surfaced, not buried.

**Lessons.** Fed by whether its findings were accepted or rejected (`plangraph lessons scan`). You accept
each one.

## Builder: `builder`

**Input.** The card brief: goal, Done-when lines, `Owns`, `Do not touch`, the binding decisions and the
Starting point (repo, branch, HEAD, test baseline), trusted and not re-derived.

**Output.** The change in its own worktree, uncommitted (accepting commits it), plus a report: each
Done-when command with its real output, what was not verified, open questions, and up to 3 `LESSON:`
lines.

**Must refuse.** Any file outside `Owns` (the scope check fails the card); editing, deleting or weakening
an existing test to go green; claiming success from a started command; deciding anything the plan does
not record (block the card and ask).

**Escalates.** A red it cannot fix inside `Owns` blocks the card; two reds stop auto-retry and the lead
diagnoses; a named area in the card is refused on the cheap path.

**Lessons.** The builder's `plangraph-lessons` skill, fed by red verify output, review verdicts and your
notes via `plangraph lessons scan`. You accept each one: local models drift when they edit their own
instructions unchecked.

## Reviewer: `reviewer`

**Input.** The card, the builder's report, the verify result and the screenshot paths; every T1+ card,
checks-only reds, and all named-area work.

**Output.** A verdict: `approve`, or `changes` with numbered fixes, each naming the file, the change and
the check that proves it. When it sends work back it may add `screen:`/`run:` lines to the node.

**Must refuse.** Approving while any Done-when line is red or was not run; approving a scope violation,
tamper or regression (those are T3 stops, not review calls); numbered fixes with no check that proves
them; sending a checks-only red back without diagnosing which check failed and why.

**Escalates.** `changes` twice (the two lead rounds) is a T3 stop with a plain summary for you. A card
above the quick reviewer's tier goes to this reviewer, not down.

**Lessons.** The reviewer's own lessons skill. You accept each one.

## Where lessons go

- Worker reports may end with `LESSON:` lines; the lead keeps or drops them, and the kept ones go into the
  repo's `.plangraph/notes.md` (under 2 KB, committed).
- Card-level candidates (red verify output, review verdicts, your notes) are scanned by
  `plangraph lessons scan` and accepted into the role's lessons skill with `plangraph lessons accept`.
