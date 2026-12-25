import { test } from 'node:test'
import assert from 'node:assert/strict'
import { createRequire } from 'node:module'
import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { createElement } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import {
  hhmm, heldFor, keptNotice, offlineLine, otherName, outsideRows, quietNote, suggestLine,
  startPolling, togetherView, OUTSIDE_SHOWN,
  type TogetherBoard, type TogetherView,
} from '../src/together'
import { TogetherBoardView, TogetherPanel } from '../src/components/Together'

// A fixed clock: 2026-12-25 04:05 UTC. heldFor reads dates against it, so the wording never depends on the
// day the test runs.
const NOW = Date.UTC(2026, 11, 25, 4, 5, 0) / 1000
const ago = (secs: number) => new Date((NOW - secs) * 1000).toISOString()

const board = (over: Partial<TogetherBoard> = {}): TogetherBoard => ({
  shared: true,
  me: 'alice',
  people: [
    { name: 'alice', tasks: [{ id: 'mine', title: 'My task', since: ago(2 * 86400), stage: 'active' }] },
    { name: 'bo', tasks: [{ id: 'theirs', title: "Bo's task", since: ago(3 * 3600), stage: 'next' }] },
  ],
  free: [
    { id: 'free-one', title: 'Free one', stage: 'next', suggested: 'alice' },
    { id: 'free-two', title: 'Free two', stage: 'next', suggested: '' },
  ],
  waiting: [],
  outside: [],
  reached_at: NOW,
  offline_since: null,
  kept: null,
  ...over,
})

const view = (b: TogetherBoard, now = NOW): TogetherView => {
  const v = togetherView(b, now)
  assert.ok(v, 'a shared plan has a panel')
  return v
}

const html = (v: TogetherView, extra: Record<string, unknown> = {}) =>
  renderToStaticMarkup(createElement(TogetherBoardView, { view: v, ...extra }))

/** The opening tag of the element with `testid`, so attributes can be checked (e.g. disabled). */
const tag = (h: string, testid: string): string => {
  const m = new RegExp(`<[a-z]+[^>]*data-testid="${testid}"[^>]*>`).exec(h)
  assert.ok(m, `found the element ${testid}`)
  return m[0]
}

// ---------------------------------------------------------------- not shared

test('nothing appears for a plan that is not shared', () => {
  assert.equal(togetherView({ shared: false }, NOW), null)
  assert.equal(togetherView(null, NOW), null)
  assert.equal(togetherView(undefined, NOW), null)
  // Before the board has answered, the panel renders nothing at all.
  assert.equal(renderToStaticMarkup(createElement(TogetherPanel, { path: 'Shared/app.md' })), '')
})

test('the panel is mounted from the top of the plan screen, before the needs list, and only once', () => {
  const home = readFileSync(resolve(process.cwd(), 'src/components/Home.tsx'), 'utf8')
  // FactoryChecked is the plan top: the panel lives beside its liveness line in the same export so it shows
  // even when that line has nothing to say.
  const fcStart = home.indexOf('export function FactoryChecked(')
  const fcEnd = home.indexOf('function FactoryCheckedLine', fcStart)
  assert.ok(fcStart > 0 && fcEnd > fcStart, 'FactoryChecked wraps its liveness line')
  const fc = home.slice(fcStart, fcEnd)
  const at = fc.indexOf('<TogetherPanel')
  assert.ok(at > 0, 'FactoryChecked renders the panel')
  assert.match(fc.slice(Math.max(0, at - 20), at + 80), /<TogetherPanel path=\{path\} stamp=\{stamp\}/)
  // Desktop Home and the phone's plan screen both render FactoryChecked, so both get the panel.
  const phone = readFileSync(resolve(process.cwd(), 'src/components/Phone.tsx'), 'utf8')
  assert.match(phone, /<FactoryChecked path=\{plan\.path\} stamp=\{plan\.generated\} \/>/)
  const app = readFileSync(resolve(process.cwd(), 'src/App.tsx'), 'utf8')
  assert.match(app, /<FactoryChecked path=\{plan\.path\} stamp=\{plan\.generated\} \/>/)
  // NeedsHome does not mount it a second time, or desktop would show two boards.
  const needs = home.slice(home.indexOf('export function NeedsHome'), home.indexOf('export function StatusFacts'))
  assert.ok(!/<TogetherPanel/.test(needs), 'NeedsHome no longer mounts the panel itself')
  assert.ok(needs.indexOf('<Section title="Needs you"') > 0)
})

