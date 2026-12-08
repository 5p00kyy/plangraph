#!/usr/bin/env bash
# Act as a stranger: clone the repo (committed HEAD) into a temp dir, make a venv, `pip install .`
# (not editable), serve on a spare port against an empty scratch vault, and assert that
#   / returns the app's HTML (not the "ui not built" JSON) and /api/plans returns JSON.
# Usage: bash scripts/fresh_install_check.sh [repo-path-or-url]   (default: the repo this script is in)
# Only the committed state is tested, so commit before running. Never touches a live vault or :8470.
set -euo pipefail

src="${1:-$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)}"
base="${TMPDIR:-/tmp}"
work="$(mktemp -d "$base/plangraph-fresh.XXXXXX")"
pid=""
cleanup() {
  if [ -n "$pid" ] && kill -0 "$pid" 2>/dev/null; then kill "$pid" 2>/dev/null || true; wait "$pid" 2>/dev/null || true; fi
  rm -rf "$work"
}
trap cleanup EXIT
fail() { echo "FAIL: $*" >&2; [ -f "$work/serve.log" ] && { echo "--- server log ---" >&2; cat "$work/serve.log" >&2; }; exit 1; }

port="$(python3 - <<'PY'
import socket
s = socket.socket(); s.bind(("127.0.0.1", 0)); print(s.getsockname()[1]); s.close()
PY
)"
[ "$port" != "8470" ] || fail "picked the live port 8470"

echo "clone   $src -> $work/repo"
git clone --quiet "$src" "$work/repo"
echo "venv    $work/v"
python3 -m venv "$work/v"
echo "install pip install . (non-editable)"
"$work/v/bin/pip" install --quiet "$work/repo" >"$work/pip.log" 2>&1 || { cat "$work/pip.log" >&2; fail "pip install failed"; }

mkdir -p "$work/vault"; touch "$work/vault/.plangraph-scratch"
# Run from the temp dir so nothing resolves to the clone's source tree; the installed package must carry the UI.
cd "$work"
echo "serve   127.0.0.1:$port (scratch vault)"
PLANGRAPH_VAULT="$work/vault" PLANGRAPH_HOST=127.0.0.1 PLANGRAPH_PORT="$port" \
  timeout 120 "$work/v/bin/plangraph-serve" >"$work/serve.log" 2>&1 &
pid=$!

up=""
for _ in $(seq 1 60); do
  kill -0 "$pid" 2>/dev/null || fail "plangraph-serve exited early"
  if curl -fsS -o /dev/null "http://127.0.0.1:$port/api/plans" 2>/dev/null; then up=1; break; fi
  sleep 0.5
done
[ -n "$up" ] || fail "server did not come up on :$port"

html="$(curl -fsS "http://127.0.0.1:$port/")" || fail "GET / failed"
case "$html" in *'<div id="root">'*) ;; *) fail "GET / is not the app HTML: ${html:0:200}" ;; esac
js="$(printf '%s' "$html" | grep -o '/assets/[^"]*\.js' | head -1)"
[ -n "$js" ] || fail "index.html references no JS bundle"
curl -fsS -o /dev/null "http://127.0.0.1:$port$js" || fail "bundle $js is not served"
plans="$(curl -fsS "http://127.0.0.1:$port/api/plans")" || fail "GET /api/plans failed"
printf '%s' "$plans" | "$work/v/bin/python" -c 'import json,sys; d=json.load(sys.stdin); assert isinstance(d,(list,dict)), d' \
  || fail "/api/plans did not return JSON: ${plans:0:200}"
grep -q "web UI is not built" "$work/serve.log" && fail "start-up said the UI is missing"

echo "PASS: / serves the app ($js), /api/plans -> ${plans:0:80}"
