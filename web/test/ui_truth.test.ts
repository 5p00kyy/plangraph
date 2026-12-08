import { test } from 'node:test'
import assert from 'node:assert/strict'
import { buildIndex } from '../src/graph'
import { APPROVED_WAIT, approvedHold, canTry, comingUp, comingUpSub, needsYou, nextStep, nodeStatusWord, ownerNeed, plainReasons, stopWhy } from '../src/plan-text'

import scenarios from '../e2e/fixtures/factory.json'
import type { Pipeline, PlanView, PNode } from '../src/types'

const base = () => structuredClone((scenarios as unknown as Record<string, { plan: PlanView }>).empty.plan) as PlanView
const pipe = (o: Partial<Pipeline>): Pipeline => ({ stage: 'stopped', tier: 'T3', reasons: [], summary: null, verify: null, review: { verdict: 'approve' }, commit: null, landed_at: null, since: null, ...o })
const okV = { ok: true, criteria: [{ kind: 'run', source_line: 'run: pytest', ok: true }] }
/** the plan with one task (settings) given this pipeline */
function with1(p: Pipeline, tweak: (n: PNode) => void = () => {}, meta: Record<string, string> = {}) {
  const plan = base()
  plan.meta = { ...plan.meta, ...meta }
  const n = plan.nodes.find((x) => x.id === 'settings')!
  n.pipeline = p; n.card = n.card || 't_x'; n.eff = 'review'; n.status = 'review'; n.accept = ['run: pytest']
  tweak(n)
  return { plan, ix: buildIndex(plan), n }
}
const text = (r: ReturnType<typeof nextStep>) => r.parts.map((x) => x.t).join('')

const TAMPER_HOLD = pipe({ reasons: ['verification is red', 'tamper: tests/test_a.py'], verify: { ...okV, ok: false, tamper: { ok: false, files: ['tests/test_a.py'] } } })
const CHANGED_HOLD = pipe({ stage: 'reviewing', tier: 'T2', reasons: ['changed tests: tests/test_a.py', 'reviewer approved'], verify: okV })

// ---- task 1: approved work that waits only for the owner's accept
test('approved + only a test-change hold: waits on your accept, is not a stop', () => {
  for (const p of [TAMPER_HOLD, CHANGED_HOLD]) {
    assert.equal(approvedHold(p), true)
    const { ix, n } = with1(p)
    assert.equal(ownerNeed(n)?.kind, 'look')
    assert.equal(nodeStatusWord(n), APPROVED_WAIT)
    const r = nextStep(ix, 0, 0)
    assert.ok(!/checks failed|stopped/i.test(text(r)), text(r))
    assert.match(text(r), /approved by the reviewer and waits on your accept/)
    assert.equal(needsYou(ix).find((x) => x.id === 'settings')?.kind, 'look')
  }
})

test('approved but a run: check failed: still a stop, names the check, never "only a test change"', () => {
  const failed = pipe({ reasons: ['verification is red: run: pytest -q tests/x', 'tamper: tests/test_a.py'], review: { verdict: 'approve' },
    verify: { ok: false, criteria: [{ kind: 'run', source_line: 'run: pytest -q tests/x', ok: false }], tamper: { ok: false, files: ['tests/test_a.py'] } } })
  assert.equal(approvedHold(failed), false)
  const { ix, n } = with1(failed)
  assert.equal(ownerNeed(n)?.kind, 'stop')
  assert.equal(nodeStatusWord(n), 'Stopped')
  const r = nextStep(ix, 0, 0)
  assert.match(text(r), /was stopped: a check failed: run: pytest -q tests\/x/)
  assert.ok(!/only red flag|test change|approved/i.test(text(r)), text(r))
  assert.equal(stopWhy(failed.reasons), 'a check failed: run: pytest -q tests/x')
  assert.deepEqual(plainReasons(['verification is red: run: a']).map((x) => x), ['a check failed: run: a'])
})

test('a reviewer that asked for changes or an out-of-scope edit is not approved work', () => {
  assert.equal(approvedHold({ ...TAMPER_HOLD, review: { verdict: 'changes' } }), false)
  assert.equal(approvedHold({ ...TAMPER_HOLD, verify: { ...TAMPER_HOLD.verify!, scope: { ok: false, outside: ['x.py'] } } }), false)
  assert.equal(approvedHold({ ...TAMPER_HOLD, reasons: [...TAMPER_HOLD.reasons, 'scope violation: changed x.py outside the owned files'] }), false)
  assert.equal(approvedHold({ ...TAMPER_HOLD, verify: null }), false)
  assert.equal(approvedHold(pipe({ reasons: ['reviewer approved'], verify: okV })), false)  // no test change at all: nothing to explain
  assert.equal(stopWhy(['verification is red', 'tamper: a.py']), 'it changed an existing test file')
})

// ---- task 2: no row asks for an answer and says there is nothing to do
test('a question that still waits on open work is "coming up" with only the reason it waits', () => {
  const plan = base()
  const q = plan.nodes.find((x) => x.id === 'name')!
  q.kind = 'decision'; q.owner = ''; q.eff = 'blocked'; q.status = 'blocked'  // marked blocked, yet it waits on open work
  q.waiting_on = ['settings']
  const ix = buildIndex(plan)
  assert.equal(needsYou(ix).some((x) => x.id === 'name'), false)  // before: it was listed as Answer next to "nothing to do yet"
  const c = comingUp(ix).find((x) => x.id === 'name')!
  assert.equal(c.kind, 'answer')
  const sub = comingUpSub(ix, q)
  assert.match(sub, /^waits for .+ to land$/)
  assert.ok(!/nothing to do/i.test(sub))
  // once what it waits for is done it is a real question again
  ix.by.get('settings')!.eff = 'done'; q.eff = 'ready'
  assert.equal(needsYou(ix).some((x) => x.id === 'name'), true)
  assert.equal(comingUpSub(ix, { ...q, waiting_on: [] }), 'later')
})

// ---- task 3: try wording matches the button
test('no preview: the next-step line never says try; with a preview it does', () => {
  const you = ['you: open it and press start']
  const noPrev = with1(pipe({ stage: 'reviewing', tier: 'T2', reasons: [], verify: okV }), (n) => { n.accept = ['run: pytest', ...you] })
  assert.equal(canTry(noPrev.plan, noPrev.n), false)
  const a = nextStep(noPrev.ix, 0, 0)
  assert.ok(!/\btry\b/i.test(text(a)) && !/to try/i.test(a.action?.label ?? ''), text(a))
  assert.match(text(a), /Accept or send back/)
  const prev = with1(pipe({ stage: 'reviewing', tier: 'T2', reasons: [], verify: okV }), (n) => { n.accept = ['run: pytest', ...you] }, { preview: 'index.html' })
  assert.equal(canTry(prev.plan, prev.n), true)
  assert.match(text(nextStep(prev.ix, 0, 0)), /try /)
  assert.equal(nextStep(prev.ix, 0, 0).action?.label, 'Open it to try')
  // a preview but nothing for a person to try (no you: line): still no Try button, so no try wording
  const noYou = with1(pipe({ stage: 'reviewing', tier: 'T2', reasons: [], verify: okV }), () => {}, { preview: 'index.html' })
  assert.equal(canTry(noYou.plan, noYou.n), false)
  assert.ok(!/\btry\b/i.test(text(nextStep(noYou.ix, 0, 0))))
})
