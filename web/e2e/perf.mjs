
// Performance check on the 150-leaf synthetic plan (Projects/Big/Plan.md in the dev vault).
import { chromium } from 'playwright'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
const HERE = path.dirname(fileURLToPath(import.meta.url))
const URL_ = process.env.PG_URL ?? 'http://127.0.0.1:8471'
const b = await chromium.launch(); const p = await b.newPage({ viewport: { width: 1680, height: 960 }, colorScheme: 'dark' })
const errs = []; p.on('pageerror', (e) => errs.push(e.message))
const ms = async () => Number(await p.locator('[data-testid="canvas"]').getAttribute('data-layout-ms'))
const t0 = Date.now()
await p.goto(`${URL_}/#/plan/${encodeURI('Projects/Big/Plan.md')}`)
await p.locator('[data-testid^="card-"]').first().waitFor()
await p.waitForTimeout(800)
console.log(`root level: ${await p.locator('[data-testid^="card-"]').count()} cards, layout ${await ms()} ms, first paint ${Date.now() - t0} ms`)
await p.screenshot({ path: path.join(HERE, 'shots/big-root.png') })
// expanded: two levels (epics -> groups); then drill into a group of 5 leaves
await p.keyboard.press('e'); await p.waitForTimeout(1500)
console.log(`expanded: ${await p.locator('[data-testid^="card-"]').count()} cards, ${await p.locator('[data-testid^="group-"]').count()} groups, layout ${await ms()} ms`)
await p.screenshot({ path: path.join(HERE, 'shots/big-expanded.png') })
// pan/zoom responsiveness: time 30 wheel events
const box = await p.locator('.react-flow__pane').boundingBox()
await p.mouse.move(box.x + box.width / 2, box.y + box.height / 2)
const t1 = Date.now()
for (let i = 0; i < 30; i++) { await p.mouse.wheel(0, i % 2 ? 120 : -120); }
await p.waitForTimeout(200)
console.log(`30 wheel-zoom events handled in ${Date.now() - t1} ms`)
// select via palette across the whole plan
await p.keyboard.press('Control+k'); await p.locator('[data-testid="palette-input"]').fill('leaf 7.2.3'); await p.waitForTimeout(150)
const t2 = Date.now(); await p.keyboard.press('Enter'); await p.locator('[data-testid="inspector"]').waitFor()
console.log(`palette jump + inspector open ${Date.now() - t2} ms`)
await p.waitForTimeout(800)
await p.screenshot({ path: path.join(HERE, 'shots/big-jump.png') })
console.log(errs.length ? 'ERRORS ' + errs.join('|') : 'no page errors')

// ---- flat 150-node level: the true worst case for one canvas
await p.goto(`${URL_}/#/plan/${encodeURI('Projects/Big/Flat.md')}`)
await p.reload()
await p.locator('[data-testid="card-s1"]').waitFor(); await p.waitForTimeout(2500)
console.log(`flat: ${await p.locator('[data-testid^="card-"]').count()} cards in DOM (off-screen culled), layout ${await ms()} ms`)
await p.screenshot({ path: path.join(HERE, 'shots/big-flat.png') })
const t3 = Date.now()
await p.locator('[data-testid="card-s1"]').click({ force: true }); await p.locator('[data-testid="inspector"][data-node="s1"]').waitFor()
console.log(`flat: select node + open inspector ${Date.now() - t3} ms`)
const t4 = Date.now(); await p.keyboard.press('2'); await p.locator('[data-testid="dock-waves"]').waitFor(); console.log(`flat: waves lens + panel ${Date.now() - t4} ms`)
await p.waitForTimeout(600); await p.screenshot({ path: path.join(HERE, 'shots/big-flat-waves.png') })
console.log(errs.length ? 'ERRORS ' + errs.join('|') : 'no page errors (flat)')
await b.close()
