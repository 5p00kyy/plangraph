# The plan format

A plan is a plain markdown file. Headings are tasks, `key:: value` lines are fields.

```markdown
---
type: plan
repo: ~/projects/example         # turns on git + code-graph overlays
test: python3 -m pytest -q       # your suite: lets verify measure it (see "Tests and the gate")
notify: telegram                 # where the factory messages you when a task needs you (see "Messages when a task needs you")
---
# Plan title
Goal paragraph.

## Build                          (H2 = node; H3+ = its children, i.e. the zoomed-in graph)
needs:: design                    (dependencies; apply to every child)
code:: src/api.py, src/ui/        (file/dir anchors in repo)
accept:: endpoints return 200     (repeatable; a worker's definition of done)
accept:: you: restart feels right (only the owner can check this: it sends the task to the owner as a "your check")
size:: S|M|L|XL
kind:: task|decision|milestone|gate|risk|research
type:: feat|fix|docs|test|chore|refactor   (names the task's branch: <type>/<task id>, e.g. fix/landing-lock)
status:: idea|next|active|review|blocked|done|dropped
owner:: you                       (only you, me or owner keeps the task from a builder; no other name does. On a decision or gate, another name takes it off your list. check warns about a name that is no Hermes profile or role)
card:: t_1234abcd                 (Kanban card: live status overlay)
branch:: feature/x                (git: ahead/behind/merged overlay)
plan:: [[Sub plan]]               (children continue in another file)
id:: stable-id                    (pinned automatically on rename/link)
```

Every field is optional, but a plan whose tasks change code should have `test:` (next section). A plain outline of headings is already a valid plan — the example in `~/plangraph/first-plan.md` is a complete one to adapt.

## The task's type: `type::`

`type::` says what kind of change a task is. It names the task's branch, `<type>/<task id>`, the way a person names one: `fix/landing-lock`, `feat/role-registry`, `docs/roles`. These are the six types the factory knows:

| Value | For |
|---|---|
| `feat` | new behaviour |
| `fix` | a bug fix |
| `docs` | documentation only |
| `test` | tests only |
| `chore` | housekeeping with no behaviour change |
| `refactor` | the same behaviour, reshaped |

Without the line the type is guessed from the task, in this order:

1. all its `code::` files are under `docs/` or end in `.md` — `docs`;
2. all its `code::` files are under `tests/` — `test`;
3. a title that opens with Fix, Stop, Never, No or "Do not" — `fix` (the way a person would read it);
4. anything else — `feat`.

A `type::` naming none of the six is ignored and the guess stands, so a typo never stops a send. `plangraph check` does not flag a bad `type::`; the branch name is where a mistake shows. The name is cut once, when the task is first sent, and written to the journal, so a rework of the same task reuses it and an open pull request keeps its name. A name the repository already holds gets `-2`, `-3`, ... appended, so two plans may share a task id.

## Messages when a task needs you: `notify:`

When a task stops for you — held, a failed landing check, a pull request closed or red — the factory sends one message through Hermes, once per stuck task. `notify:` in the plan frontmatter picks where it goes: a platform (`telegram`) or one of its channels (`discord:#ops`, `telegram:123`, ...). A plan whose `notify:` line is absent or blank uses the `notify.target` setting instead; with neither set, the message goes to the Hermes home channel, and a plan's first message there says so and where to change it. A plan's own `notify:` line wins over the setting.

| Value | What the factory does |
|---|---|
| a channel: `telegram`, `discord:#ops`, `telegram:123`, ... | Sends the message there instead of the home channel. |
| absent, or blank | Uses the `notify.target` setting; if that is blank too, the home channel. |
| `notify: off` (also `none` or `false`, any case, or a real YAML `false`) | Sends nothing. The skip is written to the journal once per stuck task (`factory.notify_skipped`), so two checks over the same stuck task leave one line. |

