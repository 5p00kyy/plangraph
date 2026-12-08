# Changelog

All notable changes to plangraph are recorded here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project uses
[Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [0.1.0] - 2026-12-08

First public release.

### Added
- **Plans from a goal.** Describe what you want in a paragraph and plangraph drafts a Markdown plan: tasks, dependencies and a definition of done for each (`New plan` in the UI, `plangraph new` in a terminal). The plan stays a plain file you can edit anywhere.
- **A live dependency graph.** What is ready, what is stuck, the critical path, tasks that would clash on the same files, and dispatch waves of work that can safely run in parallel. `plangraph check` reports cycles, missing checks, oversized tasks and drift.
- **Builders in their own worktrees.** Ready tasks go to builder agents through [Hermes Agent](https://hermes-agent.nousresearch.com), each in its own git worktree, with a separate reviewer agent. Work lands only after its checks pass and review approves.
- **Acceptance checks.** `accept::` lines can be shell commands, test runs, file checks, `screen:` checks that load the page in headless Chromium at desktop and phone size and measure it, or `you:` checks that come to the owner.
- **The factory.** A board of every task by stage (planned, building, checking, in review, landed, stopped), with stall detection and recovery, pause and resume (including stopping running builders), and a needs-you list for decisions, checks and stopped work.
- **Settings screen and `plangraph config`.** Choose which model each job uses, add a local or hosted model provider (keys go straight to Hermes and are never stored by plangraph), and set the plans folder, port and limits.
- **A plans folder.** Plans live in `~/plangraph` by default (created on first run with an example plan), or point plangraph at any folder of Markdown such as an Obsidian vault.
- **Surfaces.** Web UI (`plangraph serve`), CLI (`plangraph`), an MCP server (`plangraph-mcp`) and an HTTP API.
- `plangraph --version` and `GET /api/version`.
- **XDG Base Directory support.** plangraph honours `XDG_CONFIG_HOME` (settings, `agent.yaml`), `XDG_DATA_HOME` (journal, holdouts) and `XDG_STATE_HOME` (CI watcher state) when set to an absolute path; the old `~/.config`, `~/.local/share` and `~/.local/state` locations stay the defaults and nothing is moved. The `PLANGRAPH_*` overrides still win. `plangraph config path` prints the resolved settings file.
- **Getting started checklist.** The first time the app opens it shows six steps, each ticked by a live check on this machine (Hermes installed, gateway running, a model provider added, Hermes setup applied, git name and email set, runner on), with the exact command to copy for any that is missing, including the setup preset that matches your model (`cheap-api`, `subscription` or `local`). When all are ticked, **Make your first plan** opens New plan.
- **Role personas.** `plangraph hermes setup` gives the builder, reviewer and planner profiles a short, generic role persona (`SOUL.md`). It writes one only when it is missing or still Hermes's default; one you edited is never touched. `plangraph hermes doctor` warns when a profile still has the generic persona.
- **Send once, and the factory carries on.** The Send dialog starts the first tasks right away and, with **Keep going** ticked, switches the plan's `autosend` on so each next task goes out when it becomes ready. Home has the same switch.
- **Added tests land without you.** Work that only adds tests to an existing test file lands by itself when the suite holds and the reviewer approves, with the reason in the plan history; for Python, widening an existing import to bring in the new names still counts as adding. Changing or removing an existing test, or adding a skip, still waits for you.
- **Hosted providers by key.** Settings > Add a model provider > A hosted provider lists the providers Hermes can take a key for, including OpenRouter; the key is checked with the provider first. Sign-in providers are left out with Hermes's own instruction (`hermes model`).

### Security
- API keys you add go straight into Hermes's `.env` (mode 600 for a new file) and never onto a command line, into plangraph's settings, the journal or a log.

[Unreleased]: https://github.com/5p00kyy/plangraph/compare/v0.1.0...HEAD
[0.1.0]: https://github.com/5p00kyy/plangraph/releases/tag/v0.1.0
