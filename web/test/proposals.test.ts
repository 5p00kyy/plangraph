import { test } from 'node:test'
import assert from 'node:assert/strict'
import { ApiError } from '../src/api'
import {
  acceptedWords, actionsFor, ageWord, classifyFailure, createProposalStore, firstSentence, gateSentences, impactLines, newTasks, opCounts, opsWords,
  proposalSub, proposalTitle, reasonRest, reopensWork, sourceWords, STALE_NOTE,
} from '../src/proposals'
import type { Proposal } from '../src/types'

const P = (o: Partial<Proposal> = {}): Proposal => ({
  id: 'p1', status: 'open', plan: 'Projects/X/Plan.md', ops: [], reason: '', diff: '', impact: [], problems: [], gates: [], source: 'manual', actor: 'cli',
  request: '', node: null, hint: '', created: 1000, updated: 1000, stale: false, can_accept: true, needs_override: false, ...o,
})
const add = (title: string, fields: Record<string, unknown> = {}) => ({ op: 'add', parent: 'slice-3', title, fields })

test('title is the first sentence of the reason, trimmed', () => {
  assert.equal(firstSentence('Clone family voices on calls. Needs the voice model first.'), 'Clone family voices on calls.')
  assert.equal(reasonRest('Clone family voices on calls. Needs the voice model first.'), 'Needs the voice model first.')
  assert.equal(reasonRest('Just one sentence.'), '')
  assert.ok(firstSentence('x'.repeat(300)).length <= 110)
  assert.equal(proposalTitle(P({ reason: 'Reopen the auth task.' })), 'Reopen the auth task.')
})

test('title falls back to what the first op is about', () => {
  const t = (id: string) => ({ a: 'Auth' } as Record<string, string>)[id] ?? id
  assert.equal(proposalTitle(P({ ops: [add('Clone voices')] }), t), 'Add “Clone voices”')
  assert.equal(proposalTitle(P({ ops: [{ op: 'status', node: 'a', value: 'next' }] }), t), 'Change “Auth”')
  assert.equal(proposalTitle(P({ ops: [{ op: 'split', node: 'a', children: [] }] }), t), 'Break down “Auth”')
  assert.equal(proposalTitle(P(), t), 'Proposal p1')
})

test('a draft with sections says tasks and sections apart, so it matches the 0/6 done count', () => {
  const sec = (id: string, parent = 'root') => ({ op: 'add', parent, title: id, fields: { id } })
  const ops = [sec('a'), sec('b'), sec('t1', 'a'), sec('t2', 'a'), sec('t3', 'b'), sec('t4', 'b'), sec('t5', 'b'), sec('t6', 'b')]
  assert.deepEqual(opCounts(ops), { added: 6, sections: 2, removed: 0, changed: 0 })
  assert.equal(opsWords(ops), 'adds 6 tasks in 2 sections')
  assert.equal(opsWords([sec('only')]), 'adds 1 task')
})

test('op counts and words: adds, split children, removes, distinct changed nodes', () => {
  const ops = [add('A'), add('B'), { op: 'split', node: 'big', children: [{ title: 'c1' }, { title: 'c2' }] }, { op: 'remove', node: 'old' },
    { op: 'status', node: 'x', value: 'next' }, { op: 'set', node: 'x', field: 'size', value: 'S' }, { op: 'link', from: 'y', to: 'x' }]
  assert.deepEqual(opCounts(ops), { added: 4, sections: 0, removed: 1, changed: 3 })   // x and y, plus the split node
  assert.equal(opsWords(ops), 'adds 4 tasks, removes 1 task, changes 3')
  assert.equal(opsWords([add('A')]), 'adds 1 task')
  assert.equal(opsWords([{ op: 'undo', rev: 'r_1' }]), '1 edit')
})

test('source words: inbox, planner, held edit, terminal', () => {
  assert.equal(sourceWords(P({ inbox_item: 'i1' })), 'from the inbox')
  assert.equal(sourceWords(P({ source: 'draft', actor: 'planner-draft' })), 'from the planner')
  assert.equal(sourceWords(P({ source: 'manual', actor: 'web' })), 'held from your edit')
  assert.equal(sourceWords(P({ source: 'manual', actor: 'cli' })), 'from the terminal')
  assert.equal(proposalSub(P({ ops: [add('A')], actor: 'web' })), 'adds 1 task · held from your edit')
})

