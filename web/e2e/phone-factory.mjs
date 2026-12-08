// Phone Factory view + phone fixes, on synthetic fixture data (no backend, no real plan). 390x844.
// Self-contained: first  npm run build:fixture  then  node e2e/phone-factory.mjs [outDir]
// (or point PG_URL at vite dev / a VITE_FIXTURES=1 build you already host).
// The fixture plans carry no repo, so this is the plain-plan Factory: what needs you first, then the flow
// (Needs your look / Not started / Waiting / In progress / Done), with no workers/pause row and no lane caps.
import { chromium } from 'playwright'
import { mkdirSync, readFileSync, existsSync, statSync } from 'node:fs'
import { createServer } from 'node:http'
import path from 'node:path'
const out = process.argv[2] || 'e2e/.tmp/phone-factory'
mkdirSync(out, { recursive: true })
let URL = process.env.PG_URL
let host
if (!URL) {
  const root = path.resolve(process.env.PG_FXDIST || 'fxdist')
  const types = { '.html': 'text/html', '.js': 'text/javascript', '.css': 'text/css', '.json': 'application/json', '.svg': 'image/svg+xml', '.woff2': 'font/woff2', '.png': 'image/png', '.webmanifest': 'application/manifest+json' }
  host = createServer((q, r) => {
    let f = path.join(root, decodeURIComponent(new globalThis.URL(q.url, 'http://x').pathname))
    if (!f.startsWith(root)) { r.writeHead(403); return r.end() }
    if (!existsSync(f) || statSync(f).isDirectory()) f = path.join(root, 'index.html')
    r.writeHead(200, { 'Content-Type': types[path.extname(f)] || 'application/octet-stream' }); r.end(readFileSync(f))
  }).listen(0, '127.0.0.1')
  await new Promise((ok) => host.once('listening', ok))
  URL = 'http://127.0.0.1:' + host.address().port
}
let fails = 0
const ok = (c, m) => { console.log((c ? 'ok   ' : 'FAIL ') + m); if (!c) fails++ }
const b = await chromium.launch()
const errs = []
for (const scenario of ['factory', 'empty']) {
  const ctx = await b.newContext({ viewport: { width: 390, height: 844 }, deviceScaleFactor: 2, isMobile: true, hasTouch: true })
  const page = await ctx.newPage()
  page.on('pageerror', (e) => errs.push(e.message))
  await page.addInitScript(() => { localStorage.setItem('pg.accent', 'blue'); localStorage.setItem('pg.seen.Projects/Window Garden/Plan.md', '1') })
  const T = (id) => page.locator(`[data-testid="${id}"]`)
  await page.goto(`${URL}/?fixture=${scenario}`)
  await T('app').waitFor({ timeout: 15000 })
  await page.waitForTimeout(800)
  await page.locator('.ph-tab', { hasText: 'This plan' }).tap(); await page.waitForTimeout(500)
  const tag = scenario + ': '
  ok(await page.locator('.ph-tab').count() === 5, tag + 'five bottom tabs')
  ok(/Factory/.test((await page.locator('.ph-tab').allInnerTexts()).join('|')), tag + 'a tab is labelled Factory')
  ok(/^\d+\/\d+ done/.test((await T('status-line').innerText()).trim()), tag + 'the plan says how much is done')
  ok(await page.evaluate(() => document.scrollingElement.scrollWidth <= 390), tag + 'no sideways scroll')
  await page.screenshot({ path: `${out}/${scenario}-1-plan.png` })
  await T('tab-factory').tap(); await page.waitForTimeout(700)
  ok(await T('ph-factory').isVisible(), tag + 'Factory view opens')
  // the plain plan's board: needs-you first, then the flow (the desktop board keeps them in flow order; the phone leads with what needs you)
  const order = await page.locator('[data-testid^=pf-lane-]').evaluateAll((es) => es.map((e) => e.dataset.testid.replace('pf-lane-', '')))
  const want = ['look', 'notstarted', 'waiting', 'doing', 'done']   // nothing is In progress here, so that lane can be absent
  const expect = order.includes('doing') ? want : want.filter((l) => l !== 'doing')
  ok(order.join() === expect.join(), tag + 'lanes in phone order, needs-you first: ' + order.join())
  ok(order[0] === 'look', tag + 'Needs your look leads the board')
  const label = { look: 'Needs your look', notstarted: 'Not started', waiting: 'Waiting', doing: 'In progress', done: 'Done' }
  const names = await page.locator('[data-testid^=pf-lane-] .ph-lane-name').allInnerTexts()
  ok(names.join() === order.map((l) => label[l]).join(), tag + 'lane names match the board: ' + names.join())
  for (const l of order) {
    const lane = T('pf-lane-' + l)
    const n = await lane.locator('.ph-fc').count()
    if (n === 0) ok(/Nothing here/.test(await lane.innerText()) && (await lane.boundingBox()).height < 60, tag + `empty ${l} lane is one line`)
    else ok(/^\d+$/.test((await lane.locator('summary .ph-pill').innerText()).trim()) && +(await lane.locator('summary .ph-pill').innerText()) === n, tag + `${l} lane shows its count (${n})`)
  }
  // Adversarial pair: the factory plan has work waiting for your look; the empty plan's lane says so in one line.
  ok((await T('pf-lane-look').locator('.ph-fc').count() > 0) === (scenario === 'factory'), tag + 'Needs your look ' + (scenario === 'factory' ? 'has cards' : 'is empty'))
  ok((await T('ph-off').count() > 0) === (scenario === 'factory'), tag + 'off-board note only when tasks are off the board')
  const head = await T('stopline').boundingBox()
  ok(head.height <= 72, tag + `plan name is one compact row (${Math.round(head.height)}px)`)
  const card = page.locator('.ph-fc').first()
  const cardTxt = (await card.innerText()).replace(/\n/g, ' | ')
  const stage = ((await card.locator('.ph-stage').textContent()) || '').trim()
  const words = ['Needs your look', 'Not started', 'Waiting', 'In progress', 'Done']
  ok(words.includes(stage) || /Waits for|Blocked by/.test(stage), tag + `a card says where it sits (${stage}): ` + cardTxt)
  ok((await card.boundingBox()).height >= 56, tag + 'card is a big tap target')
  await page.screenshot({ path: `${out}/${scenario}-2-factory.png` })
  // a folded lane stays folded after a reload (nothing here has a lane cap, so every card is shown)
  await T('pf-lane-notstarted').locator('summary').tap(); await page.waitForTimeout(250)
  ok(await T('pf-lane-notstarted').locator('.ph-fc').count() === 0 || !(await T('pf-lane-notstarted').locator('.ph-fc').first().isVisible()), tag + 'Not started folds')
  await page.reload(); await page.waitForTimeout(1200); await T('tab-factory').tap(); await page.waitForTimeout(500)
  ok(await page.evaluate(() => document.querySelector('[data-testid=pf-lane-notstarted]').open === false), tag + 'the fold is remembered after a reload')
  await T('pf-lane-notstarted').locator('summary').tap(); await page.waitForTimeout(250)
  await page.screenshot({ path: `${out}/${scenario}-3-folded.png` })
  await page.locator('.ph-fc').first().tap(); await page.waitForTimeout(800)
  ok(await page.locator('.ph-drawer, [data-testid=sheet], .sheet').count() > 0, tag + 'tapping a card opens its task page')
  await page.screenshot({ path: `${out}/${scenario}-4-card.png` })
  await ctx.close()
}
ok(errs.length === 0, 'no page errors ' + errs.join(' ; ').slice(0, 200))
await b.close(); host?.close()
process.exit(fails ? 1 : 0)
