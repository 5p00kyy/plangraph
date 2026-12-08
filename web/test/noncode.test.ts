import { test } from 'node:test'
import assert from 'node:assert/strict'
import { renderToStaticMarkup } from 'react-dom/server'
import React, { createElement } from 'react'
import scenarios from '../e2e/fixtures/factory.json'
import { buildIndex } from '../src/graph'
import { factoryItems, byLane } from '../src/pipeline'
import type { PlanView, PNode } from '../src/types'
import {
  EMPTY_LANE, OPEN_TO_REVIEW, doneWhen, doneWhenPlaceholder, isCodePlan, litStatus, markDoneOps, offBoardCount, offBoardText, ownerMismatch,
  plainAccept, plainColumns, plainLaneWord, plainReason, sheetTabs, statusHint, textSaysOwnerDoes, waitsOnThis, whoAsk, whoHint, whosFor, whoWorking,
} from '../src/vocab'
import Factory from '../src/components/Factory'
import WhoPanel from '../src/components/WhoPanel'

const base = () => JSON.parse(JSON.stringify((scenarios as unknown as Record<string, { plan: PlanView }>).factory.plan)) as PlanView
const plain = (): PlanView => { const p = base(); p.meta = { ...p.meta, repo: '' }; return p }
const coded = (): PlanView => { const p = base(); p.meta = { ...p.meta, repo: '/home/user/projects/x' }; return p }

test('isCodePlan: a plan is a code plan only when meta.repo has something in it', () => {
  assert.equal(isCodePlan({ repo: '/home/user/projects/x' }), true)
  assert.equal(isCodePlan({ repo: '' }), false)
  assert.equal(isCodePlan({ repo: '   ' }), false)
  assert.equal(isCodePlan({}), false)
  assert.equal(isCodePlan(undefined), false)
})

test('a plan with no repo has no Code and no Send to workers tab; a code plan has all three', () => {
  assert.deepEqual(sheetTabs(false), ['plan'])
  assert.deepEqual(sheetTabs(true), ['plan', 'code', 'handoff'])
})

test('Builder is not offered without a repo (unless the task already says builder); the other three always are', () => {
  assert.deepEqual(whosFor(false), ['you', 'agent', 'researcher'])
  assert.deepEqual(whosFor(true), ['you', 'agent', 'researcher', 'builder'])
  assert.deepEqual(whosFor(false, 'builder'), ['you', 'agent', 'researcher', 'builder'])
})

test('plain-plan words: Ask your agent to look this up, no researcher or worker talk', () => {
  assert.equal(whoAsk('researcher', false), 'Ask your agent to look this up')
  assert.equal(whoAsk('researcher', false, true), 'Ask your agent to look again')
  assert.equal(whoAsk('researcher', true), 'Ask a researcher')
  assert.equal(whoAsk('agent', false), 'Ask your agent to look into this')
  assert.equal(whoAsk('you', false), undefined)
  assert.doesNotMatch(whoHint('researcher', false) + whoWorking('researcher', false), /researcher|local|worker|builder/i)
  assert.match(whoWorking('researcher', true), /researcher/)
})

test('"frees 13" becomes "13 tasks wait on this"', () => {
  assert.equal(waitsOnThis(13), '13 tasks wait on this')
  assert.equal(waitsOnThis(1), '1 task waits on this')
})

test('the Done-when placeholder and the accept lines read plainly without a repo', () => {
  assert.equal(doneWhenPlaceholder(false), 'Add what has to be true when this is done')
  assert.match(doneWhenPlaceholder(true), /test or a person/)
  assert.equal(plainAccept('you: lay out the stove'), 'lay out the stove')
  assert.equal(plainAccept('Manual: check the lid'), 'check the lid')
  assert.equal(plainAccept('run: pytest'), 'run: pytest')
  assert.equal(doneWhen('you: Lay out the stove'), 'Done when: lay out the stove')
  assert.equal(doneWhen('open the budget note'), 'Done when: open the budget note')
  assert.equal(doneWhen('you:  '), '')
})

// ------------------------------------------------------------------------------------------------ the board

test('plain board columns are Not started / Waiting / Needs your look / Done, with no Planned, Building, Checking or Landed', () => {
  const p = plain(); const ix = buildIndex(p)
  const cols = plainColumns(factoryItems(ix, {}))
  const labels = cols.map((c) => c.label)
  for (const l of ['Not started', 'Waiting', 'Needs your look', 'Done']) assert.ok(labels.includes(l), l)
  for (const bad of ['Planned', 'Building', 'Checking', 'Landed', 'Reviewing']) assert.ok(!labels.includes(bad), bad)
  const all = cols.reduce((n, c) => n + c.items.length, 0)
  assert.equal(all, factoryItems(ix, {}).length, 'every card is in exactly one column')
})