test('gates put reopened work first, as sentences', () => {
  const g = gateSentences(['it comes from a model draft, so the owner looks at it first', "it reopens finished work: 'Auth' is done and would become 'next'"])
  assert.equal(g[0], "It reopens finished work: 'Auth' is done and would become 'next'")
  assert.equal(g[1], 'It comes from a model draft, so the owner looks at it first')
  assert.ok(reopensWork(P({ gates: ["it reopens finished work: X"] })))
  assert.ok(!reopensWork(P({ gates: ['it crosses into another plan: Y'] })))
})

test('impact lines drop the gate sentences the server appends', () => {
  assert.deepEqual(impactLines(['Adds 2 nodes: a, b', 'Needs your say because it reopens finished work']), ['Adds 2 nodes: a, b'])
  assert.deepEqual(impactLines(undefined), [])
})

test('new tasks come from add ops and split children, with size and the done-when line', () => {
  const ts = newTasks([add('Clone voices', { size: 'M', accept: ['run: pytest -q', 'x'] }), { op: 'split', node: 'big', children: [{ title: 'Half', fields: { size: 'S', accept: ['you: it sounds right'] } }] }, { op: 'status', node: 'z', value: 'done' }])
  assert.equal(ts.length, 2)
  assert.deepEqual(ts[0], { title: 'Clone voices', size: 'M', done: 'pytest -q', parent: 'slice-3' })
  assert.deepEqual(ts[1], { title: 'Half', size: 'S', done: 'it sounds right', parent: 'big' })
})

test('Accept is on for a clean open proposal and nothing else is offered but Drop', () => {
  assert.deepEqual(actionsFor(P()), { accept: true, override: false, redraft: false, drop: true, note: null })
})

test('a stale proposal: Accept off, Redraft only when a request was kept', () => {
  const kept = actionsFor(P({ stale: true, request: 'add voice cloning' }))
  assert.equal(kept.accept, false); assert.equal(kept.redraft, true); assert.equal(kept.note, STALE_NOTE)
  const none = actionsFor(P({ stale: true }))
  assert.equal(none.redraft, false); assert.match(none.note!, /kept no request/)
  // the server's own word (a 409's can_redraft) wins over our guess
  assert.equal(actionsFor(P({ stale: true, request: 'x' }), false).redraft, false)
  assert.equal(actionsFor(P({ stale: true }), true).redraft, true)
})

test('problems: Accept off, a separate Accept anyway (never a one-click accept)', () => {
  const a = actionsFor(P({ problems: ['node q has no accept line'] }))
  assert.equal(a.accept, false); assert.equal(a.override, true); assert.equal(a.redraft, false)
  assert.match(a.note!, /1 problem open/)
  assert.match(actionsFor(P({ problems: ['a', 'b'] })).note!, /2 problems open/)
})

test('stale wins over problems: redraft first, no override on a plan that moved', () => {
  const a = actionsFor(P({ stale: true, problems: ['a'], request: 'r' }))
  assert.equal(a.override, false); assert.equal(a.redraft, true)
})

test('a decided proposal offers nothing', () => {
  for (const status of ['accepted', 'dropped'] as const) assert.deepEqual(actionsFor(P({ status })), { accept: false, override: false, redraft: false, drop: false, note: null })
})

test('failures: 409 is the plan moving on (with can_redraft), 404 is gone, 400 problems, else other', () => {
  const s = classifyFailure(new ApiError(409, 'Cannot accept: the plan changed', { detail: 'x', can_redraft: true }))
  assert.deepEqual(s, { kind: 'stale', canRedraft: true, message: 'Cannot accept: the plan changed' })
  assert.deepEqual(classifyFailure(new ApiError(409, 'm', { can_redraft: false })), { kind: 'stale', canRedraft: false, message: 'm' })
  assert.equal(classifyFailure(new ApiError(404, 'no proposal')).kind, 'gone')
  assert.equal(classifyFailure(new ApiError(400, 'p2 has 1 unresolved problem: x')).kind, 'problems')
  assert.equal(classifyFailure(new ApiError(400, 'something else')).kind, 'other')
  assert.equal(classifyFailure(new Error('boom')).kind, 'other')
})