// ---------------------------------------------------------------- grouping

test('three groups in order: Yours, bo\'s, Free to take', () => {
  const v = view(board())
  assert.deepEqual(v.groups.map((g) => g.key), ['yours', 'theirs', 'free'])
  assert.deepEqual(v.groups.map((g) => g.title), ['Yours', "bo's", 'Free to take'])
  const h = html(v)
  const pos = ['yours', 'theirs', 'free'].map((k) => h.indexOf(`data-testid="together-group-${k}"`))
  assert.ok(pos.every((p) => p >= 0), 'every group is rendered')
  assert.deepEqual([...pos].sort((a, b) => a - b), pos, 'groups appear in that order')
})

test('each row is the title, how long it was held, and one button: Take or Hand back', () => {
  const v = view(board())
  const [yours, theirs, free] = v.groups
  assert.deepEqual(yours.rows.map((r) => ({ id: r.id, title: r.title, sub: r.sub, action: r.action, button: r.button })),
    [{ id: 'mine', title: 'My task', sub: 'held 2 d', action: 'hand-back', button: 'Hand back' }])
  assert.deepEqual(theirs.rows.map((r) => ({ id: r.id, sub: r.sub, action: r.action, button: r.button })),
    [{ id: 'theirs', sub: 'held 3 h', action: null, button: '' }], 'the other person\'s row has no button')
  assert.deepEqual(free.rows.map((r) => ({ id: r.id, action: r.action, button: r.button })),
    [{ id: 'free-one', action: 'take', button: 'Take' }, { id: 'free-two', action: 'take', button: 'Take' }])

  const h = html(v)
  assert.match(h, /<button[^>]*data-testid="together-hand-back-mine"[^>]*>Hand back<\/button>/)
  assert.match(h, /<button[^>]*class="btn sm primary"[^>]*data-testid="together-take-free-one"[^>]*>Take<\/button>/)
  assert.ok(!/data-testid="together-(take|hand-back)-theirs"/.test(h), 'nothing to press on the other person\'s task')
  assert.ok(!/disabled/.test(tag(h, 'together-take-free-one')), 'Take is on while GitHub answers')
})

test('suggested tasks say "bo suggests you take this"', () => {
  const v = view(board())
  const free = v.groups.find((g) => g.key === 'free')!
  assert.equal(free.rows[0].sub, 'bo suggests you take this')
  assert.equal(free.rows[1].sub, '')
  assert.match(html(v), /bo suggests you take this/)
  assert.equal(suggestLine('alice', 'alice', 'bo'), 'bo suggests you take this')
  assert.equal(suggestLine('ALICE', 'alice', 'bo'), 'bo suggests you take this', 'names compare without case')
  assert.equal(suggestLine('bo', 'alice', 'bo'), 'suggested for bo', 'a suggestion for the other person is theirs')
  assert.equal(suggestLine('', 'alice', 'bo'), '')
  assert.equal(suggestLine('alice', 'alice', ''), 'Someone suggests you take this')
})

test('a held task with no activity for days says so, next to the time it was held', () => {
  const b = board({
    people: [
      { name: 'alice', tasks: [{ id: 'mine', title: 'Stuck one', since: ago(5 * 86400), stage: 'active', quiet_days: 5 }] },
      { name: 'bo', tasks: [] },
    ],
  })
  const v = view(b)
  assert.equal(v.groups[0].rows[0].sub, 'held 5 d · no activity for 5 days')
  assert.equal(quietNote({ id: 'x', title: 'x', since: null, stage: 'next', quiet_days: 1 }), 'no activity for 1 day')
  assert.equal(quietNote({ id: 'x', title: 'x', since: null, stage: 'next' }), '')
})

test('how long a task has been held, in plain words', () => {
  assert.equal(heldFor(ago(20), NOW), 'held just now')
  assert.equal(heldFor(ago(12 * 60), NOW), 'held 12 min')
  assert.equal(heldFor(ago(5 * 3600), NOW), 'held 5 h')
  assert.equal(heldFor(ago(4 * 86400), NOW), 'held 4 d')
  assert.equal(heldFor(null, NOW), '', 'no taken_at stamp, no made-up age')
  assert.equal(heldFor('not a date', NOW), '')
  assert.equal(heldFor(ago(-120), NOW), 'held just now', 'a stamp in the future (clock skew) is not negative')
})

