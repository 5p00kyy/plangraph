import { test } from 'node:test'
import assert from 'node:assert/strict'
import { buildIndex } from '../src/graph'
import { leadShort, nextStep, shortSecs } from '../src/plan-text'
import scenarios from '../e2e/fixtures/factory.json'
import type { PlanView } from '../src/types'

const ix = () => buildIndex((scenarios as unknown as Record<string, { plan: PlanView }>).empty.plan)
const text = (n: ReturnType<typeof nextStep>) => n.parts.map((p) => p.t).join('')

test('short ages read 2d, 21h, 5m, now', () => {
  assert.equal(shortSecs(20), 'now')
  assert.equal(shortSecs(5 * 60), '5m')
  assert.equal(shortSecs(21 * 3600 + 120), '21h')
  assert.equal(shortSecs(2 * 86400 + 5000), '2d')
})

test('the lead line is a status sentence when the Needs list already shows the item', () => {
  const base = nextStep(ix(), 0, 2)
  const one = leadShort(base, [], 2)
  assert.match(text(one), /^2 things need you/)
  assert.ok(!/“/.test(text(one)), 'no quoted task name repeated')
  const calm = nextStep(ix(), 0, 0)
  assert.deepEqual(leadShort(calm, [], 0), calm, 'nothing needing you: the line is untouched')
})

import { palFilter } from '../src/components/Palette'
test('search matches the words as typed, not letters scattered across a title', () => {
  assert.equal(palFilter('Daily focus feed for the morning brief x', 'door'), 0)
  assert.ok(palFilter('The door exposes nothing before sign-in', 'door') > 0)
  assert.ok(palFilter('Sign-in screens door-screens', 'sign screens') > 0)
  assert.equal(palFilter('Sign-in screens', 'sign door'), 0)
  assert.equal(palFilter('anything', ''), 1)
})
