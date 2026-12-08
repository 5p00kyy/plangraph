import { test } from 'node:test'
import assert from 'node:assert/strict'
import { acceptResults, buildOver, keepsBright, reviewerReading, roundWord, searchKeys, ticketWord } from '../src/task-state'
import { steps, outcomeWord, type LaneRound } from '../src/rounds'
import type { PNode } from '../src/types'

const crit = (source_line: string, ok: boolean | null, kind = 'run') => ({ kind, source_line, ok })
const node = (stage: string, kanban?: string, extra: Record<string, unknown> = {}) => ({ eff: 'review', card: 't_1', children: [], pipeline: { stage, tier: 'T2', reasons: [], review: null }, live: kanban ? { kanban: { status: kanban } } : undefined, ...extra }) as unknown as PNode

test('a done-when line is ticked when its latest check run passed', () => {
  const r = acceptResults(['run: node --test a.js', 'screen: no-page-errors', 'you: it reads well', 'run: other'], [crit('run: node --test a.js', true), crit('screen: no-page-errors', false, 'screen'), crit('you: it reads well', null, 'you')])
  assert.deepEqual(r, [true, false, null, null])
  assert.deepEqual(acceptResults(['x'], null), [null])
  assert.deepEqual(acceptResults(['Run:  node  --test a.js'], [crit('run: node --test a.js', true)]), [true], 'spacing and case do not matter')
})

test('the card chip follows the stage: a stopped task is never queued, a task in review is not just finished', () => {
  assert.equal(ticketWord(node('stopped', 'blocked')), 'stopped')
  assert.equal(ticketWord(node('reviewing', 'review')), 'in review')
  assert.equal(ticketWord(node('verifying', 'review')), 'checking')
  assert.equal(ticketWord(node('reviewing', 'review', { pipeline: { stage: 'reviewing', tier: 'T2', reasons: [], review: { verdict: 'approve' } } })), 'ready', 'a review waiting on you: short, so it never clips beside the status word')
  assert.equal(ticketWord(node('building', 'running')), 'working')
  assert.equal(ticketWord(node('queued', 'blocked')), 'queued')
  assert.equal(ticketWord({ eff: 'active', card: 't_2', children: [], live: { kanban: { status: 'running' } } } as unknown as PNode), 'working', 'no pipeline: the board ticket')
})

test('rounds say what the stage says', () => {
  assert.equal(roundWord('in progress', 'reviewing'), 'in review')
  assert.equal(roundWord('in progress', 'reviewing', true), 'your turn')
  assert.equal(roundWord('in progress', 'verifying'), 'checking')
  assert.equal(roundWord('in progress', 'stopped'), 'stopped')
  assert.equal(roundWord('in progress', 'building'), null)
  assert.equal(roundWord('landed', 'reviewing'), null)
  const r: LaneRound = { card: 't', started: 1, ended: null, by: 'first', note: '', outcome: 'in progress', built: { summary: '', minutes: null, rate_limited_minutes: 0 }, looked: { line: '', shots: [] }, checked: null, lead: null, you: null, comments: [], attachments: [] }
  assert.equal(steps(r, false)[0].label, 'Building now')
  assert.equal(steps(r, false, 'reviewing')[0].label, 'Built it', 'a task in review is not still being built')
  assert.equal(steps(r, false, 'reviewing').at(-1)!.label, 'Reviewer is reading it')
  assert.equal(steps(r, false, 'reviewing', true).at(-1)!.label, 'Waiting for a reviewer')
  assert.equal(outcomeWord(r, false, 'reviewing'), 'in review')
  assert.equal(outcomeWord(r, false), 'in progress')
  const running = { ...r, runs: [{ role: 'build' as const, profile: 'b', outcome: 'running', started: 0, ended: null, summary: '' }] }
  assert.equal(steps(running, false, 'verifying')[0].label, 'Built it, sent to review')
  assert.equal(steps(running, false, 'building')[0].label, 'Building now')
  assert.ok(buildOver('reviewing') && !buildOver('building'))
})

test('the findings text follows the real state of the review', () => {
  assert.equal(reviewerReading({ reasons: ['a reviewer is reading it'] }), true)
  assert.equal(reviewerReading({ reasons: ['waiting for a reviewer'] }), false)
  assert.equal(reviewerReading({ reasons: ['checks passed; waiting for a reviewer'] }), false)
  assert.equal(reviewerReading({ reasons: [] }), true)
})

test('only quiet work is dimmed: never a task that is building, in review or stopped', () => {
  assert.equal(keepsBright({ eff: 'done', pipeline: null }), false)
  assert.equal(keepsBright({ eff: 'active', pipeline: null }), true)
  assert.equal(keepsBright({ eff: 'ready', pipeline: null }, true), true)
  assert.equal(keepsBright(node('building')), true)
  assert.equal(keepsBright(node('stopped')), true)
})

test('the search shortcut is shown for the platform', () => {
  assert.equal(searchKeys('MacIntel'), '⌘K')
  assert.equal(searchKeys('iPhone'), '⌘K')
  assert.equal(searchKeys('Linux x86_64'), 'Ctrl K')
  assert.equal(searchKeys('Win32'), 'Ctrl K')
})
