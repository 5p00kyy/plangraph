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

// ---------------------------------------------------------------- the task sheet

import {
  commandChanges, commandsSeen, forgetCommands, handBackTask, rememberedCommands, rememberCommands,
  sheetCommands, sheetShare, takeTask, tookAt, PLAN_COMMANDS,
} from '../src/together'

const sheetSrc = readFileSync(resolve(process.cwd(), 'src/components/Sheet.tsx'), 'utf8')

test('the sheet says who has the task and since when, with Take on a free one and Hand back on yours', () => {
  // the ISO stamp that reads back as Tuesday 14:05 on this machine's own clock
  const TUE_1405 = new Date(2026, 11, 22, 14, 5, 0).toISOString()
  const b = board({
    people: [
      { name: 'alice', tasks: [{ id: 'mine', title: 'My task', since: TUE_1405, stage: 'active' }] },
      { name: 'bo', tasks: [{ id: 'theirs', title: "Bo's task", since: TUE_1405, stage: 'next' }] },
    ],
    free: [{ id: 'free-one', title: 'Free one', stage: 'next', suggested: 'alice' }],
    waiting: [{ id: 'waits', title: 'Waits', on: ['mine'] }],
  })
  const mine = sheetShare(b, 'mine')!
  assert.equal(mine.state, 'mine')
  assert.equal(mine.line, 'You have had this since Tuesday 14:05')
  assert.equal(mine.action, 'hand-back')
  assert.equal(mine.button, 'Hand back')
  assert.equal(mine.disabled, false)
  const theirs = sheetShare(b, 'theirs')!
  assert.equal(theirs.state, 'theirs')
  assert.equal(theirs.line, "bo has had this since Tuesday 14:05")
  assert.equal(theirs.action, null, "the other person's task has no button")
  assert.equal(theirs.button, '')
  const free = sheetShare(b, 'free-one')!
  assert.equal(free.state, 'free')
  assert.equal(free.line, 'Nobody has this task.')
  assert.equal(free.suggested, 'bo suggests you take this')
  assert.equal(free.action, 'take')
  assert.equal(free.button, 'Take')
  const wait = sheetShare(b, 'waits')!
  assert.equal(wait.state, 'waiting')
  assert.equal(wait.line, 'Nobody has this task yet. It waits on other tasks first.')
  assert.equal(wait.action, null)
  assert.equal(wait.button, '')
  // not shared, or not on the board (finished, a decision, a group): nothing on the sheet
  assert.equal(sheetShare({ shared: false }, 'mine'), null)
  assert.equal(sheetShare(null, 'mine'), null)
  assert.equal(sheetShare(b, 'not-on-the-board'), null)
  // a missing stamp does not invent a time; a quiet task says so on the same line
  const quiet = sheetShare(board({
    people: [{ name: 'alice', tasks: [{ id: 'q', title: 'Quiet', since: null, stage: 'active', quiet_days: 4 }] }],
  }), 'q')!
  assert.equal(quiet.line, 'You have this task · no activity for 4 days')
  // GitHub away: the line stays, the button is off, and the notice names GitHub
  const off = sheetShare(board({ offline_since: NOW, reached_at: NOW }), 'free-one')!
  assert.equal(off.disabled, true)
  assert.match(off.offlineLine, /taking waits until GitHub answers/)
  assert.equal(off.action, 'take')
})

test('a taken_at stamp reads as the person\'s own weekday and time, like the refusal does', () => {
  const local = new Date(2026, 11, 22, 14, 5, 0)
  assert.equal(tookAt(local.toISOString()), 'Tuesday 14:05')
  assert.equal(tookAt('not a stamp'), 'not a stamp', 'unreadable text is shown as it is')
  assert.equal(tookAt(''), '')
  assert.equal(tookAt(null), '')
})

