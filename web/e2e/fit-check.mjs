// Map auto-fit check: at the default view, every card in the current round plus its open blockers is fully inside the map, at a readable zoom.
// node e2e/fit-check.mjs   (server on PG_URL, default http://127.0.0.1:8475, serving a scratch vault)
import { chromium } from 'playwright'
const URL = process.env.PG_URL || 'http://127.0.0.1:8475'
const b = await chromium.launch()
let fails = 0
const ok = (c, m) => { console.log((c ? 'ok   ' : 'FAIL ') + m); if (!c) fails++ }
const plans = await (await fetch(URL + '/api/plans')).json()
for (const [w, h] of [[1600, 940], [1280, 800]]) {
  for (const pl of plans.filter((p) => (p.leaves ?? 0) <= 40 && !p.error)) {
    const page = await b.newPage({ viewport: { width: w, height: h } })
    await page.addInitScript(() => { localStorage.setItem('pg.seen.' + location.hash, '1') })
    await page.goto(`${URL}/#/plan/` + encodeURI(pl.path))
    await page.locator('[data-testid="view-plan"]').waitFor({ timeout: 15000 })
    await page.locator('[data-testid="view-plan"]').click()
    await page.locator('.card').first().waitFor({ timeout: 15000 })
    await page.waitForTimeout(1200)
    const plan = await (await fetch(`${URL}/api/plan?path=` + encodeURIComponent(pl.path))).json()
    const open = (id) => { const n = plan.nodes.find((x) => x.id === id); return n && !n.children.length && !['done', 'dropped'].includes(n.eff) }
    const round = new Set((plan.waves[0]?.nodes ?? []))
    for (const n of plan.nodes) if (!n.children.length && ['active', 'review'].includes(n.eff)) round.add(n.id)
    const need = new Set(round)
    for (const id of round) for (const d of plan.leaf_deps[id] ?? []) if (open(d)) need.add(d)
    const r = await page.evaluate((ids) => {
      const m = document.querySelector('.map').getBoundingClientRect()
      const inView = (id) => { const e = document.querySelector(`.card[data-node="${id}"]`); if (!e) return null; const r = e.getBoundingClientRect(); return r.left >= m.left - 1 && r.top >= m.top - 1 && r.right <= m.right + 1 && r.bottom <= m.bottom + 1 }
      const t = getComputedStyle(document.querySelector('.stage')).transform
      return { vis: ids.map((id) => [id, inView(id)]), k: new DOMMatrix(t).a, title: parseFloat(getComputedStyle(document.querySelector('.c-title')).fontSize) }
    }, [...need])
    const hidden = r.vis.filter(([, v]) => v === false).map(([id]) => id)
    const collapsedAway = r.vis.filter(([, v]) => v === null).length
    ok(hidden.length === 0, `${w}x${h} ${pl.title} (${pl.leaves} tasks): round + blockers in view (${r.vis.length - hidden.length - collapsedAway}/${r.vis.length - collapsedAway}${hidden.length ? ', cut off: ' + hidden.join(',') : ''}) zoom ${r.k.toFixed(2)} → title text ≈ ${(r.title * r.k).toFixed(1)}px`)
    await page.close()
  }
}
await b.close()
console.log(fails ? `${fails} failed` : 'all passed')
process.exit(fails ? 1 : 0)
