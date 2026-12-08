# Surfaces, safety and environment

## Surfaces

- CLI: `plangraph` with the commands `list`, `show`, `next`, `check`, `node`, `brief`, `suggest`, `add`, `apply`, `proposals`, `proposal`, `dispatch`, `verify`, `see`, `new`, `factory`, `undo`, `ci-watch`, `hermes`, `config`, `serve` and others. `plangraph --help` lists them all.
- MCP (stdio): `plangraph-mcp`, which exposes these tools: `plan_next`, `plan_check`, `plan_show`, `plan_apply` (dry run by default), `plan_add` (quick add, dry run by default), `plan_brief`, `plan_survey`, `plan_retro`, and `plan(action, args)`. The `plan` tool runs one of the actions `list`, `node`, `create`, `export`, `refresh_code_graph`, `verify`, `suggest_split` and `dispatch` (a dry run and held by default).
- HTTP API and web UI: `plangraph-serve` (127.0.0.1:8470 by default). See `plangraph/api.py` for the routes; `GET /api/needs` lists every plan's open owner items (decisions, checks, stopped tasks, and one "nothing can start until you check X" stall per auto plan) oldest first, and `GET /api/shot` serves only PNGs a plan's journal recorded. The UI source is in `web/`.
- In-app chat: one thread per plan with any CLI agent you configure in `agent.yaml`. Off until that file exists. Only addresses in its `allow_from` list (default: this machine) may use it. Setup is in the [README](../README.md#talk-to-an-agent-inside-plangraph).
- Obsidian: `plangraph canvas <plan>` writes `<plan>.canvas` next to the plan. The canvas is a regenerated view; never edit it.

## Safety

- Writes are guarded by a content hash. If Obsidian, Syncthing or bisync changed the file since it was read, the write is refused instead of silently overwriting it.
- Writes are atomic: temp file, then rename.
- Overlays are read-only. Kanban databases are opened in `mode=ro`, git is only queried, and the code map from graphify (the code-map tool installed with plangraph) is cached in `~/.cache/graphify/<repo name>-<hash>/`, never inside the repo.
- Paths are confined to the plans folder and must be `.md` files.

## Environment

Every `PLANGRAPH_*` variable plangraph reads. A variable beats the value in the settings file, and many are also fields on the Settings screen. The variables that name a file or folder plangraph keeps (`PLANGRAPH_CONFIG`, `PLANGRAPH_AGENT`, `PLANGRAPH_JOURNAL_DIR`, `PLANGRAPH_HOLDOUT_DIR`, `PLANGRAPH_CI_WATCH_STATE`) are in the table under [Where plangraph keeps its own files](#where-plangraph-keeps-its-own-files).

| Variable | What it does |
| --- | --- |
| `PLANGRAPH_VAULT` | The plans folder. Default `~/plangraph`. |
| `PLANGRAPH_PORT` | Port for `plangraph serve`. Default 8470. |
| `PLANGRAPH_HOST` | Address to listen on. Default `127.0.0.1`. Anything else needs `PLANGRAPH_TOKEN`. |
| `PLANGRAPH_TOKEN` | Access token for writes when the host is not loopback. Send it as `X-Plangraph-Token`. Never stored in the settings file. |
| `PLANGRAPH_AUTOPILOT` | `0` stops `plangraph serve` from also running the factory loop. |
| `PLANGRAPH_REPOS_ROOT` | Where new projects' repositories are created and looked for. Default `~/projects`. |
| `PLANGRAPH_STALL_MINUTES` | Minutes a running task may change nothing in its worktree before it is stopped and sent again. Default 30. |
| `PLANGRAPH_TASK_TIMEOUT` | Seconds an agent task (research, a look) may run. Default 900. |
| `PLANGRAPH_PLANNER_TIMEOUT` | Seconds the planner may take for a suggestion. Default 900. |
| `PLANGRAPH_INTAKE_TIMEOUT` | Seconds per model call while writing a new plan. Default 900. |
| `PLANGRAPH_INTAKE_SURVEY_TIMEOUT` | Seconds the planner may spend reading the repo and the web before it writes a new plan. Default 180. |
| `PLANGRAPH_KANBAN_URL` | A web address used to open a card in your agent's Kanban. |
| `PLANGRAPH_GRAPHIFY` | Path to the `graphify` command. Empty means plangraph finds the one installed with it. |
| `PLANGRAPH_REMOTE_GRAPHIFY` | Path to `graphify` on the remote machine of a `repo_host:` plan. Default `~/.local/bin/graphify`. |
| `PLANGRAPH_GRAPHIFY_CACHE` | Where code maps are cached. Default `~/.cache/graphify`. |
| `PLANGRAPH_PW_ROOT` | The folder whose `node_modules` holds Playwright, for `screen:` checks. |
| `PLANGRAPH_AGENT_PROFILE` | The Hermes profile used for `agent` tasks when the plan has no `agent_profile:` line. |
| `PLANGRAPH_DRAFT_PROFILE` | The Hermes profile that drafts hidden checks when the plan has no `planner:` line. Default `planner`. |
| `PLANGRAPH_FLAKY_REGISTRY` | The file that records test files that failed and then passed on a rerun. Default `flaky.json` in the journal folder. |
| `PLANGRAPH_LESSONS_FILE` | The file `plangraph lessons` writes accepted builder lessons into. Default is the builder profile's `plangraph-lessons` skill. |
| `PLANGRAPH_WORKER_MODELS` | JSON that adds models to the per-profile choices offered when sending a task, for example `{"builder": [{"id": "model", "provider": "name", "label": "Model"}]}`. |
| `PLANGRAPH_ALLOW_SCRATCH_LIVE` | `1` lets commands that touch real agents run against a scratch plans folder (one with a `.plangraph-scratch` file). For development. |

The gate plugin that `plangraph hermes setup` installs in the builder profile reads these from the profile's `.env`:

| Variable | What it does |
| --- | --- |
| `PLANGRAPH_GATE_PYTHON` | The Python that runs plangraph's check for the gate. Setup writes it. |
| `PLANGRAPH_HOME` | A plangraph source checkout to import when the gate has no `PLANGRAPH_GATE_PYTHON`. |
| `PLANGRAPH_GATE_CMD` | Replaces the whole `<python> -m plangraph.verify` command. |
| `PLANGRAPH_GATE_TIMEOUT` | Seconds the gate may run. Default 900, held just under Hermes's own hook timeout. |
| `PLANGRAPH_GATE_BUDGET` | Set by the gate for plangraph's project CI check, so it ends inside the gate's time. |

### Where plangraph keeps its own files

plangraph follows the XDG Base Directory spec. A `PLANGRAPH_*` variable wins, then the `XDG_*_HOME` variable (only an absolute path counts; a relative one is ignored, as the spec says), then the default. Existing files are never moved.

| What | Override | Location (default) |
| --- | --- | --- |
| Settings | `PLANGRAPH_CONFIG` | `$XDG_CONFIG_HOME/plangraph/config.yaml` (default `~/.config/plangraph/config.yaml`) |
| Chat agent (off until this file exists; keys in the [README](../README.md#talk-to-an-agent-inside-plangraph)) | `PLANGRAPH_AGENT` | `$XDG_CONFIG_HOME/plangraph/agent.yaml` (default `~/.config/plangraph/agent.yaml`) |
| Journal, inbox, proposals | `PLANGRAPH_JOURNAL_DIR` | `$XDG_DATA_HOME/plangraph/journal` (default `~/.local/share/plangraph/journal`) |
| Hidden checks | `PLANGRAPH_HOLDOUT_DIR` | `$XDG_DATA_HOME/plangraph/holdouts` (default `~/.local/share/plangraph/holdouts`) |
| CI watcher state | `PLANGRAPH_CI_WATCH_STATE` | `$XDG_STATE_HOME/plangraph/ci-watch.json` (default `~/.local/state/plangraph/ci-watch.json`) |

The plans folder (`~/plangraph`) is your content and stays visible in your home folder.
