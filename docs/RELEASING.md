# Releasing

plangraph uses [Semantic Versioning](https://semver.org). The version lives in one place: `version` in `pyproject.toml`. `plangraph --version`, `plangraph.__version__`, `GET /api/version` and the built wheel all read it from there.

## Run main before releasing it

The maintainer's own machine runs the newest `main`, so a release is a commit that has already done real work. `scripts/run_main.sh` installs `origin/main` when it is newer than what runs, restarts the service, checks that the version names the commit and the app answers, and puts the previous build back if not. It waits while a landing check is running. Run it from a timer; `scripts/run_main.sh --status` says what runs. Each run adds a line to `~/.local/share/plangraph/channel/channel.jsonl`. Everyone else stays on releases through `plangraph update`.

`scripts/release.sh --tag` enforces this: it refuses a commit that `scripts/run_main.sh` never recorded as installed here (a later installed commit that contains it counts), one that has run for less than two hours, and one that was rolled back. Two hours is about how long faults have taken to show up under real work; `PLANGRAPH_RELEASE_SOAK_HOURS` changes it. A contributor without a machine running `main` passes `--no-run-check`, and the script says so in its output.

## Cut a release

1. Make sure `main` is green and the `## [Unreleased]` section of `CHANGELOG.md` lists what changed, in plain words a user cares about (Added, Changed, Fixed, Removed).
2. `main` only takes pull requests, so the bump goes through one. From a clean, up-to-date `main`:

       git switch -c release/v0.2.0
       scripts/release.sh 0.2.0

   It bumps `version` in `pyproject.toml` (and in the bundled Hermes gate plugin's `plugin.yaml`), turns `## [Unreleased]` into `## [0.2.0] - <today>` (and opens a fresh empty `## [Unreleased]` above it), updates the compare links at the bottom, points the install steps in `README.md` and `docs/hermes.md` at `v0.2.0`, and commits as `Release v0.2.0`. It never pushes and does not tag.
3. Push the branch, open a pull request and merge it once the checks pass.
4. Tag the merged commit on `main` (a squash merge replaces the branch's commit, so tagging before the merge would tag a commit that never reaches `main`):

       git switch main && git pull
       scripts/release.sh --tag 0.2.0
       git push origin v0.2.0

   `--tag` refuses unless `pyproject.toml` already says `0.2.0` and the commit is on `origin/main`.
5. The `release` workflow (`.github/workflows/release.yml`) takes it from there. On a `v*` tag it checks the tag matches `pyproject.toml`, rebuilds the web UI, builds the sdist and wheel (with `web_dist` and the examples inside), and creates a GitHub Release titled with the tag (`v0.2.0`), with that version's CHANGELOG section as the notes and both files attached.

## Where releases go

Releases are on GitHub only. The name `plangraph` on PyPI belongs to an unrelated project, so plangraph is not published there and the workflow has no PyPI step. Users install from a clone checked out at the release tag (the README's install steps) or from the wheel attached to the GitHub Release. Cloning `main` gets unreleased work; that is for contributors.

## If something goes wrong

- Wrong tag pushed before the workflow ran: delete the tag locally and on the remote (`git tag -d vX.Y.Z && git push origin :refs/tags/vX.Y.Z`), fix, and tag again.
- The workflow refuses with "tag does not match pyproject": the tag and `version` disagree. Delete the tag and use `scripts/release.sh`, which keeps them together.
- A release is bad after publishing: don't reuse the version. Fix forward with the next patch release.

## When to release

A release is a decision, not something that follows every merge. Finished work collects on `main`; the README installs the latest tag, so `main` can sit ahead of it for weeks.

- **Minor (0.x.0):** one per plan. It ships when that version's plan is done or explicitly cut, normally two to four weeks apart.
- **Patch (0.x.y):** only for a regression in the current minor, lost or corrupted plan files, or a Hermes update that breaks plangraph. A small improvement waits for the next minor.
- Before tagging: CI is green on the exact commit, the version's CHANGELOG section says what an upgrading user gets, and it carries a `Plan format:` line (`unchanged`, or `changed` with what to do). A check that cannot run blocks the release.

## What 1.0 will mean

1.0 is a promise about what won't break: the plan format, the CLI's commands and flags, the supported Hermes range and the update path from the last 0.x. Before it there must be at least one person outside the project who installed a release and upgraded across a minor, two minors in a row with no plan-format break and no emergency patch, and tests that upgrade from the previous minor.

## Versioning rules of thumb

- While the major version is `0`, minor bumps may change behaviour; patch bumps are fixes only. Anything removed is warned about in the minor before, where feasible.
- A change to the plan file format that makes old plans stop working is a breaking change and gets called out under **Changed** in the CHANGELOG.
