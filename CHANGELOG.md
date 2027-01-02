# Changelog

All notable changes to plangraph are recorded here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project uses
[Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added
- **Two people on one plan.** `plangraph share <plan>` puts a plan on a new `plan` branch of its repository holding only `PLAN.md`, and the other person runs `plangraph open owner/repo` to get it as `Shared/<repo>.md`. `plangraph take` writes who has a task, shows the commands it will run, and keeps the other person's plangraph from offering or starting it. Settings and cards that belong to one machine stay there, and every change goes to the shared plan as one commit. See docs/shared-plans.md.

### Fixed
- Applying the same `add` ops twice no longer adds copies as `alpha-2`, `beta-2` and so on. When a task to add names the same id, or has a title that differs only in case or surrounding spaces, as a task already under the same parent, the dry run and the write both say plainly that it is already there and add nothing. A task with the same title under a different parent still adds, and so does a new task that takes the name a renamed task used to have.
- On a phone, the graph now says "Drag sideways to see the rest" beside it when the graph runs past the screen edge. Before, an expanded section's graph ran past the edge with only a fade to hint at the rest. The graph's content and the desktop layout are unchanged.
- `plangraph apply` with an `add` whose `after` node lives in a different file from the one the new task lands in (for example, a task under a `plan::` holder, after a node in the parent plan) is now refused with an error naming the node and both files, and writes nothing. Before, the task was written at a line number taken from the other file, so it could land in the middle of that file with no error. An `after` in the same file still lands after its node.
- An existing empty plans folder that you chose with PLANGRAPH_VAULT or in Settings now gets the example `first-plan.md` on first run, as the default folder does, so `list` and `check` show it. Before, it stayed empty and `list` said No plans. A chosen folder that does not exist is still never created, and one that already has files is left alone.
- Setting a task field to a value with a newline or carriage return is now refused by name instead of writing stray `key::` lines that read back as fields nobody set. Before, a `status` value like `next` plus a `needs::` line set the task to both `next` and `done` and gave it a need. `prepared::` and `you_do::` still split on line breaks on purpose, and normal values are unchanged.
- `plangraph gaps` now tells you to set `repo:` in a plan's frontmatter, not `repo::`, and a `repo::` line in the frontmatter is reported as the wrong form with the path shown clean. Before, the advice named the per-task form, and `repo:: ~/src/hello` in the frontmatter was read as the path `: ~/src/hello`. A per-task `repo::` line still works.
- On a phone-sized screen the first-open Getting started dialog keeps Skip for now and Check again in a footer pinned at the bottom of the dialog, so they are on screen without scrolling. Before, the steps scrolled and the buttons sat below the fold. The list still scrolls, and Settings > Getting started is unchanged.
- `plangraph add` now says what its parent argument is: `--help` gives the parent line as a node id to add under, with `root` for a top-level task, and an empty parent error says to use `root` for a top-level task instead of only `No node ''`. The README cheatsheet row for `add` names `root` too. `root` still works and dry run is still the default.
- A rename, add or split with a title containing a newline or carriage return, or a description with a line the plan parser would read as a heading or a `key::` field, is now refused and leaves the file unchanged, instead of writing extra headings and fields into the plan. Put such a line in a fenced code block instead. A description whose fence is left open at its end is refused too, instead of swallowing every task below it when the plan is read back. Plain prose descriptions and closed fenced blocks are unchanged.
- `plangraph list` on an empty plans folder now names `plangraph new` and the bundled example plan, not `plan_create`.
- The CLI cheatsheet dispatch row no longer says the default board is `default`: `plangraph dispatch` requires both `--board` and `--assignee`, and the row now says so and says new plans copy the `plans.board` setting (`default` unless changed) into their board line, while dispatch does not read the setting, only `--board`.
- The first build section now tells someone without Hermes to copy `first-plan.md` from their plans folder instead of `examples/first-plan.md`, which a wheel install does not have at that path: the example is packaged inside `plangraph/examples/` instead.
- The plan format and the branch naming docs no longer say `plangraph check` flags a bad `type::`: it does not, so a typo like `featue` passes `check` and only shows in the branch name, which falls back to the guess. Behaviour is unchanged.
- web/README.md no longer says the web page uses system fonts only. It names the bundled `@fontsource` fonts, IBM Plex Sans and JetBrains Mono, which the page already used. The bundled fonts and package.json are unchanged.
- The README now links `docs/look-check.md` from its Documentation list and names `look:` in the Checks step, where it scores screenshots the task left against a fixed rubric. Before, the page was linked from no file and the accept-line text named no `look:` line, so a reader following the README could not find how look checks work.
- On a phone, a plan group or factory lane heading scrolled to the bottom edge no longer sits under the round New plan +, so its fold arrow and count can be tapped. Before, the arrow (and part of the count) was covered by the + and a tap opened New plan instead.
- The plan page no longer counts a ready task twice on a phone: tasks of yours that the server would hold were shown under Yours to do and again under Ready, but held back, so the headings added up past the number of tasks. Each task now sits under one heading, and a builder task the server holds still appears once under Ready, but held back.
- On a phone, a group like "Yours to do" now lists every task instead of stopping at six and saying the rest are in the outline, which a phone does not have. The list scrolls. On desktop the first six and the outline sentence are unchanged.
- `plangraph check` now warns `[warning] no tasks in this file` (and still exits 0) on a plan with frontmatter and no tasks, instead of printing `Clean.`. Before, a file saved over by mistake looked like a finished plan. Plans with one or more tasks are unchanged.
- A task whose `needs::` names a task that does not exist is no longer handed out as ready. Before, `plangraph next` listed it under "Ready now" and in the first wave, and the plan page put it under "Yours to do", even though `plangraph check` called the `needs::` line an error. It now stays out of both and of the waves, `next` says in one line which task is held and why, and dispatch refuses it by name. The task still shows in the web view, waiting, with the error beside it. Fix the `needs::` line and it is ready again.
- `plangraph new` on a machine without Hermes Agent now says drafting a plan needs Hermes Agent and to copy the example plan and edit it, and where to find it. Before, it told the user to run the command again, and a second run failed the same way. It still exits 1 and writes no plan file.
- An empty plan now says "No tasks yet. Add the first one." and shows one labelled "Add a task" control. Before it said "Nothing to do right now. Open a task to see what it is waiting for." beside a 0/0 count, with a second, unlabelled plus for starting a new plan. Plans that already have tasks are unchanged. Starting a new plan from a goal is still reachable from an empty plan: as the labelled "New plan" button in the desktop header, and on the phone as the round + on every tab but This plan, where the labelled "Add a task" is the one add control.
- On a phone, section heading counts (Ready, but held back and the like, and the Home headings such as Needs you) now sit directly behind the heading words, on the left, so the round + button can never cover one however far the page is scrolled, even when a long plan title fills its heading. The fold arrows stay at the right edge, the button is in the same place and does the same thing, and the desktop layout is unchanged.
- `plangraph check` now exits 1 when it prints an `[error]`, so a script or CI run that checks the exit code stops on a broken plan. Before it always exited 0, even with errors printed. Warnings and hints alone still exit 0, and the text it prints is unchanged.
- A task that needs itself, or the section it is in, is no longer handed out as ready. Before, `plangraph next` listed it under "Ready now" and in the first wave even though `plangraph check` called the `needs::` line an error. It now stays out of both, `next` says in one line which task is held and why, and dispatch refuses it by name as well as by wave. The task still shows in the web view, waiting, with the error beside it. A section that needs itself holds all its tasks. Fix the `needs::` line and they are ready again.
- A task that broke a different test than the one already failing is now stopped, even when the number of failures is the same. Before, the checks compared only how many tests failed before and after, so a task could break another test while an old failure was fixed and still land. plangraph now compares the test files that fail with the ones that failed in the baseline, names the new files, and treats a newly failing file as a regression whatever the count. A baseline recorded when the task was sent has counts only, so when the suite is red and the count is no higher, the base commit is measured for the failing files; when that cannot be measured, the count rule still decides. When the baseline's failing files are known and the suite command can be narrowed to files, the rerun for flaky tests runs on the newly failing files alone, and a file that passes on it comes off the count; older failures stay under the count rule. When they are not known, every failing file is rerun as before. When the command cannot be narrowed, the whole suite is rerun and a new file counts as cleared when that rerun, which reports a failure count and the failing files, no longer lists it. When the per-file failure counts do not add up to the failure count, the files the rerun left out are measured again for the count they leave. This compares files, so a different test in a file that already failed is still not seen.
- The plan check no longer warns that a task has more files than a builder handles when the plan or the task raises `max_files`, and the warning names the limit that applies.
- Someone running a test version, such as 0.5.0rc1, is offered the finished 0.5.0. `plangraph update` used to treat the two as the same.
- A new plan whose draft is left with only a warning is now kept as a proposal with the warning on it. Before, a warning was treated like an error, and the draft was deleted with nothing kept.
- A task can now change an existing JavaScript or TypeScript test in a plan whose `test:` is pytest. Before, the checks at hand-off ran only Python tests, so the edit was refused as tampering; when the task also changed Python, a removed web test could pass on the green Python run. plangraph now runs `npm test` in the nearest package with a `test` script, before and after the change, and that result speaks for the web test; when no package has a `test` script the plan's own suite still does. A web test edit stays held when the task changes or removes what `npm test` runs for it: its `test`, `pretest` or `posttest` script, or which manifest is nearest.
- The plan check no longer warns that no task owns a script named in an `accept:: run:` line when the script already exists in the repository. Running a script does not change it. A file named in a run line now counts only when it is a test file or does not exist in the repository; `test:` and `file:` lines still count, and when the repository cannot be read the check behaves as before.
- A new plan's draft no longer reads a project's notes because the goal shares a longer word with its name. A project now counts as named only when every word of its name, short words and numbers included, is in the goal. Generic words like `plan` still do not count, and a name made only of generic words or words like `it` is never named.

## [0.4.1] - 2026-12-26

Fixes for plans that run by themselves: a stopped task now reaches you, finished work lands in more cases, and a check or chat that runs out of time stops everything it started. Plans from 0.4 need no edits and open unchanged.

### Fixed
- A task with the same name as one of its own files is no longer stopped for writing that name. A task called `sign-in` that owns `src/sign-in/route.ts` failed its checks for importing the file or routing to it, however good the work was.
- You now get a message when a task stops and needs you on any plan that runs by itself. Before, only plans with `flow: lane` sent one; on every other plan a stopped task waited without a word.
- When you haven't picked a place for these messages, the first one a plan sends says why it came to that chat and where to change it.
- A check stopped for running too long now takes everything it started with it. A web server left behind by a stopped browser test kept running, and the next check then failed because the server was already there. The same now holds when a builder's checks run out of time at hand-off, and when you stop the agent in the chat panel or it reaches its time limit.
- Work a reviewer had approved after running the tests no longer waits for you because its summary didn't mention the command. On plans with `flow: lane`, plangraph now also looks at what the reviewer ran.
- Finished work now lands when the branch a plan builds on isn't checked out anywhere. Before, the first task that finished after another one had landed was refused, and everything waiting on it stopped.
- Two plans that build on different branches of one project each keep their own code map. They used to replace each other's, so the map was rebuilt over and over and kept showing as out of date.
- When finished work can't land because of uncommitted changes, the message now says so first. With a long folder path that part used to be cut off.
- A task that changes an existing JavaScript or TypeScript test can now be handed over. Before, it was always refused, even with `changes_tests::`, because only Python tests were run at hand-off. The plan's whole `test:` suite now runs for those tasks.

### Upgrading
Plans from 0.4 open unchanged. Run `plangraph update` to install 0.4.1. On a pipx install it also re-runs `plangraph hermes setup` with your last choices, which refreshes the builder profile's own copy of the check that runs at hand-off; the fix for stopping everything a timed-out hand-off check started is in that copy. If `plangraph update` gives you commands to run by hand (a source checkout or a plain `pip` install), run `plangraph hermes setup --preset <same preset> --apply` after reinstalling, because that path does not run setup for you. `plangraph hermes doctor` warns when that copy is older than the plangraph you run.

## [0.4.0] - 2026-12-14

Roles let you choose which agent takes which kind of work: a cheap model for routine code, a stronger one for design, a local one for anything private, each with its own limits. This release also makes everything plangraph publishes on GitHub read like a person wrote it, and lets a repository keep its agent instructions current.

### Added
- **Roles.** Add them in Settings > Who does what > Roles: a name, a line saying what kind of work the role is for, the Hermes profile that does it, how many of its tasks may run at once, the largest task it takes and, for a profile billed per call, a dollar limit per task. A task picks its role with a `role::` line; without one it goes to the builder. Editing or removing a role affects tasks sent afterwards, never one already running. See docs/roles.md.
- **Tasks move after two failed reviews.** A task that fails review twice on one role moves to another. With `autonomy: auto` plangraph makes the change itself; otherwise it proposes the move and waits for you.
- **Spending limits.** A task on a role billed per call stops and waits for you when it reaches the role's dollar limit, with the amount spent in the reason.
- **The look check.** An `accept:: look:` line has a model that can see score a task's screenshots out of 10. Below the pass mark (7 by default) the task goes back with the problems listed, before a reviewer sees it. See docs/look-check.md.
- **A writing style for what plangraph publishes.** Commit messages and pull request descriptions that use a dash as punctuation, or a word from an avoid list, go back to the builder with the reason, and each task shows the builder a couple of the repository's recent commits to match. All three are settings (`writing.no_dashes`, `writing.avoid`, `writing.examples`), so a project with a different style can change or turn them off.

### Changed
- **Pull requests read like a person wrote them.** Each one says what changed, why, and which tests prove it, in the builder's own words, and the commit carries the same text. A missing or thin description, or one with internal ids, model names or local paths, is refused before anything is published. Plangraph no longer posts a summary comment on the pull request.
- **AGENTS.md stays current.** Every task may edit the repository's AGENTS.md, and the reviewer sends back a change that leaves one of its instructions wrong.
- Branches are named like `fix/landing-lock`, from the task's `type::` line or its files and title, instead of an internal id.
- `plangraph status` says why nothing is moving and names the task waiting on you; `plangraph next` ends with "Waiting on you: ...".
- `plangraph check` warns about unknown roles and tasks too large for their role, and catches stale decision ids as well as task ids.

### Fixed
- A merge that fails after review is reported to you with the reason, instead of the task sitting there silently.
- A newer build on the main branch is no longer overwritten by an older one when a task merges.
- Processes a stopped task left running are cleaned up, while a merge still in progress in that copy is left alone.
- Pausing stops new work only; finished tasks are still reviewed and merged.
- `notify: false` in a plan turns messages off, the same as `off`.
- `plangraph` no longer breaks when another program's `PYTHONPATH` leaks into its environment.

### Upgrading
Plans from 0.3 open unchanged. `role::` and `accept:: look:` are new and optional, and 0.3 ignores them, so a plan can be shared between both versions. Run `plangraph update`.

## [0.3.0] - 2026-12-13

Staying current gets easy: `plangraph update` moves you to the newest release the way you installed it, and the app can tell you when one is out. Work also flows with less noise, with one message per stuck task and the option to turn messages off.

### Added
- **`plangraph update`** installs the newest release using the method you installed with. A pipx install is reinstalled from the release's wheel, the agent profiles are set up again with the choices you made the first time, and the service is restarted if you run one. It finishes by printing the version now running. A clone or a plain pip install gets the exact commands to run instead.
- **`plangraph update --check`** tells you in one line whether a newer release is out. It asks GitHub at most once a day, and when you are offline it says so without failing.
- **An update notice in the app**, once Settings > General > Check for updates is on. It is off by default, so plangraph contacts GitHub only if you ask it to.
- **`plangraph hermes setup` remembers** the preset and profile names you chose, so an update can repeat them.
- **A warning when Hermes is older** than this version of plangraph expects. It never refuses to start.
- **An idle factory says why** it is idle: waiting on you, on a dependency, on a limit, or finished.
- **Messages can be turned off**, per plan with `notify: off` or for every plan with the `notify.target` setting (Settings > General).

### Changed
- **Comments that cite the plan are caught before review.** An added line that names a task id, or says which task owns a file, is reported before review so the code reads on its own.
- **One message per stuck task.** A task that is stuck or failed reaches you once through Hermes's home channel, not on every pass.
- **Landing by pull request runs less locally.** With `land: pr`, plangraph runs the task's own checks and the tests that touch the changed files; the pull request's checks run the whole suite.
- **Pausing only stops new work.** Finished tasks are still reviewed and merged while the factory is paused.

### Fixed
- A builder that is reading or running tests is no longer reported as stuck; the stall check counts its activity, not only its file writes.
- The command line no longer breaks when `PYTHONPATH` leaks in from another program's environment.
- A finished task is no longer counted twice, or missed after its card is archived.
- Private names and paths in a change are caught before review instead of at merge time.
- A task that is already done is no longer checked or announced again, and a check that could not start is reported as that, not as a regression.
- Uncommitted leftovers in a task's working copy, such as generated files, are handled before merging instead of stopping the task.
- Processes a finished task left running are ended, and a working copy is never removed while something is still running in it.
- Only one merge check runs per repository at a time, so two cannot trip over each other.
- `updates.check` and `notify.target` can be read and set with `plangraph config`, not only in the app.

### Upgrading
Plans written for 0.2 open unchanged. `notify: off` is a new optional value.

## [0.2.1] - 2026-12-09

A small fix release for projects that run their tests from their own virtualenv, plus a time limit for long test suites.

### Added
- **`test_timeout:` in a plan** sets how long the `test:` suite may run, in seconds (default 300). A suite cut off by the limit used to look like failing tests; it now says "tests stopped after the N s limit (set test_timeout: in the plan)".

### Fixed
- The full test run before merging works when the plan's `test:` line uses the repository's own virtualenv (`.venv/bin/python -m pytest`). The comparison run happened in a fresh copy without `.venv`, so it could not start and every task was held as a regression.
- The reason "added tests only, no existing line changed" now appears only when the change touched nothing but tests. A change that also edited code says "tests extended without changing an existing line" for its test file (#22).
- The "Answered ... Apply" bar stays above the map instead of sliding under the open task sheet, where on narrow windows it covered the next Decide button (#21).

### Upgrading
Plans from 0.2.0 open unchanged.

## [0.2.0] - 2026-12-09

Plangraph can now merge work through pull requests, for repositories whose main branch only accepts them.

### Added
- **`land: pr` merges finished work through pull requests.** Instead of merging locally, plangraph pushes each approved task's branch, opens a pull request, waits for its checks, squash-merges it when they pass, and only then marks the task done and starts the tasks waiting on it. Failing checks, a conflict or a closed pull request stop the task and tell you once. See "Landing through pull requests" in docs/plan-format.md.

### Fixed
- `plangraph node` (and the node action of the MCP plan tool) no longer crashes on a task whose files usually change together with another task's. The pair now reads `a.py + b.py`.

### Upgrading
Plans from 0.1 open unchanged. `land: pr` is a new optional line.

## [0.1.1] - 2026-12-09

Install steps now point at the latest release instead of `main`, along with a handful of fixes from the first day of use.

### Changed
- The README's install steps check out the latest release (`git clone --branch v<version> ...`) instead of whatever is on `main`, and the update steps in docs/hermes.md move to the newest release tag the same way.
- The reason shown for work that only adds tests no longer reads as if a risk limit was crossed. It now says, for example, "risk 37, but tests-only work lands without Accept".

### Fixed
- After you answer a decision, its task sheet closes, so the "Send N to builders" button shows straight away instead of only after you closed the sheet.
- Every rebuild of the code map after a merge is now recorded in the plan's history, not only failed ones, so you can tell whether the map was current when a later decision was made.
- **A Hermes gateway that is still starting is no longer reported as not running.** Settings and Getting started now say it is starting and check again by themselves. After about two minutes without an answer they suggest `hermes gateway restart` or `hermes logs gateway`.
- A task you have just sent no longer flashes up under Needs you as blocked while it waits to start.
- Opening any `#/settings/...` link in an open app now goes to Settings straight away.

### Upgrading
Plans from 0.1.0 open unchanged.

## [0.1.0] - 2026-12-08

The first public release. Plangraph turns a goal into a Markdown plan of tasks with dependencies and checks, shows it as a live graph, and hands ready tasks to AI builder agents, each in its own git worktree, with a separate reviewer before anything is merged.

### Added
- **Plans from a goal.** Describe what you want in a paragraph and plangraph drafts a Markdown plan: tasks, dependencies and a definition of done for each (`New plan` in the UI, `plangraph new` in a terminal). The plan stays a plain file you can edit anywhere.
- **A live dependency graph.** What is ready, what is stuck, the critical path, tasks that would clash on the same files, and dispatch waves of work that can safely run in parallel. `plangraph check` reports cycles, missing checks, oversized tasks and drift.
- **Builders in their own worktrees.** Ready tasks go to builder agents through [Hermes Agent](https://hermes-agent.nousresearch.com), each in its own git worktree, with a separate reviewer agent. Work lands only after its checks pass and review approves, and riskier work also waits for the owner's Accept.
- **Acceptance checks.** `accept::` lines can be shell commands, test runs, file checks, `screen:` checks that load the page in headless Chromium at desktop and phone size and measure it, or `you:` checks that come to the owner.
- **The factory.** A board of every task by stage (planned, building, checking, in review, landed, stopped), with stall detection and recovery, pause and resume (including stopping running builders), and a needs-you list for decisions, checks and stopped work.
- **Settings screen and `plangraph config`.** Choose which model each job uses, add a local or hosted model provider (keys go straight to Hermes and are never stored by plangraph), and set the plans folder, port and limits.
- **A plans folder.** Plans live in `~/plangraph` by default (created on first run with an example plan), or point plangraph at any folder of Markdown such as an Obsidian vault.
- **Surfaces.** Web UI (`plangraph serve`), CLI (`plangraph`), an MCP server (`plangraph-mcp`) and an HTTP API.
- `plangraph --version` and `GET /api/version`.
- **XDG Base Directory support.** plangraph honours `XDG_CONFIG_HOME` (settings, `agent.yaml`), `XDG_DATA_HOME` (journal, holdouts) and `XDG_STATE_HOME` (CI watcher state) when set to an absolute path; the old `~/.config`, `~/.local/share` and `~/.local/state` locations stay the defaults and nothing is moved. The `PLANGRAPH_*` overrides still win. `plangraph config path` prints the resolved settings file.
- **Getting started checklist.** The first time the app opens it shows steps, each ticked by a live check on this machine (Hermes installed, gateway running, a model provider added, Hermes setup applied, git name and email set, runner on), with the exact command to copy for any that is missing, including the setup preset that matches your model (`cheap-api`, `subscription` or `local`). When all are ticked, **Make your first plan** opens New plan.
- **Role personas.** `plangraph hermes setup` gives the builder, reviewer and planner profiles a short, generic role persona (`SOUL.md`). It writes one only when it is missing or still Hermes's default; one you edited is never touched. `plangraph hermes doctor` warns when a profile still has the generic persona.
- **Send once, and the factory carries on.** The Send dialog starts the first tasks right away and, with **Keep going** ticked, switches the plan's `autosend` on so each next task goes out when it becomes ready. Home has the same switch. The dialog says what that means: low-risk work that passes its checks and review merges into the plan's branch without asking, and riskier work waits for your Accept.
- **Added tests land without you.** Work that only adds tests to an existing test file lands by itself when the suite holds and the reviewer approves, with the reason in the plan history; for Python, widening an existing import to bring in the new names still counts as adding. Changing or removing an existing test, or adding a skip, still waits for you.
- **The code map comes with it.** graphify (`graphifyy` on PyPI) is installed with plangraph and builds the code map behind the clash and risk checks. plangraph finds it in its own environment first, so pipx, `uv tool` and service installs work without it on PATH. A missing graphify is reported, never hidden: `plangraph check` warns, failed map refreshes go in the journal, and `plangraph hermes doctor` says how to fix it. graphify does not support Python 3.15 yet; there plangraph still installs and the doctor says to use Python 3.14 or older.
- **The doctor checks screen checks too.** `plangraph hermes doctor` says whether Node, Playwright and Chromium can run `screen:` checks, and `plangraph check` warns before you send a plan with `screen:` lines this machine cannot run.
- **An agent inside the app.** With an `agent.yaml` (see the README), each plan gets a chat thread with an agent that can read and change it, and New plan can be talked through with it. It is off until you create the file.
- **Plain prerequisites.** Python 3.11 to 3.14 (all four tested in CI), git, Hermes Agent, Linux or macOS (no native Windows). pytest comes with plangraph so hidden test checks can run. Extras you install yourself: Node and Playwright for `screen:` checks, `gh` for the CI watcher, ssh for plans with `repo_host:`.
- **Hosted providers by key.** Settings > Add a model provider > A hosted provider lists the providers Hermes can take a key for, including OpenRouter; the key is checked with the provider first. Sign-in providers are left out with Hermes's own instruction (`hermes model`).

### Security
- API keys you add go straight into Hermes's `.env` (mode 600 for a new file) and never onto a command line, into plangraph's settings, the journal or a log.

### Upgrading
This is the first release. Plangraph is installed from GitHub only: the name `plangraph` on PyPI belongs to an unrelated project, so do not `pip install plangraph`.

[Unreleased]: https://github.com/5p00kyy/plangraph/compare/v0.4.1...HEAD
[0.4.1]: https://github.com/5p00kyy/plangraph/compare/v0.4.0...v0.4.1
[0.4.0]: https://github.com/5p00kyy/plangraph/compare/v0.3.0...v0.4.0
[0.3.0]: https://github.com/5p00kyy/plangraph/compare/v0.2.1...v0.3.0
[0.2.1]: https://github.com/5p00kyy/plangraph/compare/v0.2.0...v0.2.1
[0.2.0]: https://github.com/5p00kyy/plangraph/compare/v0.1.1...v0.2.0
[0.1.1]: https://github.com/5p00kyy/plangraph/compare/v0.1.0...v0.1.1
[0.1.0]: https://github.com/5p00kyy/plangraph/releases/tag/v0.1.0
