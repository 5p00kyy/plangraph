import { test } from 'node:test'
import assert from 'node:assert/strict'
import { renderToStaticMarkup } from 'react-dom/server'
import { createElement } from 'react'
import { buildIndex } from '../src/graph'
import { inferWho, whoOf, whoIsExplicit, serverHasWho, whoCounts, WHO_LABEL, WHO_ASK } from '../src/who'
import { nextStep, sendable, whoGroups, whoLine } from '../src/plan-text'
import { buildOutline, countsLine, whoCountsLine } from '../src/intake-outline'
import { defaultBoard, sendButton, slugBoard, canSend } from '../src/send'
import { effectiveKind, fromNotesLabel, ideasGate, notesShown, prefillState, toggleExcluded, repoLabel } from '../src/intake-form'
import { OutlineView } from '../src/components/NewPlanOutline'
const add = (id: string, title: string, parent: string, fields: Record<string, unknown> = {}) => ({ op: 'add', parent, title, fields: { id, ...fields } })
import scenarios from '../e2e/fixtures/factory.json'
import type { PlanView, PNode } from '../src/types'

const base = () => JSON.parse(JSON.stringify((scenarios as unknown as Record<string, { plan: PlanView }>).factory.plan)) as PlanView
/** the factory plan as a newer server sends it: a repo, and who on every leaf */
function withWho(over: Record<string, string> = {}): PlanView {
  const p = base()
  p.meta = { ...p.meta, repo: '/home/user/projects/x', autonomy: 'shadow' }
  for (const n of p.nodes) {
    if (n.children.length) continue
    const w = over[n.id] ?? (n.kind === 'decision' || n.kind === 'gate' ? 'you' : 'builder')
    ;(n as PNode & { who: string }).who = w
  }
  return p
}

test('who is inferred in the server order: decision/gate/owner you -> you, research -> researcher, code + repo -> builder, else you', () => {
  assert.equal(inferWho({ kind: 'decision' }, true), 'you')
  assert.equal(inferWho({ kind: 'gate', code: ['a.py'] }, true), 'you')
  assert.equal(inferWho({ kind: 'task', owner: 'you', code: ['a.py'] }, true), 'you')
  assert.equal(inferWho({ kind: 'task', owner: 'Me' }, true), 'you')
  assert.equal(inferWho({ kind: 'research' }, true), 'researcher')
  assert.equal(inferWho({ kind: 'research', owner: 'you' }, true), 'you')   // owner:: you comes first
  assert.equal(inferWho({ kind: 'task', code: ['a.py'] }, true), 'builder')
  assert.equal(inferWho({ kind: 'task', code: ['a.py'] }, false), 'you')    // no repo: nothing can build it
  assert.equal(inferWho({ kind: 'task' }, true), 'you')
})

test('the server\'s who wins; an older server (no who) is inferred client-side', () => {
  const p = base(); const leaf = p.nodes.find((n) => n.id === 'settings')!
  assert.equal(serverHasWho(p.nodes), false)
  assert.equal(whoOf(leaf, false), 'you')
  assert.equal(whoOf(leaf, true), 'builder')
  ;(leaf as PNode & { who: string }).who = 'agent'
  assert.equal(whoOf(leaf, true), 'agent')
  assert.equal(serverHasWho(p.nodes), true)
  assert.equal(whoIsExplicit(leaf), false)
  ;(leaf as PNode & { who_explicit: boolean }).who_explicit = true
  assert.equal(whoIsExplicit(leaf), true)
  assert.equal(whoIsExplicit({ ...leaf, who_explicit: undefined, fields: { who: ['agent'] } } as PNode), true)
})

test('counts by who: the server\'s who_counts when present, else worked out from the leaves', () => {
  const p = withWho({ settings: 'agent', widget: 'researcher' })
  const c = whoCounts(p)
  assert.equal(c.agent.total, 1); assert.equal(c.agent.ready, 1)
  assert.equal(c.researcher.ready, 1)
  assert.ok(c.builder.total > c.builder.ready)
  const s = whoCounts(p, { you: { ready: 9, total: 9 }, agent: { ready: 1, total: 2 }, researcher: { ready: 0, total: 0 }, builder: { ready: 3, total: 4 } })
  assert.deepEqual(s.you, { ready: 9, total: 9 })
})

