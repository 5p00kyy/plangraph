import { test } from 'node:test'
import assert from 'node:assert/strict'
import { renderToStaticMarkup } from 'react-dom/server'
import { createElement } from 'react'
import scenarios from '../e2e/fixtures/factory.json'
import { buildIndex } from '../src/graph'
import { actorLabel, describeEntry, isNoise } from '../src/plan-text'
import { workersLine, factoryItems } from '../src/pipeline'
import { doneWhen, unlocksWord } from '../src/vocab'
import { buildScenario, listShapeFields } from '../src/fixture'
import { buildOutline } from '../src/intake-outline'
import { OutlineView } from '../src/components/NewPlanOutline'
import type { JournalEntry, PlanView } from '../src/types'

const base = () => JSON.parse(JSON.stringify((scenarios as unknown as Record<string, { plan: PlanView }>).factory.plan)) as PlanView

// ---- 1: a plan with no repo has no send, pause or builder words
test('unlocksWord: a code plan keeps "frees N"; a plain plan says "N tasks wait on this"', () => {
  assert.equal(unlocksWord(3, true), 'frees 3')
  assert.equal(unlocksWord(3, false), '3 tasks wait on this')
  assert.equal(unlocksWord(1, false), '1 task waits on this')
  assert.equal(unlocksWord(0, false), '')
})