test('Take lists the commands the task will run, in the order taking.commands builds them', () => {
  const accept = [
    'run: env -u PYTHONPATH .venv/bin/python -m pytest -q tests/a.py',
    'test: tests/b.py::test_two',
    'test: pytest tests/c.py',
    'file: web/dist/index.html exists',
    'you: it looks right',
    'screen: no-bars @phone',
    'npm test passes',
    '`pytest -q tests/d.py` passes',
    '23 tests pass',
    'a plain note',
    'accept:: run: echo hi',
    'test: python3 -m pytest tests/e.py',
    'test: py.test tests/f.py',
    'run:',
    'scripts/check.sh passes',
    'node --test x.js passed.',
  ]
  const meta = {
    test: 'pytest -q', typecheck: 'tsc --noEmit', precheck: 'scripts/pre.sh', ci_check: 'bash scripts/ci.sh',
    setup: 'pip install -e .', rebuild: 'bash scripts/build.sh', other: 'not a command',
  }
  // The same list plangraph.taking.commands and verify.parse_accept give for these lines (checked against
  // the Python side): only what reaches a shell, with `test:` turned into the command verify runs.
  assert.deepEqual(sheetCommands(accept, meta), [
    'env -u PYTHONPATH .venv/bin/python -m pytest -q tests/a.py',
    'python -m pytest tests/b.py::test_two',
    'python -m pytest tests/c.py',
    'npm test',
    'pytest -q tests/d.py',
    'echo hi',
    'python -m pytest python3 -m pytest tests/e.py',
    'python -m pytest tests/f.py',
    'scripts/check.sh',
    'node --test x.js',
    'pytest -q', 'tsc --noEmit', 'scripts/pre.sh', 'bash scripts/ci.sh', 'pip install -e .', 'bash scripts/build.sh',
  ])
  assert.deepEqual([...PLAN_COMMANDS], ['test', 'typecheck', 'precheck', 'ci_check', 'setup', 'rebuild'])
  assert.deepEqual(sheetCommands([], {}), [], 'no accept lines and no plan commands: nothing runs')
  assert.deepEqual(sheetCommands(['', 'frame:: x', 'run:'], { test: '   ' }), [])
})

test('changed commands come out as before and after pairs', () => {
  assert.deepEqual(commandChanges(['a', 'b'], ['a', 'b']), [])
  assert.deepEqual(commandChanges(['a', 'b'], ['a', 'x']), [{ before: 'b', after: 'x' }])
  assert.deepEqual(commandChanges(['a'], ['a', 'b']), [{ before: '', after: 'b' }], 'an added command has no before')
  assert.deepEqual(commandChanges(['a', 'b'], ['a']), [{ before: 'b', after: '' }], 'a removed command has no after')
  assert.deepEqual(commandChanges(['a', 'b', 'c'], ['a', 'x', 'c']), [{ before: 'b', after: 'x' }])
  assert.deepEqual(commandChanges([], ['a', 'b']), [{ before: '', after: 'a' }, { before: '', after: 'b' }])
})