test('the outline puts a who on every task: named in the draft, else inferred; counts by who', () => {
  const ops = [
    add('s1', 'Section', 'root'),
    add('a', 'Look up widget sizes', 's1', { who: 'researcher' }),
    add('b', 'Choose a name', 's1', { kind: 'decision' }),
    add('c', 'Write the importer', 's1', { code: ['app/x.py'] }),
    add('d', 'Check my router notes', 's1', { who: 'agent' }),
  ] as never
  const withRepo = buildOutline(ops, true)
  assert.deepEqual(withRepo.sections[0].tasks.map((t) => t.who), ['researcher', 'builder', 'agent'])
  assert.deepEqual(withRepo.counts.who, { you: 0, agent: 1, researcher: 1, builder: 1 })
  assert.equal(whoCountsLine(withRepo.counts.who), 'Your agent 1 · Researcher 1 · Builder 1')
  assert.equal(buildOutline(ops, false).sections[0].tasks[1].who, 'you')      // no repo: code is just yours
  assert.equal(countsLine(withRepo.counts), '1 section · 3 tasks · 1 decision for you')
  assert.doesNotMatch(countsLine(withRepo.counts), /research|software|project/i)
})

test('the review outline renders a who chip on each task, in words', () => {
  const o = buildOutline([add('s1', 'Section', 'root'), add('a', 'Ask the agent', 's1', { who: 'agent' }), add('b', 'Code it', 's1', { who: 'builder' })] as never, true)
  const html = renderToStaticMarkup(createElement(OutlineView, { outline: o }))
  assert.match(html, /data-who="agent"[^>]*>Your agent</)
  assert.match(html, /data-who="builder"[^>]*>Builder</)
})

test('next line and Home group ready work by who: you first, then agent / researcher / builders', () => {
  const p = withWho({ settings: 'agent', widget: 'researcher', 'name': 'you' })
  for (const n of p.nodes) if (n.id === 'name') { n.eff = 'ready'; n.ready = true }
  for (const n of p.nodes) if (n.id === 'share') { n.eff = 'ready'; n.ready = true; n.accept = ['run: true'] }   // a builder task that is ready to go
  const ix = buildIndex(p)
  const g = whoGroups(ix)!
  assert.deepEqual(g.agent.map((n) => n.id), ['settings'])
  assert.deepEqual(g.researcher.map((n) => n.id), ['widget'])
  assert.ok(g.builder.every((n) => (n as PNode & { who: string }).who === 'builder'))
  assert.equal(whoLine(g), 'Your agent can do 1. Researchers can do 1.')
  assert.match(whoLine(g, true), /\d+ ready for builders\.$/)
  // with nothing stopped or waiting on a look, the line is the by-who summary
  const calm = withWho({ settings: 'agent', widget: 'researcher' })
  for (const n of calm.nodes) if (['blocked', 'review', 'active'].includes(n.eff) && !n.children.length) { n.eff = 'done'; n.status = 'done' }
  for (const n of calm.nodes) if (n.id === 'share') { n.eff = 'ready'; n.ready = true; n.accept = ['run: true'] }
  const t = nextStep(buildIndex(calm), 0, 0).parts.map((x) => x.t).join('')
  assert.match(t, /Your agent can do 1/); assert.match(t, /Researchers can do 1/); assert.match(t, /\d+ ready for builders/)
})

test('next line leads with the first thing for you when there is one', () => {
  const p = withWho({ settings: 'you' })
  const ix = buildIndex(p)
  const n = nextStep(ix, 0, 0)
  const g = whoGroups(ix)!
  if (g.you.length) { assert.equal(n.you, true); assert.match(n.parts.map((x) => x.t).join(''), /^Your turn: /) }
})

test('an older server: no who anywhere, and the old lines and groups are untouched', () => {
  const ix = buildIndex(base())
  assert.equal(whoGroups(ix), null)
  assert.doesNotMatch(nextStep(ix, 0, 0).parts.map((x) => x.t).join(''), /Your agent can do|Researchers can do/)
})

