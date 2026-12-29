import { test } from 'node:test'
import assert from 'node:assert/strict'
import { buildIndex } from '../src/graph'
import * as planText from '../src/plan-text'
import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import scenarios from '../e2e/fixtures/factory.json'
import type { PlanView } from '../src/types'

// Namespace on purpose: on the old code the module loads, but `heldBack`
// is undefined, so each test fails with a plain assertion instead of the
// bundle not building.
const heldBack = planText.heldBack as typeof planText.notSendable
const notSendable = planText.notSendable
const whoGroups = planText.whoGroups

const base = () => structuredClone((scenarios as unknown as Record<string, { plan: PlanView }>).empty.plan)
const leaves = (pl: PlanView) => pl.nodes.filter((n) => !n.children.length && n.id !== pl.root)
const readyAll = (pl: PlanView) => pl.nodes.filter((n) => !n.children.length && n.eff === 'ready' && n.id !== pl.root)

function setLeaf(n: (typeof leaves)[ReturnType<typeof leaves>['number']], i: number, who: string, eff: string, state?: 'held' | 'go') {
  n.id = `task-${i}`
  n.title = `Task ${i}`
  n.kind = 'task'
  n.eff = eff
  n.status = eff === 'done' ? 'done' : 'next'
  n.ready = eff === 'ready'
  n.card = ''
  ;(n as typeof n & { who: string }).who = who
  n.send = state ? { state, code: state, why: state === 'held' ? 'held for now' : '' } : undefined
}

test('the phone held-back fold uses the one partition, not its own send scan', () => {
  const phone = readFileSync(resolve(process.cwd(), 'src', 'components', 'Phone.tsx'), 'utf8')
  assert.match(phone, /heldBack\(ix, readyAll\)/, 'held back comes from heldBack')
  assert.doesNotMatch(phone, /readyHeld = readyAll\.filter/, 'no second scan that repeats WhoReady')
})

test('held back does not repeat a task WhoReady already lists by who', () => {
  const pl = base()
  const ls = leaves(pl)
  ls.slice(0, 4).forEach((n, i) => setLeaf(n, i, 'you', 'ready', 'held'))
  ls.slice(4).forEach((n, j) => setLeaf(n, j + 4, 'you', 'done'))
  const ix = buildIndex(pl)
  const held = heldBack(ix, readyAll(pl))
  const g = whoGroups(ix)!
  assert.deepEqual(held.map((h) => h.n.id), [], 'your held tasks are under Yours to do, not again under held back')
  assert.equal(g.you.length, 4)
  assert.equal(g.you.length + g.agent.length + g.researcher.length + g.builder.length + held.length + (ls.length - 4), ls.length, 'heading counts add up to the number of tasks')
})

test('held back keeps a builder task the server would hold, once', () => {
  const pl = base()
  leaves(pl).forEach((n, i) => setLeaf(n, i, 'builder', 'ready', 'held'))
  const ix = buildIndex(pl)
  const held = heldBack(ix, readyAll(pl))
  const g = whoGroups(ix)!
  assert.equal(held.length, leaves(pl).length)
  assert.equal(g.builder.length, 0, 'a held builder task is not sendable, so WhoReady does not list it')
  assert.equal(new Set(held.map((h) => h.n.id)).size, held.length, 'no task twice')
})

test('sixty held tasks of yours count once, not twice', () => {
  const pl = base()
  leaves(pl).forEach((n, i) => setLeaf(n, i, 'you', 'done'))
  const root = pl.nodes.find((n) => n.id === pl.root)!
  for (let i = 0; i < 60; i++) {
    pl.nodes.push({ id: `task-${i}`, title: `Task ${i}`, kind: 'task', parent: pl.root, children: [], status: 'next', eff: 'ready', ready: true, card: '', branch: '', who: 'you', send: { state: 'held', code: 'who_you', why: 'yours to do by hand' }, needs: [], accept: [], code: [], size: '', owner: '', desc: '', fields: {}, waiting_on: [], pipeline: null, live: null, need: null, held: null, critical: false } as never)
  }
  root.children = pl.nodes.filter((n) => n.parent === pl.root && !n.children.length).map((n) => n.id)
  const ix = buildIndex(pl)
  assert.equal(readyAll(pl).length, 60)
  assert.equal(heldBack(ix, readyAll(pl)).length, 0)
  assert.equal(whoGroups(ix)!.you.length, 60)
})

test('held back is the same set the desktop fold lists', () => {
  const pl = base()
  leaves(pl).forEach((n, i) => setLeaf(n, i, i % 2 ? 'builder' : 'agent', 'ready', 'held'))
  const ix = buildIndex(pl)
  assert.deepEqual(heldBack(ix, readyAll(pl)).map((h) => h.n.id), notSendable(ix).map((h) => h.n.id))
})