test('the plain card word and reason leave out worker and factory phrasing', () => {
  const f = factoryItems(buildIndex(plain()), {})
  for (const x of f) assert.doesNotMatch(plainLaneWord(x), /build|check|land|review|queue|worker/i)
  assert.equal(plainReason('ready to send', false), '')
  assert.equal(plainReason('ready to send', true), 'ready to send')
  assert.equal(plainReason('waits on Pick a date', false), 'waits on Pick a date')
})

test('board counts that do not add up: tasks not on the board are counted and named', () => {
  const p = plain(); const ix = buildIndex(p); const items = factoryItems(ix, {})
  const leaves = p.nodes.filter((n) => !n.children.length && n.id !== p.root && n.eff !== 'dropped').length
  assert.equal(offBoardCount(ix, items) + items.length, leaves)
  assert.equal(offBoardText(3), '3 other tasks not on the board (questions, checks)')
  assert.equal(offBoardText(1), '1 other task not on the board (questions, checks)')
})

const html = (p: PlanView, over: Partial<Parameters<typeof Factory>[0]> = {}) => {
  const ix = buildIndex(p)
  return renderToStaticMarkup(createElement(Factory, { items: factoryItems(ix, {}), selected: null, onSelect: () => {}, autopilot: null, onSend: () => {}, sendCount: 0, ix, ...over }))
}

test('Factory board on a plan with no repo says Not started / Waiting / Needs your look / Done', () => {
  const h = html(plain())
  for (const l of ['Not started', 'Waiting', 'Needs your look', 'Done']) assert.match(h, new RegExp('>' + l + '<'), l)
  for (const bad of ['>Planned<', '>Building<', '>Checking<', '>Landed<', 'workers']) assert.ok(!h.includes(bad), bad)
})

test('Factory board on a plan with a repo keeps the factory words', () => {
  const h = html(coded())
  for (const l of ['Planned', 'Reviewing', 'Landed']) assert.match(h, new RegExp('>' + l + '<'), l)
  assert.ok(!h.includes('>Not started<'))
})

test('a board with no ix speaks as a code plan, as before', () => {
  const p = coded(); const h = renderToStaticMarkup(createElement(Factory, { items: factoryItems(buildIndex(p), {}), selected: null, onSelect: () => {}, autopilot: null, onSend: () => {}, sendCount: 0 }))
  assert.match(h, />Planned</)
})

test('empty columns all say the same thing', () => {
  const h = html(coded(), { items: [] })
  assert.ok(!/No task is being built|Nothing has landed/.test(h))
  assert.equal(EMPTY_LANE, 'Nothing here')
  const lanes = html(plain())
  assert.ok(!/>Empty</.test(lanes))
})

