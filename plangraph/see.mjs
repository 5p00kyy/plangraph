#!/usr/bin/env node
// plangraph see: load one URL in a desktop and a phone-shaped Chromium, save a screenshot of each and
// print measured facts as JSON on stdout. Called by plangraph/see.py, which serves the page.
// Usage: node see.mjs <url> --out <dir> [--selector css]... [--tap] [--probe]
//   --selector  report whether this selector is visible (repeatable)
//   --tap       tap the middle of the page once before measuring (starts games that wait for a tap)
//   --probe     only check that Playwright and Chromium work, then exit
// Playwright is looked up in $PLANGRAPH_PW_ROOT, then ../web (a source checkout), then the cwd, then node's own path.
import { createRequire } from 'node:module'
import fs from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

const here = path.dirname(fileURLToPath(import.meta.url))
const done = (obj, code = 0) => { process.stdout.write(JSON.stringify(obj, null, 1) + '\n'); process.exit(code) }
const argv = process.argv.slice(2)
const flag = n => argv.includes('--' + n)
const opt = n => argv.flatMap((a, i) => a === '--' + n && argv[i + 1] !== undefined ? [argv[i + 1]] : [])

function loadPlaywright() {
  const roots = [process.env.PLANGRAPH_PW_ROOT, path.join(here, '..', 'web'), process.cwd(), here].filter(Boolean)
  for (const r of roots) {
    try { return createRequire(path.resolve(r) + path.sep)('playwright') } catch { /* try the next place */ }
  }
  return null
}

const VIEWPORTS = {
  desktop: { viewport: { width: 1440, height: 900 }, deviceScaleFactor: 1 },
  phone: {
    viewport: { width: 412, height: 915 }, deviceScaleFactor: 3, isMobile: true, hasTouch: true,
    userAgent: 'Mozilla/5.0 (Linux; Android 14; Pixel 8) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Mobile Safari/537.36',
  },
}

// Runs inside the page. Returns plain JSON.
async function measure(selectors) {
  const rect = r => ({ x: r.left, y: r.top, w: r.width, h: r.height })
  const area = el => { const r = el.getBoundingClientRect(); return r.width * r.height }
  const skip = new Set(['SCRIPT', 'STYLE', 'LINK', 'META', 'NOSCRIPT', 'TEMPLATE'])
  const canvases = [...document.querySelectorAll('canvas')]
  let main = canvases.sort((a, b) => area(b) - area(a))[0]
  if (!main) main = [...document.body.querySelectorAll('*')].filter(e => !skip.has(e.tagName)).sort((a, b) => area(b) - area(a))[0]
  const out = { viewport: { w: innerWidth, h: innerHeight, dpr: devicePixelRatio }, main: null }
  out.scroll = { w: document.documentElement.scrollWidth, h: document.documentElement.scrollHeight }
  if (main) {
    const cs = getComputedStyle(main)
    // Chromium drops -webkit-touch-callout (an iOS property) at parse time, so it is invisible to computed
    // style. Look for the declaration in the page's style text instead: 'none' if declared so anywhere, else null.
    let css = [...document.querySelectorAll('style')].map(e => e.textContent).join('\n') + (main.getAttribute('style') || '')
    for (const l of document.querySelectorAll('link[rel~=stylesheet]')) { try { css += '\n' + await (await fetch(l.href)).text() } catch { /* unreachable sheet */ } }
    const callout = /-webkit-touch-callout\s*:\s*none/i.test(css) ? 'none' : null
    const r = main.getBoundingClientRect()
    let intrinsic = null
    if (main.tagName === 'CANVAS') intrinsic = { w: main.width, h: main.height }
    else if (main.tagName === 'IMG' && main.naturalWidth) intrinsic = { w: main.naturalWidth, h: main.naturalHeight }
    else if (main.tagName === 'VIDEO' && main.videoWidth) intrinsic = { w: main.videoWidth, h: main.videoHeight }
    // Where the picture really is: object-fit: contain draws it smaller than the element box.
    let shown = rect(r)
    if (intrinsic && intrinsic.w && intrinsic.h && /contain|scale-down/.test(cs.objectFit)) {
      const k = Math.min(r.width / intrinsic.w, r.height / intrinsic.h)
      const w = intrinsic.w * k, h = intrinsic.h * k
      shown = { x: r.left + (r.width - w) / 2, y: r.top + (r.height - h) / 2, w, h }
    }
    out.main = {
      tag: main.tagName.toLowerCase(), id: main.id || null, box: rect(r), shown, intrinsic,
      css: { touchAction: cs.touchAction, userSelect: cs.userSelect, touchCallout: callout },
    }
    // A cancelable contextmenu at the middle of the element: did the page call preventDefault?
    const ev = new MouseEvent('contextmenu', { bubbles: true, cancelable: true, clientX: r.left + r.width / 2, clientY: r.top + r.height / 2 })
    out.main.contextmenuPrevented = !main.dispatchEvent(ev)
  }
  out.selectors = {}
  // Measured last: scrolling an element into view moves the page, and everything above was read at the top.
  const settle = () => new Promise(res => setTimeout(res, 60))
  const judgeEl = async e => {
    e.scrollIntoView({ block: 'center', inline: 'center', behavior: 'instant' })
    await settle()
    const cs = getComputedStyle(e), r = e.getBoundingClientRect()
    if (cs.display === 'none' || cs.visibility !== 'visible' || !(Number(cs.opacity) > 0) || !(r.width > 0 && r.height > 0)) return { visible: false }
    // the part of it inside the screen: if the page cannot bring any of it on screen, it is not visible
    const x0 = Math.max(r.left, 0), x1 = Math.min(r.right, innerWidth), y0 = Math.max(r.top, 0), y1 = Math.min(r.bottom, innerHeight)
    if (x1 <= x0 || y1 <= y0) return { visible: false }
    // covered: whatever is on top at the middle of the visible part is neither it, inside it, nor around it
    const top = document.elementFromPoint((x0 + x1) / 2, (y0 + y1) / 2)
    if (top && !(e.contains(top) || top.contains(e))) {
      const name = top.tagName.toLowerCase() + (top.id ? '#' + top.id : '')
      return { visible: false, coveredBy: name }
    }
    return { visible: true, box: rect(r) }
  }
  for (const s of selectors) {
    let els
    try { els = [...document.querySelectorAll(s)] } catch (e) { out.selectors[s] = { found: 0, visible: false, error: 'not a valid selector' }; continue }
    let res = { visible: false }, covered = null
    for (const e of els) {
      const j = await judgeEl(e)
      if (j.visible) { res = j; break }
      if (j.coveredBy && !covered) covered = j.coveredBy
    }
    out.selectors[s] = { found: els.length, visible: !!res.visible, box: res.visible ? res.box : null, ...(!res.visible && covered ? { coveredBy: covered } : {}) }
  }
  window.scrollTo({ left: 0, top: 0, behavior: 'instant' })   // the screenshot is of the top of the page, as it was
  return out
}