test('Take keeps the commands it showed; Looks fine posts to commands-seen and moves the seen list on', async () => {
  const store = new Map<string, string>()
  const g = globalThis as { localStorage?: unknown }
  const realLs = g.localStorage
  g.localStorage = {
    getItem: (k: string) => store.get(k) ?? null,
    setItem: (k: string, v: string) => { store.set(k, v) },
    removeItem: (k: string) => { store.delete(k) },
  }
  const real = globalThis.fetch
  const calls: { url: string; init?: RequestInit }[] = []
  try {
    globalThis.fetch = (async (url: string, init?: RequestInit) => {
      calls.push({ url, init })
      if (String(url).startsWith('/api/take')) {
        return { ok: true, status: 200, json: async () => ({ node: 'free-one', title: 'Free one', taken: 'alice', taken_at: '2026-12-22T14:05Z', commands: ['pytest -q tests/a.py', 'pytest -q'] }) } as Response
      }
      if (String(url).startsWith('/api/commands-seen')) {
        return { ok: true, status: 200, json: async () => ({ node: 'free-one', title: 'Free one', commands: ['pytest -q tests/a.py', 'pytest -q --new'], changed: [] }) } as Response
      }
      return { ok: true, status: 200, json: async () => ({}) } as Response
    }) as typeof fetch
    const got = await takeTask('Shared/app.md', 'free-one')
    assert.deepEqual(got.commands, ['pytest -q tests/a.py', 'pytest -q'])
    assert.equal(got.taken, 'alice')
    assert.match(String(calls[0].url), /^\/api\/take$/)
    assert.deepEqual(JSON.parse(String(calls[0].init?.body)), { path: 'Shared/app.md', id: 'free-one' })
    assert.deepEqual(rememberedCommands('Shared/app.md', 'free-one'), ['pytest -q tests/a.py', 'pytest -q'])
    // the plan's commands move on: the diff shows before and after until Looks fine moves the seen list
    const after = await commandsSeen('Shared/app.md', 'free-one')
    assert.deepEqual(after, ['pytest -q tests/a.py', 'pytest -q --new'])
    assert.match(String(calls[1].url), /^\/api\/commands-seen$/)
    assert.equal(calls[1].init?.method, 'POST')
    assert.deepEqual(JSON.parse(String(calls[1].init?.body)), { path: 'Shared/app.md', id: 'free-one' })
    assert.deepEqual(commandChanges(rememberedCommands('Shared/app.md', 'free-one')!, after),
      [{ before: 'pytest -q', after: 'pytest -q --new' }])
    rememberCommands('Shared/app.md', 'free-one', after)
    assert.deepEqual(commandChanges(rememberedCommands('Shared/app.md', 'free-one')!, after), [])
    // another plan's task is kept apart, and handing back drops what was seen
    rememberCommands('Other/plan.md', 'free-one', ['make'])
    await handBackTask('Shared/app.md', 'free-one')
    assert.equal(rememberedCommands('Shared/app.md', 'free-one'), null)
    assert.deepEqual(rememberedCommands('Other/plan.md', 'free-one'), ['make'])
    forgetCommands('Other/plan.md', 'free-one')
    assert.equal(rememberedCommands('Other/plan.md', 'free-one'), null)
  } finally {
    globalThis.fetch = real
    g.localStorage = realLs
  }
})

test('when the other person takes the task while the sheet is open, the button goes and a late click gets the plain sentence', async () => {
  const b = board()
  assert.equal(sheetShare(b, 'free-one')?.action, 'take')
  // bo takes it: the same sheet is now looking at a board where free-one is bo's
  const taken = board({
    people: [
      ...(b.people ?? []),
      { name: 'bo', tasks: [{ id: 'free-one', title: 'Free one', since: ago(60), stage: 'next' }] },
    ],
    free: (b.free ?? []).filter((f) => f.id !== 'free-one'),
  })
  const after = sheetShare(taken, 'free-one')!
  assert.equal(after.state, 'theirs')
  assert.equal(after.action, null, 'no Take left to press')
  assert.equal(after.button, '')
  assert.match(after.line, /^bo has had this since /)
  // a click sent a moment before the board caught up gets the server's plain sentence, not silence
  const real = globalThis.fetch
  try {
    globalThis.fetch = (async () => ({ ok: false, status: 409, statusText: 'Conflict', json: async () => ({ detail: 'bo has had this since Tuesday 14:05' }) }) as Response) as typeof fetch
    await assert.rejects(takeTask('Shared/app.md', 'free-one'), /bo has had this since Tuesday 14:05/)
  } finally {
    globalThis.fetch = real
  }
  // the sheet keeps asking for the board: on a timer while the page is visible and when the plan's stamp
  // changes, so the line and the button follow without a reload
  const share = sheetSrc.slice(sheetSrc.indexOf('function SheetShare('))
  assert.match(share, /fetchBoard\(plan\.path\)/)
  assert.match(share, /startPolling\(load, \(\) => document\.visibilityState === 'visible'\)/)
  assert.match(share, /\}, \[plan\.path, plan\.generated, id\]\)/)
  // and a refused click shows the sentence and asks again for the board
  assert.match(share, /setError\(\(e as Error\)\.message \|\| 'The server did not answer\.'\)/)
  assert.match(share, /await refresh\(\)/)
})

