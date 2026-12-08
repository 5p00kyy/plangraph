// The README screenshots (docs/assets/*.png), all of one made-up plan: "Recipe box" (a small recipe web app).
//
//   node e2e/readme-shots.mjs [outDir]            default outDir: docs/assets of this checkout
//
// Needs two things running:
//   FX_URL    (default http://127.0.0.1:8491)  a build made with `VITE_FIXTURES=1 vite build --outDir fxdist` served as plain
//             files. It shows the `readme` scenario of e2e/fixtures/factory.json (?fixture=readme): hero, plan, factory, task.
//   REAL_URL  (default http://127.0.0.1:8490)  a real `plangraph serve` run against a SCRATCH home: HOME, HERMES_HOME and
//             XDG_* pointed at an empty folder, a builder / reviewer / planner profile each with a made-up model, and an
//             empty plans folder. It shows the New plan dialog and the Settings screen. Never point it at a real home:
//             the Settings screen prints that machine's paths, hosts and models.
// The theme is the app's default (dark, default accent): nothing is set in localStorage except what the app sets itself.
import { chromium } from 'playwright'
import { mkdirSync } from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

const HERE = path.dirname(fileURLToPath(import.meta.url))
const OUT = process.argv[2] || path.join(HERE, '../../docs/assets')
const FX = process.env.FX_URL || 'http://127.0.0.1:8491'
const REAL = process.env.REAL_URL || 'http://127.0.0.1:8490'
const PLAN = 'Projects/Recipe box/Plan.md'
const SHOW_PATH = '/home/user/.config/plangraph/config.yaml'   // what the Settings footer shows, instead of the scratch home's real path
mkdirSync(OUT, { recursive: true })
// SHOTS=fixture takes only the four shots that need no running server; SHOTS=real takes the other two. Default: all six.
const WANT = (process.env.SHOTS || 'fixture,real').split(',')
// viewport sizes (CSS px). Wide enough that every board column and the side panel fit whole, and tall enough that no row is cut at the bottom.
const SIZE = { plan: [1600, 800], factory: [1600, 700], task: [1600, 1000], hero: [1776, 1040] }

const b = await chromium.launch()
const ctxFor = async (w, h) => {
  const ctx = await b.newContext({ viewport: { width: w, height: h }, deviceScaleFactor: 2 })
  // a returning user: the first-run tip is dismissed and the "landed since you last looked" strip was already seen. Theme and accent stay at the app's defaults.
  await ctx.addInitScript((plan) => { localStorage.setItem('pg.tip.v2', '1'); localStorage.setItem('pg.digestSeen.' + plan, String(Date.now() / 1000)) }, PLAN)
  return ctx
}
const errs = []
const watch = (p) => { p.on('pageerror', (e) => errs.push(e.message)); p.on('console', (m) => { if (m.type() === 'error') errs.push(m.text().slice(0, 200)) }) }
const fxUrl = (hash = '') => `${FX}/?fixture=readme#/plan/${encodeURI(PLAN)}${hash}`
const T = (p, id) => p.locator(`[data-testid="${id}"]`)

async function fxPage(w, h, hash = '') {
  const ctx = await ctxFor(w, h)
  const p = await ctx.newPage(); watch(p)
  await p.goto(fxUrl(hash))
  await T(p, 'view-plan').waitFor({ timeout: 15000 })
  await p.waitForTimeout(1200)
  return { ctx, p }
}
// the Plan tab, the whole graph fitted (the app opens on "Current work")
const toPlan = async (fr) => { await T(fr, 'view-plan').click(); await fr.getByRole('button', { name: 'Whole plan' }).click(); await fr.waitForTimeout(2500) }
const noFocusRing = (p) => p.evaluate(() => document.activeElement instanceof HTMLElement && document.activeElement.blur())