`notify.target` (Settings > General, or `plangraph config set notify.target off`) is the default for every plan: a channel like `telegram` or `discord:#ops`, or `off` to turn the factory's messages off for every plan at once. An empty setting means the home channel. Turning the messages off changes nothing else: the task is still held for you and the journal still records it — only the message is not sent.

## Sending on its own: `autosend:`

`autosend:` is a plan frontmatter switch. It only matters when the plan runs with `autonomy: auto`; with any other autonomy the factory never sends a task by itself.

| Value | What the factory does |
|---|---|
| absent, or `true` | Sends ready tasks that have no ticket yet each time it checks the plan (a plan with `flow: lane` sends all of them; the older flow sends the next round when nothing is in flight). It needs `board:` and `assignee:` on the plan. |
| `false` (also `no`, `0`) | Sends nothing by itself. Tasks are sent only when you press Send (or run `plangraph dispatch --go`). The factory still builds, checks, reviews and lands what was sent. |

`plangraph new` and New plan write `autosend: false`, so a freshly drafted plan sends nothing until you say so. The first Send in the web UI is that say-so: the dialog has a tick, "Keep going: send the rest of this plan as tasks become ready", on by default, which writes `autosend: true`. Under "Ready for builders" on Home, "Let the factory send these" switches it on or off later. Both write the same edit (`meta` op, field `autosend`), and you can change it by hand in the frontmatter or with `plangraph apply`. `autosend` is one of the plan's own switches, so an edit made by an agent is held as a proposal for you to accept; the web UI accepts it for you because the click is yours.

## Landing through pull requests: `land:`

A plan with `workspace: worktrees:<base>` and `commit_on_accept: true` lands each finished task on `<base>`. By default (`land: merge`, or the line absent) the factory merges the task's branch into `<base>` itself. A repository whose `<base>` only takes pull requests (a GitHub ruleset or branch protection with required checks) needs `land: pr` instead:

