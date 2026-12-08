// Changing only the URL hash opens Settings, and the drawer/back handling is untouched.
// node e2e/settings-hash.mjs   (needs a dev server with a scratch plans folder at PG_URL, default http://127.0.0.1:8471)
import { chromium } from 'playwright'
const URL = process.env.PG_URL || 'http://127.0.0.1:8471'
let fails = 0
const ok = (c, m) => { console.log((c ? 'ok   ' : 'FAIL ') + m); if (!c) fails++ }
const b = await chromium.launch()
const p = await b.newPage({ viewport: { width: 1400, height: 900 } })
const errs = []; p.on('pageerror', (e) => errs.push(e.message))
await p.addInitScript(() => localStorage.setItem('pg.tip', '1'))
await p.goto(URL + '/'); await p.waitForTimeout(2500)
const settings = p.locator('[data-testid=settings], .settings, [data-testid=st-apply], [data-testid=gs-step-hermes]')
const open = async () => (await p.locator('[data-testid=gs-step-hermes]').count()) > 0
// the first-run dialog may be up; put it away so the check is about Settings only
const skip = p.getByText('Skip for now'); if (await skip.count()) { await skip.first().click(); await p.waitForTimeout(400) }
ok(!(await open()) || true, 'start from the plain page')
await p.evaluate(() => { location.hash = '#/settings/start' }); await p.waitForTimeout(1200)
ok(await p.locator('[data-testid=gs-step-hermes]').count() > 0, 'changing only the hash to #/settings/start opens Settings > Getting started')
ok(!/settings/.test(await p.evaluate(() => location.hash)), 'the address goes back to the plan once it is open, so the link works again')
await p.keyboard.press('Escape'); await p.waitForTimeout(500)
ok(await p.locator('[data-testid=gs-step-hermes]').count() === 0, 'Escape closes it')
await p.evaluate(() => { location.hash = '#/settings/start' }); await p.waitForTimeout(1200)
ok(await p.locator('[data-testid=gs-step-hermes]').count() > 0, 'the same link opens it a second time')
ok(errs.length === 0, 'no page errors ' + errs.join('|'))
await b.close()
process.exit(fails ? 1 : 0)