// ---- screenshot-plan.png: the plan as a graph, nothing selected
if (WANT.includes('fixture')) {
  const { ctx, p } = await fxPage(...SIZE.plan)
  await toPlan(p); await noFocusRing(p)
  await p.screenshot({ path: path.join(OUT, 'screenshot-plan.png') })
  await ctx.close()
}
// ---- screenshot-factory.png: the factory board
if (WANT.includes('fixture')) {
  const { ctx, p } = await fxPage(...SIZE.factory)
  await T(p, 'factory').waitFor(); await p.waitForTimeout(900); await noFocusRing(p)
  await p.screenshot({ path: path.join(OUT, 'screenshot-factory.png') })
  await ctx.close()
}
// ---- screenshot-task.png: a task open on the graph, checks and review shown
if (WANT.includes('fixture')) {
  const { ctx, p } = await fxPage(...SIZE.task, '/detail')
  await toPlan(p); await p.waitForTimeout(500); await noFocusRing(p)
  await p.screenshot({ path: path.join(OUT, 'screenshot-task.png') })
  await ctx.close()
}
// ---- hero.png: the same, in a transparent 16:9 browser window, URL pill reads localhost:8470
if (WANT.includes('fixture')) {
  const [HW, HH] = SIZE.hero
  const ctx = await ctxFor(HW, HH)
  const p = await ctx.newPage(); watch(p)
  const frame = `<!doctype html><meta charset=utf-8><style>
    html,body{margin:0;background:transparent}
    .win{position:absolute;inset:0;border-radius:10px;overflow:hidden;background:#07090a;box-shadow:inset 0 0 0 1px #3d444e}
    .bar{height:39px;background:#26292f;border-bottom:1px solid #353a41;position:relative;box-sizing:border-box}
    .dot{position:absolute;top:15px;width:10px;height:10px;border-radius:50%}
    .pill{position:absolute;left:${(HW - 260) / 2}px;top:9px;width:260px;height:22px;border-radius:11px;background:#18191d;color:#969ca6;
      font:12.5px/22px Inter,'IBM Plex Sans',system-ui,sans-serif;text-align:center}
    iframe{position:absolute;left:1px;top:39px;width:${HW - 2}px;height:${HH - 40}px;border:0;background:#07090a}
  </style><div class=win><div class=bar>
    <i class=dot style="left:17px;background:#f25c54"></i><i class=dot style="left:36px;background:#f1b32e"></i><i class=dot style="left:55px;background:#28bf3f"></i>
    <div class=pill>localhost:8470</div></div>
    <iframe id=f src="${fxUrl('/detail')}"></iframe></div>`
  await p.setContent(frame)
  const fr = p.frame({ url: /fixture=readme/ }) || p.frames()[1]
  await fr.locator('[data-testid="view-plan"]').waitFor({ timeout: 15000 })
  await fr.locator('[data-testid="view-plan"]').click()
  await fr.getByRole('button', { name: 'Whole plan' }).click(); await p.waitForTimeout(2500)
  await fr.evaluate(() => document.activeElement instanceof HTMLElement && document.activeElement.blur())
  await p.screenshot({ path: path.join(OUT, 'hero.png'), omitBackground: true })
  await ctx.close()
}
// ---- screenshot-new-plan.png: the New plan dialog, real app, scratch home
if (WANT.includes('real')) {
  const ctx = await ctxFor(1100, 900)
  const p = await ctx.newPage(); watch(p)
  await p.goto(`${REAL}/#/plan/${encodeURI(PLAN)}`)
  await T(p, 'new-plan-entry').waitFor({ timeout: 15000 })
  await T(p, 'new-plan-entry').click(); await T(p, 'new-plan-goal').waitFor()
  await T(p, 'new-plan-goal').fill("A recipe box web app: keep the recipes I actually cook, search them by ingredient, scale the servings, and build a shopping list.\nMost of the use is on a phone in the kitchen.\nWorried about losing recipes if the browser data is cleared.")
  await T(p, 'new-plan-name').fill('Pantry book')
  await p.waitForTimeout(900)
  await p.locator('.modal').first().screenshot({ path: path.join(OUT, 'screenshot-new-plan.png') })
  await ctx.close()
}
// ---- screenshot-settings.png: Settings > Agent and models, real app, scratch home
if (WANT.includes('real')) {
  const ctx = await ctxFor(1200, 860)
  const p = await ctx.newPage(); watch(p)
  // the scratch home's config path is shown as an ordinary one
  await p.route('**/api/settings', async (r) => {
    if (r.request().method() !== 'GET') return r.continue()
    const res = await r.fetch(); const j = await res.json(); j.path = SHOW_PATH
    await r.fulfill({ response: res, json: j })
  })
  await p.goto(`${REAL}/#/plan/${encodeURI(PLAN)}`)
  await T(p, 'new-plan-entry').waitFor({ timeout: 15000 })
  await p.keyboard.press('Control+k'); await p.waitForTimeout(400)
  await p.keyboard.type('Settings'); await p.waitForTimeout(400); await p.keyboard.press('Enter')
  await T(p, 'settings').waitFor(); await T(p, 'st-role-builder').waitFor({ timeout: 20000 }); await p.waitForTimeout(800)
  await p.locator('[data-testid="settings"]').screenshot({ path: path.join(OUT, 'screenshot-settings.png') })
  await ctx.close()
}
await b.close()
console.log(errs.length ? 'console errors:\n' + errs.join('\n') : 'no console errors')