test('a plan with only you has two groups; an empty group says so once', () => {
  const solo = view(board({ people: [{ name: 'alice', tasks: [] }], free: [] }))
  assert.deepEqual(solo.groups.map((g) => g.key), ['yours', 'free'])
  assert.equal(solo.groups[0].empty, 'Nothing taken by you.')
  assert.equal(solo.groups[1].empty, 'Nothing free to take.')
  const h = html(solo)
  assert.match(h, /data-testid="together-empty-yours"/)
  assert.match(h, /Nothing free to take\./)
  assert.ok(!/together-group-theirs/.test(h), 'no "someone else" group when there is nobody else')
  // bo is on the plan but holds nothing: the group is still there, in order.
  const v = view(board({ people: [{ name: 'alice', tasks: [] }, { name: 'bo', tasks: [] }] }))
  assert.deepEqual(v.groups.map((g) => g.key), ['yours', 'theirs', 'free'])
  assert.equal(v.groups[1].empty, 'bo has nothing taken.')
  assert.equal(otherName(board()), 'bo')
  assert.equal(otherName(board({ people: [{ name: 'alice', tasks: [] }] })), '')
})

// ---------------------------------------------------------------- kept

test('when kept is set, the panel says the other person changed the plan first and names the file', () => {
  const file = 'app (your edit 2026-12-24 14-05).md'
  const v = view(board({ kept: file }))
  assert.deepEqual(v.kept, { who: 'bo', file, text: `bo changed the plan first. Your edit was saved to ${file}.` })
  const h = html(v)
  assert.match(h, /data-testid="together-kept"/)
  assert.ok(h.includes(file), 'the file your edit was saved to is named')
  assert.match(h, /bo changed the plan first\. Your edit was saved to /)
  assert.equal(html(view(board({ kept: null }))).includes('together-kept'), false, 'nothing about an edit when none was kept')
  // No other person known: still names the file, without inventing a name.
  assert.equal(keptNotice(board({ kept: file, people: [{ name: 'alice', tasks: [] }] }))?.text,
    `The other person changed the plan first. Your edit was saved to ${file}.`)
})

// ---------------------------------------------------------------- offline

test('when GitHub can\'t be reached: last checked time, and the buttons are off', () => {
  const at1405 = new Date(2026, 11, 25, 14, 5, 0).getTime() / 1000   // 14:05 on this machine's clock
  const b = board({ offline_since: at1405 + 30, reached_at: at1405 })
  const v = view(b)
  assert.equal(v.offline, true)
  assert.equal(v.canAct, false)
  assert.equal(v.offlineLine, 'Last checked 14:05. You can look, but taking waits until GitHub answers')
  for (const r of v.groups.flatMap((g) => g.rows)) assert.equal(r.disabled, true, `${r.id} is off`)
  const h = html(v)
  assert.match(h, /data-testid="together-offline"[^>]*>Last checked 14:05\. You can look, but taking waits until GitHub answers</)
  assert.match(tag(h, 'together-take-free-one'), /disabled/, 'Take is off')
  assert.match(tag(h, 'together-hand-back-mine'), /disabled/, 'Hand back is off')
  // Still readable: rows, titles and times stay on screen.
  assert.match(h, /Free one/)
  assert.match(h, /held 2 d/)
})

test('the board is fetched again on a timer while the page is visible, so GitHub coming back shows up', async () => {
  let visible = true
  let loads = 0
  let ticks = 0
  const stop = startPolling(() => { loads++ }, () => visible, () => { ticks++ }, 5)
  await new Promise((r) => setTimeout(r, 40))
  stop()
  const seen = loads
  assert.ok(seen >= 2, `the board is polled while the page is visible (${seen} loads)`)
  assert.ok(ticks >= seen, 'every poll also moves the held times on')
  // A hidden tab keeps counting but does not fetch.
  visible = false
  const stopHidden = startPolling(() => { loads++ }, () => visible, () => { ticks++ }, 5)
  await new Promise((r) => setTimeout(r, 30))
  stopHidden()
  assert.equal(loads, seen, 'nothing is fetched while the page is hidden')
  const after = ticks
  await new Promise((r) => setTimeout(r, 20))
  assert.equal(ticks, after, 'the stopped timer does not keep firing')
  // The panel wires the timer to a real refetch of the board, not only to a re-render, and asks again when
  // the plan's stamp changes.
  const src = readFileSync(resolve(process.cwd(), 'src/components/Together.tsx'), 'utf8')
  const panel = src.slice(src.indexOf('export function TogetherPanel'))
  assert.match(panel, /startPolling\(load, \(\) => document\.visibilityState === 'visible'/)
  assert.match(panel, /fetchBoard\(path\)\.then/, 'the polled function fetches the board')
  assert.match(panel, /\}, \[path, stamp\]\)/)
})

