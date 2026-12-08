#!/usr/bin/env bash
# Cut a release locally: bump pyproject.toml, date the CHANGELOG, commit and tag. Never pushes.
# Usage: scripts/release.sh X.Y.Z
set -euo pipefail
root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$root"

new="${1:-}"
if [[ ! "$new" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]]; then
  echo "usage: scripts/release.sh X.Y.Z   (semantic version, no leading v)" >&2; exit 2
fi
tag="v$new"

[[ -z "$(git status --porcelain --untracked-files=no)" ]] || { echo "release: the working tree has uncommitted changes" >&2; exit 1; }
git rev-parse -q --verify "refs/tags/$tag" >/dev/null && { echo "release: tag $tag already exists" >&2; exit 1; }

old="$(sed -n 's/^version *= *"\([^"]*\)".*/\1/p' pyproject.toml | head -1)"
[[ -n "$old" ]] || { echo "release: no version found in pyproject.toml" >&2; exit 1; }
[[ "$old" != "$new" ]] || { echo "release: pyproject.toml is already at $new" >&2; exit 1; }
grep -q '^## \[Unreleased\]' CHANGELOG.md || { echo "release: CHANGELOG.md has no '## [Unreleased]' heading" >&2; exit 1; }
# The Unreleased section must say something.
body="$(awk '/^## \[Unreleased\]/{f=1;next} /^## \[/{f=0} f' CHANGELOG.md | grep -v '^[[:space:]]*$' || true)"
[[ -n "$body" ]] || { echo "release: the [Unreleased] section of CHANGELOG.md is empty; write what changed first" >&2; exit 1; }

today="$(date +%F)"
python3 - "$old" "$new" "$today" <<'PY'
import re, sys
old, new, today = sys.argv[1:4]
p = open("pyproject.toml", encoding="utf-8").read()
p, n = re.subn(r'(?m)^version\s*=\s*"[^"]+"', f'version = "{new}"', p, count=1)
assert n == 1, "version line not found"
open("pyproject.toml", "w", encoding="utf-8").write(p)

c = open("CHANGELOG.md", encoding="utf-8").read()
c = c.replace("## [Unreleased]", f"## [Unreleased]\n\n## [{new}] - {today}", 1)
repo = "https://github.com/5p00kyy/plangraph"
c = re.sub(r"(?m)^\[Unreleased\]:.*$", f"[Unreleased]: {repo}/compare/v{new}...HEAD\n[{new}]: {repo}/compare/v{old}...v{new}", c, count=1)
open("CHANGELOG.md", "w", encoding="utf-8").write(c)
PY

git add pyproject.toml CHANGELOG.md
git commit -q -m "Release $tag"
git tag -a "$tag" -m "plangraph $new"

echo "Released $new locally (commit and tag $tag). Nothing was pushed. To publish:"
echo "  git push origin main && git push origin $tag"
