# Delegation: briefs, dispatch, builders and checks

How a plan's tasks reach builder agents, how the results are checked, and how the factory lands them.

## Briefs, dispatch and proposals

- `plangraph brief <plan> <node>` builds a worker brief: goal, done-when, what the node builds on, binding decisions, the files it owns, callers to keep working (from the code map that graphify, installed with plangraph, builds), files other open work owns, rules, stop conditions and a report format.
- `plangraph dispatch <plan> --board B --assignee builder [--wave N | --node X] [--go] [--release]` creates one Kanban card per leaf. Each card's body is the brief, its parents mirror the plan's dependencies, and it gets an idempotency key per node. Card ids are written back as `card::`. The command is a dry run by default, and cards are created *held* (blocked) unless you pass `--release`. Decisions, gates, milestones, nodes already done or active, and nodes without `accept::` are skipped.
- `plangraph suggest <plan> <node>` asks the plan's Hermes planner profile (`planner:` in the frontmatter, else `planner`; create it with `plangraph hermes setup`) for a breakdown. One call, `hermes -p <planner> chat --query-file`, with the plan, the repo's files and the op rules; the answer must be a JSON list of plangraph ops. It is parsed, dry-run on the plan, screened (no status edits, no edits to done nodes, no new file overlaps with open tasks, no empty `needs::`) and sent back once with the problems if any. It returns the ops, a diff and any leftover problems and never writes anything; the CLI and MCP tool also keep the draft as a proposal.
- Proposals: an edit that reopens finished work, crosses into another plan or comes from a model draft is not written by `plangraph apply --write`, `add --write`, `plan_apply`, `plan_add` or `POST /api/apply`; it is held (`held as proposal p1: <why>`, HTTP 202) and decided with `plangraph proposals <plan>` / `plangraph proposal <plan> <id> [--accept [--override] | --drop REASON | --redraft]` or `GET /api/proposals`, `GET /api/proposal`, `POST /api/proposal/{accept,drop,redraft}`. Marking a node done is never held.

## Checking the result

`plangraph see <plan> [--node id] [--out dir]` serves the plan's `preview:` file from its `repo:` on a temporary local port, loads it in headless Chromium at desktop (1440x900) and a Pixel-class phone (412x915 CSS px, scale 3, touch), and writes `desktop.png`, `phone.png` and `facts.json` (default: a new folder under `$TMPDIR`), then prints the paths and the numbers. It takes a few seconds. Facts per viewport: viewport size, the main canvas (or largest element) box and its intrinsic size, page and console errors, whether a `contextmenu` event on it is cancelled, `touch-action` / `user-select` / `-webkit-touch-callout`, page scroll size, and visibility of any selectors asked for. With `--node`, that node's `screen:` lines are judged too.

An app that links absolute paths (`/app.css`, `/app.js`) and lives in a sub-folder needs `preview_root: web` in the frontmatter: that folder is served as `/` and `preview:` is read relative to it (`preview: index.html`; the repo-relative `web/index.html` still works). The same hidden-file and escape rules apply to the folder. `preview_query: ?fixtures=1` is appended to the page URL (for demo data or a debug switch). Every URL the page asked for that answered 404 is listed as `notFound` in `facts.json`, on a `404:` line of the `see` output, and after any failing `screen:` message, so a broken preview says why.

`accept:: screen: <check> [@phone|@desktop]` lines are judged by the verifier from those facts (one browser run per verification; no suffix means both viewports):

- `fills-viewport`: the main element covers at least 98% of the screen.
- `no-stretch`: displayed aspect ratio is within 2% of the canvas's intrinsic aspect ratio.
- `no-bars`: no uncovered band wider than 2% at the top, bottom, left or right.
- `no-page-errors`: no page errors or console errors.
- `long-press-prevented`: a contextmenu event on the main element is cancelled and `user-select` is `none`.
- `element-visible <selector>`: the selector matches something visible.

A failure says what was measured and what was expected, e.g. `phone: the canvas #game is drawn 412x915 (aspect 0.450) from 640x480 (aspect 1.333): 66.2% stretched, expected within 2%`. Unknown check names fail, and so does a `screen:` line in a plan with no `preview:`. If Node, Playwright or Chromium is missing the line reports `could not run` (red, never a pass). The browser part is `plangraph/see.mjs`; it finds Playwright via `$PLANGRAPH_PW_ROOT` (a folder whose `node_modules` has it), a sibling `web/` folder in a source checkout, or the working directory. See [Screen checks](../README.md#screen-checks-need-node-and-playwright) for the setup. plangraph does not install Node or Playwright.

In an `autonomy: auto` plan, dispatch refuses a leaf a builder cannot finish in one sitting: size L or bigger, more than 3 `code::` files, or no `run:`/`test:`/`file:`/`screen:` accept line ("Too big for one builder sitting: split it first"). The refusal shows in dispatch's errors and as a needs-you item ("Split X before it can be built"). Raise or lower the limits with `max_size:` and `max_files:` in the frontmatter (or on one node); `plangraph dispatch --force` (lead agent, by hand) sends anyway.

Accept lines are `run:`, `test:`, `file:` or `screen:` (a machine runs them), `you:` (only the owner can check it; it caps the task at tier T2 and shows on the owner's card), or plain prose. Plain prose is a note for the reviewer: no machine runs it and the owner is not asked, and `plangraph check` warns "a check no machine runs: make it run:/screen:, or mark it you:". Plans written before this can set `legacy_manual: true` in the frontmatter to keep the old rule (every prose line is the owner's).

When the owner presses Send back with a note, a lead card (reviewer profile) reads the note, the accept lines, the last build report and its screenshots, restates the problem in one sentence, adds 1-3 failing `ADD-CHECK:` lines and lists numbered fixes. The loop appends the checks and sends the fixes to a builder; the task cannot return to the owner until every check, including the added ones, passes. That lead card does not count toward `lead_rounds:`. With `autonomy: off` there is no loop, so the note goes straight to a builder.

## Lane flow

A plan can set `flow: lane` in its frontmatter: then every task lives on ONE Kanban card for its whole life, and work
moves through review without hand-dispatching. `plangraph dispatch` creates one card per task and its body names the
reviewer. The builder works it and hands off with `kanban_request_review`; the `plangraph-gate` plugin runs the task's
checks on that call and vetoes the hand-off while they fail, so a red check never reaches the reviewer. The plan's
`reviewer:` profile then approves or asks for changes on the same card, and the factory lands approved work: it re-runs
the checks on the exact worktree state, then merges and marks the node `status:: done` (in an `autonomy: auto` plan;
`shadow` decides but never lands or sends).

Frontmatter keys the flow reads:

- `flow: lane` — turns the flow on. Without it a task is sent the old way, one card per round.
- `reviewer: <profile>` — who reviews every task. Required, and it must not be the builder profile.
- `max_rounds: N` (default 2) — once the reviewer has asked for changes more than `N` times, the card is blocked for the owner.

Pausing is two levels deep:

- `plangraph factory pause <plan>` — stop sending new work; running tasks finish.
- `plangraph factory pause <plan> --now` — also park running tasks and stop their builders (lane plans only).
- `plangraph factory resume <plan>` — let the plan send again; parked tasks are unblocked.

`plangraph hermes setup --preset local|cheap-api|subscription` creates the builder / reviewer / planner profiles, their
skills and the gate plugin a lane plan needs; add `--apply` to make the changes (the default is a dry run).
