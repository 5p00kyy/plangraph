// scratch: node e2e/_gb-shots.mjs <tag> [base]   -> ./scratch/pg-ux/after-graph/<tag>-*.png
import { chromium } from 'playwright'
import { mkdirSync } from 'node:fs'
const tag = process.argv[2] || 'after'
const base = process.argv[3] || 'http://127.0.0.1:8683'
const out = './scratch/pg-ux/after-graph/'
mkdirSync(out, { recursive: true })
const hash = (p) => '#/plan/' + encodeURI(p)
const AC = 'Projects/Demo App/Plan.md', PG = 'Projects/Demo Plan/Plan.md'
const b = await chromium.launch()
const log = (p) => { p.on('pageerror', (e) => console.log('[pageerror]', e.message)) }

for (const [theme, accent] of [['dark', 'blue'], ['light', 'blue']]) {
  // phone
  const ctx = await b.newContext({ viewport: { width: 390, height: 844 }, deviceScaleFactor: 2, hasTouch: true, isMobile: true })
  await ctx.addInitScript(([t, a]) => { localStorage.setItem('pg.mode', t); localStorage.setItem('pg.accent', a) }, [theme, accent])
  const p = await ctx.newPage(); log(p)
  for (const [name, plan] of [['ac', AC], ['pg', PG]]) {
    await p.goto(base + '/' + hash(plan)); await p.waitForTimeout(1200)
    await p.click('[data-testid=tab-graph]'); await p.waitForTimeout(1800)
    await p.screenshot({ path: `${out}${tag}-m-graph-${name}-${theme}.png` })
    if (theme === 'dark') {
      await p.click('[data-testid=tab-plan]'); await p.waitForTimeout(600)
      await p.screenshot({ path: `${out}${tag}-m-plan-${name}-${theme}.png` })
      await p.evaluate(() => { const m = document.querySelector('.ph-main'); m.scrollTop = m.scrollHeight }); await p.waitForTimeout(300)
      await p.screenshot({ path: `${out}${tag}-m-plan-${name}-bottom.png` })
    }
  }
  await ctx.close()
  // desktop
  const dctx = await b.newContext({ viewport: { width: 1440, height: 900 } })
  await dctx.addInitScript(([t, a]) => { localStorage.setItem('pg.mode', t); localStorage.setItem('pg.accent', a) }, [theme, accent])
  const d = await dctx.newPage(); log(d)
  for (const [name, plan] of [['pg', PG], ['ac', AC]]) {
    await d.goto(base + '/' + hash(plan)); await d.waitForTimeout(1500)
    await d.keyboard.press('w'); await d.waitForTimeout(1200)
    await d.screenshot({ path: `${out}${tag}-d-factory-${name}-${theme}.png` })
    await d.keyboard.press('g'); await d.waitForTimeout(300)
    await d.keyboard.press('g'); await d.waitForTimeout(300)
    await d.keyboard.press('Escape')
  }
  await d.goto(base + '/' + hash(AC)); await d.waitForTimeout(1500)
  await d.screenshot({ path: `${out}${tag}-d-map-ac-${theme}.png` })
  await dctx.close()
}
await b.close()
