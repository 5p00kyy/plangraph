// Factory view walkthrough on synthetic fixture data (no backend). Needs a build made with VITE_FIXTURES=1 served at PG_URL (default http://127.0.0.1:8475).
// node e2e/factory-shots.mjs [outDir]
import { chromium } from 'playwright'
import { mkdirSync } from 'node:fs'
const out = process.argv[2] || 'e2e/.tmp/factory'
mkdirSync(out, { recursive: true })
const URL = process.env.PG_URL || 'http://127.0.0.1:8475'
let fails = 0
const ok = (c, m) => { console.log((c ? 'ok   ' : 'FAIL ') + m); if (!c) fails++ }
const b = await chromium.launch()
const errs = []
for (const [w, h] of [[1600, 940], [1280, 800]]) {
  const ctx = await b.newContext({ viewport: { width: w, height: h } })
  const page = await ctx.newPage()
  page.on('pageerror', (e) => errs.push(e.message))
  page.on('console', (m) => { if (m.type() === 'error') errs.push(m.text().slice(0, 200)) })
  await page.addInitScript(() => { localStorage.setItem('pg.accent', 'blue'); localStorage.setItem('pg.seen.Projects/Window Garden/Plan.md', '1'); localStorage.setItem('pg.digestSeen.Projects/Window Garden/Plan.md', String(Date.now() / 1000 - 3600)) })
  const T = (id) => page.locator(`[data-testid="${id}"]`)
  await page.goto(`${URL}/?fixture=factory`)
  await T('factory').waitFor({ timeout: 15000 })
  ok(await T('view-factory').getAttribute('aria-selected') === 'true', `${w}: running work defaults to Factory`)
  await page.waitForTimeout(900)
  await page.screenshot({ path: `${out}/factory-${w}-1-lanes.png` })
  for (const l of ['planned', 'building', 'checking', 'reviewing', 'landed', 'stopped']) ok(await T('lane-col-' + l).count() === 1, `${w}: lane ${l}`)
  ok(/lands itself/.test(await T('chip-schema').innerText()), `${w}: T0 chip says "lands itself"`)
  ok(/lands, in digest/.test(await T('chip-storage').innerText()), `${w}: T1 chip says "lands, in digest"`)
  ok(/needs your look/.test(await T('chip-export').innerText()), `${w}: T2 chip says "needs your look"`)
  ok(/stopped/.test(await T('chip-notif').innerText()), `${w}: T3 chip says "stopped"`)
  ok(/app\/schedule\.py|reminders\.py|storage\.py|thinking|schedule/.test(await T('chip-reminders').innerText()), `${w}: building chip shows the worker's current step`)
  const home = T('overview')
  ok(await home.isVisible(), `${w}: home column visible`)
  ok(await T('need-notif').count() === 1 && /Accept anyway/.test(await T('need-notif').innerText()) && /Send back/.test(await T('need-notif').innerText()) && /Look at changes/.test(await T('need-notif').innerText()), `${w}: stop item has Accept / Send back / Look at changes`)
  ok(/check failed|edited a test file/.test(await T('need-notif').innerText()), `${w}: stop item gives reasons in words`)
  await page.screenshot({ path: `${out}/factory-${w}-2-stop-item.png` })
  await home.evaluate((el) => { el.scrollTop = 99999 })
  ok(await T('digest').count() === 1, `${w}: digest strip present`)
  await page.screenshot({ path: `${out}/factory-${w}-3-digest.png` })
  ok(await T('stopline').isVisible() && /watching only/.test(await T('autopilot-mode').innerText()), `${w}: stop-the-line shows mode "watching only"`)
  // chip -> sheet with verification
  await T('chip-export').click(); await T('sheet').waitFor()
  ok(await T('verification').count() === 1 && await T('verify-criteria').locator('li.ok').count() >= 1 && await T('verify-criteria').locator('li.mn').count() === 1, `${w}: sheet shows green checks and the manual one`)
  await page.screenshot({ path: `${out}/factory-${w}-4-ready-for-look-sheet.png` })
  await T('chip-notif').click(); await page.waitForTimeout(400)
  ok(await T('verify-criteria').locator('li.no').count() >= 1 && /not its own|Edited the checks/.test(await T('sheet').innerText()), `${w}: red check, scope and tamper notes shown`)
  await page.screenshot({ path: `${out}/factory-${w}-5-stopped-sheet.png` })
  await page.keyboard.press('Escape')
  // pause
  await T('workers-paused').click(); await T('factory-paused').waitFor()
  ok(/Workers are paused/.test(await T('factory-paused').innerText()), `${w}: pausing shows a banner`)
  await page.screenshot({ path: `${out}/factory-${w}-6-paused.png` })
  await T('workers-running').click(); await T('factory-paused').waitFor({ state: 'detached' })
  // undo with confirm
  await T('overview').evaluate((el) => { el.scrollTop = 99999 })
  await T('undo-storage').click(); await T('undo-confirm').waitFor()
  await page.screenshot({ path: `${out}/factory-${w}-7-undo-confirm.png` })
  await T('undo-go').click(); await T('undo-confirm').waitFor({ state: 'detached' })
  // G toggles to the plan, map shows the current round
  await page.keyboard.press('g'); await T('legend').waitFor(); await page.waitForTimeout(1800)
  ok(await T('view-plan').getAttribute('aria-selected') === 'true', `${w}: G switches to Plan`)
  await page.screenshot({ path: `${out}/factory-${w}-8-plan-autofit.png` })
  await page.keyboard.press('g'); await T('factory').waitFor()
  // empty home
  await page.goto(`${URL}/?fixture=empty`)
  await T('needs-empty').waitFor({ timeout: 15000 })
  await page.waitForTimeout(700)
  ok(/Nothing needs you\./.test(await T('needs-empty').innerText()) && /building/.test(await T('needs-empty').innerText()) && /queued/.test(await T('needs-empty').innerText()) && /Last landed/.test(await T('needs-empty').innerText()), `${w}: empty home reads "Nothing needs you. N building, M queued. Last landed…"`)
  ok(await T('undo-last').count() === 1, `${w}: empty home offers Undo on the last landing`)
  await page.screenshot({ path: `${out}/factory-${w}-9-empty-home.png` })
  await ctx.close()
}
await b.close()
ok(errs.length === 0, 'no console errors' + (errs.length ? ': ' + errs.join(' | ') : ''))
console.log(fails ? `${fails} failed` : 'all passed')
process.exit(fails ? 1 : 0)
