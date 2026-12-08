
// Split-with-AI UI flow. /api/suggest is mocked (the real one needs a local model + key);
// the dry-run preview inside the modal still goes to the REAL /api/apply.
import { chromium } from 'playwright'
import path from 'node:path'
import fs from 'node:fs'
import { fileURLToPath } from 'node:url'
const HERE = path.dirname(fileURLToPath(import.meta.url))
const URL_ = process.env.PG_URL ?? 'http://127.0.0.1:8471'
const FILE = path.join((process.env.PG_VAULT ?? (() => { throw new Error('set PG_VAULT to a scratch vault') })()), 'Projects/Example App/Plan.md')
const before = fs.readFileSync(FILE, 'utf8')
let failed = 0
const ok = (c, m) => { console.log((c ? '  ok   ' : '  FAIL ') + m); if (!c) failed++ }
const b = await chromium.launch(); const p = await b.newPage({ viewport: { width: 1680, height: 960 }, colorScheme: 'dark' })
p.setDefaultTimeout(8000)
try {
  await p.goto(`${URL_}/#/plan/${encodeURI('Projects/Example App/Plan.md')}`)
  await p.locator('[data-testid="card-compaction"]').waitFor(); await p.waitForTimeout(800)
  // 1. failure path
  await p.route('**/api/suggest', async (r) => { await new Promise((s) => setTimeout(s, 1200)); r.fulfill({ json: { ok: false, error: 'model returned no JSON', raw: 'I think you should split it into two parts...' } }) })
  await p.locator('[data-testid="card-compaction"]').click()
  await p.locator('[data-testid="split-ai"]').click()
  await p.locator('[data-testid="split-run"]').click()
  await p.locator('[data-testid="split-running"]').waitFor()
  ok(true, 'progress state shown while the model works')
  await p.locator('[data-testid="split-failed"]').waitFor()
  ok(/no JSON/.test(await p.locator('[data-testid="split-failed"]').innerText()) && /I think you should/.test(await p.locator('[data-testid="split-failed"]').innerText()), 'ok:false shows the error and the raw output')
  await p.keyboard.press('Escape')
  // 2. success path
  await p.unroute('**/api/suggest')
  const kids = [
    { title: 'Summary writer', desc: 'Write the summary into the checkpoint shape.', fields: { id: 'summary-writer', size: 'M', accept: ['summary round-trips into the existing checkpoint shape'], code: ['src/app/context.py'], needs: [] } },
    { title: 'Deterministic fallback', desc: 'Fallback when the model fails.', fields: { id: 'compaction-fallback', size: 'S', accept: ['fallback used when the compaction model errors'], code: ['src/app/runtime.py'], needs: ['summary-writer'] } },
  ]
  await p.route('**/api/suggest', (r) => r.fulfill({ json: { ok: true, reason: 'Two separable concerns.', children: kids, model: 'mock-model', ops: [] , preview: null } }))
  await p.locator('[data-testid="split-ai"]').click()
  await p.locator('[data-testid="split-hint"]').fill('keep the writer separate')
  await p.locator('[data-testid="split-run"]').click()
  await p.locator('[data-testid="split-result"]').waitFor()
  ok(await p.locator('.srow').count() === 2, 'two proposed children shown as editable rows')
  await p.locator('.srow .t').first().fill('Summary writer (edited)')
  await p.waitForTimeout(900)
  await p.locator('[data-testid="split-result"] .fx-box [data-testid="effects"]').waitFor()
  const fxt = await p.locator('.fx-box').innerText(); if (!/added/i.test(fxt)) console.log('   fx-box:', JSON.stringify(fxt.slice(0, 400)))
  ok(/added/i.test(fxt), 'effects preview re-computed from the real /api/apply after editing a row')
  await p.waitForTimeout(400)
  await p.screenshot({ path: path.join(HERE, 'shots/split.png') })
  ok(fs.readFileSync(FILE, 'utf8') === before, 'nothing written before Apply')
  await p.locator('[data-testid="split-apply"]').click()
  await p.locator('[data-testid="toast-effects"]').waitFor()
  await p.waitForTimeout(500)
  const after = fs.readFileSync(FILE, 'utf8')
  ok(/Summary writer \(edited\)/.test(after) && /Deterministic fallback/.test(after), 'Apply wrote both children into the plan')
  await p.locator('[data-testid="undo"]').click()
  await p.waitForTimeout(1500)
  ok(fs.readFileSync(FILE, 'utf8') === before, 'Undo removed the split children, file restored byte for byte')
} catch (e) { failed++; console.log('ERROR', e.message); await p.screenshot({ path: path.join(HERE, 'shots/split-failure.png') }) }
finally { fs.writeFileSync(FILE, before); await b.close() }
console.log(failed ? failed + ' failed' : 'all checks passed'); process.exit(failed ? 1 : 0)
