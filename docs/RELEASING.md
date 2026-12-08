# Releasing

plangraph uses [Semantic Versioning](https://semver.org). The version lives in one place: `version` in `pyproject.toml`. `plangraph --version`, `plangraph.__version__`, `GET /api/version` and the built wheel all read it from there.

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

## Versioning rules of thumb

- While the major version is `0`, minor bumps may change behaviour; patch bumps are fixes only.
- A change to the plan file format that makes old plans stop working is a breaking change and gets called out under **Changed** in the CHANGELOG.
