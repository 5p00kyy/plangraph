import { test } from 'node:test'
import assert from 'node:assert/strict'
import { stuckWords } from '../src/stuck-words'
import scenarios from '../e2e/fixtures/factory.json'

type FxNode = { id: string; pipeline?: { reasons?: string[] } }
const factory = (scenarios as unknown as { factory: { needs: { kind: string; reason: string }[] } }).factory

// The fixture's own stop reasons: the two stopped needs, and every reason any node in the fixture carries
// (the note-bearing stop is `roof` in the fixture's second plan).
const fixtureNeeds = factory.needs.filter((n) => n.kind === 'stopped').map((n) => n.reason)
const nodes: FxNode[] = []
const walk = (x: unknown) => {
  if (!x || typeof x !== 'object') return
  if (Array.isArray(x)) return x.forEach(walk)
  const o = x as unknown as Record<string, unknown> & FxNode
  if (typeof o.id === 'string' && o.pipeline) nodes.push(o)
  Object.values(o).forEach(walk)
}
walk(scenarios)
const fixtureReasons = nodes.reduce<string[]>((a, n) => a.concat(n.pipeline?.reasons || []), [])

/** What the owner screens must never show, from "4. Words" in the UX research (the UX research). */
const NEVER = [
  'scope violation', 'owned files', 'outside scope', 'tamper', 'protected file', 'regression', 'probe',
  'parked', 'lands itself', 'spot check', 'lease', 'rebase', 'merge', 'shadow', 'slice', 'round',
  'pytest', 'unittest', 'npm test', 'T0', 'T1', 'T2', 'T3', 'commit', 'branch',
]

/** The sentence is a thing a person reads, whatever the reason: no path, no file name, no hash, no test count. */
function assertPlain(sentence: string) {
  assert.ok(!sentence.includes('/'), `a path leaked: ${sentence}`)
  assert.ok(!/\b[0-9a-f]{7,40}\b/i.test(sentence), `a hash leaked: ${sentence}`)
  assert.ok(!/[\w-]+\.(?:py|ts|tsx|js|jsx|json|md|css|yaml|yml|toml|sh)\b/i.test(sentence), `a file name leaked: ${sentence}`)
  assert.ok(!/\d+\s+tests?\b/i.test(sentence), `a test count leaked: ${sentence}`)
  for (const w of NEVER) assert.ok(!sentence.toLowerCase().includes(w.toLowerCase()), `"${w}" leaked: ${sentence}`)
}

test('the fixture has the two stop reasons this table is written for', () => {
  assert.deepEqual(fixtureNeeds, ['Stopped: a check failed', 'Stopped: the worker stopped'])
  assert.ok(fixtureReasons.some((r) => r.startsWith('a check failed')))
  assert.ok(fixtureReasons.some((r) => r.startsWith('the worker stopped:')))
})

test('the fixture\'s two stop reasons read as plain sentences', () => {
  const stopped = stuckWords(fixtureNeeds)
  assert.equal(stopped.sentence, "The automatic check didn't pass.")   // the graver of the two, from the table's order
  assert.equal(stopped.known, true)

  const note = stuckWords(['the worker stopped: no measurements for the back wall'])
  assert.equal(note.sentence, 'The builder stopped and left a note.')
  assert.equal(note.note, 'no measurements for the back wall')
  assert.equal(note.known, true)
})

test('a check failure and a worker stop, one reason each', () => {
  const check = stuckWords(['a check failed: tests/test_push.py (1 of 4 tests)'])
  assert.deepEqual(check, { sentence: "The automatic check didn't pass.", note: null, known: true })
  const tests = stuckWords(['tests failed'])
  assert.deepEqual(tests, { sentence: "The automatic check didn't pass.", note: null, known: true })
  const quit = stuckWords(['the worker stopped'])
  assert.deepEqual(quit, { sentence: 'The builder stopped and left a note.', note: null, known: true })
})

test('a scope violation counts the files, and says "files" when it cannot', () => {
  const one = stuckWords(['scope violation: changed web/src/stuck-words.ts outside the owned files'])
  assert.deepEqual(one, { sentence: "The builder changed 1 file it wasn't given.", note: null, known: true })
  const many = stuckWords(['scope violation: changed web/src/a.ts, web/src/b.ts, web/test/c.ts outside the owned files'])
  assert.equal(many.sentence, "The builder changed 3 files it wasn't given.")
  const bare = stuckWords(['scope violation'])
  assert.equal(bare.sentence, "The builder changed files it wasn't given.")
})

test('a CI failure is the project\'s own checks, and a scope violation outranks a red check', () => {
  const ci = stuckWords(['landing failed: CI check failed at `npm test` (exit 1)'])
  assert.deepEqual(ci, { sentence: "The project's own checks failed after this was added.", note: null, known: true })
  const ciPlain = stuckWords(['CI check is red: npm run lint'])
  assert.equal(ciPlain.sentence, "The project's own checks failed after this was added.")
  const red = stuckWords(['a check failed: tests/test_push.py (1 of 4 tests)', 'scope violation: changed a.ts, b.ts outside the owned files'])
  assert.equal(red.sentence, "The builder changed 2 files it wasn't given.")
})

test('an empty list, and anything unrecognised, are said plainly with the raw text kept', () => {
  assert.deepEqual(stuckWords([]), { sentence: "This stopped for a reason the app doesn't know yet.", note: null, known: false })
  const odd = stuckWords(['the cache went sideways at 3am'])
  assert.deepEqual(odd, { sentence: "This stopped for a reason the app doesn't know yet.", note: 'the cache went sideways at 3am', known: false })
  const only = stuckWords([''])
  assert.deepEqual(only, { sentence: "This stopped for a reason the app doesn't know yet.", note: null, known: false })
})

test('every sentence, over the fixture and over filth, is plain', () => {
  const filth = [
    ...fixtureReasons, ...fixtureNeeds,
    'scope violation: changed /home/user/projects/plangraph/web/src/x.ts, .venv/lib/y.py outside the owned files',
    'deadbeefcafe1234567890 the worker stopped: 2469 tests passing (was 2465), see f727658',
    'verification is red: pytest tests/test_push.py exit 1',
    'tamper: tests/test_x.py, config/protected.example',
    'tier T3, slice 2, probe parked: landed itself, spot check: worth a glance',
    'landing failed: CI check failed at `cd web && npm test` (exit 2): 12 files changed',
  ]
  const sentences = new Set([
    "The automatic check didn't pass.",
    'The builder stopped and left a note.',
    "The project's own checks failed after this was added.",
    "This stopped for a reason the app doesn't know yet.",
  ])
  for (const reason of filth) {
    const w = stuckWords([reason])
    assert.ok(sentences.has(w.sentence) || /^The builder changed (?:1 file|\d+ files|files) it wasn't given\.$/.test(w.sentence), `off-table sentence: ${w.sentence}`)
    assertPlain(w.sentence)
  }
  // and the two-reason case the fixture really shows
  assertPlain(stuckWords(fixtureNeeds.slice(0, 1).concat(fixtureReasons)).sentence)
})
