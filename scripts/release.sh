#!/usr/bin/env bash
# Cut a release in two steps, because main only takes pull requests and a squash merge discards
# the release branch's own commit:
#   scripts/release.sh X.Y.Z         on a release branch: bump pyproject.toml, date the CHANGELOG,
#                                    point the install docs at vX.Y.Z, commit. Then PR and merge it.
#   scripts/release.sh --tag X.Y.Z   on main after the merge (a test version: on its version branch X.Y):
#                                    tag the commit, which must have already run on this machine
#                                    (scripts/run_main.sh).
#   scripts/release.sh --publish X.Y.Z  after pushing the tag: wait for its workflow to build the files and
#                                    create the GitHub Release from this account, notes from CHANGELOG.md.
# X.Y.ZrcN is a test version of X.Y.Z: same steps, but the notes stay under [Unreleased], the install docs keep
# naming the last release, and it is published as a pre-release, which `plangraph update` never offers.
# Never pushes.
set -euo pipefail
root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$root"

die() { echo "release: $*" >&2; exit 1; }
mode=bump
ci_check=1
run_check=1
positional=()
for arg in "$@"; do
  case "$arg" in
    --tag) mode=tag ;;
    --publish) mode=publish ;;
    --no-ci-check) ci_check=0 ;;
    --no-run-check) run_check=0 ;;
    *) positional+=("$arg") ;;
  esac
done
new="${positional[0]:-}"
if [[ ! "$new" =~ ^[0-9]+\.[0-9]+\.[0-9]+(rc[1-9][0-9]*)?$ ]]; then
  echo "usage: scripts/release.sh X.Y.Z[rcN] | --tag X.Y.Z [--no-ci-check] [--no-run-check] | --publish X.Y.Z   (semantic version, no leading v)" >&2; exit 2
fi
tag="v$new"
rc=0; [[ "$new" == *rc* ]] && rc=1

if [[ "$mode" == publish ]]; then
  # The tag's workflow builds the files; the Release is created here, under the maintainer's own account,
  # with the CHANGELOG section as its notes.
  command -v gh >/dev/null 2>&1 || die "gh is needed to publish the release"
  git ls-remote --exit-code --tags origin "refs/tags/$tag" >/dev/null || die "$tag is not on origin; push it first"
  gh release view "$tag" >/dev/null 2>&1 && die "a release for $tag already exists"
  py="python3"; [[ -x .venv/bin/python ]] && py=".venv/bin/python"
  "$py" scripts/release_notes.py --check "$new" || die "the release notes for $new are not ready (see above)"
  run=""
  for _ in $(seq 1 60); do
    run="$(gh run list --workflow release.yml --branch "$tag" --json databaseId,status,conclusion \
           --jq '.[0] | select(.status == "completed") | "\(.databaseId) \(.conclusion)"' 2>/dev/null || true)"
    [[ -n "$run" ]] && break
    sleep 20
  done
  [[ -n "$run" ]] || die "the release workflow for $tag has not finished; run this again once it has"
  [[ "${run#* }" == success ]] || die "the release workflow for $tag did not succeed (${run#* }); see gh run view ${run%% *}"
  dist="$(mktemp -d)"; trap 'rm -rf "$dist"' EXIT
  gh run download "${run%% *}" -n dist -D "$dist" || die "could not download the built files from run ${run%% *}"
  "$py" scripts/release_notes.py "$new" > "$dist/notes.md"
  gh release create "$tag" "$dist"/*.whl "$dist"/*.tar.gz --verify-tag --title "$tag" --notes-file "$dist/notes.md" $( ((rc)) && echo --prerelease ) \
    || die "gh could not create the release"
  echo "Published $tag: $(gh release view "$tag" --json url --jq .url)"
  exit 0
fi

[[ -z "$(git status --porcelain --untracked-files=no)" ]] || die "the working tree has uncommitted changes"
git rev-parse -q --verify "refs/tags/$tag" >/dev/null && die "tag $tag already exists"
cur="$(sed -n 's/^version *= *"\([^"]*\)".*/\1/p' pyproject.toml | head -1)"
[[ -n "$cur" ]] || die "no version found in pyproject.toml"

