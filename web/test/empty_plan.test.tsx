import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { buildIndex } from '../src/graph'
import { isEmptyPlan, nextStep } from '../src/plan-text'
import { showNewPlanFab } from '../src/phone'
import { renderToStaticMarkup } from 'react-dom/server'
import { createElement } from 'react'
import Outline from '../src/components/Outline'
import scenarios from '../e2e/fixtures/factory.json'
import type { PlanView } from '../src/types'

const base = () => structuredClone((scenarios as unknown as Record<string, { plan: PlanView }>).factory.plan)
const text = (n: ReturnType<typeof nextStep>) => n.parts.map((p) => p.t).join('')
const src = (f: string) => readFileSync(resolve(process.cwd(), 'src', f), 'utf8')

function emptyPlan(): PlanView {
  const p = base()
  p.nodes = [p.nodes.find((n) => n.id === p.root)!]
  p.nodes[0].children = []
  p.summary = { ...p.summary, leaves: 0, done: 0, active: 0, ready: 0, waves: 0 }
  p.waves = []
  p.edges = []
  return p
}

function oneTaskPlan(): PlanView {
  const p = emptyPlan()
  const leaf = base().nodes.find((n) => !n.children.length && n.id !== p.root)!
  leaf.parent = p.root
  leaf.ready = true
  leaf.accept = ['test: tests/test_one.py']
  p.nodes.push(leaf)
  p.nodes[0].children = [leaf.id]
  p.summary = { ...p.summary, leaves: 1, ready: 1 }
  return p
}

test('an empty plan says No tasks yet. Add the first one.', () => {
  const ix = buildIndex(emptyPlan())
  assert.equal(text(nextStep(ix, 0, 0)), 'No tasks yet. Add the first one.')
})

test('a plan with one task is not empty and does not show the empty line', () => {
  const ix = buildIndex(oneTaskPlan())
  assert.doesNotMatch(text(nextStep(ix, 0, 0)), /No tasks yet/)
})

test('a plan with one branch, and tasks under it, is not empty', () => {
  const p = emptyPlan()
  const branch = base().nodes.find((n) => n.children.length && n.id !== p.root)!
  const leaf = base().nodes.find((n) => !n.children.length && n.id !== p.root)!
  leaf.parent = branch.id
  leaf.eff = 'done'
  branch.parent = p.root
  p.nodes.push(branch, leaf)
  p.nodes[0].children = [branch.id]
  p.summary = { ...p.summary, leaves: 1, done: 1 }
  assert.equal(text(nextStep(buildIndex(p), 0, 0)), 'Everything is done.')
})

test('a plan whose only task is done still says Everything is done, not No tasks yet', () => {
  const p = oneTaskPlan()
  const leaf = p.nodes.find((n) => n.id !== p.root)!
  leaf.eff = 'done'
  leaf.ready = false
  p.summary = { ...p.summary, leaves: 1, done: 1, ready: 0 }
  const ix = buildIndex(p)
  assert.equal(text(nextStep(ix, 0, 0)), 'Everything is done.')
})

const renderOutline = (plan: PlanView) => renderToStaticMarkup(createElement(Outline, {
  ix: buildIndex(plan), selected: null, onSelect: () => {}, folded: new Set<string>(), onFold: () => {}, edit: () => {},
}))

test('the outline on an empty plan draws one labelled Add a task control', () => {
  const h = renderOutline(emptyPlan())
  assert.equal((h.match(/data-testid="outline-add-task"/g) ?? []).length, 1)
  assert.match(h, /data-testid="outline-add-task" aria-label="Add a task"[^>]*>.*Add a task/)
  assert.doesNotMatch(h, /Add a top-level item/)
})

test('the outline on a one-task plan draws no labelled Add a task control', () => {
  const h = renderOutline(oneTaskPlan())
  assert.doesNotMatch(h, /outline-add-task|Add a task/)
  assert.match(h, /title="Add a top-level item"/)
})

test('the round + on an empty plan shows on Home, Factory, Graph and More, not on This plan', () => {
  const empty = isEmptyPlan(buildIndex(emptyPlan()))
  assert.equal(empty, true)
  for (const tab of ['plans', 'factory', 'graph', 'more'] as const) {
    assert.equal(showNewPlanFab({ phone: true, emptyPlan: empty, ptab: tab, sheetOpen: false }), true, tab)
  }
  assert.equal(showNewPlanFab({ phone: true, emptyPlan: empty, ptab: 'plan', sheetOpen: false }), false)
})

test('the round + on a one-task plan shows on This plan and Home alike', () => {
  const one = isEmptyPlan(buildIndex(oneTaskPlan()))
  assert.equal(one, false)
  assert.equal(showNewPlanFab({ phone: true, emptyPlan: one, ptab: 'plan', sheetOpen: false }), true)
  assert.equal(showNewPlanFab({ phone: true, emptyPlan: one, ptab: 'plans', sheetOpen: false }), true)
})

test('the round + stays hidden on desktop and under an open task sheet', () => {
  assert.equal(showNewPlanFab({ phone: false, emptyPlan: false, ptab: 'plan', sheetOpen: false }), false)
  assert.equal(showNewPlanFab({ phone: true, emptyPlan: false, ptab: 'plans', sheetOpen: true }), false)
})

test('the phone keeps its single labelled Add a task control', () => {
  assert.match(src('components/Phone.tsx'), /data-testid="add-task"><Plus size=\{18\} aria-hidden \/> Add a task/)
})
