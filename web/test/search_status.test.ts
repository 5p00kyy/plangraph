import { test } from 'node:test'
import assert from 'node:assert/strict'
import { buildIndex } from '../src/graph'
import { palFilter, parseStatusQuery, searchTasks, statusRows } from '../src/search-status'
import scenarios from '../e2e/fixtures/factory.json'
import type { PlanView, PNode } from '../src/types'

const base = () => structuredClone((scenarios as unknown as Record<string, { plan: PlanView }>).factory.plan)
const ix = () => buildIndex(base())
const ids = (r: { id: string }[]) => r.map((x) => x.id)

test('status questions map to a status', () => {
  for (const q of ['stopped', 'Stopped', 'why did it stop', 'Why did it stop?', 'why has it stopped', 'what stopped', 'failed']) assert.equal(parseStatusQuery(q), 'stopped', q)
  for (const q of ['what needs me', 'What needs you?', 'needs you', 'needs me', 'waiting on me', "what's waiting for you"]) assert.equal(parseStatusQuery(q), 'needs', q)
  for (const q of ['building', 'what is building', 'in progress', 'being built']) assert.equal(parseStatusQuery(q), 'building', q)
  for (const q of ['waiting', 'blocked', 'queued', 'what is waiting']) assert.equal(parseStatusQuery(q), 'waiting', q)
})

test('a name is not a status question', () => {
  for (const q of ['', 'push', 'stopped clock widget', 'offline cache', 'build the door', 'waiting room']) assert.equal(parseStatusQuery(q), null, q)
})

test("'stopped' lists the stopped tasks, each with a one-line reason", () => {
  const r = searchTasks(ix(), 'stopped')
  assert.equal(r.kind, 'stopped')
  const stopped = r.found.filter((f) => f.why !== null)
  assert.deepEqual(new Set(ids(stopped)), new Set(['notif', 'offline']))
  for (const s of stopped) { assert.ok(s.why && s.why.length > 3 && !s.why.includes('\n'), s.why ?? ''); assert.ok(!/^(run|test):/.test(s.why!)) }
  assert.match(stopped.find((s) => s.id === 'offline')!.why!, /protected/)
  assert.match(stopped.find((s) => s.id === 'notif')!.why!, /checks? failed/)
})

test('"why did it stop" gives the same answer as "stopped"', () => {
  assert.deepEqual(searchTasks(ix(), 'why did it stop').found, searchTasks(ix(), 'stopped').found)
})

test('adversarial: a task whose title says "stop" but is not stopped ranks after the real stopped tasks', () => {
  const p = base()
  const decoy = { ...p.nodes.find((n) => n.id === 'schema')!, id: 'decoy', title: 'Stop words list', parent: p.root, children: [], eff: 'ready', status: 'next', pipeline: null } as PNode
  p.nodes.unshift(decoy)  // first in plan order: a plain name match would list it first
  p.nodes.find((n) => n.id === p.root)!.children.push('decoy')
  const r = searchTasks(buildIndex(p), 'stopped')
  const order = ids(r.found)
  assert.deepEqual(new Set(order.slice(0, 2)), new Set(['notif', 'offline']))
  assert.equal(r.found.find((f) => f.id === 'decoy')?.why ?? null, null)
  // 'stop' alone is also a status query; the decoy still never carries a stopped reason
  const r2 = searchTasks(buildIndex(p), 'stop')
  assert.ok(r2.found.find((f) => f.id === 'decoy')!.why === null)
  assert.ok(order.indexOf('decoy') === -1 || order.indexOf('decoy') >= 2)
})

test('status rows score above name matches in the palette filter', () => {
  assert.ok(palFilter('status:stopped stopped notif', 'stopped') > palFilter('Stopped clock stopped-clock', 'stopped'))
  assert.equal(palFilter('Daily focus feed for the morning brief x', 'door'), 0)
})

test('"what needs me" lists the owner\'s tasks with a reason; "building" and "waiting" list theirs', () => {
  const x = ix()
  const needs = statusRows(x, 'needs')
  assert.ok(needs.length >= 2 && needs.every((r) => r.why))
  assert.ok(ids(needs).includes('notif'))
  const building = statusRows(x, 'building')
  assert.ok(building.length > 0 && !ids(building).includes('notif'))
  const waiting = statusRows(x, 'waiting')
  assert.ok(waiting.length > 0 && waiting.every((r) => r.why))
  assert.equal(new Set([...ids(statusRows(x, 'stopped')), ...ids(building)]).size, ids(statusRows(x, 'stopped')).length + ids(building).length)
})

test('nothing stopped: the status is recognised and the rows are empty', () => {
  const p = (scenarios as unknown as Record<string, { plan: PlanView }>).empty.plan
  const r = searchTasks(buildIndex(p), 'stopped')
  assert.equal(r.kind, 'stopped')
  assert.equal(r.found.filter((f) => f.why !== null).length, 0)
})
