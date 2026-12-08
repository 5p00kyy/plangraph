# Contributing to plangraph

Thanks for helping. Development happens in the open at <https://github.com/5p00kyy/plangraph>: work on a branch in this repository (or a fork), open a pull request against `main`, and CI runs on it.

## Setup

You need Python 3.11 to 3.14, git, and Node 22+ (only if you touch the web UI). `pip install -e '.[dev]'` brings graphify and pytest with it.

    git clone https://github.com/5p00kyy/plangraph.git && cd plangraph
    python3 -m venv .venv && .venv/bin/pip install -e '.[dev]'
    cd web && npm ci && cd ..          # only for web UI work

The layout: the Python engine is in `plangraph/`, the web UI source in `web/`, tests in `tests/`, docs in `docs/`.

## Never point development at your real plans

Use a scratch plans folder containing a `.plangraph-scratch` marker file, and keep the journal out of your real history:

    mkdir -p /tmp/pg-scratch/journal && touch /tmp/pg-scratch/.plangraph-scratch
    export PLANGRAPH_VAULT=/tmp/pg-scratch PLANGRAPH_JOURNAL_DIR=/tmp/pg-scratch/journal

Without the second variable, the journal still writes to `~/.local/share/plangraph/journal`, which is your live history. Actions that would touch real agents or boards refuse to run against a scratch folder.

## Tests

    .venv/bin/python -m pytest -q                    # everything (a few minutes)
    .venv/bin/python -m pytest -q -m "not live"      # what CI runs

Tests marked `live` need a headless Chromium (and tests that skip themselves without one are tagged automatically); CI deselects them. For screenshot checks locally, set up Playwright as in the [README](README.md#screen-checks-need-node-and-playwright).

Web UI:

    cd web
    npm run typecheck && npm run build
    npm test

If you change anything under `web/`, rebuild the packaged UI and commit the result with your source change: `bash scripts/build_web.sh` (it rewrites `plangraph/web_dist`, which tests hash).

## Code conventions

- Plan files are written only through `plangraph/ops.py` (hash-guarded, atomic). Don't write plans any other way.
- Overlays (Kanban, git, the code graph) are read-only. Engine code doesn't write to them; `dispatch.py` is the one writer, through the `hermes kanban` CLI.
- Add or update a test with every behaviour change. Prefer plain, specific error messages: one line a user can act on, never a traceback.

## Commits and pull requests

- Small, focused commits. Subject in the imperative, under about 72 characters, saying what the change does ("Stop re-sending a task whose builder is still running"). Add a body when the why isn't obvious.
- You may use a prefix such as `docs:`, `web:` or `ci:` when it helps, but it isn't required.
- One logical change per pull request. Fill in the PR template: what changed, how you tested it, and a screenshot for UI changes.
- Update `CHANGELOG.md` under `## [Unreleased]` for anything a user would notice.
- Don't bump the version in a PR; releases are cut by the maintainer with `scripts/release.sh` ([docs/RELEASING.md](docs/RELEASING.md)).

## Reporting problems

Use the issue templates for bugs and feature requests. For security problems, don't open an issue: see [SECURITY.md](SECURITY.md).