test('online says nothing about GitHub, and reached_at may be missing when offline', () => {
  assert.equal(view(board()).offlineLine, '')
  assert.equal(view(board()).canAct, true)
  assert.ok(!/together-offline/.test(html(view(board()))))
  assert.equal(offlineLine(board({ reached_at: null, offline_since: NOW })), 'You can look, but taking waits until GitHub answers')
  assert.equal(offlineLine(board()), '')
  assert.equal(hhmm(new Date(2026, 11, 25, 9, 5, 0).getTime() / 1000), '09:05', 'the clock is zero-padded')
})

// ---------------------------------------------------------------- not from the plan

test('"Not from the plan" is a short list of outside work, with who did what and which tasks it touches', () => {
  const outside = [
    { kind: 'pr', who: 'bo', title: 'Add a login page', url: 'https://example.test/pr/1', files: 2, touches: ['mine'] },
    { kind: 'merged', who: 'bo', title: 'Fix the header', url: 'https://example.test/pr/2', files: 1, touches: [] },
    { kind: 'branch', who: 'cy', title: 'spike', url: '', files: 0, touches: [] },
    { kind: 'pr', who: '', title: 'Wide one', url: 'https://example.test/pr/3', files: 400, touches: [], wide: true },
    { kind: 'pr', who: 'bo', title: 'Five', url: 'https://example.test/pr/5', files: 1, touches: [] },
    { kind: 'pr', who: 'bo', title: 'Six', url: 'https://example.test/pr/6', files: 1, touches: [] },
  ]
  const v = view(board({ outside }))
  assert.equal(v.outside.length, OUTSIDE_SHOWN)
  assert.equal(v.outsideMore, 2)
  assert.equal(v.outside[0].title, 'Add a login page')
  assert.equal(v.outside[0].sub, 'bo opened a pull request · touches My task')
  assert.equal(v.outside[1].sub, 'bo merged a pull request')
  assert.equal(v.outside[2].sub, 'cy pushed a branch')
  assert.equal(v.outside[3].sub, 'Someone opened a pull request · touches too many files to tell which tasks')
  assert.equal(v.outside[2].url, '', 'a branch with no url has no link')
  const h = html(v)
  assert.match(h, /Not from the plan/)
  assert.match(h, /and 2 more\./)
  assert.match(h, /<a href="https:\/\/example\.test\/pr\/1" target="_blank" rel="noreferrer"[^>]*>Add a login page<\/a>/)
  // The list is counted on the panel, and no list at all when there is none.
  assert.ok(!/together-outside/.test(html(view(board({ outside: [] })))))
  assert.ok(!/together-outside/.test(html(view(board({ outside: null })))))
  assert.deepEqual(outsideRows(null), { rows: [], more: 0 })
})

// ---------------------------------------------------------------- words and looks

