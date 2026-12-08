// Geometry checks on the live map: overlaps, overflow out of regions, clipped titles, on-screen text size.
// node e2e/layout-check.mjs <hash> [width] [height]
import { chromium } from 'playwright'
const [hash = '', W = '1680', H = '960'] = process.argv.slice(2)
const b = await chromium.launch()
const p = await b.newPage({ viewport: { width: +W, height: +H } })
const errs = []
p.on('pageerror', (e) => errs.push(e.message))
p.on('console', (m) => { if (m.type() === 'error') errs.push(m.text().slice(0, 200)) })
await p.goto('http://127.0.0.1:8471/' + hash)
await p.waitForSelector('.card', { timeout: 10000 })
await p.waitForTimeout(900)
const r = await p.evaluate(() => {
  const rect = (el) => el.getBoundingClientRect()
  const cards = [...document.querySelectorAll('.card')].map((el) => ({ id: el.dataset.node, r: rect(el), el }))
  const regions = [...document.querySelectorAll('.region')].map((el) => ({ id: el.dataset.node, r: rect(el) }))
  const ov = (a, b) => a.left < b.right - 1 && b.left < a.right - 1 && a.top < b.bottom - 1 && b.top < a.bottom - 1
  const overlaps = []
  for (let i = 0; i < cards.length; i++) for (let j = i + 1; j < cards.length; j++) if (ov(cards[i].r, cards[j].r)) overlaps.push(cards[i].id + ' x ' + cards[j].id)
  const clipped = cards.filter((c) => { const t = c.el.querySelector('.c-title'); return t && t.scrollHeight > t.clientHeight + 1 }).map((c) => c.id)
  const metaClip = cards.filter((c) => { const m = c.el.querySelector('.c-meta'); return m && m.scrollWidth > m.clientWidth + 1 }).map((c) => c.id)
  const cardClip = cards.filter((c) => c.el.scrollHeight > c.el.clientHeight + 1).map((c) => c.id)
  const map = document.querySelector('.map').getBoundingClientRect()
  const inView = cards.filter((c) => c.r.right > map.left && c.r.left < map.right && c.r.bottom > map.top && c.r.top < map.bottom)
  const k = +(document.querySelector('.stage').style.transform.match(/scale\(([\d.]+)\)/)?.[1] ?? 1)
  const tools = document.querySelector('.map-tools')?.getBoundingClientRect()
  const toolsOver = tools ? inView.filter((c) => ov(c.r, tools)).map((c) => c.id) : []
  return { cards: cards.length, regions: regions.length, inView: inView.length, zoom: k.toFixed(2), titlePx: (13.5 * k).toFixed(1),
    overlaps, clipped, metaClip, cardClip, toolsOver,
    status: document.querySelector('[data-testid=status-line]')?.innerText }
})
console.log(JSON.stringify(r, null, 1)); if (errs.length) console.log('ERRORS', errs)
await b.close()
