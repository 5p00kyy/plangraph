import { test } from 'node:test'
import assert from 'node:assert/strict'
import { steps, outcomeWord, restarted, type LaneRound } from '../src/rounds'

const run = (role: 'build' | 'review', outcome: string, summary = '') => ({ role, profile: 'p', outcome, summary, started: 0, ended: 60 })
const round = (runs: ReturnType<typeof run>[], outcome: LaneRound['outcome'] = 'in progress'): LaneRound => ({
  card: 't_1', started: 1, ended: null, by: 'first', note: '', outcome,
  built: { summary: '', minutes: 1, rate_limited_minutes: 0 }, looked: { line: '', shots: [] }, checked: null, lead: null, you: null, comments: [], attachments: [], runs,
})
const CRASH = '[managed worker lost: EOFError]'

test('a crash followed by another attempt in the same round is one muted line, not red', () => {
  const s = steps(round([run('build', 'crashed', CRASH), run('build', 'running')]))
  assert.deepEqual([s[0].label, s[0].tone, s[0].text], ['Worker restarted after a dropped connection', 'muted', ''])
  assert.equal(s[1].label, 'Building now')
})

test('a crash that is the last run of a round followed by a later round is muted too', () => {
  const r = round([run('build', 'crashed', CRASH)], 'stopped')
  assert.equal(steps(r, true)[0].tone, 'muted')
  assert.equal(restarted(r, true), true)
  assert.equal(outcomeWord(r, true), 'restarted')
})

test('a crash with no later attempt stays red', () => {
  const r = round([run('build', 'crashed', CRASH)], 'stopped')
  const s = steps(r)
  assert.deepEqual([s[0].label, s[0].tone], ['The worker stopped', 'bad'])
  assert.equal(restarted(r, false), false)
  assert.equal(outcomeWord(r, false), 'stopped')
})

test('a round that really stopped (reviewer blocked) is not softened just because a later round exists', () => {
  const r = round([run('build', 'review_requested'), run('review', 'blocked')], 'stopped')
  assert.equal(restarted(r, true), false)
  assert.equal(outcomeWord(r, true), 'stopped')
  assert.equal(steps(r, true)[1].tone, 'bad')
})

test('timeouts that were retried are muted; reviewer runs are never muted', () => {
  assert.equal(steps(round([run('build', 'timed_out'), run('build', 'running')]))[0].tone, 'muted')
  assert.equal(steps(round([run('review', 'blocked'), run('build', 'running')]))[0].tone, 'bad')
})
