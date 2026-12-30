# plangraph web

Vite + React 19 + TypeScript + `@xyflow/react` 12 + `elkjs`. No UI kit, no CDN. Fonts are bundled with `@fontsource`: IBM Plex Sans and JetBrains Mono.

```
npm install
npm run build        # tsc --noEmit && vite build  -> web/dist (served by plangraph.api at /)
npm run dev          # vite on :5173, proxies /api -> 127.0.0.1:8471
```

Backend for development (scratch vault only: a folder you made for this, never your real plans):

```
PLANGRAPH_VAULT=<scratch vault> PLANGRAPH_PORT=8471 python -m plangraph.api
```

## Verification

```
node e2e/smoke.mjs   # real backend + dev vault: drill, lenses, waves, inspector, dry-run/apply/undo, SSE, palette, link, 409, API down
node e2e/split.mjs   # split-with-AI flow (model call mocked, preview/apply hit the real API)
node e2e/perf.mjs    # 150-leaf tree plan and 150-node flat level (Projects/Big/*.md in the scratch vault)
```
Screenshots land in `e2e/shots/`. Set `PG_URL` and `PG_VAULT` (a scratch plans folder, required) for the e2e scripts. Each script restores the vault file it edits.

## Layout

- `src/App.tsx` state, hash routing, SSE, the edit pipeline (dry-run -> preview -> apply -> effects toast with Undo)
- `src/graph.ts` visible-level model: edge lifting, transitive reduction, conflict lifting, wave/hold lookups
- `src/layout.ts` ELK layered (worker), grouped sub-flows for expanded mode
- `src/components/Map.tsx` the graph canvas (React Flow): lenses, keyboard, tween, level-of-detail
- `src/components/Outline.tsx` the outline view of the same plan
- `src/components/Factory.tsx`, `Floor.tsx` the factory board for one plan, and every live plan at once
- `src/components/Settings.tsx`, `NewPlan.tsx`, `GettingStarted.tsx` settings, the New plan dialog and the first-run checklist
- `test/` unit tests (`npm test`); `e2e/` Playwright scripts (see Verification)
