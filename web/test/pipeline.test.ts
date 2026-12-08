import { test } from 'node:test'
import assert from 'node:assert/strict'
import { buildIndex } from '../src/graph'
import { api } from '../src/api'
import { PAUSE_WORDS, STOP_NOW_CONFIRM, canStopNow, pauseLevel, byLane, factoryItems, phoneLanes, runningCount, sinceWord, stageWords, workersLine, ageSecs, laneWord } from '../src/pipeline'
import scenarios from '../e2e/fixtures/factory.json'
import type { PlanView, WorkerActivity } from '../src/types'

const NOW = 1_800_000_000
// the fixture uses "#-N" (epoch seconds N ago) and "@-N" (ISO N seconds ago); resolve them against NOW so the numbers are stable
function resolve<T>(v: T): T {
  if (typeof v === 'string') {
    const a = /^@-(\d+)$/.exec(v); if (a) return new Date((NOW - +a[1]) * 1000).toISOString() as T
    const b = /^#-(\d+)$/.exec(v); if (b) return (NOW - +b[1]) as T
    return v
  }
  if (Array.isArray(v)) return v.map(resolve) as T
  if (v && typeof v === 'object') return Object.fromEntries(Object.entries(v).map(([k, x]) => [k, resolve(x)])) as T
  return v
}
const load = (name: 'factory' | 'empty') => {
  const sc = resolve((scenarios as unknown as Record<string, { plan: PlanView; acts: Record<string, WorkerActivity>; autopilot: { mode: 'off' | 'shadow' | 'auto'; paused: boolean } }>)[name])
  const ix = buildIndex(sc.plan)
  return { sc, ix, items: factoryItems(ix, sc.acts) }
}

test('phone lanes are the desktop lanes, same names, same order, each card once', () => {
  const { items } = load('factory')
  const desk = byLane(items), ph = phoneLanes(items)
  assert.deepEqual(ph.map((l) => l.id), ['stopped', 'planned', 'building', 'checking', 'reviewing', 'landed'])
  assert.deepEqual(ph.map((l) => l.label), ['Stopped', 'Planned', 'Building', 'Checking', 'Reviewing', 'Landed'])
  for (const l of ph) assert.deepEqual(l.items.map((f) => f.id), desk[l.id].map((f) => f.id), l.id)
  assert.deepEqual(ph.flatMap((l) => l.items).map((f) => f.id).sort(), items.map((f) => f.id).sort())
})

test('Stopped only shows when something is stopped; the other lanes always do', () => {
  const { items } = load('empty')   // nothing reviewing, nothing stopped
  const ph = phoneLanes(items)
  assert.deepEqual(ph.map((l) => l.id), ['planned', 'building', 'checking', 'reviewing', 'landed'])
  assert.ok(!phoneLanes(items.filter((f) => f.lane !== 'stopped')).some((l) => l.id === 'stopped'))
})

test('a row says its lane in the lane\'s own word', () => {
  const { items } = load('factory')
  const by = Object.fromEntries(items.map((f) => [f.id, f]))
  assert.equal(laneWord(by.reminders), 'Building')
  assert.equal(laneWord(by.photo), 'Building, second try')
  assert.equal(laneWord(by.search), 'Checking')
  assert.equal(laneWord(by.export), 'Your check')
  assert.equal(laneWord(by.tags), 'Reviewing')
  assert.equal(laneWord(by.notif), 'Stopped')
  assert.match(laneWord(by.widget), /^Ready to send$/)
})

test('running count: building, checking and reviews nobody has to act on', () => {
  const { items } = load('factory')
  const lanes = byLane(items)
  const mineReviews = lanes.reviewing.filter((f) => f.needsYou).length
  assert.equal(runningCount(items), lanes.building.length + lanes.checking.length + lanes.reviewing.length - mineReviews)
  assert.ok(runningCount(items) > 0)
})

test('each live card says who has it', () => {
  const { items } = load('factory')
  const by = Object.fromEntries(items.map((f) => [f.id, f]))
  assert.match(by.reminders.who!, /^builder · worker-small$/)       // a worker with a model
  assert.equal(by.search.who, 'its tests run, no AI')                // checking
  assert.equal(by.export.who, 'waiting for you')                     // a review the owner has to do
  assert.equal(by.notif.who, 'waiting for you')                      // stopped
  assert.equal(by.tags.who, 'a reviewer is reading it')              // T0 review: the reviewer has it
  assert.equal(by.widget.who, null)                                  // planned: nobody yet
})

test('time in lane, in words', () => {
  assert.equal(sinceWord(5), 'under a minute')
  assert.equal(sinceWord(180), '3 min')
  assert.equal(sinceWord(4320), '1 h 12 min')
  assert.equal(sinceWord(7200), '2 h')
  assert.equal(sinceWord(86400), '1 day')
  assert.equal(sinceWord(86400 * 3 + 5), '3 days')
  const { items } = load('factory')
  const by = Object.fromEntries(items.map((f) => [f.id, f]))
  assert.equal(Math.round(ageSecs(by.reminders, NOW)!), 150)  // building: since its worker started
  assert.equal(Math.round(ageSecs(by.export, NOW)!), 500)
  assert.equal(ageSecs(by.widget, NOW), null)
})