test('paused: the send button is disabled and says "Workers are paused"; running: it says Send N to workers', () => {
  const p = coded()
  const paused = html(p, { items: [], autopilot: { mode: 'shadow', paused: true }, sendCount: 3 })
  assert.match(paused, /<button[^>]*disabled=""[^>]*data-testid="factory-send"[^>]*>Workers are paused<\/button>|<button[^>]*data-testid="factory-send"[^>]*disabled=""[^>]*>Workers are paused<\/button>/)
  assert.ok(!paused.includes('Send 3 to workers'))
  const running = html(p, { items: [], autopilot: { mode: 'shadow', paused: false }, sendCount: 3 })
  assert.match(running, />Send 3 to workers</)
  assert.ok(!/factory-send"[^>]*disabled/.test(running) && !/disabled=""[^>]*data-testid="factory-send"/.test(running))
})

test('a plain plan never offers to send to workers, even with something sendable', () => {
  const h = html(plain(), { items: [], sendCount: 4 })
  assert.ok(!/Send 4|factory-send/.test(h))
})

test('a reviewing card that waits for you has the verb "Open to review"', () => {
  const p = coded(); const ix = buildIndex(p)
  const items = factoryItems(ix, {}).map((f) => (f.lane === 'reviewing' ? { ...f, needsYou: true } : f))
  assert.ok(items.some((f) => f.lane === 'reviewing'), 'the fixture has a reviewing card')
  const h = html(p, { items })
  assert.ok(h.includes(OPEN_TO_REVIEW))
  const none = html(p, { items: items.map((f) => ({ ...f, needsYou: false })) })
  assert.ok(!none.includes(OPEN_TO_REVIEW))
})

// ------------------------------------------------------------------------------------------------ who panel

test('the task text says the owner does it: you, call, contact, ring', () => {
  const says = (t: string, d = '') => textSaysOwnerDoes({ title: t, desc: d })
  assert.ok(says('Find out how the transfer works', 'One sitting, done by you on Tue 17.'))
  assert.ok(says('Ring the landlord'))
  assert.ok(says('Call the removalist'))
  assert.ok(says('Check support', 'You will need the account number.'))
  assert.ok(says('Acme Telecom', 'Contact Acme Telecom (support or account page).'))
  assert.ok(says('Sort it', 'Notes\n- you call the shop on Monday'))
  assert.ok(!says('Research tents', 'Compare three two-person tents under $200.'))
  assert.ok(!says('Update your agent config', 'Edit the file.'))
  assert.ok(!says('Find the contact details', 'Look on the site.'))
})

test('the owner-text note shows only for an agent or a researcher', () => {
  const n = { title: 'Contact Acme Telecom', desc: 'You on Tue 17.' }
  assert.equal(ownerMismatch('researcher', n), true)
  assert.equal(ownerMismatch('agent', n), true)
  assert.equal(ownerMismatch('you', n), false)
  assert.equal(ownerMismatch('builder', n), false)
  assert.equal(ownerMismatch('agent', { title: 'Compare tents', desc: '' }), false)
})

test('one status word: no status chip is lit when the shown status is not the saved one', () => {
  assert.equal(litStatus({ status: 'idea', eff: 'ready' }), null)
  assert.equal(litStatus({ status: 'idea', eff: 'waiting' }), null)
  assert.equal(litStatus({ status: 'next', eff: 'next' }), 'next')
  assert.equal(litStatus({ status: 'done', eff: 'done' }), 'done')
  assert.equal(statusHint({ status: 'next', eff: 'next' }, 'Next'), '')
  assert.match(statusHint({ status: 'idea', eff: 'ready' }, 'Ready'), /^Ready: everything it waits for is done/)
  assert.ok(!/not started/i.test(statusHint({ status: 'idea', eff: 'ready' }, 'Ready') + statusHint({ status: 'idea', eff: 'waiting' }, 'Blocked')))
})

test('marking done: one status op, and an undo that puts the task back exactly (no status line stays no status line)', () => {
  const n = { id: 't', status: 'idea', fields: {} } as unknown as PNode
  const a = markDoneOps(n)
  assert.deepEqual(a.ops, [{ op: 'status', node: 't', value: 'done' }])
  assert.deepEqual(a.inverse, [{ op: 'set', node: 't', field: 'status', value: null }])
  const b = markDoneOps({ id: 't', status: 'next', fields: { status: 'next' } } as unknown as PNode)
  assert.deepEqual(b.inverse, [{ op: 'status', node: 't', value: 'next' }])
})

// The panel itself, rendered. task-run's store has no server snapshot, so give useSyncExternalStore one for these renders.
const R = React as unknown as { useSyncExternalStore: unknown }
const realUSES = R.useSyncExternalStore
function withServerStore<T>(f: () => T): T {
  R.useSyncExternalStore = (_sub: unknown, get: () => unknown, srv?: () => unknown) => (srv ?? get)()
  try { return f() } finally { R.useSyncExternalStore = realUSES }
}
function panel(p: PlanView, id: string, who: string, over: Partial<PNode> = {}) {
  const ix = buildIndex(p)
  const n = ix.by.get(id)!
  Object.assign(n, { who, who_explicit: true, ready: true, eff: 'ready', status: 'idea', ...over })
  const edits: unknown[][] = []
  const h = withServerStore(() => renderToStaticMarkup(createElement(WhoPanel, { plan: p, ix, n, edit: (...a: unknown[]) => { edits.push(a) }, onChanged: () => {} })))
  return { h, n }
}
const firstLeaf = (p: PlanView) => p.nodes.find((n) => !n.children.length && n.id !== p.root && n.kind === 'task')!.id

test('who panel, no repo: three choices, no Builder; a task of yours has the primary "I did this, mark done" button', () => {
  const p = plain(); const id = firstLeaf(p)
  const r = panel(p, id, 'you')
  assert.ok(!r.h.includes('data-testid="who-builder"'))
  assert.match(r.h, /data-testid="mark-done"/)
  assert.match(r.h, /I did this, mark done/)
})

test('who panel: an agent task whose text says you do it gets the note and "Make it mine"', () => {
  const p = plain(); const id = firstLeaf(p)
  const r = panel(p, id, 'agent', { title: 'Phone the removalist', desc: 'You call on Monday.' })
  assert.match(r.h, /The task text says you do this/)
  assert.match(r.h, /Make it mine/)
  assert.ok(!r.h.includes('mark-done'))
})

test('byLane still groups the code board the same way (the plain board does not change it)', () => {
  const l = byLane(factoryItems(buildIndex(coded()), {}))
  assert.deepEqual(Object.keys(l), ['planned', 'building', 'checking', 'reviewing', 'landed', 'stopped'])
})