# A release is a commit that already ran here. scripts/run_main.sh appends one JSON line per run to the
# channel record (installed, current, busy, failed, rolled_back), and only a commit with an installed
# line that has soaked can be tagged.
ran_here() {  # sha: the 12-char short sha of the commit being tagged
  local sha="$1" cand cands=("$1") rec line l_sha l_ts ran_at now age left parent changed
  rec="${PLANGRAPH_CHANNEL_DIR:-$HOME/.local/share/plangraph/channel}/channel.jsonl"
  local soak="${PLANGRAPH_RELEASE_SOAK_HOURS:-2}"
  [[ "$soak" =~ ^[0-9]+$ ]] || die "PLANGRAPH_RELEASE_SOAK_HOURS must be a whole number of hours, not '$soak'"
  # The release commit itself (the version bump a pull request merges) never ran here. It counts as
  # run when it changes nothing but the version files and the install docs, and the commit it builds on
  # ran here.
  if parent="$(git rev-parse -q --verify "$sha^1")"; then
    changed="$(git diff --name-only "$parent" "$sha")"
    if [[ -n "$changed" ]] && ! grep -qvE '^(pyproject\.toml|CHANGELOG\.md|README\.md|docs/hermes\.md|plangraph/hermes_assets/plugins/plangraph-gate/plugin\.yaml)$' <<<"$changed"; then
      cands+=("$(git rev-parse --short=12 "$parent")")
    fi
  fi
  for cand in "${cands[@]}"; do
    ran_at=""
    if [[ -f "$rec" ]]; then
      while IFS= read -r line; do
        l_sha="$(sed -n 's/.*"sha": *"\([^"]*\)".*/\1/p' <<<"$line")"
        [[ -n "$l_sha" ]] || continue
        if grep -q '"result": *"rolled_back"' <<<"$line"; then
          if [[ "$l_sha" == "$cand" ]]; then
            die "$cand was rolled back here (see $rec); it never stayed up, so it cannot be released"
          fi
          continue
        fi
        grep -q '"result": *"installed"' <<<"$line" || continue
        if [[ "$l_sha" != "$cand" ]]; then     # a later commit on main that contains it
          git cat-file -e "$l_sha^{commit}" 2>/dev/null || continue
          git merge-base --is-ancestor "$cand" "$l_sha" 2>/dev/null || continue
        fi
        l_ts="$(sed -n 's/.*"ts": *\([0-9][0-9]*\).*/\1/p' <<<"$line")"
        [[ -n "$l_ts" ]] || continue
        if [[ -z "$ran_at" || "$l_ts" -lt "$ran_at" ]]; then ran_at="$l_ts"; fi
      done < "$rec"
    fi
    [[ -n "$ran_at" ]] || continue         # nothing for this one: try the parent of a release commit
    now="$(date +%s)"
    age=$(( now - ran_at ))
    if (( age < soak * 3600 )); then
      left="$(awk -v a="$age" -v s="$soak" 'BEGIN { printf "%.1f", (s * 3600 - a) / 3600 }')"
      age="$(awk -v a="$age" 'BEGIN { printf "%.1f", a / 3600 }')"
      die "$cand ran here ${age}h ago; PLANGRAPH_RELEASE_SOAK_HOURS=${soak} has not passed yet: about ${left}h left before it can be released"
    fi
    return 0
  done
  die "$sha never ran here; run scripts/run_main.sh first"
}

if [[ "$mode" == tag ]]; then
  [[ "$cur" == "$new" ]] || die "pyproject.toml is at $cur, not $new: merge the release pull request first, then run this on main"
  ((rc)) || grep -q "^## \[$new\]" CHANGELOG.md || die "CHANGELOG.md has no '## [$new]' section"
  # The section is the release notes: a summary, the changes, and an Upgrading section (scripts/release_notes.py).
  py="python3"; [[ -x .venv/bin/python ]] && py=".venv/bin/python"
  "$py" scripts/release_notes.py --check "$new" || die "the release notes for $new are not ready (see above)"
  if git rev-parse -q --verify refs/remotes/origin/main >/dev/null; then
    # a test version is cut from the version's own branch (X.Y); a finished one must be on main, or on
    # the release branch of an urgent fix for the last minor while main already holds the next one.
    on_branch() { git rev-parse -q --verify "$1" >/dev/null && git merge-base --is-ancestor HEAD "$1"; }
    if ((rc)); then
      on_branch origin/main || on_branch "refs/remotes/origin/${new%.*}" \
        || die "HEAD is not on origin/main or origin/${new%.*}: tag the commit that was pushed to one of them"
    else
      on_branch origin/main || on_branch "refs/remotes/origin/release/${new%.*}" \
        || die "HEAD is not on origin/main: tag the merged release commit on main, not the release branch"
    fi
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
  # A release is a commit that already ran here: scripts/run_main.sh records every run in the channel
  # record, and only a commit with an installed line that has soaked can be tagged. A checkout that does
  # not know what main is (no origin/main) cannot read the record against it, so it is not checked.
  if [[ "$run_check" == 0 ]]; then
    echo "release: --no-run-check given; skipping the run check for this commit."
  elif ! git rev-parse -q --verify refs/remotes/origin/main >/dev/null; then
    echo "release: this checkout has no origin/main, so the run record cannot be read against main; tagging without checking it."
  else
    ran_here "$(git rev-parse --short=12 HEAD)"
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
# The last release, which is not $cur when a test version came in between.
last="$(sed -n 's|^\[Unreleased\]: .*/compare/v\(.*\)\.\.\.HEAD$|\1|p' CHANGELOG.md | head -1)"
last="${last:-$cur}"
python3 - "$last" "$new" "$today" "$rc" <<'PY'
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
if sys.argv[4] == "1":
    sys.exit(0)   # a test version: the notes and the install steps wait for the release itself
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

echo "Merged since v$last, for the release notes (each change a user would notice belongs in them):"
git log --format='  %s' "v$last..HEAD^" 2>/dev/null || true
py="python3"; [[ -x .venv/bin/python ]] && py=".venv/bin/python"
"$py" scripts/release_notes.py --check "$new" || echo "Edit the $( ((rc)) && echo Unreleased || echo "$new" ) section of CHANGELOG.md until the check above passes, and amend the commit."
echo "Committed the $new release on $(git rev-parse --abbrev-ref HEAD). Nothing was pushed or tagged. Next:"
if ((rc)); then
  echo "  push this version branch, then tag that commit there once its checks pass:"
else
  echo "  push this branch, open a pull request and merge it once the checks pass, then on the updated main:"
fi
echo "  scripts/release.sh --tag $new && git push origin $tag && scripts/release.sh --publish $new"
