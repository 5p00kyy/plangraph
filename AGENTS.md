# plangraph: rules for agents

Read your brief first: it names the files you own, the base branch, the test baseline and the checks. This file holds only what the brief and the code will not tell you. The plan format is in `docs/plan-format.md`.

## Running and checking
- Run tests as `env -u PYTHONPATH .venv/bin/python -m pytest`, never `pytest` or `.venv/bin/pytest`. In a card worktree the linked `.venv` holds an editable install of the main checkout, so console scripts import the main checkout's code and only `python -m` imports yours.
- The same applies to the CLI: try a change to the engine with `.venv/bin/python -m plangraph.cli`. The `plangraph` command still runs the main checkout's engine, which is fine for running a plan's checks but does not exercise your change to it.
- On a card, `plangraph verify <plan> <node>` runs the tests near your change and the full suite runs at landing. Working by hand, run `env -u PYTHONPATH .venv/bin/python -m pytest -q -m "not live"` before you report back.
- A change under `web/src` fails `tests/test_web_dist.py` until `bash scripts/build_web.sh` rebuilds `plangraph/web_dist`; commit both. In a card worktree `web/node_modules` links to the main checkout's copy, so never run `npm ci` there.
- `tests/test_no_owner_traces.py` reads every shipped file and test: no absolute home paths, private network addresses or your own task id in code, tests or docstrings.

## Never
- Point anything at a live vault or journal. Use a scratch copy containing a `.plangraph-scratch` marker with `PLANGRAPH_VAULT=<copy>` and `PLANGRAPH_JOURNAL_DIR=<scratch>/journal`; a scratch vault alone still writes live history. The test suite already redirects the journal in `tests/conftest.py`.
- Write a plan file except through `ops.py` (base-hash guarded, atomic), or change a `status::` yourself.
- Write to a Kanban database from engine code. Read it with `mode=ro` and change cards through the `hermes kanban` CLI.
- Push, merge, start services or edit Hermes config, or edit files outside the ones your brief owns.

## Keeping this file true
Every task may edit this file. If your change makes a line here wrong, fix the line in the same change; the reviewer checks it. Keep it short: a fact about one function or one test belongs in a comment beside it, not here.
