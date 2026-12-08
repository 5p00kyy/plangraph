// ad-hoc screenshot helper: node e2e/shot.mjs <hash> <out.png> [wait-ms]
import { chromium } from 'playwright'
const [hash = '', out = 'e2e/.tmp/x.png', wait = '1500'] = process.argv.slice(2)
const b = await chromium.launch()
const p = await b.newPage({ viewport: { width: 1680, height: 960 } })
p.on('console', (m) => { if (['error', 'warning'].includes(m.type())) console.log('[console]', m.type(), m.text().slice(0, 300)) })
p.on('pageerror', (e) => console.log('[pageerror]', e.message))
await p.goto('http://127.0.0.1:8471/' + hash)
await p.waitForTimeout(+wait)
await p.screenshot({ path: out })
await b.close()
