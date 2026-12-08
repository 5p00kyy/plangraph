// Every plan on a running scratch server: no two map cards may overlap (the unlinked lane once put two on top of each other).
// PLANGRAPH_PORT=8473 node e2e/card-overlap.mjs   (a scratch vault only; this reads, never writes)
import { chromium } from 'playwright'
const PORT = process.env.PLANGRAPH_PORT || '8471', U = `http://127.0.0.1:${PORT}`
const b = await chromium.launch(), p = await b.newPage({ viewport: { width: 1440, height: 900 } })
const plans = (await (await fetch(U + '/api/plans')).json()).map((x) => x.path)
let bad = 0
for (const pl of plans) {
  await p.goto(`${U}/#/plan/` + encodeURI(pl)); await p.waitForTimeout(500)
  await p.locator('[data-testid="view-plan"]').click().catch(() => {}); await p.waitForTimeout(900)
  const o = await p.evaluate(() => { const cs = [...document.querySelectorAll('.card')].map((c) => ({ id: c.dataset.node, r: c.getBoundingClientRect() })), o = []
    for (let i = 0; i < cs.length; i++) for (let j = i + 1; j < cs.length; j++) { const a = cs[i].r, c = cs[j].r; if (a.left < c.right - 1 && a.right > c.left + 1 && a.top < c.bottom - 1 && a.bottom > c.top + 1) o.push(cs[i].id + ' x ' + cs[j].id) }
    return o })
  console.log((o.length ? 'FAIL ' : 'ok   ') + pl + (o.length ? ' ' + o.join(', ') : '')); bad += o.length ? 1 : 0
}
await b.close(); process.exit(bad ? 1 : 0)
