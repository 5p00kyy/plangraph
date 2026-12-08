
// node e2e/crop.mjs <hash> <out> x y w h  — full-res clip screenshot (ad-hoc)
import { chromium } from 'playwright'
const [hash, out, x, y, w, h] = process.argv.slice(2)
const b = await chromium.launch(); const p = await b.newPage({ viewport: { width: 1680, height: 960 }, colorScheme: 'dark' })
await p.goto('http://127.0.0.1:8471/' + hash); await p.waitForTimeout(2200)
await p.screenshot({ path: out, clip: { x: +x, y: +y, width: +w, height: +h } }); await b.close()
