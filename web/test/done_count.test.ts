import { test } from 'node:test'
import assert from 'node:assert/strict'
import { buildIndex } from '../src/graph'
import { doneCount, doneLabel } from '../src/done-count'
import { progress } from '../src/plan-text'
import { switchRows } from '../src/components/Palette'
import scenarios from '../e2e/fixtures/factory.json'
import type { PlanListItem, PlanView } from '../src/types'

const plan = () => structuredClone((scenarios as unknown as Record<string, { plan: PlanView }>).factory.plan)

// the server's definition (plangraph/service.py view()): leaves = nodes without children, not the root; done = eff in (done, dropped)
const serverCount = (p: PlanView) => { const l = p.nodes.filter((n) => !n.children.length && n.id !== p.root); return { done: l.filter((n) => n.eff === 'done' || n.eff === 'dropped').length, leaves: l.length } }

test('header, status line and switcher read the same count as the server', () => {
  const p = plan()
  p.nodes.filter((n) => !n.children.length && n.id !== p.root).slice(0, 2).forEach((n, i) => { n.eff = i ? 'dropped' : 'done' })
  const s = serverCount(p)
  const ix = buildIndex(p)
  assert.deepEqual(doneCount(p), { done: s.done, total: s.leaves })
  assert.equal(progress(ix).done, s.done)   // the header
  assert.equal(progress(ix).total, s.leaves)
  const row: PlanListItem = { path: p.path, title: p.title, mtime: 0, leaves: s.leaves, done: s.done }
  assert.equal(switchRows([row], 'other', false)[0].sub, `${s.done}/${s.leaves} done`)
  assert.equal(switchRows([row], p.path, false, doneCount(p))[0].sub, `current · ${s.done}/${s.leaves} done`)
})

test('dropped tasks count as finished in the header (the 122/201 vs 124/203 fault)', () => {
  const p = plan()
  const leaves = p.nodes.filter((n) => !n.children.length && n.id !== p.root)
  const before = progress(buildIndex(p))
  leaves.find((n) => n.eff === 'waiting')!.eff = 'dropped'
  const after = progress(buildIndex(p))
  assert.equal(after.total, before.total)        // a dropped task stays in the total (it used to leave it)
  assert.equal(after.done, before.done + 1)      // and counts as done, like the switcher's row
})

test('the open plan\'s switcher row is counted live, not from a stale list row', () => {
  const p = plan()
  const stale: PlanListItem = { path: p.path, title: p.title, mtime: 0, leaves: 99, done: 50 }
  assert.match(switchRows([stale], p.path, false, doneCount(p))[0].sub, new RegExp(`^current · ${doneCount(p).done}/${doneCount(p).total} done$`))
  assert.equal(switchRows([stale], p.path, false)[0].sub, 'current · 50/99 done')
})

test('doneLabel is empty when a row has no count', () => { assert.equal(doneLabel({}), ''); assert.equal(doneLabel(null), '') })
