# plangraph: rules for agents

- Read README.md for the format and surfaces.
- Python engine is in `plangraph/`, the web UI in `web/`, and tests in `tests/`. On a factory card, `plangraph verify <plan> <node>` runs the tests near your change before you hand off, and the full `.venv/bin/python -m pytest -q` runs at landing; working by hand, run the full suite before you report back, and it must pass.
- Never point anything at a live vault during development. Use a scratch copy containing a `.plangraph-scratch` marker file and set `PLANGRAPH_VAULT=<copy>`. Also set `PLANGRAPH_JOURNAL_DIR=<scratch>/journal`: the journal, inbox and proposals default to `~/.local/share/plangraph/journal`, which is live, so a scratch vault alone still writes live history.
- Overlays are read-only. Don't write to Kanban databases, git repos or the Graphify cache from engine code. The only writer is `dispatch.py`, through the `hermes kanban` CLI.
- Plan writes go through `ops.py` (base-hash guarded, atomic). Don't write plan files any other way.
- Don't change `status::` in plan files yourself. Report results and the owner updates the plan.
- Keep changes inside the files your brief says you own. Commit on your own branch; never push, merge, start services or edit Hermes config.
- Web: `bash scripts/build_web.sh` (rebuilds `plangraph/web_dist`, which the tests hash; commit it with web/src). In a card worktree `web/node_modules` is a symlink to the main checkout's: never `npm ci` there, it wipes the shared copy; the e2e test is `node e2e/smoke.mjs` against a dev server on :8471 using the scratch vault.