test('send gating: only builder tasks are ever sendable, and a plan with none has nothing to send', () => {
  const p = withWho({ settings: 'agent', widget: 'researcher', sync: 'you' })
  for (const n of p.nodes) if (n.children.length === 0) (n as PNode & { send?: unknown }).send = { state: 'go', why: '' }  // even if an old verdict says go
  const ids = sendable(buildIndex(p)).map((n) => n.id)
  for (const id of ['settings', 'widget', 'sync']) assert.ok(!ids.includes(id), id + ' must not be sendable')
  const none = withWho(Object.fromEntries(p.nodes.filter((n) => !n.children.length).map((n) => [n.id, 'you'])))
  assert.equal(sendable(buildIndex(none)).length, 0)
  assert.equal(canSend(0), false); assert.equal(canSend(2), true)
})

test('the Send button never says Queue 0; it says what happens', () => {
  assert.equal(sendButton(3, true), 'Start 3 now')
  assert.equal(sendButton(3, false), 'Queue 3, start later')
  assert.equal(sendButton(1, true), 'Start 1 now')
  assert.equal(sendButton(0, false), 'Nothing to send')
  assert.doesNotMatch(sendButton(0, true), /Queue 0|Start 0/)
})

test('the board fills itself: the plan\'s board:, else the last one used, else a board named like the plan, else the only one', () => {
  assert.equal(slugBoard('Move house Nov 2026'), 'move-house-nov-2026')
  assert.equal(defaultBoard({ planBoard: 'mine', boards: ['a'] }), 'mine')
  assert.equal(defaultBoard({ planBoard: 'mine', boards: [] }), 'mine')
  assert.equal(defaultBoard({ remembered: 'b', boards: ['a', 'b'] }), 'b')
  assert.equal(defaultBoard({ remembered: 'gone', title: 'Window Garden', boards: ['x', 'window-garden'] }), 'window-garden')
  assert.equal(defaultBoard({ boards: ['only'] }), 'only')
  assert.equal(defaultBoard({ boards: ['a', 'b'] }), '')
})

test('new plan needs only the ideas; a repo is optional, and the server kind is worked out from it', () => {
  assert.equal(ideasGate('  ', '', ''), 'Write your ideas to continue.')
  assert.equal(ideasGate('a thing', '', ''), '')
  assert.match(ideasGate('a thing', '__other', ' '), /repo path/)
  assert.equal(ideasGate('a thing', '__other', '/home/user/projects/x'), '')
  assert.equal(effectiveKind(''), 'project'); assert.equal(effectiveKind('/home/user/projects/x'), 'software')
  assert.equal(repoLabel(''), 'No repo'); assert.equal(repoLabel('/home/user/projects/star-hop/'), 'star-hop')
})

test('a prefilled answer starts as editable text, is labelled with its source, and says edited once changed', () => {
  const pf = { answer: ' The family. ', source: 'Notes/Network.md' }
  const st = prefillState(pf)!
  assert.deepEqual(st, { picks: [], text: 'The family.' })
  assert.equal(fromNotesLabel(pf, st), 'From your notes: Notes/Network.md')
  assert.equal(fromNotesLabel(pf, { picks: [], text: 'The family and friends.' }), 'From your notes: Notes/Network.md (edited)')
  assert.equal(fromNotesLabel(pf, { picks: ['Just me'], text: 'The family.' }), 'From your notes: Notes/Network.md (edited)')
  assert.equal(fromNotesLabel(undefined, undefined), '')
  assert.equal(prefillState(undefined), undefined); assert.equal(prefillState({ answer: '  ' }), undefined)   // an older server: no prefill, today's behaviour
})

test('notes I used: removing one drops it from the list sent as context_exclude, putting it back restores it', () => {
  const ctx = [{ path: 'a.md', name: 'A', chars: 10 }, { path: 'b.md', name: 'B', chars: 20 }]
  let ex: string[] = []
  ex = toggleExcluded(ex, 'a.md'); assert.deepEqual(ex, ['a.md'])
  assert.deepEqual(notesShown(ctx, ex).map((c) => c.path), ['b.md'])
  ex = toggleExcluded(ex, 'a.md'); assert.deepEqual(ex, [])
})

test('plain words: nobody is told about kinds or categories', () => {
  for (const w of ['you', 'agent', 'researcher', 'builder'] as const) assert.doesNotMatch(WHO_LABEL[w] + (WHO_ASK[w] ?? ''), /gate|kind|profile|software/i)
  assert.equal(WHO_ASK.agent, 'Ask your agent to look into this'); assert.equal(WHO_ASK.researcher, 'Ask a researcher')
})
