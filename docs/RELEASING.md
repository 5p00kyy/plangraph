# Releasing

plangraph uses [Semantic Versioning](https://semver.org). The version lives in one place: `version` in `pyproject.toml`. `plangraph --version`, `plangraph.__version__`, `GET /api/version` and the built wheel all read it from there.

## The flow

| Version | What it holds | Cut from |
|---|---|---|
| Patch, `0.4.1` | bug fixes only | `main` |
| Test version, `0.5.0rc1` | the next minor, for people who agreed to try it | `0.5` |
| Minor, `0.5.0` | the last test version that held up, plus nothing new | `main`, after `0.5` is merged into it |

1. Fixes go to `main` as they are ready, and ship as patches the whole time. A minor is built on a branch named after it (`0.5`).
2. After each fix, merge `main` into `0.5`, so the version branch has every fix that has shipped. Do this before tagging the patch: while the machine follows `0.5`, the patch passes the run check only after `main` has been merged into `0.5`, installed there and soaked.
3. Cut test versions from `0.5`: bump on the branch, push the branch, and tag that commit there once its checks pass. CI runs on pushes to `0.5` as it does on `main`. `main` stays the released version plus fixes, so a patch can still be cut from it while the minor is being tried.
4. The maintainer's machine follows the test version: set `PLANGRAPH_REF=origin/0.5` in the environment of the timer that runs `scripts/run_main.sh`. A one-off setting on the command line is undone by the next timer run, which installs `main` again, so put it where the timer reads it.
5. What a tester trips over becomes an issue. If the released version does it too, fix it on `main` and merge `main` into `0.5`. If only the unreleased one does, fix it on `0.5`, and it reaches `main` when the branch is merged. Cut `rc2`, `rc3` as needed.
6. When the rules under [When to release](#when-to-release) hold for the newest test version, merge `0.5` into `main` with one pull request. Then remove `PLANGRAPH_REF` from the timer's environment so the machine follows `origin/main` again, let the merged commit install and soak, and only then cut `0.5.0` from `main`.

An urgent fix for the released minor while `main` already holds the next one: branch `release/0.4` from the last 0.4 tag, push it, bring the fix in with a pull request to that branch, and cut the patch there. Pass `--no-run-check` when tagging, because that branch never runs on the maintainer's machine. Put the same fix on `main`.

## Run main before releasing it

The maintainer's own machine runs the newest `main`, so a release is a commit that has already done real work. While a minor is being tried it follows that version's branch instead, with `PLANGRAPH_REF=origin/0.5` in the timer's environment. `scripts/run_main.sh` installs what `PLANGRAPH_REF` names (`origin/main` unless it is set) when it is newer than what runs, restarts the service, checks that the version names the commit and the app answers, and puts the previous build back if not. It waits while a landing check is running. Run it from a timer; `scripts/run_main.sh --status` says what runs. Each run adds a line to `~/.local/share/plangraph/channel/channel.jsonl`. Everyone else stays on releases through `plangraph update`.

`scripts/release.sh --tag` enforces this: it refuses a commit that `scripts/run_main.sh` never recorded as installed here (a later installed commit that contains it counts), one that has run for less than two hours, and one that was rolled back. Two hours is about how long faults have taken to show up under real work; `PLANGRAPH_RELEASE_SOAK_HOURS` changes it. A contributor without a machine running `main` passes `--no-run-check`, and the script says so in its output.

## Cut a release

1. Make sure `main` is green and the `## [Unreleased]` section of `CHANGELOG.md` is ready to be the release notes. That section is published as they are, so write it for someone who has never seen the project:
   - a sentence or two first, before any heading, on what this release is about;
   - the changes under Added, Changed, Fixed or Removed, in words a user knows (no internal names), one change per bullet;
   - `### Upgrading` last, saying what someone on the previous release does about their plans ("Plans from 0.3 open unchanged", or the steps when the format changed).

   Maintainer-only changes (release scripts, CI) stay out. `python scripts/release_notes.py --check <version>` checks the shape and the house style; the bump prints every pull request merged since the last tag so nothing is missed.
2. `main` only takes pull requests, so the bump goes through one. From a clean, up-to-date `main`:

       git switch -c release/v0.2.0
       scripts/release.sh 0.2.0

   It bumps `version` in `pyproject.toml` (and in the bundled Hermes gate plugin's `plugin.yaml`), turns `## [Unreleased]` into `## [0.2.0] - <today>` (and opens a fresh empty `## [Unreleased]` above it), updates the compare links at the bottom, points the install steps in `README.md` and `docs/hermes.md` at `v0.2.0`, and commits as `Release v0.2.0`. It never pushes and does not tag.
3. Push the branch, open a pull request and merge it once the checks pass.
4. Tag the merged commit on `main` (a squash merge replaces the branch's commit, so tagging before the merge would tag a commit that never reaches `main`):

       git switch main && git pull
       scripts/release.sh --tag 0.2.0
       git push origin v0.2.0

   `--tag` refuses unless `pyproject.toml` already says `0.2.0`, the commit is on `origin/main` and the notes pass the check.
5. The `release` workflow (`.github/workflows/release.yml`) builds on the tag: it checks the tag matches `pyproject.toml` and the notes are ready, rebuilds the web UI, and builds the sdist and wheel (with `web_dist` and the examples inside). It does not publish anything.
6. Publish the release from your own account, so it shows a person, not a bot:

       scripts/release.sh --publish 0.2.0

   It waits for the tag's workflow, downloads the files it built, and creates the GitHub Release titled `v0.2.0` with that version's CHANGELOG section as the notes and both files attached.

### A test version

The same steps on the version branch `0.5` (see [The flow](#the-flow)), with `0.5.0rc1` as the version: bump on the branch, push the branch, tag the pushed commit there, publish. No pull request; the branch reaches `main` only when `0.5.0` is about to be released. The notes stay under `## [Unreleased]` and are published from there, so they must be ready; they get their date and number when `0.5.0` is cut. The README keeps naming the last release, and GitHub marks the test version as a pre-release. `plangraph update` never offers one. Testers install it by name:

    pipx install --force git+https://github.com/5p00kyy/plangraph@v0.5.0rc1

They have to be told about `rc2`. The finished `0.5.0` is offered to them like any other update.

## Where releases go

Releases are on GitHub only. The name `plangraph` on PyPI belongs to an unrelated project, so plangraph is not published there and the workflow has no PyPI step. Users install from a clone checked out at the release tag (the README's install steps) or from the wheel attached to the GitHub Release. Cloning `main` gets unreleased work; that is for contributors.

## If something goes wrong

- Wrong tag pushed: it stays, because the repository does not allow a `v*` tag to be moved or deleted. Don't publish it; fix the problem and cut the next patch or test version.
- The workflow refuses with "tag does not match pyproject": the tag and `version` disagree. Cut the next version with `scripts/release.sh`, which keeps them together.
- A release is bad after publishing: don't reuse the version. Fix forward with the next patch release.

## When to release

A release is a decision, not something that follows every merge. `main` holds the released version plus fixes; the next minor's finished work collects on its version branch (`0.5`). The README installs the latest tag, so fixes can sit on `main` for weeks before they ship as a patch.

- **Minor (0.x.0):** one per theme. It ships when its milestone is done or explicitly cut, at least two weeks after the last minor, and only after a real project other than plangraph has been built on it.
- **Patch (0.x.y):** bug fixes only, never a new option or a change in how something works. Ordinary fixes are batched, at most one patch a week, and they have run on the maintainer's machine through real work first. These ship the same day instead: a regression in the current minor, lost or corrupted plan files, a Hermes update that breaks plangraph, or a documented install or `plangraph update` that fails. A small improvement waits for the next minor.
- Before tagging: CI is green on the exact commit and the version's CHANGELOG section passes `scripts/release_notes.py --check`, including an Upgrading section that says what to do about plans. A check that cannot run blocks the release.

## What 1.0 will mean

1.0 is a promise about what won't break: the plan format, the CLI's commands and flags, the supported Hermes range and the update path from the last 0.x. Before it there must be at least one person outside the project who installed a release and upgraded across a minor, two minors in a row with no plan-format break and no emergency patch, and tests that upgrade from the previous minor.

## Versioning rules of thumb

- While the major version is `0`, minor bumps may change behaviour; patch bumps are fixes only. Anything removed is warned about in the minor before, where feasible.
- A change to the plan file format that makes old plans stop working is a breaking change and gets called out under **Changed** in the CHANGELOG.
