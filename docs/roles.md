# Roles

Two kinds of role.

**Build roles** are the ones you add: a row in the roles table under Settings > Who does what, carried by
a Hermes profile you name. A task picks one with a `role::` line, and everything the factory does with
that task afterwards — the send, the rework, the review and the ledger — follows the role.

**The fixed roles** are the jobs plangraph ships: the planner, the critic, the builder, the reviewer and
the optional quick reviewer. They are not rows and cannot be edited from the roles table; opening those
up is not in this release. [The fixed roles](#the-fixed-roles) at the end of this page says what each one
takes in, hands back and must refuse.

A plan that names no role behaves exactly as it did before roles existed, and a plan that uses roles
still opens in the previous release: `role::` is an ordinary `key:: value` line to the plan reader.

## What a role is

One row of the roles table, saved as the `roles.list` setting and read live on every use, so a role you
add or edit is in force on the next tick with no restart.

| Field | What it is | Default |
| --- | --- | --- |
| `name` | The name a task writes after `role::`. A letter, then `a-z`, `0-9` or `-`, up to 32 characters; unique among the rows. `you`, `agent` and `researcher` are refused: they are `who::` words, not roles. | required |
| `purpose` | One line saying what kind of work the role is for. | required |
| `carrier` | The agent that does the work, as `{kind: hermes, profile: builder-profile}`. Only `hermes` is supported: plangraph builds nothing for another kind of agent yet. | required |
| `parallel` | How many of the role's tasks may be in flight at once (1 to 32). | `1` |
| `max_size` | The largest task it takes: `S`, `M` or `L`. | `L` |
| `vision` | Whether the carrier profile can look at images. A plan with `look:` lines needs a role with this on. | `false` |
| `dollar_limit` | A spend cap per task, above 0, or none. See [Billing kinds and dollar limits](#billing-kinds-and-dollar-limits). | none |
| `billing` | What the role's work costs: `auto`, `per_call`, `subscription` or `local`. `auto` takes the carrier profile's own kind. | `auto` |

The builder is always one of the rows and cannot be removed. A row that does not pass is refused by
name, so you can find it, and nothing is saved: the whole list is validated before any of it is written.

A row as the table shows it:

    name: docs          purpose: Writes and updates the documentation.
    carrier: hermes profile builder-profile
    parallel: 2         max size: M            vision: off
    dollar limit: none  billing: auto

## `role::` on a task

A task names its role with a plain `role::` line in its node:

    ## Write the migration guide
    role:: docs
    code:: docs/guide.md
    accept:: file: docs/guide.md exists

- The name is read stripped and lower-cased, so `role:: Docs ` finds the `docs` row.
- **No `role::` line: the builder.** That is the ordinary case, and `role:: builder` says it explicitly
  and puts the task under the builder row's own caps. The plan's own `builder:` frontmatter still has the
  last word over the builder row's carrier profile, as it did before roles existed.
- **A name that is no row: the builder**, with a plan check warning (see below). That covers a role you
  have since removed, and one of the fixed jobs such as `reviewer` or `planner`, which is not a build
  role.
- A card for a task on a role goes to that role's carrier profile. The plan-level `builder_model:` and
  `builder_provider:` pins belong to the builder, so another role runs its own profile's model unless the
  node's `model::` pins one.
- Only builder work has a role. A task that is not builder work — `who:: you`, `who:: agent`,
  `who:: researcher`, or a `kind::` of decision, gate, milestone or research — ignores `role::`.

## What the plan check says

`plangraph check <plan>` reports two warnings, both read through the same role resolution the send uses,
so the check and the send cannot disagree:

- **`unknown-role`** — the task names a role no row has. The message names the role and says the task is
  built by the builder, so you can see the plan is not doing what it says. Add the role, or point the
  task at one that exists.
- **`role-too-big`** — the task's `size::` is above the role's `max_size` (`XS < S < M < L < XL`), so
  sending the card would refuse it. Split the task, or raise the role's max size.

Only a task that writes a `role::` line is judged, and a name nobody has gets `unknown-role` alone: its
size is judged once the role exists. A plan that uses no roles produces exactly the checks it produced
before roles existed.

## Per-role caps at send time

Both caps are read from the role row as it is now, for a ready task that names the role:

- **`parallel`** — a ready task is skipped this tick while its role already has that many cards in
  flight. It is only waiting its turn: a later tick sends it once one of those cards finishes, so nothing
  is raised for you and no reason is written to the journal.
- **`max_size`** — a task above its role's max size is never sent. It is held, with the reason you read on
  the card: `size M above role designer max S`.

The plan's own limits still apply on top — how many of the plan's tasks may build at once, and the plan's
`max_size::` — and a task that names no role keeps exactly the sending it had before roles existed.

## The snapshot at send time

When a card is created, the journal's `card.dispatched` entry records the role the card went out on:
`task_role` (the role's name) and `role_snapshot` (the row's fields at that moment).

Everything afterwards reads that snapshot, never the live rows: a cap counts a running card against the
role it was sent on, a rework goes back to that role's carrier profile, and the ledger groups the card by
its `task_role`. So editing or removing a role never re-routes a card that is already in flight — the
change applies to the next task you send.

A review card is not a role's build, and a card sent before roles existed carries no snapshot: both read
as builder work.

## The reroute after two rounds

A card that fails two review rounds on one role is moved to another one by the lead.

**Which role.** A row whose carrier profile is not the profile that just failed the task; whose
`max_size` is at least the task's size; and that would not be reviewed by the profile carrying it — one
reviewer reviews every role's work, so such a row would sign off its own work. The builder comes first
when the failing role is not the builder, then the other rows in the order the table holds them.

**How.** Under `autonomy: auto` the lead applies the `role::` edit itself and records the move in the
journal, with both role names. Otherwise — autonomy `off` or `shadow`, and `auto` when a gate fires — it
proposes the move and holds the card until you decide; while that is open the card cannot go back to the
role that just failed it twice.

**After the move.** The task is sent fresh: a new `card.dispatched` freezes the new role's snapshot, and
the new role's round count starts at zero. With no row to move to, the card is held for you:
`failed 2 rounds on <role>, no other role fits`.

## Billing kinds and dollar limits

A profile's kind is read from its Hermes config, from the **configured** primary provider and never from
its sessions: a subscription profile that fell back to a paid provider once is still a subscription
profile. Four kinds:

- **`per_call`** — anything else that names a provider: every call is paid for.
- **`subscription`** — the provider name says so (it contains `subscription`, or it is a sign-in provider
  such as `openai-codex`).
- **`local`** — the provider's address is localhost, a loopback address or a private address.
- **`unknown`** — no profile, no config, or no provider named. No dollars are shown and no dollar limit
  applies.

A role may override the guess with its own `billing` field; `auto` takes the carrier profile's kind.

The roles table shows the carrier profile's kind and its fallbacks (the profile's `fallback_providers`,
read-only: they live in the Hermes profile, not here). A profile **may bill** when its primary provider
or any of its fallbacks is per call, because a subscription profile with a paid fallback can cost money
once its window is spent. The dollar-limit field appears only on a row that may bill; other rows say
`time and tokens`.

Dollar figures apply only to work billed per call. A row that may bill also carries a `dollar_limit`: a
spend cap for one task, above 0, stored on the row and shown in the table. Nothing enforces it in this
release — the stop-and-hold that would act on it is not built yet — so a stored limit does not stop or
hold a task.

The session, not the profile, decides what a run cost, so a fallback run on a subscription profile is
counted as the per-call work it really was.

## The ledger by role

`plangraph ledger <plan>` (add `--json` for the raw report) ends with a **By task role** block: the
plan's build cards grouped by the `task_role` their dispatch froze.

- One line per role: rounds, worker time, tokens, and cost — `no per-call cost` rather than `$0.00` when
  none of the role's runs was billed per call, which would otherwise read as free work.
- `fallback_runs` counts the role's runs that fell back to a paid provider.
- **Local share** is the share of the grouped worker time that ran on local billing, with rate-limit
  waits excluded.
- Work sent before roles existed is one `builder` row, and review runs are not build work, so they are
  left out.

The per-role block above it totals every worker run — builds, reviews, reworks, retries — and keys on the
run kind, not the task role. Both blocks are read-only.

## The fixed roles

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

### The escalation triggers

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

### Planner: `planner`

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

### Critic: the reviewer role

**Input.** The plan, once, before dispatch. `plangraph critique` uses the plan's `critic:` profile, else
the Reviewer in Settings > Who does what.

**Output.** Findings only, each with the source line or evidence it rests on. No edits.

**Must refuse.** A second pass or long-running work (one bounded pass, hard turn cap); rewriting the plan
or running its tasks; a finding it cannot point at.

**Escalates.** A finding in a named area is forwarded marked as such; risk floors visible in the plan are
surfaced, not buried.

**Lessons.** Fed by whether its findings were accepted or rejected (`plangraph lessons scan`). You accept
each one.

### Builder: `builder`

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

### Reviewer: `reviewer`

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

### Where lessons go

- Worker reports may end with `LESSON:` lines; the lead keeps or drops them, and the kept ones go into the
  repo's `.plangraph/notes.md` (under 2 KB, committed).
- Card-level candidates (red verify output, review verdicts, your notes) are scanned by
  `plangraph lessons scan` and accepted into the role's lessons skill with `plangraph lessons accept`.
