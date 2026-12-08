// Phone + desktop screenshots and layout checks for the mobile layout.
//   node e2e/mobile.mjs <tag> [baseUrl]      tag = before | after
// Read-only: it only navigates and opens sheets, it never presses a button that writes.
import { chromium } from 'playwright'
import { writeFileSync, mkdirSync } from 'node:fs'

const tag = process.argv[2] || 'after'
const base = process.argv[3] || 'http://127.0.0.1:8480'
const out = new URL('./shots/mobile/', import.meta.url).pathname
mkdirSync(out, { recursive: true })
const PLAN = 'Projects/Example Pulse/Plan.md'
const hash = (node) => '#/plan/' + encodeURI(PLAN) + (node ? '/' + encodeURIComponent(node) : '')

const TAPPABLE = 'a[href], button, input:not([type=hidden]), select, textarea, summary, [role=button], [role=tab], [role=radio], [role=menuitem], [role=option], [role=treeitem], [cmdk-item]'
/** runs in the page: geometry / tap-target / font facts for the current screen */
const probe = (TAPPABLE) => {
  const vw = innerWidth
  const se = document.scrollingElement
  const vis = (el) => {
    const r = el.getBoundingClientRect(), cs = getComputedStyle(el)
    return r.width > 0 && r.height > 0 && cs.visibility !== 'hidden' && cs.display !== 'none'
  }
  const label = (el) => (el.getAttribute('aria-label') || el.getAttribute('data-testid') || el.textContent || el.placeholder || '').trim().replace(/\s+/g, ' ').slice(0, 40)
  const small = [], hoverOnly = [], clipped = []
  let tappable = 0
  for (const el of document.querySelectorAll(TAPPABLE)) {
    if (!vis(el) || el.closest('.stage, .minimap, [aria-hidden=true]') || el.disabled && el.type === 'checkbox') continue
    const r = el.getBoundingClientRect()
    // a checkbox/radio inside a tappable label counts through its label
    if (el.matches('input[type=checkbox], input[type=radio]') && el.closest('label') ) { const lr = el.closest('label').getBoundingClientRect(); if (lr.height >= 44) { tappable++; continue } }
    tappable++
    const cs = getComputedStyle(el)
    if (Number(cs.opacity) === 0) hoverOnly.push(el.tagName.toLowerCase() + ' ' + label(el))
    if (r.height < 43.5 || r.width < 43.5) small.push({ el: el.tagName.toLowerCase() + '.' + String(el.className).split(' ')[0], text: label(el), w: Math.round(r.width), h: Math.round(r.height) })
    if (r.right > vw + 1 || r.left < -1) clipped.push(el.tagName.toLowerCase() + ' ' + label(el))
  }
  // smallest rendered text (leaf text nodes only)
  const sizes = {}
  const w = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT)
  while (w.nextNode()) {
    const t = w.currentNode, s = t.textContent.trim()
    if (!s) continue
    const p = t.parentElement
    if (!p || !vis(p) || p.closest('.stage, .minimap, script, style')) continue
    const fs = parseFloat(getComputedStyle(p).fontSize)
    const k = fs.toFixed(1)
    ;(sizes[k] ||= []).push(s.slice(0, 28) + ' <' + p.tagName.toLowerCase() + '.' + String(p.className).split(' ')[0] + '>')
  }
  const fonts = Object.keys(sizes).map(Number).sort((a, b) => a - b).slice(0, 3).map((k) => ({ px: k, n: sizes[k.toFixed(1)].length, eg: sizes[k.toFixed(1)].slice(0, 3) }))
  return { vw, scrollW: se.scrollWidth, overflowX: se.scrollWidth > vw, bodyScrollW: document.body.scrollWidth, tappable, small, hoverOnly, clipped, fonts }
}

const results = {}
const browser = await chromium.launch()
async function run(name, ctxOpts, steps) {
  const ctx = await browser.newContext(ctxOpts)
  const page = await ctx.newPage()
  const errs = []
  page.on('pageerror', (e) => errs.push(e.message))
  page.on('console', (m) => { if (m.type() === 'error') errs.push(m.text().slice(0, 200)) })
  for (const [id, fn] of steps) {
    await fn(page)
    await page.waitForTimeout(900)
    await page.screenshot({ path: `${out}${tag}-${name}-${id}.png` })
    results[`${name}/${id}`] = await page.evaluate(probe, TAPPABLE)
    console.log('shot', `${tag}-${name}-${id}.png`)
  }
  results[name + '/errors'] = errs
  await ctx.close()
}
const go = (h = '') => async (p) => { await p.goto(base + '/' + h); await p.reload(); await p.waitForLoadState('networkidle').catch(() => {}); await p.waitForTimeout(1200) }
const click = (sel) => async (p) => { await p.locator(sel).first().click() }

const phone = { viewport: { width: 412, height: 915 }, deviceScaleFactor: 2.625, isMobile: true, hasTouch: true, userAgent: 'Mozilla/5.0 (Linux; Android 16; Pixel 8) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/140.0.0.0 Mobile Safari/537.36' }
const desk = { viewport: { width: 1440, height: 900 }, deviceScaleFactor: 1 }

await run('desktop', desk, [
  ['plan', go(hash())],
  ['plan-list', async (p) => { await p.keyboard.press('Control+k'); await p.waitForTimeout(300) }],
  ['node', go(hash('golive'))],
  ['decision', go(hash('night'))],
])
if (process.argv[5] !== 'desktop-only') {
  await run('phone', phone, [
    ['plan-list', go('')],
    ['plan', go(hash())],
    ['plan-scrolled', async (p) => { await go(hash())(p); await p.evaluate(() => { const m = document.querySelector('.ph-main'); m.scrollTop = m.scrollHeight }) }],
    ['node', go(hash('golive'))],
    ['decision', go(hash('night'))],
    ['graph', async (p) => { await go(hash())(p); const t = p.locator('[data-testid=tab-graph]'); if (await t.count()) await t.click() }],
    ['more', async (p) => { await go(hash())(p); const t = p.locator('[data-testid=tab-more]'); if (await t.count()) await t.click() }],
  ])
}
await browser.close()
writeFileSync(`${out}${tag}-checks.json`, JSON.stringify(results, null, 1))
for (const [k, v] of Object.entries(results)) {
  if (Array.isArray(v)) { console.log(k, 'errors:', v.length, v.slice(0, 3)); continue }
  console.log(k.padEnd(22), 'vw', v.vw, 'scrollW', v.scrollW, v.overflowX ? 'OVERFLOW' : 'ok', '| tappable', v.tappable, 'small', v.small.length, 'hoverOnly', v.hoverOnly.length, 'clipped', v.clipped.length, '| minfont', v.fonts[0]?.px)
}