test('the panel uses the existing Section, heading, list and button classes and no new colours or pictures', () => {
  const h = html(view(board()))
  assert.match(h, /<section class="sec">/)
  assert.match(h, /<h3[^>]*>Shared plan/)
  assert.match(h, /class="need-grp"/)
  assert.match(h, /class="list"/)
  assert.match(h, /class="btn sm primary"/)
  const src = readFileSync(resolve(process.cwd(), 'src/together.ts'), 'utf8') +
    readFileSync(resolve(process.cwd(), 'src/components/Together.tsx'), 'utf8')
  assert.ok(!/#[0-9a-f]{3,8}\b|rgba?\(|hsla?\(/i.test(src), 'no colour literals: all colours come from the stylesheet')
  assert.ok(!/\p{Extended_Pictographic}/u.test(src), 'no emoji')
  assert.ok(!/<img|<svg|avatar|photo|picture/i.test(src), 'no pictures of people')
})

// ---------------------------------------------------------------- the routes behind the buttons

test('Take and Hand back post to the taking routes, and a refusal shows the server\'s plain sentence', async () => {
  const { fetchBoard, takeTask, handBackTask } = await import('../src/together')
  const real = globalThis.fetch
  const calls: { url: string; init?: RequestInit }[] = []
  try {
    globalThis.fetch = (async (url: string, init?: RequestInit) => {
      calls.push({ url, init })
      return { ok: false, status: 409, statusText: 'Conflict', json: async () => ({ detail: 'bo already took it.' }) } as Response
    }) as typeof fetch
    await assert.rejects(takeTask('Shared/app.md', 'free-one'), /bo already took it\./)
    await assert.rejects(handBackTask('Shared/app.md', 'mine'), /bo already took it\./)
    assert.match(calls[0].url, /^\/api\/take$/)
    assert.equal(calls[0].init?.method, 'POST')
    assert.deepEqual(JSON.parse(String(calls[0].init?.body)), { path: 'Shared/app.md', id: 'free-one' })
    assert.match(calls[1].url, /^\/api\/hand-back$/)
    assert.deepEqual(JSON.parse(String(calls[1].init?.body)), { path: 'Shared/app.md', id: 'mine' })
    globalThis.fetch = (async () => ({ ok: true, status: 200, json: async () => ({ shared: false }) }) as Response) as typeof fetch
    assert.deepEqual(await fetchBoard('Shared/app.md'), { shared: false })
  } finally {
    globalThis.fetch = real
  }
})

// ---------------------------------------------------------------- the 360 px case

const LONG_NAME = 'b'.repeat(39)
const LONG_TITLE = 'Keep the shared plan board readable when a task title is very long and keeps going'.padEnd(90, 'x').slice(0, 90)

const narrowBoard = (): TogetherBoard => board({
  me: 'alice',
  people: [
    { name: 'alice', tasks: [{ id: 'mine', title: LONG_TITLE, since: ago(4 * 86400), stage: 'active', quiet_days: 4 }] },
    { name: LONG_NAME, tasks: [{ id: 'theirs', title: LONG_TITLE, since: ago(3600), stage: 'next' }] },
  ],
  free: [{ id: 'free-one', title: LONG_TITLE, stage: 'next', suggested: 'alice' }],
})

test('a 90-character title and a 39-character name fit a 360 px phone and home column without covering the button', async (t) => {
  assert.equal(LONG_TITLE.length, 90)
  assert.equal(LONG_NAME.length, 39)
  const v = view(narrowBoard())
  assert.equal(v.groups[1].title, `${LONG_NAME}'s`)
  const h = html(v)
  assert.ok(h.includes(LONG_TITLE), 'the whole title is rendered, not cut in the markup')
  assert.ok(h.includes(LONG_NAME), 'the long name is rendered')
  // The layout that keeps them apart: a flex row whose text column shrinks and breaks inside a word, and a
  // button that never shrinks.
  const row = tag(h, 'together-row-free-one')
  assert.match(row, /display:flex/)
  assert.match(row, /min-width:0/)
  const titleTag = /<span style="([^"]*)"[^>]*>Keep the shared/.exec(h)
  assert.ok(titleTag && /overflow-wrap:anywhere/.test(titleTag[1]), 'the title breaks inside a long word')
  const subTag = tag(h, 'together-sub-free-one')
  assert.match(subTag, /overflow-wrap:anywhere/)
  const btn = tag(h, 'together-take-free-one')
  assert.match(btn, /flex:none/, 'the button does not shrink away')
  const head = tag(h, 'together-head-theirs')
  assert.match(head, /overflow-wrap:anywhere/, 'a long name breaks in its group heading')

  // A real browser lays it out at 360 px when one is installed on this machine (CI has none, so it skips).
  let chromium: typeof import('playwright').chromium
  try {
    chromium = createRequire(import.meta.url)('playwright').chromium
  } catch {
    t.skip('playwright is not installed here')
    return
  }
  let browser: import('playwright').Browser
  try { browser = await chromium.launch() } catch {
    t.skip('no headless chromium here')
    return
  }
  try {
    const css = readFileSync(resolve(process.cwd(), 'src/styles.css'), 'utf8').replace(/@import[^;]+;/g, '')
    const page = await browser.newPage({ viewport: { width: 360, height: 800 } })
    // Both hosts the panel is mounted in: the desktop Home column, and the phone's plan screen. The phone is
    // where the narrow case really happens, so it is measured inside .app.phone > .ph-main > .ph-pad.
    const hosts: [string, string][] = [
      ['desktop home column', `<div id="col" class="overview" style="width:360px">${h}</div>`],
      ['phone plan screen', `<div id="col" class="app phone" style="width:360px">` +
        `<main class="ph-main tab-plan"><div class="ph-pad">${h}</div></main></div>`],
    ]
    for (const [where, body] of hosts) {
      await page.setContent(`<!doctype html><html><head><style>${css}</style></head>` +
        `<body style="margin:0">${body}</body></html>`)
      const m = await page.evaluate((title: string) => {
        const col = document.getElementById('col') as HTMLElement
        const sec = col.querySelector('.sec') as HTMLElement
        const btn = col.querySelector('[data-testid="together-take-free-one"]') as HTMLElement
        const titleEl = [...col.querySelectorAll('span')].find((el) => el.textContent === title) as HTMLElement
        const head = col.querySelector('[data-testid="together-head-theirs"]') as HTMLElement
        const scroller = (col.querySelector('.ph-main') as HTMLElement | null) ?? col
        const box = (el: Element) => { const b = el.getBoundingClientRect(); return { l: b.left, r: b.right, t: b.top, b: b.bottom, w: b.width, h: b.height } }
        const br = box(btn), tr = box(titleEl), hr = box(head), sr = box(sec)
        const kids = [...sec.querySelectorAll('*')].map((el) => ({ el, b: box(el) }))
        const hit = document.elementFromPoint(br.l + br.w / 2, br.t + br.h / 2)
        return {
          br, tr, hr,
          maxRight: Math.max(...kids.map((k) => k.b.r)),
          minLeft: Math.min(...kids.map((k) => k.b.l)),
          spillers: kids.filter((k) => k.b.r > sr.r + 0.5 || k.b.l < sr.l - 0.5)
            .map((k) => `${k.el.tagName}.${k.el.getAttribute('class') ?? ''}[${k.el.getAttribute('data-testid') ?? ''}] ${Math.round(k.b.l)}..${Math.round(k.b.r)}`),
          secOverflow: sec.scrollWidth - sec.clientWidth,
          scrollerOverflow: scroller.scrollWidth - scroller.clientWidth,
          titleOverflow: titleEl.scrollWidth - titleEl.clientWidth,
          headOverflow: head.scrollWidth - head.clientWidth,
          hit: hit === btn || btn.contains(hit),
        }
      }, LONG_TITLE)
      assert.ok(m.secOverflow <= 1, `${where}: the panel does not scroll sideways (${m.secOverflow}px past its width; ${m.spillers.join(' | ')})`)
      assert.ok(m.scrollerOverflow <= 1, `${where}: nothing spills out of the column (${m.scrollerOverflow}px past its width; ${m.spillers.join(' | ')})`)
      assert.ok(m.titleOverflow <= 1, `${where}: the title does not spill out of its column (${m.titleOverflow}px)`)
      assert.ok(m.headOverflow <= 1, `${where}: the long name does not spill out of the panel (${m.headOverflow}px)`)
      assert.ok(m.maxRight <= 360.5 && m.minLeft >= -0.5, `${where}: everything stays inside the 360 px column (${m.minLeft}..${m.maxRight})`)
      assert.ok(m.hr.r <= 360.5, `${where}: the long group heading stays on screen`)
      assert.ok(m.br.l >= 0 && m.br.r <= 360, `${where}: the button is inside the screen (${m.br.l}..${m.br.r})`)
      assert.ok(m.br.w > 0 && m.br.h >= 20, `${where}: the button has a real size (${m.br.w}x${m.br.h})`)
      const overlapX = Math.min(m.tr.r, m.br.r) - Math.max(m.tr.l, m.br.l)
      const overlapY = Math.min(m.tr.b, m.br.b) - Math.max(m.tr.t, m.br.t)
      assert.ok(!(overlapX > 0 && overlapY > 0), `${where}: the title never runs under the button`)
      assert.ok(m.tr.r <= m.br.l + 0.5, `${where}: the text column ends before the button (${m.tr.r} vs ${m.br.l})`)
      assert.ok(m.hit, `${where}: the button is on top and can be pressed`)
    }
  } finally {
    await browser.close()
  }
})