test('stage words', () => {
  const { items } = load('factory')
  const by = Object.fromEntries(items.map((f) => [f.id, f]))
  assert.equal(stageWords(by.reminders), 'Building')
  assert.equal(stageWords(by.photo), 'Building, second try')
  assert.equal(stageWords(by.search), 'Being checked')
  assert.equal(stageWords(by.export), 'Your turn to look')
  assert.equal(stageWords(by.tags), 'Being reviewed')
  assert.equal(stageWords(by.notif), 'Stopped, needs you')
  assert.equal(stageWords(by.sync), 'Queued for a builder')
  assert.equal(stageWords(by.widget), 'Ready to send')
  assert.equal(stageWords(by.share), 'Waiting')
})

test('workers line says why nothing is working', () => {
  const { ix, items } = load('factory')
  const auto = (mode: 'off' | 'shadow' | 'auto', paused = false) => ({ mode, paused })
  // working: counts, mode word
  assert.equal(workersLine(ix, items, auto('shadow'), 2)!.head, '2 builders working')
  assert.equal(workersLine(ix, items, auto('shadow'), 1)!.head, '1 builder working')
  // paused: says so and counts what is waiting
  const p = workersLine(ix, items, auto('auto', true), 0)!
  assert.equal(p.head, 'Workers paused'); assert.match(p.why, /until you resume/)
  // queued cards: waiting for a free worker
  const q = workersLine(ix, items, auto('shadow'), 0)!
  assert.match(q.why, /queued, waiting for a free builder/)
  // nothing queued, ready work, not auto: nothing has been sent
  const noQueue = items.filter((f) => f.ready !== 'queued')
  const s = workersLine(ix, noQueue, auto('shadow'), 0)!
  assert.match(s.why, /ready, but nothing has been sent/)
  // auto: the factory sends them itself
  assert.match(workersLine(ix, noQueue, auto('auto'), 0)!.why, /sends them to builders itself/)
  assert.equal(workersLine(ix, items, null, 0), null)
})

test('workers line: nothing ready explains itself too', () => {
  const { ix } = load('factory')
  const none = [] as ReturnType<typeof factoryItems>
  // no items and the fixture plan still has ready leaves, so make a plan with none ready
  const idle = { ...ix, plan: { ...ix.plan, nodes: ix.plan.nodes.map((n) => ({ ...n, ready: false, held: null })) } }
  const w = workersLine(idle, none, { mode: 'shadow', paused: false }, 0)!
  assert.match(w.why, /Nothing ready to send/)
})

test('pause level: running, Stop sending (also the old plain true), Stop now; Stop now only for lane plans', () => {
  assert.equal(pauseLevel(null), null)
  assert.equal(pauseLevel({ mode: 'auto', paused: false }), null)
  assert.equal(pauseLevel({ mode: 'auto', paused: true }), 'sending')
  assert.equal(pauseLevel({ mode: 'auto', paused: true, flow: 'lane' }), 'sending')
  assert.equal(pauseLevel({ mode: 'auto', paused: true, flow: 'lane', pause: 'now' }), 'now')
  assert.equal(canStopNow({ mode: 'auto', paused: false, flow: 'lane' }), true)
  assert.equal(canStopNow({ mode: 'auto', paused: false }), false)
  assert.equal(canStopNow(null), false)
  assert.equal(PAUSE_WORDS.sending.button, 'Stop sending new work')
  assert.equal(PAUSE_WORDS.now.button, 'Stop now')
  assert.equal(STOP_NOW_CONFIRM, 'Parks running tasks and stops their builders')
})

test('workers line tells Stop now from Stop sending', () => {
  const { ix, items } = load('factory')
  const now = workersLine(ix, items, { mode: 'auto', paused: true, flow: 'lane', pause: 'now' }, 0)!
  assert.equal(now.head, 'Workers stopped'); assert.match(now.why, /parked/)
  assert.equal(workersLine(ix, items, { mode: 'auto', paused: true, flow: 'lane' }, 0)!.head, 'Workers paused')
})

test('api.setPaused sends the level as is and returns the server sentence on a 400', async () => {
  const sent: unknown[] = []
  const orig = globalThis.fetch
  const reply = (status: number, body: unknown) => (async (_u: unknown, init?: RequestInit) => { sent.push(JSON.parse(String(init?.body))); return { ok: status < 400, status, headers: { get: () => 'application/json' }, json: async () => body } }) as unknown as typeof fetch
  try {
    globalThis.fetch = reply(200, { mode: 'auto', paused: true, pause: 'now' })
    assert.deepEqual(await api.setPaused('P/x.md', 'now'), { mode: 'auto', paused: true, pause: 'now' })
    assert.deepEqual(sent.pop(), { path: 'P/x.md', paused: 'now' })
    await api.setPaused('P/x.md', false); assert.deepEqual(sent.pop(), { path: 'P/x.md', paused: false })
    globalThis.fetch = reply(400, { detail: 'Stop now needs a lane-flow plan (flow: lane)' })
    assert.deepEqual(await api.setPaused('P/x.md', 'now'), { error: 'Stop now needs a lane-flow plan (flow: lane)' })
    globalThis.fetch = (async () => { throw new Error('down') }) as unknown as typeof fetch
    assert.deepEqual(await api.setPaused('P/x.md', 'sending'), { error: 'Cannot reach the plangraph server. Nothing changed.' })
  } finally { globalThis.fetch = orig }
})
