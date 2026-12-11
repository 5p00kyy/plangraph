# When the preview can't load your files

`plangraph see <plan> --node <id>` loads the plan's `preview:` entry with the frontmatter `preview_query` as-is — no clicks, no navigation. If your card owns a `web/*.js` screen module but `index.html` doesn't load it, `element-visible` can never pass and `no-page-errors` trivially passes. Don't edit an unowned `index.html`: prove the fix on a scratch mount and block for the loader decision.

## A plan whose `workspace:` is a worktree-per-card flavour (every lane card)

`plangraph see <plan> --node <id>` cannot resolve a workspace for these plans and answers
`ERROR: no usable workspace (got None); set repo: in the plan`, even though the plan has a `repo:` —
a per-card `worktree::` is only resolved inside `verify.run`, never by `see`. Run the runner recipe
below instead, with the **card's own worktree root** as the root: the plan's `repo:` is the main
checkout, which does not contain your worktree's built preview, so the preview would show stale
code and `element-visible` would judge the wrong page. `plangraph verify --gate <plan> <node>` does
resolve the card's worktree and stays the authoritative hand-off check (its `run:` line is the plan's
own accept command).

## Scratch-mount proof (works in single-query kanban runs)

1. `cp -a <repo>/<preview folder>/ <scratch>/mount/`, add the hook lines (`<link rel="stylesheet" href="/x.css">`, `<script src="/x.js" defer></script>`) to the **copy's** index.html only.
2. write_file a runner script that does `from plangraph import see` (plangraph is installed in the Python that runs `plangraph`), then `facts = see.see(mount, "index.html", out=..., selectors=("#sel",), preview_query="...")` and `see.judge("element-visible #sel @phone", facts)` per check. Run it with the Python that has plangraph installed (find it with `head -1 $(command -v plangraph)`) — terminal blocks `python3 -c`, heredocs and `rm -r`/`rm -rf` in single-query mode, and `execute_code` is blocked outright.
3. Judge the acceptance lines from that run, then also run the real `plangraph see` in the worktree to show the honest current state.
4. kanban_attach of a base64-pasted PNG truncates (tens-of-KB limit in practice); cite the absolute PNG paths instead (`<out>/phone.png`, `desktop.png`, `facts.json`).

## Preview-mode module pitfalls

- The see server is static: any `/api/*` fetch 404s and lands in `notFound` — give fixtures/preview mode an inline data fallback, no fetches.
- Deep-linking via `location.hash` must wait until the shell has painted once (e.g. `#tabs .tab` exists): the shell's hashchange handler renders with data that is null until its boot fetch resolves, and the thrown error fails `no-page-errors`.
- For click-level proof, use Playwright from the project's own `node_modules` in a .mjs script; serve the mount with `python3 -m http.server` launched via terminal background=true (foreground detection rejects inline `&` server launches).
- Repaint/state helpers must scope to the whole screen container, not just the list element — controls outside the list (e.g. a play button on a pinned "current" card) silently miss state updates; an interaction probe caught exactly this.

## When another card's overlay owns the preview page

A screen module that self-mounts under the plan's `preview_query` (a sign-in overlay on `?fixtures=1`, say) can cover the whole page, so `element-visible` for any app screen reports "not on the page" however good your code is. Confirm from the screenshot (the page is the overlay, no app content). A node can carry its own query on its `screen:` line (`screen: element-visible #hud ?screen=voice`, see `see.query_of_line`; the node's key wins over the plan's), so first try a query that opens your screen. Otherwise prove your screen on a scratch mount (copy `web/`, drop the other card's `<script>` from the copy only) and block for the owner's decision; don't edit the other card's files.
