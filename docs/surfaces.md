# Surfaces, safety and environment

## Surfaces

- CLI: `plangraph list | show | next | check | node | brief | add | apply | suggest | proposals | proposal | dispatch | see | spec | canvas | retro | refresh | serve`
- MCP (stdio): `plangraph-mcp`, which exposes the tools `plan_list`, `plan_show`, `plan_next`, `plan_check`, `plan_node`, `plan_apply` (dry run by default), `plan_add` (quick add, dry run by default), `plan_brief`, `plan_suggest_split`, `plan_dispatch` (dry run and held by default), `plan_create`, `plan_export`, `plan_retro` and `plan_refresh_code_graph`.
- HTTP API and web UI: `plangraph-serve` (127.0.0.1:8470 by default). See `plangraph/api.py` for the routes; `GET /api/needs` lists every plan's open owner items (decisions, checks, stopped tasks, and one "nothing can start until you check X" stall per auto plan) oldest first, and `GET /api/shot` serves only PNGs a plan's journal recorded. The UI source is in `web/`.
- Obsidian: `plangraph canvas <plan>` writes `<plan>.canvas` next to the plan. The canvas is a regenerated view; never edit it.

## Safety

- Writes are guarded by a content hash. If Obsidian, Syncthing or bisync changed the file since it was read, the write is refused instead of silently overwriting it.
- Writes are atomic: temp file, then rename.
- Overlays are read-only. Kanban databases are opened in `mode=ro`, git is only queried, and Graphify output lives in `~/.cache/graphify/<repo>/`, never inside the repo.
- Paths are confined to the plans folder and must be `.md` files.

## Environment

`PLANGRAPH_VAULT` (the plans folder; default `~/plangraph`), `PLANGRAPH_PORT`, `PLANGRAPH_HOST`,
`PLANGRAPH_GRAPHIFY_CACHE`, `PLANGRAPH_PLANNER_TIMEOUT` (seconds to wait for the planner, default 900).

### Where plangraph keeps its own files

plangraph follows the XDG Base Directory spec. A `PLANGRAPH_*` variable wins, then the `XDG_*_HOME` variable (only an absolute path counts; a relative one is ignored, as the spec says), then the default. Existing files are never moved.

| What | Override | Location (default) |
| --- | --- | --- |
| Settings | `PLANGRAPH_CONFIG` | `$XDG_CONFIG_HOME/plangraph/config.yaml` (default `~/.config/plangraph/config.yaml`) |
| Chat agent | `PLANGRAPH_AGENT` | `$XDG_CONFIG_HOME/plangraph/agent.yaml` (default `~/.config/plangraph/agent.yaml`) |
| Journal, inbox, proposals | `PLANGRAPH_JOURNAL_DIR` | `$XDG_DATA_HOME/plangraph/journal` (default `~/.local/share/plangraph/journal`) |
| Hidden checks | `PLANGRAPH_HOLDOUT_DIR` | `$XDG_DATA_HOME/plangraph/holdouts` (default `~/.local/share/plangraph/holdouts`) |
| CI watcher state | `PLANGRAPH_CI_WATCH_STATE` | `$XDG_STATE_HOME/plangraph/ci-watch.json` (default `~/.local/state/plangraph/ci-watch.json`) |

The plans folder (`~/plangraph`) is your content and stays visible in your home folder.
