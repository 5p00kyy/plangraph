---
name: plangraph-look
description: "Use when a plangraph brief ends with a Look at it step: render the preview, view both PNGs, fix what looks wrong."
---

# Look at the page

A plan with `preview:` in its frontmatter gets a look step at the end of every worker brief.
The code compiling is not enough: you must actually see the page.

## Procedure

1. Run `plangraph see <plan path> --node <node id>` (both are in the brief's Look at it section).
   It renders the plan's `preview:` entry and writes two PNGs: one phone-sized, one desktop.
2. Open **both** PNGs with your vision tool. Reading the source does not count.
3. Check each image for:
   - black bars, letterboxing, or blank regions where content should be
   - stretched or squashed layout; elements cut off at an edge
   - overlapping or misaligned UI; text unreadable or too small to tap
   - console errors reported by the render
   - measure before judging a black bar: a near-black strip exactly 1px along the bottom and right
     edge is the renderer's capture frame. Decode the PNG with stdlib `zlib` and sample edge pixels
     instead of trusting the impression at thumbnail size.
   - content below the fold in the phone PNG is only a fault if it is unreachable: the screenshot is
     one viewport. If the screen container scrolls, prove the element lands in view after scrolling
     it (CDP device-metrics override at the phone viewport, then read its bounding rect) and report
     that instead of restyling.
4. Fix what looks wrong in your own files, then run `plangraph see` again and re-look.
   At most two fix-and-re-look rounds; if it still looks wrong, stop and report it.
5. End your report with a `Looked:` line: what you checked and the paths of the PNGs you looked at.

If `element-visible` can never pass because nothing in the preview loads your new `web/*.js` (index.html is usually owned by no card): prove the fix on a scratch mount with the hook lines added there, run the real `see` too, and block for the loader decision. See `references/preview-loader-gaps.md` for the exact runner recipe and preview-mode pitfalls.

If another card's overlay covers the page so your screen never shows, see the second section of
`references/preview-loader-gaps.md` (a per-node `?screen=` query on the `screen:` line may fix it).

## Completion criterion

Both PNGs have been opened with a vision tool, every fault found was fixed or reported, and the
report carries the `Looked:` line with both PNG paths.
