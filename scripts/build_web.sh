#!/usr/bin/env bash
# Build the web UI and copy it into plangraph/web_dist, which ships as package data
# (so a plain `pip install .` serves the UI). Source maps are left out to keep it small.
# Run this after changing anything under web/, and commit the result.
set -euo pipefail
root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
out="$root/plangraph/web_dist"
cd "$root/web"
# A card worktree symlinks web/node_modules to the main checkout's; `npm ci` there would wipe the shared copy
# under every other builder. Install only when node_modules is missing.
if [ ! -e node_modules ]; then npm ci; fi
npm run build
rm -rf "$out"
mkdir -p "$out"
cp -R dist/. "$out/"
find "$out" -name '*.map' -delete
echo "build_web: $out/version.json records a hash of web/src + package files, compared in tests/test_web_dist.py"
cat "$out/version.json"
echo "build_web: $(find "$out" -type f | wc -l) files, $(du -sh "$out" | cut -f1) in plangraph/web_dist"
