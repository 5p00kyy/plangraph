<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/assets/wordmark-dark.svg">
    <img src="docs/assets/wordmark-light.svg" alt="plangraph" height="64">
  </picture>
</p>

<p align="center"><strong>Turn a goal into a plan, a plan into working code, and check every step before it lands.</strong></p>

<p align="center">
  <a href="https://github.com/5p00kyy/plangraph/releases"><img alt="version" src="https://img.shields.io/github/v/release/5p00kyy/plangraph?include_prereleases&sort=semver&label=version&color=3ecf8e"></a>
  <a href="pyproject.toml"><img alt="Python 3.11+" src="https://img.shields.io/badge/python-3.11%2B-4d86ff"></a>
  <a href="https://github.com/5p00kyy/plangraph/actions/workflows/ci.yml"><img alt="CI" src="https://img.shields.io/github/actions/workflow/status/5p00kyy/plangraph/ci.yml?branch=main&label=CI"></a>
  <a href="LICENSE"><img alt="MIT license" src="https://img.shields.io/badge/license-MIT-lightgrey"></a>
</p>

<p align="center">
  <img src="docs/assets/hero.png" alt="plangraph showing a small web app plan as a dependency graph, with a task under review and its passing checks" width="900">
</p>

<p align="center"><em>A goal becomes a plan. Each task is built in its own git worktree. Checks and you decide what lands.</em></p>

## What it is

