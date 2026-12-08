// Phone Graph-tab framing: node e2e/graphfit.mjs <tag> [baseUrl]   (read-only: navigates and taps tabs only)
import { chromium } from 'playwright'
import { mkdirSync, writeFileSync } from 'node:fs'
const tag = process.argv[2] || 'after'
const base = process.argv[3] || 'http://127.0.0.1:8481'
const out = new URL('./shots/graphfit/', import.meta.url).pathname
mkdirSync(out, { recursive: true })
const PLANS = { 'pulse': 'Projects/Example Pulse/Plan.md', 'v3-plan': 'Projects/Demo Plan/v3 Plan.md' }
const b = await chromium.launch()
const report = {}
for (const [slug, plan] of Object.entries(PLANS)) {
  const ctx = await b.newContext({ viewport: { width: 412, height: 915 }, deviceScaleFactor: 2.625, isMobile: true, hasTouch: true })
  const p = await ctx.newPage()
  const errs = []
  p.on('pageerror', (e) => errs.push(e.message))
  await p.goto(base + '/#/plan/' + encodeURI(plan))
  await p.waitForSelector('[data-testid=tab-graph]')
  await p.waitForTimeout(1500)
  await p.click('[data-testid=tab-graph]')
  await p.waitForTimeout(1500)
  // geometry: how much of each card is inside the map, smallest card font on screen
  const g = await p.evaluate(() => {
    const m = document.querySelector('.ph-graph .map').getBoundingClientRect()
    const cards = [...document.querySelectorAll('.ph-graph .card')].map((c) => {
      const r = c.getBoundingClientRect(); const t = c.querySelector('.c-title')
      return { id: c.getAttribute('data-id') || c.textContent.slice(0, 20), l: r.left, r: r.right, t: r.top, b: r.bottom, fs: t ? parseFloat(getComputedStyle(t).fontSize) * (r.width / c.offsetWidth) : 0 }
    }).filter((c) => c.r > m.left && c.l < m.right && c.b > m.top && c.t < m.bottom)
    const cut = cards.filter((c) => c.l < m.left - 1 || c.r > m.right + 1 || c.t < m.top - 1 || c.b > m.bottom + 1)
    const minL = Math.min(...cards.map((c) => c.l - m.left)), maxR = Math.max(...cards.map((c) => m.right - c.r))
    return { map: [m.width, m.height], visible: cards.length, cut: cut.length, marginL: Math.round(minL), marginR: Math.round(maxR), minTitlePx: Math.round(Math.min(...cards.map((c) => c.fs)) * 10) / 10, transform: document.querySelector('.ph-graph .stage').style.transform }
  })
  report[slug] = { ...g, errs }
  await p.screenshot({ path: out + `${tag}-${slug}-graph.png` })
  await p.click('.map-tools .tool:has-text("Whole plan")'); await p.waitForTimeout(700)
  await p.screenshot({ path: out + `${tag}-${slug}-whole.png` })
  await ctx.close()
}
writeFileSync(out + `${tag}-report.json`, JSON.stringify(report, null, 1))
console.log(JSON.stringify(report, null, 1))
await b.close()