async function look(browser, name, url, out, selectors, tap) {
  const ctx = await browser.newContext(VIEWPORTS[name])
  const page = await ctx.newPage()
  const pageErrors = [], consoleErrors = []
  page.on('pageerror', e => pageErrors.push(String(e && e.message ? e.message : e)))
  page.on('console', m => {
    if (m.type() !== 'error') return
    if (/favicon\.ico/.test(m.location().url || '')) return
    consoleErrors.push(m.text())
  })
  await page.goto(url, { waitUntil: 'load', timeout: 20000 })
  await page.waitForTimeout(400)
  if (tap) {
    const v = VIEWPORTS[name].viewport
    if (name === 'phone') await page.touchscreen.tap(v.width / 2, v.height / 2)
    else await page.mouse.click(v.width / 2, v.height / 2)
    await page.waitForTimeout(500)
  }
  const facts = await page.evaluate(measure, selectors)
  const shot = path.join(out, name + '.png')
  await page.screenshot({ path: shot })
  await ctx.close()
  return { name, ...facts, errors: { page: pageErrors, console: consoleErrors }, screenshot: shot }
}

const pw = loadPlaywright()
if (!pw) done({ ok: false, error: 'Playwright is not installed (set PLANGRAPH_PW_ROOT to a folder whose node_modules has it)' }, 3)
let browser
try { browser = await pw.chromium.launch() } catch (e) {
  done({ ok: false, error: 'Chromium could not start: ' + String(e.message).split('\n')[0] }, 3)
}
if (flag('probe')) { await browser.close(); done({ ok: true }) }

const url = argv[0]
const out = opt('out')[0]
if (!url || !out) done({ ok: false, error: 'usage: see.mjs <url> --out <dir>' }, 2)
fs.mkdirSync(out, { recursive: true })
try {
  const names = Object.keys(VIEWPORTS)
  const views = await Promise.all(names.map(n => look(browser, n, url, out, opt('selector'), flag('tap'))))
  done({ ok: true, url, viewports: Object.fromEntries(views.map(v => [v.name, v])) })
} catch (e) {
  done({ ok: false, error: 'the page did not load: ' + String(e.message).split('\n')[0] }, 3)
} finally {
  await browser.close()
}
