import { test } from 'node:test'
import assert from 'node:assert/strict'
import { buildIndex } from '../src/graph'
import { clipWords, nextStep, stopWhy } from '../src/plan-text'
import scenarios from '../e2e/fixtures/factory.json'
import type { Pipeline, PlanView } from '../src/types'

// ---- clipWords
test('clipWords: a reason shorter than the cap is never given an ellipsis', () => {
  assert.equal(clipWords('the build timed out', 140), 'the build timed out')
  // exactly at the cap counts as short: no ellipsis
  const edge = 'the build timed out '.padEnd(140, 'x')
  assert.equal(clipWords(edge, 140), edge)
})

test('clipWords: a long reason is cut on a word boundary with an ellipsis', () => {
  const s = Array.from({ length: 30 }, (_, i) => `word${i}`).join(' ')
  assert.ok(s.length > 140)
  const c = clipWords(s, 140)
  assert.ok(c.endsWith('…'))
  assert.ok(c.length <= 141)
  assert.ok(s.startsWith(c.slice(0, -1)), 'the cut must leave whole words behind')
})

test('clipWords: a single 200-char word is cut at the cap, not returned whole', () => {
  const w = 'a'.repeat(200)
  const c = clipWords(w, 140)
  assert.equal(c, 'a'.repeat(140) + '…')
  assert.notEqual(c, w)
})

// ---- stopWhy: the "was stopped" echo is not said twice
test('stopWhy: the worker\'s own "stopped:" echo is stripped', () => {
  assert.equal(stopWhy(['stopped: the build timed out']), 'the build timed out')
  // the double echo from the brief: "stopped: the worker stopped (exit 1) because …"
  assert.equal(stopWhy(['stopped: the worker stopped (exit 1) because the output was empty']), '(exit 1) because the output was empty')
})

test('stopWhy: the engine\'s "the worker stopped:" prefix (factory.py) is stripped too', () => {
  assert.equal(stopWhy(['the worker stopped: waiting on the owner']), 'waiting on the owner')
  assert.equal(stopWhy(['the worker stopped: the test suite failed at the network step']), 'the test suite failed at the network step')
})

test('stopWhy: an echo-only reason comes back empty, so the line just says "was stopped"', () => {
  assert.equal(stopWhy(['the worker stopped']), '')
  assert.equal(stopWhy(['stopped:']), '')
})

test('stopWhy: reasons without the echo pass through untouched', () => {
  assert.equal(stopWhy(['the network dropped mid-build']), 'the network dropped mid-build')
  // the existing named branches still win
  assert.equal(stopWhy(['verification is red: run: pytest -q tests/x']), 'a check failed: run: pytest -q tests/x')
  assert.equal(stopWhy(['verification is red', 'tamper: a.py']), 'it changed an existing test file')
})

test('stopWhy: a long reason is capped at 140 chars on a word boundary', () => {
  const s = Array.from({ length: 30 }, (_, i) => `word${i}`).join(' ')
  assert.ok(s.length > 140)
  const c = stopWhy([s])
  assert.ok(c.endsWith('…'))
  assert.ok(c.length <= 141)
  assert.ok(s.startsWith(c.slice(0, -1)), 'the cut must leave whole words behind')
  // a short reason through the same path keeps no ellipsis
  assert.equal(stopWhy(['the build timed out']), 'the build timed out')
})

test('stopWhy: the echo is stripped before the cap, so "the worker stopped: " never eats words', () => {
  const s = Array.from({ length: 30 }, (_, i) => `word${i}`).join(' ')
  const c = stopWhy([`the worker stopped: ${s}`])
  assert.ok(c.length <= 141)
  assert.ok(c.endsWith('…'))
  assert.ok(s.startsWith(c.slice(0, -1)))
  assert.ok(!/^the worker stopped/i.test(c))
})

// ---- the your-turn line end to end
const pipe = (o: Partial<Pipeline>): Pipeline => ({ stage: 'stopped', tier: 'T3', reasons: [], summary: null, verify: null, review: { verdict: 'approve' }, commit: null, landed_at: null, since: null, ...o })
function with1(p: Pipeline) {
  const plan = structuredClone((scenarios as unknown as Record<string, { plan: PlanView }>).empty.plan) as PlanView
  const n = plan.nodes.find((x) => x.id === 'settings')!
  n.pipeline = p; n.card = n.card || 't_x'; n.eff = 'review'; n.status = 'review'; n.accept = ['run: pytest']
  return { ix: buildIndex(plan) }
}
const text = (r: ReturnType<typeof nextStep>) => r.parts.map((x) => x.t).join('')

test('the your-turn line does not repeat "stopped"', () => {
  const { ix } = with1(pipe({ reasons: ['stopped: the worker stopped (exit 1) because the output was empty'] }))
  const r = text(nextStep(ix, 0, 0))
  assert.match(r, /was stopped: \(exit 1\) because the output was empty/)
  assert.ok(!/stopped: stopped|was stopped: the worker stopped/i.test(r), r)
})

test('the your-turn line with an echo-only reason says "was stopped" once, with no colon tail', () => {
  const { ix } = with1(pipe({ reasons: ['the worker stopped'] }))
  const r = text(nextStep(ix, 0, 0))
  assert.match(r, /was stopped\. Open it to see what was found\./)
  assert.ok(!/: stopped|stopped: /i.test(r), r)
})
