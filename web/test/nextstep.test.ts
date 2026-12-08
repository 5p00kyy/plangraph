import { test } from 'node:test'
import assert from 'node:assert/strict'
import { buildIndex } from '../src/graph'
import { nextStep } from '../src/plan-text'
import scenarios from '../e2e/fixtures/factory.json'
import type { PlanView } from '../src/types'

const ix = () => buildIndex((scenarios as unknown as Record<string, { plan: PlanView }>).empty.plan)
const text = (n: ReturnType<typeof nextStep>) => n.parts.map((p) => p.t).join('')

test('no proposals: the line is unchanged', () => {
  assert.equal(nextStep(ix(), 0, 0).action?.kind === 'proposals', false)
})

test('open proposals are never "nothing needs you"', () => {
  const r = nextStep(ix(), 0, 2)
  assert.ok(!/nothing needs you|nothing to do/i.test(text(r)), text(r))
  assert.match(text(r), /2 proposals wait for your say/)
  assert.equal(r.you, true)
  assert.equal(r.action?.kind, 'proposals')
})

test('one proposal reads in the singular', () => {
  assert.match(text(nextStep(ix(), 0, 1)), /1 proposal waits for your say/)
})
