# Changelog

All notable changes to plangraph are recorded here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project uses
[Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

Two people can work from one plan. Each runs plangraph on their own machine, with their own agent, and sees who has which task. Plans you don't share work as before.

### Added
- **Share a plan.** `plangraph share <plan>` puts it on its own `plan` branch of the project's repository. The other person runs `plangraph open owner/repo` to get it. It works whether they sign in to GitHub over https or ssh. Settings, cards and working copies stay on your machine, and opening a plan never starts a build.
- **Take a task.** `plangraph take` and `plangraph hand-back`, or the buttons in the app, show the other person what is yours. A task they hold is never offered to you or sent to your builder. `plangraph suggest` proposes a free task to them. Nor can you remove, drop or split a task they are working on.
- **See who has what.** A shared plan lists your tasks, the other person's and the free ones, on desktop and phone. It also lists pull requests and branches that didn't come from the plan, and asks you when merged work may already cover a task.
- **Get each other's code.** Sharing a plan makes finished work go to GitHub as a pull request, and a task is ticked done only once that is merged.
- **Know what will run.** Taking a task shows the commands it runs on your machine. If someone changes them afterwards, nothing runs until you have looked.
- **Edit at the same time.** Changes to different things are both kept. If you both change the same thing, the second person is told what changed and nothing is overwritten.
- **Test versions.** Someone running one, such as 0.5.0rc1, is offered the finished release by `plangraph update`.

[Working on one plan together](https://github.com/5p00kyy/plangraph/blob/0.5/docs/shared-plans.md) walks through it, and says what happens when GitHub can't be reached. Anyone who can push to the repository can change the plan, and on a public repository anyone can read it.

### Upgrading
Plans from 0.4 open unchanged, and nothing is shared until you run `plangraph share`. Both people need 0.5 to work on a shared plan. To try the test version: `pipx install --force git+https://github.com/5p00kyy/plangraph@v0.5.0rc2`.

## [0.4.2] - 2027-01-02

Fixes for editing plans, for the checks on finished work, and for using plangraph on a phone. A mistake in a plan file is now refused or named where it used to be written, sent to a builder or silently passed over. Plans from 0.4 open unchanged.

### Fixed

Editing a plan:
- Applying the same changes twice no longer adds every task again as `alpha-2`, `beta-2` and so on. A task that is already there, by title or by the id you gave, is reported and left alone.
- A title, description or field value that would break the plan file is refused, and the file stays as it was. Before, a line break or a stray `key::` line could add headings and fields nobody wrote.
- Adding a task after one that lives in a different file is refused and names both files. Before, it could land in the middle of the wrong one.
- `plangraph add` explains its parent argument, and says to use `root` for a top-level task when the parent is empty.

Checking a plan:
- `plangraph check` exits 1 when it finds an error, so a script or a CI job can stop on a broken plan. It used to exit 0 every time. Warnings alone still exit 0.
- A task that needs itself, or needs a task that doesn't exist, is held and named. Before, it was offered as ready and could be sent to a builder.
- A plan with no tasks gets a warning instead of `Clean.`
- The check no longer warns about the number of files when you raised `max_files` yourself, or about a script that a task only runs.
- `plangraph gaps` names the right form, `repo:`, for the line at the top of a plan.

Checking finished work:
- A task that breaks a test is stopped even when another failing test was fixed in the same change. Before, only the number of failures was compared. This works per test file, so a different failure in a file that already failed is still missed.
- A task can change an existing JavaScript or TypeScript test in a plan that is tested with pytest. plangraph runs that package's `npm test` before and after the change. Before, the edit was refused, and a deleted web test could slip through beside working Python.

Starting a plan:
- A draft that only has warnings is kept as a proposal with the warnings on it. It used to be thrown away.
- A draft reads a project's notes only when your goal contains the project's whole name, not when it shares one word with it.
- An empty plans folder you chose yourself gets the example plan, as the default folder does.
- Without Hermes Agent, `plangraph new` says that drafting needs it and points to the example plan. It used to tell you to run the same command again.
- An empty plan says so and has one clear "Add a task" button.
- `plangraph list` on an empty plans folder names `plangraph new` and the example plan. It used to name a command that only agents have.

On a phone:
- The plan page counts each task once and lists all of them. It used to stop at six.
- The round New plan button no longer covers counts or fold arrows.
- A graph wider than the screen says that you can drag it sideways.
- "Skip for now" stays on the screen in Getting started.

The documentation now says what `dispatch` needs, that the check doesn't catch a misspelled `type::`, and where to read about the look check.

### Upgrading
Plans from 0.4 open unchanged. Run `plangraph update` to install 0.4.2. If a script runs `plangraph check` and expects it to succeed whatever it finds, it will now stop on a plan with errors. Fix the errors it lists, or ignore the exit code there.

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

[Unreleased]: https://github.com/5p00kyy/plangraph/compare/v0.4.2...HEAD
[0.4.2]: https://github.com/5p00kyy/plangraph/compare/v0.4.1...v0.4.2
[0.4.1]: https://github.com/5p00kyy/plangraph/compare/v0.4.0...v0.4.1
[0.4.0]: https://github.com/5p00kyy/plangraph/compare/v0.3.0...v0.4.0
[0.3.0]: https://github.com/5p00kyy/plangraph/compare/v0.2.1...v0.3.0
[0.2.1]: https://github.com/5p00kyy/plangraph/compare/v0.2.0...v0.2.1
[0.2.0]: https://github.com/5p00kyy/plangraph/compare/v0.1.1...v0.2.0
[0.1.1]: https://github.com/5p00kyy/plangraph/compare/v0.1.0...v0.1.1
[0.1.0]: https://github.com/5p00kyy/plangraph/releases/tag/v0.1.0
