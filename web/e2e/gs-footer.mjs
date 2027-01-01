// First-open dialog at 412x780: Skip for now and Check again stay inside the
// viewport without scrolling, pinned as the dialog footer.
// Run against a fresh HOME with the default plans folder, e.g.:
//   PG_URL=http://127.0.0.1:8765 node e2e/gs-footer.mjs
import { chromium } from 'playwright'
import fs from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

const HERE = path.dirname(fileURLToPath(import.meta.url))
const URL_ = process.env.PG_URL ?? 'http://127.0.0.1:8471'
const SHOTS = path.join(HERE, 'shots')
fs.mkdirSync(SHOTS, { recursive: true })

let failed = 0
const ok = (cond, msg) => { console.log((cond ? '  ok   ' : '  FAIL ') + msg); if (!cond) failed++ }

const browser = await chromium.launch(fs.existsSync('/usr/bin/chromium') ? { executablePath: '/usr/bin/chromium' } : {})
const page = await browser.newPage({ viewport: { width: 412, height: 780 }, colorScheme: 'dark' })
page.setDefaultTimeout(10000)
try {
  await page.goto(`${URL_}/`)
  const skip = page.locator('[data-testid="gs-skip"]')
  await skip.waitFor()
  await page.waitForTimeout(800)
  for (const id of ['gs-skip', 'gs-recheck']) {
    const box = await page.locator(`[data-testid="${id}"]`).boundingBox()
    ok(!!box && box.y >= 0 && box.y + box.height <= 780 && box.x >= 0 && box.x + box.width <= 412,
      `${id} inside 412x780 viewport: ${JSON.stringify(box)}`)
  }
  const dialog = await page.locator('[data-testid="getting-started-dialog"]').boundingBox()
  ok(!!dialog && dialog.y + dialog.height <= 780, `dialog inside viewport: ${JSON.stringify(dialog)}`)
  await page.screenshot({ path: path.join(SHOTS, 'gs-footer-412x780.png') })
  const body = page.locator('[data-testid="getting-started-dialog"] .modal-body')
  await body.evaluate((el) => { el.scrollTop = el.scrollHeight })
  const afterScroll = await skip.boundingBox()
  ok(!!afterScroll && afterScroll.y + afterScroll.height <= 780 && afterScroll.y >= 0,
    `Skip stays in view after scrolling the steps: ${JSON.stringify(afterScroll)}`)
} catch (e) {
  failed++
  console.log('ERROR', e.message)
} finally {
  await browser.close()
}
console.log(failed ? `${failed} check(s) failed` : 'all checks passed')
process.exit(failed ? 1 : 0)