test('the phone and Home source never hard-code "frees N" any more', async () => {
  const { readFileSync } = await import('node:fs')
  for (const f of ['src/components/Phone.tsx', 'src/components/Home.tsx', 'src/App.tsx']) {
    const s = readFileSync(new URL('file://' + process.cwd() + '/' + f), 'utf8')
    assert.ok(!/`frees \$\{/.test(s), f + ' still says `frees ${n}` directly')
  }
})

test('a lead line on a plain plan never says frees', async () => {
  const { lead } = await import('../src/plan-text')
  const p = base(); p.meta = { ...p.meta, repo: '' }
  const ix = buildIndex(p)
  const t = lead(ix, 0, {} as never, { paused: false, quiet: false, listShown: false }).parts.map((x) => x.t).join('')
  assert.ok(!/\bfrees\b|builders|workers/i.test(t), t)
})

// ---- 2: accept lines
test('Done when: the new-plan review shows "Done when: ..." with no raw you: prefix', () => {
  const ops = [{ op: 'add', parent: 'root', title: 'Lay out the stove', fields: { id: 'stove', accept: ['you: the stove is on the bench'] } }]
  const o = buildOutline(ops as never, false)
  const html = renderToStaticMarkup(createElement(OutlineView, { outline: o }))
  assert.ok(!/you:/i.test(html))
  const all = [...o.sections.flatMap((s) => s.tasks), ...((o as unknown as { loose?: { done: string }[] }).loose ?? [])]
  assert.equal(doneWhen(all[0].done), 'Done when: the stove is on the bench')
})

// ---- 6: fixture fields are lists, like service.py sends
test('fixture node fields are list-shaped, like the real server', () => {
  const nodes = [{ fields: { finding: 'a.md', who: ['you'], empty: '' } }, {}] as { fields?: Record<string, unknown> }[]
  listShapeFields(nodes)
  assert.deepEqual(nodes[0].fields, { finding: ['a.md'], who: ['you'], empty: [] })
  assert.deepEqual(nodes[1].fields, {})
  for (const name of ['factory', 'who', 'who-old']) {
    const sc = buildScenario(scenarios as never, name)
    for (const n of sc.plan.nodes) for (const [k, v] of Object.entries(n.fields)) assert.ok(Array.isArray(v), `${name}: ${n.id}.${k}`)
  }
})

// ---- 7: recent changes read as a short story
const e = (o: Partial<JournalEntry>): JournalEntry => ({ ts: 1, time: '', plan: 'p', actor: 'web', ...o }) as JournalEntry
const T = (id: string) => id
test('actor names are people words', () => {
  assert.equal(actorLabel('lane-b-real-run'), 'A builder')
  assert.equal(actorLabel('spec-writer'), 'The planner')
  assert.equal(actorLabel('critic'), 'The reviewer')
  assert.equal(actorLabel('reviewer'), 'The reviewer')
  assert.equal(actorLabel('cli'), 'You')
  assert.equal(actorLabel('web'), 'You')
  assert.ok(!/terminal/.test(actorLabel('cli')))
})
test('pure-noise events are dropped', () => {
  for (const k of ['factory.heartbeat', 'plan.intake_checked', 'graph.refreshed']) assert.equal(isNoise(e({ kind: k })), true, k)
  assert.equal(isNoise(e({ kind: 'plan.apply', ops: [{ op: 'meta', field: 'updated', value: 'x' }] })), true)
  assert.equal(isNoise(e({ kind: 'plan.apply', ops: [{ op: 'status', node: 'a', value: 'done' }] })), false)
  assert.equal(isNoise(e({ kind: 'proposal.created' })), false)
  // graphify is part of plangraph: a refresh that failed, including "graphify not installed", is a fault and shows
  for (const k of ['graph.refresh_failed', 'factory.refresh_failed']) {
    assert.equal(isNoise(e({ kind: k, error: 'graphify not installed' } as Partial<JournalEntry>)), false, k)
    assert.equal(isNoise(e({ kind: k, error: 'graphify timed out after 600s' } as Partial<JournalEntry>)), false, k)
  }
})
test('journal kinds without a sentence of their own say something readable', () => {
  assert.equal(describeEntry(e({ kind: 'proposal.created', actor: 'spec-writer' }), T), 'proposed changes for you to look at')
  assert.equal(describeEntry(e({ kind: 'plan.drafted' }), T), 'drafted the plan')
  assert.equal(describeEntry(e({ kind: 'task.run.finished', node: 'x', finding: 'f.md' } as never), T), 'finished x and wrote up what it found')
  const sweep = e({ ops: ['a', 'b', 'c'].map((n) => ({ op: 'set', node: n, field: 'who', value: 'you' })) })
  assert.equal(describeEntry(sweep, T), 'chose who does 3 tasks')
  for (const k of ['proposal.created', 'plan.drafted', 'plan.critiqued', 'task.run.started', 'agent.reply', 'factory.paused']) assert.ok(!/[._]/.test(describeEntry(e({ kind: k }), T)), k)
})

test('workersLine still works for a code plan (unchanged)', () => {
  const p = base(); p.meta = { ...p.meta, repo: '/x' }
  const ix = buildIndex(p)
  const w = workersLine(ix, factoryItems(ix, {}), { mode: 'auto', paused: false } as never, 0)
  assert.match(w!.head, /Builders|builder/)
})

// ---- 8: short plan names and the switcher
import { shortName, shortNames } from '../src/plan-name'
import { groupRows, switchRows } from '../src/components/Palette'
test('shortName: the part before the colon, else the project, else the first words', () => {
  assert.equal(shortName('Demo Plan v3: a factory that sees, judges and fixes its own'), 'Demo Plan v3')
  assert.equal(shortName('Move house Nov 2026'), 'Move house Nov 2026')
  assert.equal(shortName("Build Demo Pulse's structured situation model, the attention gate and more", 'Pulse situation model'), 'Pulse situation model')
  assert.ok(shortName('Make the whole garden feel lived in by the end of the long summer break').length <= 33)
  assert.equal(shortName(''), '')
})
test('shortNames: two plans that would read the same keep their full titles', () => {
  const m = shortNames([{ path: 'a', title: 'Demo Plan: one' }, { path: 'b', title: 'Demo Plan: two' }, { path: 'c', title: 'Star Hop' }])
  assert.equal(m.get('a'), 'Demo Plan: one'); assert.equal(m.get('c'), 'Star Hop')
})
test('the switcher marks the current plan and groups code plans apart from the rest when the server says which is which', () => {
  const P = (path: string, title: string, repo?: string) => ({ path, title, mtime: 0, ...(repo === undefined ? {} : { repo }) })
  const rows = switchRows([P('a', 'A: x', '/r'), P('m', 'Move house', ''), P('b', 'B: y', '/r2')], 'm', false)
  assert.equal(rows[0].current, true)
  assert.equal(rows[0].short, 'Move house')
  const g = groupRows(rows)
  assert.deepEqual(g.map((x) => x.heading), ['Code plans', 'Other plans'])
  assert.deepEqual(g[1].rows.map((r) => r.path), ['m'])
  assert.equal(groupRows(switchRows([P('a', 'A'), P('b', 'B')], 'a', false)).length, 1)   // an older server: one list, as before
})

test('a run writing its finding and an answer with its status flip each read as one line; no builders on a plain plan', () => {
  const run = e({ actor: 'lane-b-real-run', ops: [{ op: 'set', node: 'x', field: 'finding', value: 'f.md' }, { op: 'set', node: 'x', field: 'status', value: 'done' }] })
  assert.equal(describeEntry(run, T), 'x: wrote up what it found')
  assert.equal(isNoise(run), true)   // the run's own 'finished x and wrote up what it found' line already says it
  const ans = e({ ops: [{ op: 'set', node: 'q', field: 'answer', value: 'Use the fallback' }, { op: 'status', node: 'q', value: 'done' }] })
  assert.equal(describeEntry(ans, T), 'answered “q”: Use the fallback')
  assert.equal(actorLabel('lane-b-real-run', true), 'A builder')
  assert.equal(actorLabel('lane-b-real-run', false), 'Your agent')
  assert.equal(actorLabel('web', false), 'You')
})

test('a review card is said to go to a reviewer, and a decision for you says so', () => {
  const e = (x: Record<string, unknown>) => x as never
  assert.equal(describeEntry(e({ kind: 'card.dispatched', node: 'a', card: 't_1', role: 'review' }), (id) => id), 'a sent to a reviewer as ticket t_1')
  assert.equal(describeEntry(e({ kind: 'card.dispatched', node: 'a', card: 't_2' }), (id) => id), 'a sent to builders as ticket t_2')
  assert.equal(describeEntry(e({ kind: 'decision.made', node: 'a', action: 'you' }), (id) => id), 'a: waiting for your look')
})
