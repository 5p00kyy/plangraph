import { test } from 'node:test'
import assert from 'node:assert/strict'
import { buildIndex } from '../src/graph'
import { api } from '../src/api'
import { factoryItems, QUEUED_WORDS } from '../src/pipeline'
import { autosendOff, builderNote, factorySends, offersKeepGoing, startNowDefault } from '../src/send'
import { heldCardOf, setAutosend } from '../src/hold'
import { needsAll } from '../src/plan-text'
import scenarios from '../e2e/fixtures/factory.json'
import type { PlanView, PNode } from '../src/types'

const base = () => JSON.parse(JSON.stringify((scenarios as unknown as Record<string, { plan: PlanView }>).factory.plan)) as PlanView

test('Start right away starts ticked, and then follows the last choice', () => {
  assert.equal(startNowDefault(null), true)
  assert.equal(startNowDefault('true'), true)
  assert.equal(startNowDefault('false'), false)
})

test('autosend: absent is on; false, no and 0 are off', () => {
  assert.equal(autosendOff({}), false)
  assert.equal(autosendOff({ autosend: 'true' }), false)
  for (const v of ['false', 'No', ' 0 ']) assert.equal(autosendOff({ autosend: v }), true, v)
})

test('the Keep going tick shows only for an auto plan whose autosend is off', () => {
  assert.equal(offersKeepGoing({ autonomy: 'auto', autosend: 'false' }), true)
  assert.equal(offersKeepGoing({ autonomy: 'auto' }), false)
  assert.equal(offersKeepGoing({ autonomy: 'shadow', autosend: 'false' }), false)
  assert.equal(factorySends({ autonomy: 'auto' }), true)
  assert.equal(factorySends({ autonomy: 'auto', autosend: 'false' }), false)
  assert.equal(factorySends({ autosend: 'true' }), false)
})

test('the Ready for builders note only says the factory sends when it will', () => {
  assert.match(builderNote({ paused: false, meta: { autonomy: 'auto' } }), /factory sends these itself/)
  const off = builderNote({ paused: false, meta: { autonomy: 'auto', autosend: 'false' } })
  assert.doesNotMatch(off, /sends these itself/)
  assert.match(off, /Nothing is sent until you send it/)
  assert.match(off, /Keep going/)
  assert.doesNotMatch(builderNote({ paused: false, meta: { autonomy: 'off' } }), /itself/)
  assert.match(builderNote({ paused: true, meta: { autonomy: 'auto' } }), /paused/)
})

function held(over: Partial<PNode['live']> = {}, pipeline?: Partial<NonNullable<PNode['pipeline']>> | null): { n: PNode; ix: ReturnType<typeof buildIndex> } {
  const plan = base()
  const n = plan.nodes.find((x) => !x.children.length && x.id !== plan.root && x.status !== 'done')!
  n.card = 't_held'; n.status = 'next'; n.eff = 'ready'
  n.live = { kanban: { board: 'b', status: 'blocked', assignee: 'builder', last_run: null }, ...over } as PNode['live']
  if (pipeline === null) delete n.pipeline
  else n.pipeline = { stage: 'queued', tier: null, reasons: [QUEUED_WORDS], lane_stage: 'building', ...pipeline } as NonNullable<PNode['pipeline']>
  return { n, ix: buildIndex(plan) }
}

test('a card sent held and never run offers Start', () => {
  const { n, ix } = held()
  assert.equal(heldCardOf(n), 't_held')
  const f = factoryItems(ix, {}).find((x) => x.id === n.id)!
  assert.equal(f.lane, 'planned'); assert.equal(f.ready, 'queued'); assert.equal(f.hold, 't_held'); assert.equal(f.needsYou, false)
  assert.equal(f.reason, QUEUED_WORDS)
})

test('a stopped card (or one that ran) gets no Start here: the sheet has Retry', () => {
  const stopped = held({}, { stage: 'stopped', tier: 'T3', reasons: ['the worker stopped: x'] })
  assert.equal(heldCardOf(stopped.n), null)
  const ran = held({ kanban: { board: 'b', status: 'blocked', assignee: 'builder', last_run: { status: 'crashed', outcome: 'crashed' } } } as never, null)
  assert.equal(heldCardOf(ran.n), null)
  const running = held({ kanban: { board: 'b', status: 'running', assignee: 'builder' } } as never)
  assert.equal(heldCardOf(running.n), null)
})

test('without a server pipeline a held card still says to press Start, in the same words', () => {
  const { n, ix } = held({}, null)
  const f = factoryItems(ix, {}).find((x) => x.id === n.id)!
  assert.equal(f.reason, QUEUED_WORDS); assert.equal(f.hold, 't_held')
})

test('setAutosend writes a meta op on a fresh base and accepts the proposal the server holds', async () => {
  const calls: { url: string; body: Record<string, unknown> | null }[] = []
  const orig = globalThis.fetch
  const json = (status: number, body: unknown) => ({ ok: status < 400, status, headers: { get: () => 'application/json' }, json: async () => body, text: async () => JSON.stringify(body) })
  globalThis.fetch = (async (u: unknown, init?: RequestInit) => {
    const url = String(u); calls.push({ url, body: init?.body ? JSON.parse(String(init.body)) : null })
    if (url.startsWith('/api/plan')) return json(200, { path: 'P/x.md', base: { 'P/x.md': 'h2' } })
    if (url === '/api/apply') return json(202, { applied: false, proposal_id: 'p7', message: 'held', gates: ['g'] })
    return json(200, { proposal: { id: 'p7' }, result: {} })
  }) as unknown as typeof fetch
  try {
    await setAutosend('P/x.md', true)
    const apply = calls.find((c) => c.url === '/api/apply')!
    assert.deepEqual(apply.body, { path: 'P/x.md', ops: [{ op: 'meta', field: 'autosend', value: 'true' }], base: { 'P/x.md': 'h2' }, dry_run: false })
    assert.deepEqual(calls[calls.length - 1], { url: '/api/proposal/accept', body: { path: 'P/x.md', id: 'p7', override: false, note: '' } })
    await setAutosend('P/x.md', false)
    assert.deepEqual((calls.filter((c) => c.url === '/api/apply').pop()!.body as { ops: unknown[] }).ops, [{ op: 'meta', field: 'autosend', value: 'false' }])
  } finally { globalThis.fetch = orig }
  void api
})

test('a card sent held is queued: it is never listed under Needs you as Blocked', () => {
  for (const pipeline of [undefined, null] as const) {
    const { n, ix } = held({}, pipeline as never)
    n.eff = 'blocked'
    assert.equal(needsAll(ix).some((x) => x.id === n.id), false, `pipeline ${String(pipeline)}`)
  }
})

test('a card that really stopped is still a problem under Needs you', () => {
  const stopped = held({}, { stage: 'stopped', tier: 'T3', reasons: ['the worker stopped: x'] })
  stopped.n.eff = 'blocked'
  const need = needsAll(stopped.ix).find((x) => x.id === stopped.n.id)!
  assert.equal(need.cls, 'problem')
  const ran = held({ kanban: { board: 'b', status: 'blocked', assignee: 'builder', last_run: { status: 'crashed', outcome: 'crashed' } } } as never, null)
  ran.n.eff = 'blocked'
  assert.equal(needsAll(ran.ix).find((x) => x.id === ran.n.id)?.cls, 'problem')
})
