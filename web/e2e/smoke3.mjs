// v3 end-to-end smoke against a running server (PLANGRAPH_PORT, default 8471; use 8473 for a worktree) serving a scratch vault (never the real one).
// node e2e/smoke3.mjs <vault-dir>
import { chromium } from 'playwright'
import { existsSync, readFileSync, writeFileSync } from 'node:fs'
const vault = process.argv[2]
if (!vault || !existsSync(`${vault}/.plangraph-scratch`)) { console.error('pass a scratch vault dir (it must contain a .plangraph-scratch marker)'); process.exit(2) }
const PORT = process.env.PLANGRAPH_PORT || '8471'
const PLAN = 'Projects/Example App/Plan.md'
const file = `${vault}/${PLAN}`
const original = readFileSync(file, 'utf8')
let fails = 0
const ok = (c, m) => { console.log((c ? 'ok   ' : 'FAIL ') + m); if (!c) fails++ }
const b = await chromium.launch()
const page = await b.newPage({ viewport: { width: 1600, height: 940 } })
const errs = []
page.on('pageerror', (e) => errs.push(e.message + ' @ ' + (e.stack || '').split('\n').slice(1, 4).join(' <- ')))
page.on('console', (m) => { if (m.type() === 'error') errs.push(m.text().slice(0, 200)) })
await page.addInitScript(() => { window.__sent = []; window.hermes = { send: (p) => window.__sent.push(p) } })
const card = (id) => page.locator(`.card[data-node="${id}"]`)
const T = (id) => page.locator(`[data-testid="${id}"]`)
try {
  await page.goto(`http://127.0.0.1:${PORT}/#/plan/` + encodeURI(PLAN))
  // v2: with a worker running the plan opens on the Factory floor; this script tests the map
  await T('view-plan').click()
  await card('identity').waitFor({ timeout: 10000 })
  ok(/\d+\/\d+ done/.test(await T('status-line').innerText()), 'top bar shows the done meter')
  ok(/Identity as stable prefix is holding up/.test(await T('next-step').innerText()), 'the one lead line names the blocker')
  ok(await T('overview').isVisible(), 'overview column shows when nothing is selected')
  ok(/Needs you/.test(await T('overview').innerText()), 'overview has Needs you')

  // status line node link selects it
  await T('next-step').locator('.inline-node', { hasText: 'Identity as stable prefix' }).click()
  await T('sheet').waitFor()
  ok(await page.locator('.title-input').inputValue() === 'Identity as stable prefix', 'clicking the status line opens the sheet')
  await page.keyboard.press('Escape')
  await T('overview').waitFor()

  // select a leaf, change status: pending edit with effects, then apply, then undo
  await card('snapshots').click()
  await T('sheet').waitFor()
  await page.locator('.seg-b', { hasText: 'running' }).click()
  await T('pending').waitFor()
  await page.locator('[data-testid="pd-apply"]:not([disabled])').waitFor()
  const fx = await page.locator('.pd-fx').innerText()
  ok(fx.length > 3, 'pending edit explains its effects: ' + fx.replace(/\s+/g, ' '))
  ok(await page.locator('.card.fx').count() >= 1, 'map marks the nodes the edit touches')
  await T('pd-apply').click()
  await T('toast-effects').waitFor()
  await page.waitForFunction(() => /running/i.test(document.querySelector('.card[data-node="snapshots"] .word')?.textContent ?? ''))
  ok(/status:: active/.test(readFileSync(file, 'utf8')), 'markdown on disk updated')
  await T('undo').first().click()
  await page.waitForFunction(() => !/running/i.test(document.querySelector('.card[data-node="snapshots"] .word')?.textContent ?? 'running'), null, { timeout: 8000 })
  ok(!/Request snapshots[\s\S]{0,200}status:: active/.test(readFileSync(file, 'utf8')), 'undo restored the markdown')

  // discard path
  await page.locator('.seg-b', { hasText: 'blocked' }).click()
  await T('pending').waitFor()
  await page.keyboard.press('Escape')
  await T('pending').waitFor({ state: 'detached' })
  ok(!/Request snapshots[\s\S]{0,200}status:: blocked/.test(readFileSync(file, 'utf8')), 'Esc discards a pending edit without writing')

  // acceptance line (instant edit)
  await T('add-accept').fill('snapshot file written for every call')
  await T('add-accept').press('Enter')
  await page.waitForFunction(() => document.querySelector('.accept')?.textContent?.includes('snapshot file written'))
  ok(readFileSync(file, 'utf8').includes('accept:: snapshot file written for every call'), 'acceptance line written to markdown')

  // tabs
  await T('tab-code').click()
  ok(/Owns/.test(await T('sheet').innerText()), 'code tab shows owned files')
  await T('tab-handoff').click()  // labelled “Send to workers”
  await page.locator('.brief .md').waitFor({ timeout: 8000 })
  ok(/Request snapshots/.test(await page.locator('.brief').innerText()), 'hand-off tab renders the brief')
  await T('tab-plan').click()

  // (the old 'Ask sends to window.hermes.send' step is gone: chat goes through /api/agent now, and no agent is configured on a scratch vault)

  // link picking: L then click target, previewed, discarded
  await page.locator('.map').click({ position: { x: 5, y: 5 } }).catch(() => {})
  await card('session-search').click()
  await page.keyboard.press('l')
  await page.locator('.link-hint').waitFor()
  await card('compaction').click()
  await T('pending').waitFor()
  ok(/waits for/.test(await page.locator('.pd-label').innerText()), 'link pick creates a pending dependency edit')
  await T('pd-discard').click()

  // outline: add a child item and remove it via undo
  await page.locator('.ol-row[data-row="telegram-for-real"]').click()
  await page.locator('.ol-list').focus()
  await page.keyboard.press('Shift+Enter')
  await T('outline-add').fill('Smoke child')
  await T('outline-add').press('Enter')
  await page.locator('.ol-row', { hasText: 'Smoke child' }).waitFor({ timeout: 8000 })
  ok(readFileSync(file, 'utf8').includes('Smoke child'), 'outline add writes a heading')
  await T('undo').first().click()
  await page.locator('.ol-row', { hasText: 'Smoke child' }).waitFor({ state: 'detached', timeout: 8000 })
  ok(!readFileSync(file, 'utf8').includes('Smoke child'), 'undo removes it again')

  // palette
  await page.keyboard.press('Escape')
  await page.keyboard.press('Control+k')
  await T('palette').waitFor()
  await page.keyboard.type('quit')
  await page.keyboard.press('Enter')
  await T('sheet').waitFor()
  ok(await page.locator('.title-input').inputValue() === 'Quit rule', 'palette jumps to a task')
  await page.keyboard.press('Escape')

  // timeline scrub
  await T('rounds-btn').click()  // the round preview is opt-in now (a Rounds button on the map)
  await T('wave-2').click()
  ok(await page.locator('.card.scrub-now').count() >= 1, 'scrubbing to round 2 highlights its tasks')
  ok(/Previewing round 2\. Nothing has changed/.test(await T('preview-banner').innerText()), 'preview banner says nothing has changed')
  ok(await T('send-ready').isDisabled(), 'Send is disabled while previewing')
  ok(/Round 2/.test(await page.locator('.tl-info').innerText()), 'timeline explains the wave')
  await page.locator('.tl-step.today').click()
  ok(await page.locator('.card.scrub-now').count() === 0, 'Today clears the scrub')

  // external edit (Obsidian, a worker over MCP) shows up live
  writeFileSync(file, readFileSync(file, 'utf8').replace('### /why command', '### /why command edited outside'))
  await page.locator('.card[data-node="why"] .c-title', { hasText: 'edited outside' }).waitFor({ timeout: 8000 })
  ok(true, 'external markdown edit appears live')

  // Esc closes the help dialog; map cards are keyboard reachable
  await page.keyboard.press('?')
  await T('help').waitFor()
  await page.keyboard.press('Escape')
  await T('help').waitFor({ state: 'detached' })
  ok(true, 'Esc closes the shortcuts dialog')
  ok((await page.locator('.card[role=button][tabindex="0"]').count()) > 5, 'map cards are tab-reachable')
  ok((await T('more').count()) === 1 && (await T('open-palette').count()) === 1, 'top bar keeps search and the more menu')

  // hand off preview for the ready wave (dry run only)
  await page.locator('.map').click({ position: { x: 5, y: 5 } }).catch(() => {})
  await page.keyboard.press('Escape')
  const send = T('send-ready')
  if (await send.count()) {
    await send.click()
    await T('send-modal').waitFor()
    const boards = await page.locator('[data-testid="send-board"] option').allInnerTexts()
    if (boards.includes('plangraph-test')) {
      await T('send-board').selectOption('plangraph-test')
      await page.locator('.dispatch-list li .dim', { hasText: /instructions ready|after|skipped/ }).first().waitFor({ timeout: 8000 })
      ok(true, 'send dialog previews tickets (dry run, nothing created)')
    } else ok(true, 'hand-off modal opens (no scratch board to preview against)')
    await page.keyboard.press('Escape').catch(() => {})
    await page.locator('.modal .icon-btn').click().catch(() => {})
  }

  // narrow screen still usable
  await page.setViewportSize({ width: 700, height: 900 })
  await page.waitForTimeout(300)
  ok(await T('overview').isVisible(), 'phone width: overview still reachable')
} catch (e) {
  ok(false, 'threw: ' + e.message.split('\n')[0])
  await page.screenshot({ path: 'e2e/.tmp/smoke3-fail.png' })
} finally {
  writeFileSync(file, original)
  ok(errs.length === 0, 'no page errors' + (errs.length ? ': ' + errs.join(' | ') : ''))
  await b.close()
  console.log(fails ? `${fails} failed` : 'all passed')
  process.exit(fails ? 1 : 0)
}
