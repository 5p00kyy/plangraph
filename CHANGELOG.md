# Changelog

All notable changes to plangraph are recorded here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project uses
[Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [0.4.0] - 2026-12-14

### Added
- **Roles you can add.** A role is a row you add in Settings > Who does what > Roles: a name, one line saying what kind of work it is for, the Hermes profile that carries it out, how many of its tasks may run at once, the largest task size it takes, and, only when its profile is billed per call, a dollar limit per task. A task names its role with a `role::` line; no line means the builder, and an unknown or removed role is built by the builder with a plan-check warning. Sending, rework, the hand-off to review and the ledger all follow the task's role, and a role you edit or remove applies to the tasks sent afterwards, never to one already running. See "Roles" in docs/roles.md.
- **The look check.** An `accept:: look: <glob> [min N]` line names screenshots a finished task left in its own working copy; a role whose model can see scores them against a fixed rubric in one call, and the score and the numbered defects go in the journal. A score under the line's pass mark (7 out of 10 by default) sends the task back to its role with the defects as the note, before the reviewer sees it. See docs/look-check.md.
- **A house style for commit messages, in Settings.** A published message that uses a dash as punctuation (an em dash, an en dash outside a number range, or a spaced hyphen mid-sentence; list bullets and hyphenated words are fine), or a word from the avoid list, is sent back to the builder with the reason, and each task shows the builder a couple of the repository's own recent commits to match. All three are settings (`writing.no_dashes`, `writing.avoid`, `writing.examples`), so a project with a different style changes or turns them off.
- **A task that fails two review rounds on one role moves to another.** With `autonomy: auto` the factory changes the task's `role::` itself; otherwise it proposes the move and holds the task for you. When no other role fits, the task is held with that reason.

### Changed
- **The reviewer checks the repository's AGENTS.md against each change.** Every task may edit AGENTS.md, and a change that makes one of its instructions wrong is sent back until the line is fixed in the same pull request.
- Task branches are named `<type>/<task>` (`fix/landing-lock`, `feat/role-registry`) from the task's `type::` line, or guessed from its files and title when it has none, instead of the older `plangraph/<hash>/<task>` name.
- **`plangraph status` says why nothing is moving.** When the factory is idle it names the first task waiting on you, and `plangraph next` ends with "Waiting on you: ...".
- **Plan check knows about roles.** It warns on an unknown role and on a task larger than its role takes, counts `look:` lines as machine-checkable, and catches stale decision ids as well as task ids.

### Fixed
- **Pull requests the factory opens always have a real description.** The builder's commit message is the pull request: a subject, two to four sentences on what changed and why, and a paragraph on which tests prove it. A missing or thin message, or one with task ids, risk tiers, model names or local paths, is refused at hand-off with the reason instead of being published, and the factory no longer posts a check-summary comment. Sentences that mention the project's own name are kept as written; they used to be dropped, which left many descriptions empty. The squash commit carries the same subject and body. The builder's own `LESSON:`, `KEEP:` and `Looked:` lines end the published text, so they are never part of a commit or pull request.
- **A task past its dollar limit is held.** A running task on a role billed per call is stopped and held once its spend reaches the role's dollar limit, with the amount in the reason: `spent $X.XX of $Y.YY limit on role <name>`. A role that is not billed per call is never held for cost.
- **A paused factory still reviews and lands finished work.** Pausing stops new work from being sent and nothing else: a task that is finished still goes through its review and lands.
- **A working copy is never removed while a process is still running in it**, and a process a finished task left running is ended instead of left behind.
- **One landing check runs per repository at a time**, so two landings cannot trip over each other, and the time one spends waiting for the other does not count against its own limit.
- **The command line ignores a leaked `PYTHONPATH`.** `plangraph` runs its own installed code even when another program's `PYTHONPATH` is in the environment, and the programs it starts inherit the clean environment.
- **A landing that fails after review is raised to you** with the reason, instead of the task sitting approved and silent.
- **A stopped task's leftover processes are ended**, including tasks stopped by Kanban and tasks landed by the older flow, while a landing still running in that copy (a `git push`, a `gh` call or a holder of the landing lock) is left alone.
- **A newer build on the base branch is no longer undone when a task lands.** A stale generated file left in the task's copy is restored first, unless the task changed that build's inputs.
- **`notify: false` in a plan turns messages off**, the same as `off` or `none`.
- **A plan with `role::` lines reads and writes back unchanged in 0.3**, so a plan can be shared across versions.

Plan format: unchanged for existing plans. `role::` on a task and `accept:: look:` lines are new and optional; 0.3 opens plans that use them and ignores those lines.

## [0.3.0] - 2026-12-13

Plan format: unchanged

### Added
- **`plangraph update`** installs the newest release the way this copy was installed. A pipx install is reinstalled from the release's wheel, the agent profiles are set up again with the choices made the first time, the service is restarted when there is one, and it ends by saying which version is answering. A clone or a plain pip install gets the exact commands printed instead.
- **`plangraph update --check`** says in one line whether a newer release is out. It asks GitHub at most once a day and says nothing alarming when offline.
- **A notice in the app** when a newer release exists, once Settings > General > Check for updates is on. It is off by default: nothing leaves the machine unless you ask.
- **`plangraph hermes setup` remembers** the preset and profile names it was run with, so an update can repeat them.
- **A warning when Hermes is older** than this plangraph expects. It never refuses to start.
- **An idle factory says why**: waiting on you, on a dependency, on a limit, or finished.
- **`scripts/run_main.sh`** for a maintainer who runs `main`: it installs the newest commit, checks it, and puts the previous build back if the check fails (docs/RELEASING.md).
- **The factory's messages can be turned off**, per plan with a `notify: off` line or for every plan with the `notify.target` setting (Settings > General); the skip is written to the journal either way.

### Changed
- **Comments that cite the plan are caught before review.** An added line that names a task id or says which task owns a file is reported with the other pre-review findings, so code reads on its own.
- **One message per stuck task.** A task that is stuck or failed reaches you once through Hermes' home channel, not on every pass.
- **Landing by pull request runs less locally.** Under `land: pr` the factory runs the task's own checks and the tests that touch the changed files; the pull request's checks run the whole suite.
- **A paused factory still reviews and lands finished work.** Pausing stops new work from being sent, nothing else.
- **A release cannot be tagged unless it is ready**: `scripts/release.sh --tag` refuses when it is not.
- **A release must have run on the maintainer's machine first.** `scripts/release.sh --tag` refuses a commit that has not run there for two hours, or that was rolled back (docs/RELEASING.md).

### Fixed
- The stall check counts a builder's activity, not only its file writes, so a builder that is reading or running tests is no longer reported as stuck.
- The command line no longer breaks when `PYTHONPATH` leaks in from another program's environment.
- Finished work is counted from the journal, so a task that landed is not counted twice or missed after its card is archived.
- Private names and paths in a change are caught before review, not at landing.
- The factory no longer re-checks or announces a task that is already done, and a check that could not start is reported as that, not as a regression.
- Uncommitted leftovers in a task's working copy (generated files, stray output) are dealt with before landing instead of stopping it.
- Processes a finished task left running are ended, and a working copy is never removed while something is still running in it.
- One landing check runs per repository at a time, so two landings cannot trip over each other.
- `updates.check` and `notify.target` can be read and set with `plangraph config`, not only in the app.

Plan format: unchanged. `notify: off` is a new optional value; plans written for 0.2 open as they are.

## [0.2.1] - 2026-12-09

### Added
- **`test_timeout:` in a plan** sets how long the `test:` suite may run (seconds, default 300). A suite cut off by the limit used to read as failing tests; it now says "tests stopped after the N s limit (set test_timeout: in the plan)".

### Fixed
- The full suite run before landing works with a `test:` line that uses the repository's own virtualenv (`.venv/bin/python -m pytest`). The "before" run happens in a fresh copy of the repository that did not get `.venv` or `web/node_modules` linked in, as a task's copy does, so it could not start (exit 127) and every task was held as a regression with nothing to compare against.
- The landing reason "added tests only, no existing line changed" now appears only when the change touched nothing but tests. A change that also edited code says "tests extended without changing an existing line" for its test file instead (#22).
- The "Answered ... Apply" bar for an answer you haven't applied yet stays over the map instead of running under the open task sheet. Its slide-in animation was overriding the rule that centred it, so the bar started at the map's middle and, on narrower windows, covered the next decision's Decide button and took its click (#21).

## [0.2.0] - 2026-12-09

### Added
- **`land: pr` lands finished work through pull requests.** For a repository whose base branch only takes pull requests, the factory now pushes each approved task's branch and opens a pull request instead of merging locally, waits for its checks, squash-merges it when they pass, and only then marks the task done and sends the tasks that wait on it. Red checks, a conflict or a closed pull request stop the task for you once. See "Landing through pull requests" in docs/plan-format.md.

### Fixed
- `plangraph node` (and the node action of the MCP plan tool) no longer crashes on a task that has a co-change clash, files that usually change together. It printed the other clash kinds and raised a TypeError on this one; the pair now reads `a.py + b.py`.

## [0.1.1] - 2026-12-09

### Changed
- The install steps in the README check out the latest release (`git clone --branch v<version> ...`) instead of whatever is on `main`, and the update steps in docs/hermes.md move to the newest release tag the same way. `scripts/release.sh` keeps both pointing at the new version, and a release is now tagged after its pull request is merged (`scripts/release.sh --tag`), see docs/RELEASING.md.
- The reason for work that only adds tests no longer reads as if a risk score went past the line. A task at risk 37 that landed because it only added tests now says "risk 37, but tests-only work lands without Accept" instead of "risk 37 (>= 25)". Nothing about what lands or waits changed.

### Fixed
- After you answer a decision (Decide, then Apply), its task sheet closes, so the plan's Home appears with the "Send N to builders" button. Before, the header already said "Next: send 1 task" but the sheet stayed over Home, so the button looked as if it took a minute to show up; it only appeared once you closed the sheet. Changing an answer you already gave leaves the sheet open.
- The code map rebuilt after a landing is now written to the journal. Before, only a failed rebuild was recorded (as `factory.refresh_failed`), so a landing that rebuilt the map left no `graph.refreshed` entry and you could not tell from the journal whether the map was current when a later decision was made. Every rebuild now leaves one `graph.refreshed` (seconds and node count) or one `graph.refresh_failed`.
- **A gateway that is still starting is no longer reported as not running.** Right after `hermes gateway install` the gateway process is up for about a minute before it answers. Settings > Add a model provider > A hosted provider used to say "The Hermes gateway isn't running" and show the install command, and Check again did not help, while Getting started already ticked the gateway. Now both say the gateway is starting, show no command, and look again by themselves every few seconds. After about two minutes without an answer they say it still isn't answering and suggest `hermes gateway restart` or `hermes logs gateway`. Getting started only ticks the gateway once it answers, and Check again always asks afresh instead of repeating an earlier failure. This also covers the first seconds after the install, before the new gateway has written its pid file: when `hermes gateway status` already says the service is running, both screens say it is starting instead of offering the install command.
- A task you have just sent no longer flashes up under Needs you as a "Blocked" problem for a few seconds. A task that is queued and waiting to start now reads as queued; only a task that a worker or reviewer really stopped, or one you blocked yourself, shows as a problem.
- Changing only the end of the address to `#/settings/start` (or any `#/settings/...` link) now opens Settings straight away. Before, it only worked when the page was loaded fresh at that address.

## [0.1.0] - 2026-12-08

First public release.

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

### Notes
- Releases are on GitHub only. The name `plangraph` on PyPI belongs to an unrelated project, so do not `pip install plangraph` from PyPI.

### Security
- API keys you add go straight into Hermes's `.env` (mode 600 for a new file) and never onto a command line, into plangraph's settings, the journal or a log.

[Unreleased]: https://github.com/5p00kyy/plangraph/compare/v0.4.0...HEAD
[0.4.0]: https://github.com/5p00kyy/plangraph/compare/v0.3.0...v0.4.0
[0.3.0]: https://github.com/5p00kyy/plangraph/compare/v0.2.1...v0.3.0
[0.2.1]: https://github.com/5p00kyy/plangraph/compare/v0.2.0...v0.2.1
[0.2.0]: https://github.com/5p00kyy/plangraph/compare/v0.1.1...v0.2.0
[0.1.1]: https://github.com/5p00kyy/plangraph/compare/v0.1.0...v0.1.1
[0.1.0]: https://github.com/5p00kyy/plangraph/releases/tag/v0.1.0