test('age word: Out of date replaces the age on a stale proposal', () => {
  assert.equal(ageWord(P({ stale: true }), () => '2 h ago'), 'Out of date')
  assert.equal(ageWord(P(), () => '2 h ago'), '2 h ago')
})

test('accepted toast says how many tasks were added', () => {
  assert.equal(acceptedWords(P({ ops: [add('a'), add('b'), add('c'), add('d')], impact: ['Adds 4 nodes: a, b, c, d', 'Becomes ready to build: a'] })).title, 'Added 4 tasks')
  assert.equal(acceptedWords(P({ ops: [{ op: 'status', node: 'x', value: 'next' }] })).title, 'Accepted p1')
})

// ---------------------------------------------------------------- the store
const list = (...ps: Proposal[]) => ({ items: ps, counts: { open: ps.filter((p) => p.status === 'open').length, accepted: 0, dropped: 0 } })

test('store: holds the open proposals of the plan on screen and counts them', async () => {
  const s = createProposalStore(async () => list(P({ id: 'p1' }), P({ id: 'p2', status: 'dropped' })))
  s.setPath('A.md')
  await s.refresh()
  assert.deepEqual(s.get().open.map((p) => p.id), ['p1'])
  assert.equal(s.get().loaded, true)
})

test('store: a list for another plan is ignored, switching plans starts empty and shuts the panel', async () => {
  const s = createProposalStore(async () => list(P()))
  s.setPath('A.md'); await s.refresh(); s.openDetail('p1')
  assert.equal(s.get().panel?.id, 'p1')
  s.put('B.md', list(P({ id: 'zz' })))
  assert.deepEqual(s.get().open.map((p) => p.id), ['p1'])
  s.setPath('B.md')
  assert.equal(s.get().open.length, 0); assert.equal(s.get().panel, null); assert.equal(s.get().loaded, false)
})

test('store: an unchanged list does not notify (the 20 s poll must not re-render the app)', async () => {
  const s = createProposalStore(async () => list(P()))
  s.setPath('A.md'); await s.refresh()
  let n = 0; s.subscribe(() => n++)
  await s.refresh(); await s.refresh()
  assert.equal(n, 0)
  s.put('A.md', list(P({ stale: true })))
  assert.equal(n, 1)
})

test('store: a failed load keeps what it had', async () => {
  let ok = true
  const s = createProposalStore(async () => { if (!ok) throw new Error('down'); return list(P()) })
  s.setPath('A.md'); await s.refresh(); ok = false; await s.refresh()
  assert.equal(s.get().open.length, 1)
})

test('store: after a decision it returns to the list while more wait, else closes', async () => {
  const s = createProposalStore(async () => list(P({ id: 'p1' }), P({ id: 'p2' })))
  s.setPath('A.md'); await s.refresh(); s.openDetail('p1'); s.afterDecision()
  assert.deepEqual(s.get().panel, { id: null })
  s.put('A.md', list(P({ id: 'p2' }))); s.put('A.md', { items: [], counts: { open: 0, accepted: 2, dropped: 0 } })
  s.openDetail('p2'); s.afterDecision()
  assert.equal(s.get().panel, null)
  assert.equal(s.get().counts.accepted, 2)
})

test('store: openList / openDetail / close', async () => {
  const s = createProposalStore(async () => list(P()))
  s.setPath('A.md')
  s.openList(); assert.deepEqual(s.get().panel, { id: null })
  s.openDetail('p9'); assert.deepEqual(s.get().panel, { id: 'p9' })
  s.close(); assert.equal(s.get().panel, null)
})

import { plainImpact, slugify } from '../src/proposals'
test('impact lines name tasks by title and use the words the app uses', () => {
  const t = (id: string) => (id === 'feel' ? 'Feel and readability pass' : id === 'new-one' ? 'A new one' : null)
  assert.equal(slugify('A new one!'), 'a-new-one')
  assert.equal(plainImpact("Adds 1 node: 'new-one'", t), 'Adds 1 task: “A new one”')
  assert.equal(plainImpact("Becomes ready to build: 'new-one'", t), 'Can be sent to a worker straight away: “A new one”')
  assert.equal(plainImpact("'Feel and readability pass' (feel) goes from idea to dropped", t), '“Feel and readability pass” goes from idea to dropped')
  assert.equal(plainImpact("New warn on new-one: No accept:: line.", t, (m) => 'plain ' + m), 'Heads up for “A new one”: plain No accept:: line.')
})
