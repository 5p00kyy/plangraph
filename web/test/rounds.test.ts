import { test } from 'node:test'
import assert from 'node:assert/strict'
import { steps, runWords, roundTitle, outcomeWord, checksWord, clip, type LaneRound } from '../src/rounds'

const base: LaneRound = {
  card: 't_c1', started: 1, ended: null, by: 'first', note: '', outcome: 'in progress',
  built: { summary: 'Built the endpoint.\nLooked: opened it, shots/a.png', minutes: 5, rate_limited_minutes: 0 },
  looked: { line: '', shots: [] }, checked: null, lead: null, you: null, comments: [], attachments: [],
}
const run = (role: 'build' | 'review', outcome: string, summary = '', started: number | null = 0, ended: number | null = 300) => ({ role, profile: 'p', outcome, summary, started, ended })

test('a round shows the runs of the card: built, reviewed, changes asked', () => {
  const r: LaneRound = { ...base, outcome: 'reworked', runs: [run('build', 'review_requested', 'Built the endpoint.\nLooked: opened it'), run('review', 'changes_requested', '1. a\n2. b', 310, 400)],
    lead: { verdict: 'changes', lines: [], fixes: ['1. guard null', '2. rename'], add_checks: [], card: 't_c1' } }
  const s = steps(r)
  assert.deepEqual(s.map((x) => [x.who, x.label, x.tone]), [['build', 'Built it, sent to review', 'plain'], ['review', 'Reviewer asked for changes', 'warn']])
  assert.equal(s[0].text, 'Built the endpoint.')      // the Looked: line is shown elsewhere, not repeated
  assert.equal(s[0].minutes, 5)
  assert.equal(s[1].text, 'guard null · rename')
})

test('approved, still running and rate limited runs read plainly', () => {
  assert.equal(runWords('review', 'completed').label, 'Reviewer approved it')
  assert.equal(runWords('build', 'running').tone, 'live')
  assert.equal(runWords('build', 'rate_limited').tone, 'warn')
  assert.equal(runWords('build', 'crashed').tone, 'bad')
  assert.equal(runWords('review', 'weird_thing').label, 'Reviewer: weird thing')
  const r: LaneRound = { ...base, runs: [run('build', 'rate_limited', 'limit', 0, 60), run('build', 'running', '', 100, null)] }
  const s = steps(r)
  assert.equal(s[0].text, '')            // nothing useful in a rate-limit note
  assert.equal(s[1].minutes, null)       // a run still going has no duration
})

test('old-flow rounds (no runs) are rebuilt from built and lead', () => {
  const r: LaneRound = { ...base, outcome: 'landed', lead: { verdict: 'approve', lines: ['Looks right.'], fixes: [], add_checks: [], card: 't_r' } }
  assert.deepEqual(steps(r).map((x) => x.label), ['Built it', 'Reviewer approved it'])
  assert.equal(steps({ ...base, built: { ...base.built, summary: '' } })[0].label, 'Building now')
})

test('titles, outcome words and the checks phrase', () => {
  assert.equal(roundTitle({ ...base, by: 'owner' }, 3), 'Round 3 · sent back by you')
  assert.equal(outcomeWord({ ...base, outcome: 'reworked' }), 'changes asked')
  assert.equal(checksWord(base), null)
  assert.deepEqual(checksWord({ ...base, checked: { ok: false, passed: 1, failed: 2, lines: [] } }), { ok: false, text: '2 checks failed' })
  assert.deepEqual(checksWord({ ...base, checked: { ok: true, passed: 3, failed: 0, lines: [] } }), { ok: true, text: 'checks passed (3)' })
  assert.equal(clip('a'.repeat(300), 10), 'aaaaaaaaa…')
})
