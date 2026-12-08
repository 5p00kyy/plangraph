import { test } from 'node:test'
import assert from 'node:assert/strict'
import { buildIndex } from '../src/graph'
import { leadShort, needCountsText, needsYou, needsActive, nextStep, notSendable, sendable, stopQuestionShort, stopWhy } from '../src/plan-text'
import scenarios from '../e2e/fixtures/factory.json'
import type { PlanView, PNode } from '../src/types'

const base = () => structuredClone((scenarios as unknown as Record<string, { plan: PlanView }>).empty.plan)
const text = (n: ReturnType<typeof nextStep>) => n.parts.map((p) => p.t).join('')

test('Ready to send is exactly the server verdict `go`; held tasks carry the server reason', () => {
  const pl = base()
  const ready = pl.nodes.filter((n) => n.ready && !n.children.length && !n.card && n.kind === 'task')
  assert.ok(ready.length >= 2)
  ready[0].send = { state: 'go', code: 'go', why: '' }
  for (const n of ready.slice(1)) n.send = { state: 'held', code: 'clash', why: 'shares files with in-flight “Reminders”: it goes after that one lands' }
  const ix = buildIndex(pl)
  assert.deepEqual(sendable(ix).map((n) => n.id), [ready[0].id])
  const held = notSendable(ix)
  assert.equal(held.length, ready.length - 1)
  assert.ok(held.every((h) => /in-flight “Reminders”/.test(h.why)))
})

test('no server verdicts (an older server): the browser guess still works', () => {
  const ix = buildIndex(base())
  assert.ok(sendable(ix).every((n) => n.ready && n.accept.length > 0))
})

test('a stop is a problem; a parked blocked task is parked with its section reason, and is not an action', () => {
  const pl = base()
  const blocked = pl.nodes.find((n) => !n.children.length && n.eff === 'ready')!
  blocked.eff = 'blocked'; blocked.status = 'blocked'
  blocked.need = { class: 'parked', parked_by: { id: 'g-feat', title: 'Features', reason: 'Parked: Unpark by giving its tasks run: checks.' } }
  const ix = buildIndex(pl)
  const all = needsYou(ix)
  const p = all.find((x) => x.id === blocked.id)!
  assert.equal(p.cls, 'parked')
  assert.match(p.parkedBy!.reason, /Unpark by giving/)
  assert.ok(!needsActive(ix).some((x) => x.id === blocked.id), 'parked is not something to act on')
  assert.equal(needCountsText(all).includes('parked'), false, 'the one-line summary counts only what needs action')
})

test('the banner is one line with a count by class, no task names', () => {
  const pl = base()
  const ix0 = buildIndex(pl)
  const base0 = nextStep(ix0, 0, 0)
  const fake = [{ id: 'a', why: '', kind: 'stop', now: true, unlocks: 0, cls: 'problem' }, { id: 'b', why: '', kind: 'check', now: true, unlocks: 0, cls: 'your_check' },
    { id: 'c', why: '', kind: 'unblock', now: true, unlocks: 0, cls: 'parked' }] as ReturnType<typeof needsYou>
  const line = text(leadShort({ ...base0, you: true, action: { label: 'Open it', kind: 'open', id: 'a' } }, fake, 0))
  assert.match(line, /^2 things need you: 1 problem, 1 check for you/)
  assert.match(line, /1 more are parked on purpose/)
  assert.ok(!/“/.test(line))
})

test('stopWhy for a status line is one short line; the question keeps everything', () => {
  const long = 'Owner, pick one:\n(a) add App.tsx to the envelope node code:: for a small mount point,\n(b) accept the component here and add a follow-up node. ' + 'x'.repeat(300)
  const one = stopWhy([long])
  assert.ok(!one.includes('\n') && one.length <= 142, one)
  const mid = 'word '.repeat(200).trim()
  assert.equal(stopQuestionShort(mid), mid, 'a 1000-character question is shown whole')
})

test('a check on your agent’s turn or waiting on a date is listed, not counted as needing you', () => {
  const pl = base()
  const leaves = pl.nodes.filter((n) => !n.children.length && n.eff === 'ready' && n.id !== pl.root)
  assert.ok(leaves.length >= 3)
  const [a, w, y] = leaves
  for (const n of [a, w, y]) { n.kind = 'gate'; n.waiting_on = []; n.owner = 'you' }
  a.need = { class: 'agent', reason: 'Nothing yet: your agent should first plan it.' }
  w.need = { class: 'waiting', reason: 'Wait. This is too early to check.' }
  y.need = { class: 'your_check' }
  const ix = buildIndex(pl)
  const all = needsYou(ix)
  const by = new Map(all.map((x) => [x.id, x]))
  assert.equal(by.get(a.id)?.cls, 'agent')
  assert.equal(by.get(a.id)?.reason, 'Nothing yet: your agent should first plan it.')
  assert.equal(by.get(w.id)?.cls, 'parked')
  assert.equal(by.get(w.id)?.parkedBy?.id, 'waiting')
  assert.deepEqual(needsActive(ix).filter((x) => [a.id, w.id, y.id].includes(x.id)).map((x) => x.id), [y.id])
  const line = text(leadShort({ ...nextStep(ix, 0, 0), you: true, action: { label: 'Open it', kind: 'open', id: y.id } }, all, 0))
  assert.match(line, /^One thing needs you: 1 check for you\./)
})

test('a finding sent as a list (the server shape) is read, never crashes', async () => {
  const { findingOf } = await import('../src/who')
  const n = { fields: { finding: ['Projects/X/findings/a.md', 'second'] } } as unknown as PNode
  assert.equal(findingOf(n), 'Projects/X/findings/a.md')
  assert.equal(findingOf({ fields: { finding: '  b.md ' } } as unknown as PNode), 'b.md')
  assert.equal(findingOf({ fields: {} } as unknown as PNode), '')
  assert.equal(findingOf({ fields: { finding: ['', '  '] } } as unknown as PNode), '')
})