1. When the reviewer approves and the checks pass, the factory commits the task's files on its own branch, pushes that branch to `origin` and opens a pull request into `<base>`. The task is not done yet; it shows "pull request #N is open".

   The builder writes the commit message and the pull request: its hand-off ends with a `COMMIT:` block (an imperative subject, then two to four sentences on what changed and why) and a `TESTING:` paragraph (which tests prove it, or "Docs only."). The pull request's title is the subject and its description is the body followed by the testing paragraph; the squash commit gets the subject and body. plangraph never rewrites those words. A missing or thin message, or one carrying task ids, risk tiers, model names or local paths, is refused at hand-off with the reason, so the builder fixes it in the same session, and no pull request is ever opened without a real description. Nothing else is posted on the pull request; its checks are the public record.

   The house style is in Settings > factory: `writing.no_dashes` (refuse a dash used as punctuation: em dashes, en dashes outside number ranges and spaced hyphens mid-sentence; list bullets and hyphenated words pass; on by default), `writing.avoid` (words a message may not use; empty for none) and `writing.examples` (how many of the repository's own recent commits each task shows the builder as examples, 2 by default).
2. On each later check it reads the pull request. While its checks run it waits. A branch that fell behind `<base>` is brought up to date. When the checks are green and GitHub says it can merge, the factory squash-merges it.
3. Once merged (by the factory or by you), the local `<base>` is fast-forwarded from `origin`, the task is marked done and the next tasks are cut from the new tip.

Red checks, a conflict or a pull request closed without merging stop the task for you once; push a fix to the pull request and the next check picks it up. Accepting a task by hand (`plangraph accept` or the Accept button) goes through the same pull request: it opens one when there is none and ticks the task done only once the pull request has merged. Undo cannot revert a pull-request landing locally: use the Revert button on the pull request, then reopen the task. `land: pr` needs the GitHub CLI (`gh`) signed in with push access, and `origin` pointing at GitHub.

## Tests and the gate

When a builder hands a task over, `plangraph verify` runs the task's `accept:: run:` lines and checks what the builder touched. Changing an existing test file counts as **tampering** and the hand-off is refused (`tamper_undeclared_edit`), unless verify can prove the suite still holds. That proof needs a measured suite run, which needs the plan's `test:` line. These are the keys:

| Key | Where | What it does |
|---|---|---|
| `test: <command>` | plan frontmatter | Your whole suite (`python3 -m pytest -q`, `python3 -m unittest discover -s tests`, `npm test`, `cargo test`). verify runs it before and after the builder's change (only the tests near the change at hand-off; the whole suite when the task lands). Without it nothing is measured and any edit to an existing test file is refused. When this is a pytest command and the task edits an existing JavaScript or TypeScript test, verify also runs `npm test` in the nearest folder above it whose `package.json` has a `test` script, before and after the change. That result decides about the web test, not the Python one; the Python run decides only when no folder above the test has a `test` script in the base or after the change. When the task changes or removes what `npm test` runs for the test (its `test`, `pretest` or `posttest` script, or which manifest is nearest), the edit stays held. |
| `test_timeout: <seconds>` | plan frontmatter | How long the `test:` suite may run before it is stopped (default 300). Raise it when your full suite takes longer than five minutes: a suite that is cut off counts as failing, and the task is held with "tests stopped after the N s limit". |
| `code:: src/x.py, tests/test_x.py` | task | List the test file the task extends next to the source file. A task may only change files it lists (or creates). With `test:` set, **adding** tests to a listed existing test file is accepted when the suite is green, nothing was removed or skipped and the passing count did not drop. When the file only gained code (no line deleted, no existing test changed or defined twice) the work still lands by itself under `autonomy: auto`, with the reason "added tests only, no existing line changed". In a Python file an existing top-level import may also gain names (`from m import a` -> `from m import a, b`) as long as the new names do not rebind anything the file already uses; the reason then reads "added tests and widened an import". An edit to a line that was already there waits for you. |
| `changes_tests:: tests/test_x.py` | task | For a task that **rewrites, renames or removes** tests on purpose (it also needs `test:` and the file in `code::`). The declaration holds only while the suite stays green. |

So the usual task, "add a function and a test for it in the existing test file", needs exactly `test:` in the frontmatter and the test file in the task's `code::`. A task that only creates a new test file needs neither. `plangraph check` and `plangraph hermes doctor` warn (`no-test-line`) when a plan has code tasks and no `test:`. `plangraph new` writes `test:` for you from the repo's runner when it can tell which one it is.

```markdown
---
type: plan
repo: ~/src/hello
test: python3 -m unittest discover -s tests
---
# Hello

## Add farewell
id:: add-farewell
code:: hello.py, tests/test_hello.py
accept:: run: python3 -m unittest discover -s tests
Add `farewell(name)` returning `"bye <name>"`, and a test for it in `tests/test_hello.py`.
```

## What plangraph computes

- **Lifted dependencies.** `needs:: X` on a parent applies to all its leaves. A need on a parent means all of that parent's leaves.
- **Readiness and rollups.** Effective status of every node, with progress by count and by size weight.
- **Critical path and slack.** Computed over the size-weighted leaf DAG.
- **Clashes.** Two open leaves that are not ordered relative to each other and share code anchors are a *hard* clash and are never scheduled in the same wave. Overlap through the import/call graph that graphify (the code-map tool installed with plangraph) builds is a *soft* clash: reported, not blocking.
- **Dispatch waves.** Dependency-ready leaves are list-scheduled by longest remaining chain, with a cap of four per wave.
- **Health checks.** Cycles, dangling needs, missing acceptance, oversized leaves, decisions without an owner, decisions that bottleneck downstream work, large nodes on the critical path, active nodes with no card or branch, parents marked done while they still have open children, missing anchors, and live collisions.
- **Drift.** The card is done but the plan isn't (or the reverse), a branch is merged but its node is still open, code under a node's anchors has changed since the plan was edited, or an anchor no longer exists.
- **Effects of an edit.** Every edit can be dry-run first. The dry run shows the diff plus what the edit disturbs: status changes, newly ready and no-longer-ready nodes, the critical path and its weight before and after, the wave count, and checks that appear or clear.
