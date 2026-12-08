# Releasing

plangraph uses [Semantic Versioning](https://semver.org). The version lives in one place: `version` in `pyproject.toml`. `plangraph --version`, `plangraph.__version__`, `GET /api/version` and the built wheel all read it from there.

## Cut a release

1. Make sure `main` is green and the `## [Unreleased]` section of `CHANGELOG.md` lists what changed, in plain words a user cares about (Added, Changed, Fixed, Removed).
2. Run the script from a clean `main`:

       scripts/release.sh 0.2.0

   It bumps `version` in `pyproject.toml`, turns `## [Unreleased]` into `## [0.2.0] - <today>` (and opens a fresh empty `## [Unreleased]` above it), updates the compare links at the bottom, commits as `Release v0.2.0` and creates the annotated tag `v0.2.0`. It never pushes; it prints the commands.
3. Push the commit and the tag:

       git push origin main
       git push origin v0.2.0

4. The `release` workflow (`.github/workflows/release.yml`) takes it from there. On a `v*` tag it checks the tag matches `pyproject.toml`, rebuilds the web UI, builds the sdist and wheel (with `web_dist` and the examples inside), and creates a GitHub Release titled with the tag (`v0.2.0`), with that version's CHANGELOG section as the notes and both files attached.

## Publishing to PyPI

The workflow has a PyPI step that is off by default. To turn it on, set the repository variable `PUBLISH_TO_PYPI` to `true` (Settings > Secrets and variables > Actions > Variables) and configure a [trusted publisher](https://docs.pypi.org/trusted-publishers/) for the `plangraph` project pointing at `release.yml`. No token is stored.

## If something goes wrong

- Wrong tag pushed before the workflow ran: delete the tag locally and on the remote (`git tag -d vX.Y.Z && git push origin :refs/tags/vX.Y.Z`), fix, and tag again.
- The workflow refuses with "tag does not match pyproject": the tag and `version` disagree. Delete the tag and use `scripts/release.sh`, which keeps them together.
- A release is bad after publishing: don't reuse the version. Fix forward with the next patch release.

## Versioning rules of thumb

- While the major version is `0`, minor bumps may change behaviour; patch bumps are fixes only.
- A change to the plan file format that makes old plans stop working is a breaking change and gets called out under **Changed** in the CHANGELOG.
