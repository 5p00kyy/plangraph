#!/usr/bin/env bash
# The maintainer channel: run the newest main on this machine before anyone else gets it.
#   scripts/run_main.sh            install origin/main if it is newer than what runs here, restart the
#                                  service, check it, and put the previous build back if the check fails
#   scripts/run_main.sh --status   say what runs here and what main is, change nothing
# Releases stay for everyone else (`plangraph update`); a release is a commit that already ran here.
#
# It waits rather than interrupt: while the service keeps a child process (a landing check running)
# it does nothing and says so, and the next run tries again. Every run appends one JSON line to
# $STATE/channel.jsonl (installed, current, busy, failed, rolled_back), the record a release reads.
#
# Settings (environment): PLANGRAPH_UNIT (default plangraph.service, a systemd --user unit),
# PLANGRAPH_PORT (8470), PLANGRAPH_REF (origin/main), PLANGRAPH_PY (python3, builds the wheel),
# PLANGRAPH_CHANNEL_DIR (~/.local/share/plangraph/channel), PLANGRAPH_REPO (the checkout; default: the one
# this script is in). A timer can run main's own copy: git show origin/main:scripts/run_main.sh | bash -s
# Never pushes, never tags.
set -euo pipefail
root="${PLANGRAPH_REPO:-$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)}"
unit="${PLANGRAPH_UNIT:-plangraph.service}"
port="${PLANGRAPH_PORT:-8470}"
ref="${PLANGRAPH_REF:-origin/main}"
py="${PLANGRAPH_PY:-python3}"
state="${PLANGRAPH_CHANNEL_DIR:-$HOME/.local/share/plangraph/channel}"
mode=run
[ "${1:-}" = "--status" ] && mode=status
mkdir -p "$state/wheels"

say() { echo "run_main: $*"; }
record() {  # result sha [note]
  local note="${3:-}"
  printf '{"ts": %s, "result": "%s", "sha": "%s", "note": "%s"}\n' \
    "$(date +%s)" "$1" "$2" "${note//\"/\'}" >> "$state/channel.jsonl"
}

git -C "$root" fetch -q origin 2>/dev/null || say "fetch failed; using the ref as it is"
want="$(git -C "$root" rev-parse --short=12 "$ref")"
have="$(cat "$state/current" 2>/dev/null || echo none)"

if [ "$mode" = status ]; then
  say "running $have, $ref is $want"
  [ -f "$state/channel.jsonl" ] && tail -n 3 "$state/channel.jsonl"
  exit 0
fi
if [ "$want" = "$have" ]; then
  say "already running $want"; exit 0
fi

# The service starts short-lived helpers all the time; only a child that stays (a landing check) means
# busy. Look for a moment with no children for up to PLANGRAPH_GAP_WAIT seconds (default 120).
pid="$(systemctl --user show -p MainPID --value "$unit" 2>/dev/null || echo 0)"
if [ -n "$pid" ] && [ "$pid" != 0 ]; then
  left="${PLANGRAPH_GAP_WAIT:-120}"
  while pgrep -P "$pid" >/dev/null 2>&1; do
    if [ "$left" -le 0 ]; then
      say "busy: $unit has a check running; trying again next time"
      record busy "$want"; exit 0
    fi
    sleep 2; left=$((left - 2))
  done
fi

# Build a wheel from the committed tree at $want. The version gets a local label (0.2.1+g<sha>) so
# `plangraph --version` says which commit runs, and a later real release still counts as newer.
work="$(mktemp -d)"; trap 'rm -rf "$work"' EXIT
git -C "$root" archive "$want" | tar -x -C "$work"
sed -i -E "0,/^version = \"([^\"+]+)\"/s//version = \"\\1+g$want\"/" "$work/pyproject.toml"
if ! "$py" -m pip wheel -q --no-deps -w "$work/dist" "$work" >"$work/build.log" 2>&1; then
  say "the wheel for $want did not build; nothing changed"; tail -n 5 "$work/build.log" >&2
  record failed "$want" "build"; exit 1
fi
wheel="$(ls "$work"/dist/plangraph-*.whl | head -n 1)"
cp "$wheel" "$state/wheels/"
wheel="$state/wheels/$(basename "$wheel")"

install() { pipx install -q --force "$1" >/dev/null 2>&1 && systemctl --user restart "$unit"; }
healthy() {  # sha: the version names it (a release has no sha to check), the API answers JSON, / serves the app
  if [[ "$1" =~ ^[0-9a-f]{7,}$ ]]; then plangraph --version 2>/dev/null | grep -q "g$1" || return 1; fi
  for _ in $(seq 1 30); do
    if curl -fsS -m 3 "http://127.0.0.1:$port/api/plans" 2>/dev/null | grep -q '^[[{]' &&
       curl -fsS -m 3 "http://127.0.0.1:$port/" 2>/dev/null | grep -qi '<html'; then return 0; fi
    sleep 1
  done
  return 1
}

prev="$(cat "$state/current.wheel" 2>/dev/null || true)"
if install "$wheel" && healthy "$want"; then
  echo "$want" > "$state/current"; echo "$wheel" > "$state/current.wheel"
  say "now running $want (was $have)"; record installed "$want" "was $have"
  # keep the five newest wheels: enough to roll back, not a growing pile
  ls -t "$state"/wheels/plangraph-*.whl | tail -n +6 | while read -r old; do rm -f "$old"; done
  exit 0
fi

say "$want failed its check"
if [ -n "$prev" ] && [ -f "$prev" ] && install "$prev" && healthy "$have"; then
  say "put $have back"; record rolled_back "$want" "back to $have"
else
  say "could not put the previous build back: needs a person"; record failed "$want" "no rollback"
fi
exit 1
