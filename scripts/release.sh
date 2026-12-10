#!/usr/bin/env bash
# Cut a release in two steps, because main only takes pull requests and a squash merge discards
# the release branch's own commit:
#   scripts/release.sh X.Y.Z         on a release branch: bump pyproject.toml, date the CHANGELOG,
#                                    point the install docs at vX.Y.Z, commit. Then PR and merge it.
#   scripts/release.sh --tag X.Y.Z   on main after the merge: tag the merged commit.
# Never pushes.
set -euo pipefail
root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$root"

die() { echo "release: $*" >&2; exit 1; }
mode=bump
ci_check=1
positional=()
for arg in "$@"; do
  case "$arg" in
    --tag) mode=tag ;;
    --no-ci-check) ci_check=0 ;;
    *) positional+=("$arg") ;;
  esac
done
new="${positional[0]:-}"
if [[ ! "$new" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]]; then
  echo "usage: scripts/release.sh X.Y.Z | --tag X.Y.Z [--no-ci-check]   (semantic version, no leading v)" >&2; exit 2
fi
tag="v$new"

[[ -z "$(git status --porcelain --untracked-files=no)" ]] || die "the working tree has uncommitted changes"
git rev-parse -q --verify "refs/tags/$tag" >/dev/null && die "tag $tag already exists"
cur="$(sed -n 's/^version *= *"\([^"]*\)".*/\1/p' pyproject.toml | head -1)"
[[ -n "$cur" ]] || die "no version found in pyproject.toml"

if [[ "$mode" == tag ]]; then
  [[ "$cur" == "$new" ]] || die "pyproject.toml is at $cur, not $new: merge the release pull request first, then run this on main"
  grep -q "^## \[$new\]" CHANGELOG.md || die "CHANGELOG.md has no '## [$new]' section"
  # Every release must state, in its own section, whether the plan file format changed.
  section="$(awk -v ver="$new" '
    /^## \[/ { h=$0; sub(/^## \[/, "", h); sub(/\].*$/, "", h); inf=(h==ver) }
    inf
  ' CHANGELOG.md)"
  grep -qE '^Plan format:[[:space:]]*(unchanged|changed)' <<<"$section" \
    || die "the CHANGELOG.md section for $new has no 'Plan format:' line; add 'Plan format: unchanged', or 'Plan format: changed' with what to do"
  if git rev-parse -q --verify refs/remotes/origin/main >/dev/null; then
    git merge-base --is-ancestor HEAD origin/main \
      || die "HEAD is not on origin/main: tag the merged release commit on main, not the release branch"
  fi
  # The commit being tagged must have a green CI run, unless --no-ci-check skips the check.
  if [[ "$ci_check" == 0 ]]; then
    echo "release: --no-ci-check given; skipping the CI check for this commit."
  elif ! command -v gh >/dev/null 2>&1; then
    die "gh is not installed, so the CI run for this commit cannot be checked; install gh, or pass --no-ci-check to skip this check"
  elif ! git remote | grep -q .; then
    echo "release: this clone has no git remote, so there is no CI run to check; tagging without one."
  else
    sha="$(git rev-parse HEAD)"
    if ! conclusion="$(gh run list --commit "$sha" --workflow ci.yml --json conclusion --jq '.[0].conclusion' 2>&1)"; then
      die "gh could not check the CI run for $sha: $conclusion"
    fi
    if [[ "$conclusion" != "success" ]]; then
      if [[ -z "$conclusion" || "$conclusion" == "null" ]]; then
        die "no CI run was found for $sha (workflow ci.yml); wait for CI to run, or pass --no-ci-check to skip this check"
      fi
      die "the newest CI run for $sha did not succeed (conclusion: $conclusion); fix it, or pass --no-ci-check to skip this check"
    fi
    echo "release: the newest CI run for $sha succeeded."
  fi
  git tag -a "$tag" -m "plangraph $new"
  echo "Tagged $tag at $(git rev-parse --short HEAD). Nothing was pushed. To publish:"
  echo "  git push origin $tag"
  exit 0
fi

[[ "$cur" != "$new" ]] || die "pyproject.toml is already at $new"
grep -q '^## \[Unreleased\]' CHANGELOG.md || die "CHANGELOG.md has no '## [Unreleased]' heading"
# The Unreleased section must say something.
body="$(awk '/^## \[Unreleased\]/{f=1;next} /^## \[/{f=0} f' CHANGELOG.md | grep -v '^[[:space:]]*$' || true)"
[[ -n "$body" ]] || die "the [Unreleased] section of CHANGELOG.md is empty; write what changed first"

today="$(date +%F)"
python3 - "$cur" "$new" "$today" <<'PY'
import re, sys
old, new, today = sys.argv[1:4]

def edit(path, pattern, repl, want=1):
    s = open(path, encoding="utf-8").read()
    s, n = re.subn(pattern, repl, s)
    assert n == want, f"{path}: expected {want} match(es) for {pattern!r}, found {n}"
    open(path, "w", encoding="utf-8").write(s)

edit("pyproject.toml", r'(?m)^version\s*=\s*"[^"]+"', f'version = "{new}"')
# The Hermes gate plugin carries the plangraph version too.
edit("plangraph/hermes_assets/plugins/plangraph-gate/plugin.yaml", r"(?m)^version: .+$", f"version: {new}")
# The install and update steps name the release to check out.
edit("README.md", r"git clone --branch v\d+\.\d+\.\d+ ", f"git clone --branch v{new} ")
edit("docs/hermes.md", r"git checkout v\d+\.\d+\.\d+ ", f"git checkout v{new} ")

c = open("CHANGELOG.md", encoding="utf-8").read()
# The new section opens with a Plan format line the owner edits if the format changed.
c = c.replace("## [Unreleased]", f"## [Unreleased]\n\n## [{new}] - {today}\n\nPlan format: unchanged", 1)
repo = "https://github.com/5p00kyy/plangraph"
c = re.sub(r"(?m)^\[Unreleased\]:.*$", f"[Unreleased]: {repo}/compare/v{new}...HEAD\n[{new}]: {repo}/compare/v{old}...v{new}", c, count=1)
open("CHANGELOG.md", "w", encoding="utf-8").write(c)
PY

git add pyproject.toml CHANGELOG.md README.md docs/hermes.md plangraph/hermes_assets/plugins/plangraph-gate/plugin.yaml
git commit -q -m "Release $tag"

echo "Committed the $new release on $(git rev-parse --abbrev-ref HEAD). Nothing was pushed or tagged. Next:"
echo "  push this branch, open a pull request and merge it once the checks pass, then on the updated main:"
echo "  scripts/release.sh --tag $new && git push origin $tag"
