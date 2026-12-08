import { test } from 'node:test'
import assert from 'node:assert/strict'
import { buildIndex } from '../src/graph'
import { NOT_PREPARED, checkStatusWord, checkText, fieldLines, isCheckNode, richParts, waitRows } from '../src/plan-text'
import { resolveNeed } from '../src/util'
import type { PlanView, PNode } from '../src/types'

const node = (o: Partial<PNode>): PNode => ({
  id: 'x', title: 'X', parent: 'root', children: [], depth: 1, file: 'P.md', line: 1, status: 'idea', eff: 'ready', kind: 'task', size: '', owner: '',
  needs: [], code: [], accept: [], card: '', branch: '', subplan: '', answer: '', option: [], options: [], fields: {}, desc: '', progress: null,
  ready: true, waiting_on: [], critical: false, slack: null, checks: [], ...o,
} as PNode)

const plan = (nodes: PNode[]): PlanView => ({ path: 'P.md', root: 'root', nodes: [node({ id: 'root', title: 'Root', parent: null, children: nodes.map((n) => n.id), kind: 'task' }), ...nodes], leaf_deps: {}, conflicts: [], waves: [], meta: {} } as unknown as PlanView)

test('fieldLines: lists, strings and line breaks all become clean lines', () => {
  const n = node({ fields: { prepared: ['a', ' b ', ''], you_do: 'one\ntwo' } as never })
  assert.deepEqual(fieldLines(n, 'prepared'), ['a', 'b'])
  assert.deepEqual(fieldLines(n, 'you_do'), ['one', 'two'])
  assert.deepEqual(fieldLines(n, 'why'), [])
})

test('checkText: written fields win', () => {
  const n = node({ kind: 'gate', fields: { why: ['Because.'], prepared: ['Ran 12 tests', 'See [report](https://x.test/r)'], you_do: ['Open it (2 min)'] } as never, accept: ['you: old line'], desc: 'note' })
  const t = checkText(n)
  assert.equal(t.why, 'Because.')
  assert.deepEqual(t.prepared, ['Ran 12 tests', 'See [report](https://x.test/r)'])
  assert.deepEqual(t.youDo, ['Open it (2 min)'])
  assert.equal(t.hasPrep, true)
  assert.equal(t.youDoFromAccept, false)
})

test('checkText: nothing written falls back to the accept line and the note, and says it is not prepared', () => {
  const n = node({ kind: 'gate', accept: ['you: try the thing'], desc: 'First line.\nSecond.' })
  const t = checkText(n)
  assert.equal(t.hasPrep, false)
  assert.deepEqual(t.youDo, ['try the thing'])
  assert.equal(t.youDoFromAccept, true)
  assert.equal(t.why, 'First line.')
  assert.match(NOT_PREPARED, /Your agent hasn.t prepared this check yet/)
})

test('checkText: no accept line either falls back to the note', () => {
  assert.deepEqual(checkText(node({ kind: 'gate', desc: 'Do it.' })).youDo, ['Do it.'])
  assert.deepEqual(checkText(node({ kind: 'gate' })).youDo, [])
})

test('isCheckNode: only a leaf gate', () => {
  assert.equal(isCheckNode(node({ kind: 'gate' })), true)
  assert.equal(isCheckNode(node({ kind: 'gate', children: ['c'] })), false)
  assert.equal(isCheckNode(node({ kind: 'task' })), false)
})

test('waitRows: each need says done or not done; dropped counts as done; unknown stays open', () => {
  const g = node({ id: 'g', kind: 'gate', needs: ['a', 'b', 'c', 'ghost'] })
  const p = plan([node({ id: 'a', title: 'A', status: 'done', eff: 'done' }), node({ id: 'b', title: 'B', status: 'dropped', eff: 'dropped' }), node({ id: 'c', title: 'C', eff: 'active' }), g])
  const rows = waitRows(buildIndex(p), g, resolveNeed)
  assert.deepEqual(rows.map((r) => [r.title, r.done]), [['A', true], ['B', true], ['C', false], ['ghost', false]])
})

test('checkStatusWord: a gate whose needs are done reads Ready for you, never "Idea" or a contradiction', () => {
  const done = [{ token: 'a', id: 'a', title: 'A', done: true }]
  const open = [{ token: 'a', id: 'a', title: 'A', done: false }]
  assert.equal(checkStatusWord(node({ kind: 'gate', status: 'idea', eff: 'ready' }), done), 'Ready for you')
  assert.equal(checkStatusWord(node({ kind: 'gate', eff: 'waiting' }), open), 'Not ready: waiting on earlier work')
  assert.equal(checkStatusWord(node({ kind: 'gate', eff: 'ready' }), open), 'Not ready: waiting on earlier work')
  assert.equal(checkStatusWord(node({ kind: 'gate', eff: 'done', status: 'done' }), done), 'You checked this')
  assert.equal(checkStatusWord(node({ kind: 'gate', eff: 'ready', need: { class: 'parked' } as never }), []), 'Parked')
})

test('richParts: code, labelled links and bare links; trailing punctuation stays out of the link', () => {
  assert.deepEqual(richParts('Run `plangraph survey` then see [report](https://x.test/r), or https://y.test/a.'), [
    { t: 'Run ' }, { t: 'plangraph survey', code: true }, { t: ' then see ' }, { t: 'report', href: 'https://x.test/r' }, { t: ', or ' },
    { t: 'https://y.test/a', href: 'https://y.test/a' }, { t: '.' },
  ])
  assert.deepEqual(richParts('plain'), [{ t: 'plain' }])
  // never a javascript: link
  assert.ok(!richParts('[x](javascript:alert(1))').some((p) => p.href))
})
