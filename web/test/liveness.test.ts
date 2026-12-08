import { test } from 'node:test'
import assert from 'node:assert/strict'
import { agoWords, liveLine, type Liveness } from '../src/liveness'

const L = (o: Partial<Liveness>): Liveness => ({ state: 'ok', checked_ts: 1, age_s: 120, error: null, problem: null, ...o })

test('agoWords: just now, minutes, hours, days', () => {
  assert.equal(agoWords(5), 'just now')
  assert.equal(agoWords(120), '2 min ago')
  assert.equal(agoWords(3 * 3600 + 5), '3 h ago')
  assert.equal(agoWords(86400), '1 day ago')
  assert.equal(agoWords(3 * 86400), '3 days ago')
  assert.equal(agoWords(-4), 'just now')
})

test('a recent check reads calm, with Check now', () => {
  const r = liveLine(L({}))!
  assert.deepEqual([r.tone, r.text, r.checkNow], ['calm', 'Factory checked 2 min ago', true])
})

test('stale and erroring read differently from calm, and say what happened', () => {
  const stale = liveLine(L({ state: 'stale', age_s: 7200, problem: { what: 'Nothing has checked this plan for 2 h', waits: 'Nobody is waiting on you.', press: 'Check now' } }))!
  assert.equal(stale.tone, 'warn')
  assert.equal(stale.text, 'Nothing has looked at this plan for 2 h.')
  assert.doesNotMatch(stale.detail, /\. \./)
  const bad = liveLine(L({ state: 'erroring', problem: { what: 'The last check failed 1 min ago: boom', waits: 'It checks again by itself.', press: 'Check now' } }))!
  assert.equal(bad.tone, 'bad')
  assert.match(bad.text, /^The last check failed 2 min ago\./)
  assert.match(bad.detail, /boom/)
  const never = liveLine(L({ state: 'never', age_s: null, checked_ts: null, problem: { what: 'Nothing has checked this plan yet', waits: 'w', press: 'Check now' } }))!
  assert.equal(never.tone, 'warn')
  assert.notEqual(new Set([stale.text, bad.text, never.text, liveLine(L({}))!.text]).size, 1)
})

test('the age keeps counting after the fetch', () => {
  assert.equal(liveLine(L({}), 600)!.text, 'Factory checked 10 min ago')
})

test('plans no tick is expected for, and a missing endpoint, show nothing; paused offers no Check now', () => {
  assert.equal(liveLine(L({ state: 'off' })), null)
  assert.equal(liveLine(null), null)
  const p = liveLine(L({ state: 'paused' }))!
  assert.equal(p.checkNow, false)
  assert.match(p.text, /paused; last checked 2 min ago/)
})
