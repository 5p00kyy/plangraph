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
if [[ "${1:-}" == "--tag" ]]; then mode=tag; shift; fi
new="${1:-}"
if [[ ! "$new" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]]; then
  echo "usage: scripts/release.sh X.Y.Z | --tag X.Y.Z   (semantic version, no leading v)" >&2; exit 2
fi
tag="v$new"

[[ -z "$(git status --porcelain --untracked-files=no)" ]] || die "the working tree has uncommitted changes"
git rev-parse -q --verify "refs/tags/$tag" >/dev/null && die "tag $tag already exists"
cur="$(sed -n 's/^version *= *"\([^"]*\)".*/\1/p' pyproject.toml | head -1)"
[[ -n "$cur" ]] || die "no version found in pyproject.toml"

if [[ "$mode" == tag ]]; then
  [[ "$cur" == "$new" ]] || die "pyproject.toml is at $cur, not $new: merge the release pull request first, then run this on main"
  grep -q "^## \[$new\]" CHANGELOG.md || die "CHANGELOG.md has no '## [$new]' section"
  if git rev-parse -q --verify refs/remotes/origin/main >/dev/null; then
    git merge-base --is-ancestor HEAD origin/main \
      || die "HEAD is not on origin/main: tag the merged release commit on main, not the release branch"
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
c = c.replace("## [Unreleased]", f"## [Unreleased]\n\n## [{new}] - {today}", 1)
repo = "https://github.com/5p00kyy/plangraph"
c = re.sub(r"(?m)^\[Unreleased\]:.*$", f"[Unreleased]: {repo}/compare/v{new}...HEAD\n[{new}]: {repo}/compare/v{old}...v{new}", c, count=1)
open("CHANGELOG.md", "w", encoding="utf-8").write(c)
PY

git add pyproject.toml CHANGELOG.md README.md docs/hermes.md plangraph/hermes_assets/plugins/plangraph-gate/plugin.yaml
git commit -q -m "Release $tag"

echo "Committed the $new release on $(git rev-parse --abbrev-ref HEAD). Nothing was pushed or tagged. Next:"
echo "  push this branch, open a pull request and merge it once the checks pass, then on the updated main:"
echo "  scripts/release.sh --tag $new && git push origin $tag"