test('the task sheet renders the shared line, asks before taking, and shows before and after with Looks fine', () => {
  // mounted on the sheet of a leaf task, fed by board, commands and the seen list; nothing for an unshared plan
  assert.match(sheetSrc, /\{leaf && <SheetShare plan=\{plan\} id=\{id\} accept=\{n\.accept\} onChanged=\{onChanged\} \/>\}/)
  assert.match(sheetSrc, /const share = sheetShare\(board, id\)/)
  assert.match(sheetSrc, /if \(!share\) return null/)
  assert.match(sheetSrc, /data-testid="sheet-share-line"[\s\S]*?\{share\.line\}/)
  assert.match(sheetSrc, /data-testid=\{'sheet-' \+ share\.action\}/)
  // Take opens the commands it will run; nothing is taken until you confirm
  assert.match(sheetSrc, /const current = sheetCommands\(accept, plan\.meta\)/)
  assert.match(sheetSrc, /if \(share\.action === 'take'\) setConfirming\(true\)/)
  assert.match(sheetSrc, /This task will run these commands:/)
  assert.match(sheetSrc, /data-testid="sheet-confirm-commands"/)
  assert.match(sheetSrc, /data-testid="sheet-confirm-go"[\s\S]*?act\('take'\)/)
  assert.match(sheetSrc, /data-testid="sheet-confirm-cancel"/)
  assert.match(sheetSrc, /This task runs no commands\./)
  // changed commands: before and after, and "Looks fine" clears the wait through commands-seen
  assert.match(sheetSrc, /const changes = mine && seen !== null \? commandChanges\(seen, current\) : \[\]/)
  assert.match(sheetSrc, /The other person changed the commands this task runs/)
  assert.match(sheetSrc, />Before: \{c\.before\}</)
  assert.match(sheetSrc, />After: \{c\.after\}</)
  assert.match(sheetSrc, /'Looks fine'/)
  assert.match(sheetSrc, /await commandsSeen\(plan\.path, id\)/)
  assert.match(sheetSrc, /rememberCommands\(plan\.path, id, after\)/)
  // Hand back goes through hand-back; an offline board keeps the button off and shows the notice
  assert.match(sheetSrc, /await handBackTask\(plan\.path, id\)/)
  assert.match(sheetSrc, /disabled=\{share\.disabled \|\| busy !== ''\}/)
  assert.match(sheetSrc, /data-testid="sheet-share-offline"/)
  // the sheet's own accept edits move the seen list, so they are not shown back as the other person's
  assert.match(sheetSrc, /const setAccept = \(value: string\[\], label: string\) => \{/)
  assert.ok(!/setField\('accept', (n\.accept|\[)/.test(sheetSrc), 'accept edits go through setAccept')
  assert.ok((sheetSrc.match(/setAccept\(/g) ?? []).length >= 3, 'every accept edit calls setAccept')
})

test('a command the task and the plan share is listed once and never reads as a change', () => {
  const meta = { test: 'pytest -q plan', setup: 'pnpm install' }
  const accept = ['run: pytest -q plan', 'run: pytest -q one']
  const now = sheetCommands(accept, meta)
  assert.deepEqual(now, ['pytest -q plan', 'pytest -q one', 'pnpm install'])
  // right after Take: the server's list has each command once
  assert.deepEqual(commandChanges(['pytest -q plan', 'pytest -q one', 'pnpm install'], now), [])
  // a list this browser kept before repeats were dropped
  assert.deepEqual(commandChanges(['pytest -q plan', 'pytest -q one', 'pytest -q plan', 'pnpm install'], now), [])
  // a real change still shows, next to a repeat
  assert.deepEqual(commandChanges(['pytest -q plan', 'pytest -q one', 'pytest -q plan'], ['pytest -q plan', 'pytest -q two']),
    [{ before: 'pytest -q one', after: 'pytest -q two' }])
})