plangraph turns a one-paragraph goal into a plain Markdown plan: a dependency graph of tasks, each with acceptance checks a machine can run. It then hands each task to an AI builder agent ([Hermes Agent](https://hermes-agent.nousresearch.com)) that works in its own git worktree, runs the checks (tests, and screenshot checks for anything with a UI), and lands the result only when they pass. You follow all of it in a local web UI or from the `plangraph` command line, and the Markdown file stays the source of truth: edit it in any editor and everything follows.

## How it works

**1. Goal → plan.** Describe what you want in a paragraph. plangraph drafts a plan: tasks, what depends on what, and a definition of done for each.

<p align="center"><img src="docs/assets/screenshot-new-plan.png" alt="The New plan dialog" width="520"></p>

**2. Plan → graph.** The plan is a live graph: what is ready, what is stuck, what sits on the critical path, and which tasks can safely run in parallel.

<p align="center"><img src="docs/assets/screenshot-plan.png" alt="A plan as a dependency graph with an outline and a status panel" width="900"></p>

**3. Builders.** Ready tasks go to builder agents, each in its own git worktree so parallel work cannot collide. The factory board shows where every task is: planned, building, checking, in review, landed, or stopped and waiting for you. A task that stalls is noticed and sent again.

<p align="center"><img src="docs/assets/screenshot-factory.png" alt="The factory board with tasks in different stages" width="900"></p>

**4. Checks.** Every task carries `accept::` lines: shell commands, test runs, file checks, and `screen:` checks that load the page in headless Chromium at desktop and phone size and measure it. A task lands only when its checks pass and a reviewer agent signs off. Anything that needs your taste is marked `you:` and comes to you.

<p align="center"><img src="docs/assets/screenshot-task.png" alt="A task with its checks passing and a reviewer reading it" width="900"></p>

**5. Landed.** Passing work is merged and the plan marks the task done. A landing can be undone from the UI.

## Quick start

You need Python 3.11+, git and pipx (or `uv tool install`); current Debian and Ubuntu refuse a plain `pip install` into the system Python. On Debian or Ubuntu the apt line needs `sudo` unless you are root:

    sudo apt install git pipx && pipx ensurepath   # once; or: brew install git pipx
    git clone https://github.com/5p00kyy/plangraph.git ~/src/plangraph && cd ~/src/plangraph
    pipx install .                                  # adds plangraph, plangraph-mcp, plangraph-serve

`pipx install .` prints nothing until it finishes, and on a fresh machine that can take several minutes while it downloads the dependencies (7 minutes on a clean Debian 13 container in testing); it has not hung. Open a new shell afterwards so `plangraph` is on your PATH. Clone somewhere other than `~/plangraph`: that folder is where your plans live by default, so a checkout there would be taken for the plans folder (plangraph warns when it is).

Inside a virtualenv, `pip install /path/to/plangraph` works too.

Your plans live in a plain folder of markdown files, `~/plangraph` by default. The first `plangraph` command you run (any of them, `serve` included) creates it and puts an example plan in it, so there is nothing to set up. Check the example:

    plangraph check ~/plangraph/first-plan.md      # Clean.

Already keep notes in Obsidian, or somewhere else? Point plangraph at that folder instead (Settings > General > Plans folder, or `export PLANGRAPH_VAULT=~/my-notes`). Any file with `type: plan` in the frontmatter is a plan.

Then open the UI and watch the plan appear:

    plangraph serve    # prints the address, http://127.0.0.1:8470 by default

If port 8470 is taken, use `plangraph serve --port 8471` (or `PLANGRAPH_PORT`, or Settings > General > Port). The UI serves the built app from the installed package, so this works without Node. Edit the plan in any editor and the graph, the checks and the UI update on save.

### Hermes: the agent that does the work

[Hermes Agent](https://hermes-agent.nousresearch.com) is the open-source agent runtime plangraph hands tasks to: it builds, reviews and plans. Planning, the graph and the UI work without it; sending work to an agent needs it. Install it once (Linux, macOS, WSL2). The installer builds Hermes' own environment, so expect several minutes (about nine on a small machine) and a few GB of disk:

    curl -fsSL https://hermes-agent.nousresearch.com/install.sh | bash

The app's **Getting started** panel (it opens on first run, and lives under Settings) checks the steps in this section (and the gateway, git and runner ones after it) on your machine, and shows the command for any that is missing.

Start the gateway first (`hermes gateway install`, below): a hosted provider's list and key go through it, and the form says so when it is not running. Then open **Settings > Agent and models** in the UI and choose **Add a model provider**: a local OpenAI-compatible server (llama.cpp, vLLM, Ollama, LM Studio: name, address, model) or a hosted provider's API key (OpenRouter, Anthropic, OpenAI, DeepSeek and the rest of Hermes's list; a provider that signs in instead of taking a key is left out, and the form says to run `hermes model` for it). **Test** asks the server for its models; **Review** shows exactly what will change before anything does. plangraph hands the key to Hermes's own `.env` and never stores it anywhere else; it is never put on a command line. OpenRouter is added as a provider at `https://openrouter.ai/api/v1` after the key is checked with OpenRouter, which is what `--preset cheap-api` then builds from. The same from a terminal:

    plangraph hermes setup --preset local --base-url http://localhost:8080/v1 --model my-model --apply
    plangraph hermes setup --preset cheap-api --apply     # small fast builder, mid-priced reviewer; needs a hosted provider key in Hermes

Without `--apply` it prints what it would do and changes nothing. You do not need to run `hermes setup` first.

Before builders can run, three more things are yours to do, and `plangraph hermes doctor` checks them along with everything else (profiles, skills, models, limits, git), printing the exact command for each fix:

    git config --global user.name "Your Name"     # builders commit their work; git needs to know who
    git config --global user.email "you@example.com"
    hermes gateway install                        # nothing hands tasks to builders until a gateway is running; this also starts it
    hermes config set kanban.auto_decompose false # otherwise Hermes may split tasks your plan already broke down

(`hermes gateway start` only works once the service is installed; on a fresh Hermes it says "Gateway service is not installed". On Linux the gateway is a systemd user service, so run `hermes gateway install` from a real login (SSH or a desktop terminal) as the user who runs plangraph: under `su -` or `sudo -u` there is no user session bus and it fails with "Failed to connect to user scope bus". The same login matters for finding the commands: the installers add `~/.local/bin` to PATH only in your shell's rc file, so `hermes` and `plangraph` need a new login shell, and a plain `ssh host 'hermes ...'` will not find them.) While `plangraph serve` is open it also runs the factory loop, so finished tasks are checked, reviewed and landed with no second command. Turn that off in Settings > Advanced (or `PLANGRAPH_AUTOPILOT=0`) and run `plangraph factory run` yourself if you prefer.

plangraph never edits that global Hermes setting for you. More in [docs/hermes.md](docs/hermes.md).

<p align="center"><img src="docs/assets/screenshot-settings.png" alt="Settings: which model does each job" width="760"></p>

### Your first build

Make a plan (New plan in the UI, or `plangraph new hello.md --goal "..." --repo ~/src/hello`; drafting works best on a fast model, and says plainly within a few minutes if the planner does not answer) and send a task. A plan whose tasks change code needs these keys, and `plangraph new` writes the first for you when it can tell which test runner the repo uses:

    ---
    type: plan
    repo: ~/src/hello
    test: python3 -m unittest discover -s tests    # your suite; without it, adding a test to an existing test file is refused
    ---
    ## Add farewell
    code:: hello.py, tests/test_hello.py            # the source file and the existing test file the task extends
    accept:: run: python3 -m unittest discover -s tests

A task that rewrites or removes existing tests also needs `changes_tests:: tests/test_hello.py`. Details in [docs/plan-format.md](docs/plan-format.md#tests-and-the-gate). `plangraph check` warns when `test:` is missing.

Upgrading, removing and customising the Hermes side: [docs/hermes.md](docs/hermes.md#updating). A card that sits in `triage`: [docs/hermes.md](docs/hermes.md#a-card-is-stuck).

### Reaching it from another machine

`plangraph serve` listens on `127.0.0.1` only. To bind anything else (`PLANGRAPH_HOST=0.0.0.0`) you must also set `PLANGRAPH_TOKEN`; without a token the server refuses to start and writes stay off. Send the token as `X-Plangraph-Token`.

## Configuration

Everything has a default; change only what you need.

- **In the UI:** the **Settings** screen (command palette, or the ⋯ menu on a phone): plans folder, port, which model each job uses, limits.
- **From a terminal:** `plangraph config` lists every setting and where its value comes from (`env`, `file` or `default`); `plangraph config set port 8480` changes one; `plangraph config path` prints the config file (`$XDG_CONFIG_HOME/plangraph/config.yaml`, default `~/.config/plangraph/config.yaml`).
- **From the environment:** `PLANGRAPH_VAULT` (plans folder), `PLANGRAPH_PORT`, `PLANGRAPH_HOST` (needs `PLANGRAPH_TOKEN`), `PLANGRAPH_JOURNAL_DIR` and more, listed in [docs/surfaces.md](docs/surfaces.md). An environment variable wins over the file.

## CLI cheatsheet

| Command | What it does |
| --- | --- |
| `plangraph list` | List plans and how far along each is |
| `plangraph show <plan>` | Print a plan as a tree with statuses |
| `plangraph next <plan>` | What is ready to start, in dispatch order |
| `plangraph check <plan>` | Health check: cycles, missing checks, oversized tasks, drift |
| `plangraph new <path.md> --goal "..."` | Draft a plan from a goal paragraph |
| `plangraph add` / `apply` | Edit a plan; every edit can be a dry run first |
| `plangraph brief <plan> <node>` | The brief a builder gets for one task |
| `plangraph dispatch <plan>` | Send ready tasks to builders (dry run unless `--go`) |
| `plangraph verify <plan> <node>` | Run a task's checks |
| `plangraph see <plan>` | Screenshot the preview at desktop and phone size and measure it |
| `plangraph factory pause\|resume <plan>` | Stop or restart sending new work |
| `plangraph undo <plan> <revision>` | Revert a plan edit |
| `plangraph hermes setup\|doctor` | Create the agent profiles; say what is missing |
| `plangraph config [get\|set\|path]` | Show or change settings |
| `plangraph serve` | Run the web UI (`plangraph-serve` does the same) |
| `plangraph --version` | Print the version |

`plangraph <command> --help` has the flags. `plangraph-mcp` exposes the planning tools to any MCP-capable agent. The full list is in [docs/surfaces.md](docs/surfaces.md).

## Known limitations

- Landing merges the task's branch into your branch locally. There is no pull-request mode yet (planned for 0.2).
- The planner's survey of your repository is read-only because its instructions say so, not because of a sandbox. plangraph checks `git status` afterwards and discards the survey's notes if files changed.
- A hand-written plan whose task changes an existing test file must list that file in the task's `code::` line, and the plan needs a `test:` line, or the verifier refuses the change. See [docs/plan-format.md](docs/plan-format.md#tests-and-the-gate).
- Getting a card out of Kanban triage is documented ([docs/hermes.md](docs/hermes.md#a-card-is-stuck)) but has no button yet.
- Answering a decision takes two clicks: Decide, then Apply.
- Clash and risk checks from a code map need graphify, an optional tool. Without it plangraph still works.
- `plangraph hermes setup` creates the agent profiles (Settings can also create one when you name a new profile and pick a model). Nothing in the UI removes one; see [Removing](docs/hermes.md#removing).
- Not on PyPI yet: install from a clone as shown above. Another project already uses the name `plangraph` on PyPI, so `pipx install plangraph` installs something else.

## FAQ

**What do I need?** Python 3.11+, git and pipx. For the factory (builders, review, landing): the [Hermes Agent](https://hermes-agent.nousresearch.com) command on your PATH and a model for it to use. For `screen:` checks: Node and Chromium (`npm i playwright && npx playwright install chromium`). Without Hermes, planning, `check`, `next`, `show`, `brief`, the graph and the UI all still work.

**Which models can it use?** Whatever Hermes can: a local OpenAI-compatible server (llama.cpp, vLLM, Ollama, LM Studio) or a hosted provider. `plangraph hermes setup --preset local|cheap-api|subscription` sets up the builder, reviewer and planner profiles.

**Where is my data?** Plans are Markdown files in your plans folder. The history of what happened (the journal) is under `$XDG_DATA_HOME/plangraph` (default `~/.local/share/plangraph`); machine state such as the CI watcher's marker is under `$XDG_STATE_HOME/plangraph` (default `~/.local/state/plangraph`); settings are in `$XDG_CONFIG_HOME/plangraph` (default `~/.config/plangraph`). API keys go straight to Hermes and are never stored by plangraph.

**Does it touch my repository?** Builders work in separate git worktrees. Work lands (merges) only after its checks pass and review approves, and a landing can be undone from the UI. plangraph does not push anywhere.

**What does a plan look like?** Plain headings plus `key:: value` lines; every field is optional. See [docs/plan-format.md](docs/plan-format.md) and the example in `first-plan.md` in your plans folder (`~/plangraph/first-plan.md` by default).

## Documentation

- [The plan format and what plangraph computes](docs/plan-format.md)
- [Delegation: briefs, dispatch, checks, the factory and the lane flow](docs/delegation.md)
- [Hermes: setup and what needs it](docs/hermes.md)
- [Surfaces, safety and environment](docs/surfaces.md)
- [Releasing](docs/RELEASING.md) · [Changelog](CHANGELOG.md)

## Contributing

Issues and pull requests are welcome. [CONTRIBUTING.md](CONTRIBUTING.md) covers the dev setup, running the tests and the commit style. Report security problems privately, as described in [SECURITY.md](SECURITY.md).

## License

[MIT](LICENSE) © 2026 5p00kyy
