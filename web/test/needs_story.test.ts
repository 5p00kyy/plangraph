import { test } from 'node:test'
import assert from 'node:assert/strict'
import { buildIndex } from '../src/graph'

import { homeNeeds, lead, sendable, needWord, needsActive, nothingNeedsYou, ownerCount, plansLoading, readyWord, whoGroups, type Phrase } from '../src/plan-text'
import { liveLine, sentences, type Liveness } from '../src/liveness'
import { busyWords, workersLine, type FItem } from '../src/pipeline'
import scenarios from '../e2e/fixtures/factory.json'
import type { PlanView, PNode } from '../src/types'

const base = (): PlanView => structuredClone((scenarios as unknown as Record<string, { plan: PlanView }>).factory.plan)
const text = (n: { parts: Phrase[] }) => n.parts.map((p) => p.t).join('')

// ---- one owner count (other-plans #2)
test('ownerCount counts problems and checks plus proposals, never the agent\u2019s turn, never parked', () => {
  const pl = base()
  const leaves = pl.nodes.filter((n) => !n.children.length && n.eff === 'ready' && n.id !== pl.root)
  const [a, w, y] = leaves
  for (const n of [a, w, y]) { n.kind = 'gate'; n.waiting_on = []; n.owner = 'you' }
  a.need = { class: 'agent', reason: 'x' }; w.need = { class: 'waiting', reason: 'y' }; y.need = { class: 'your_check' }
  const ix = buildIndex(pl)
  const mine = needsActive(ix).length
  assert.equal(ownerCount(ix, 2), mine + 2)
  assert.ok(!needsActive(ix).some((x) => x.id === a.id || x.id === w.id))
  const rows = homeNeeds(ix)
  assert.equal(rows.length, mine)                         // the phone Home reads the very same list
  assert.ok(!rows.some((r) => r.node === a.id || r.node === w.id))
  assert.equal(needWord({ id: a.id, kind: 'check', cls: 'agent', why: '' } as never, a), 'Your agent\u2019s turn')
  assert.equal(needWord({ id: w.id, kind: 'check', cls: 'parked', why: '' } as never, w), 'Waiting')
})

// ---- Nothing needs you never sits beside a your-turn line (#3)
test('the calm line never says Nothing needs you next to a task of yours', () => {
  const pl = base()
  const ix0 = buildIndex(pl)
  assert.equal(nothingNeedsYou(null), 'Nothing needs you.')
  const mine = whoGroups(ix0)?.you ?? []
  if (!mine.length) assert.equal(nothingNeedsYou(ix0), 'Nothing needs you.')
  else assert.doesNotMatch(nothingNeedsYou(ix0), /^Nothing needs you/)
})

/** the factory plan as a newer server sends it (who on every leaf), with nothing stopped and nothing to check */
function calmWho(over: Record<string, string> = {}): PlanView {
  const p = base()
  p.meta = { ...p.meta, repo: '/home/user/projects/x', autonomy: 'shadow' }
  for (const n of p.nodes) {
    if (n.children.length) continue
    ;(n as PNode & { who: string }).who = over[n.id] ?? (n.kind === 'decision' || n.kind === 'gate' ? 'you' : 'builder')
    if (['blocked', 'review', 'active'].includes(n.eff)) { n.eff = 'done'; n.status = 'done' }
    n.need = undefined
  }
  return p
}

// ---- a task of yours that frees work outranks a review nobody waits on (#3)
test('a your-turn task that frees work is the lead, and says how much it frees', () => {
  const pl = calmWho({ settings: 'you' })
  const idle = pl.nodes.find((n) => n.id === 'tags')!
  idle.eff = 'review'; idle.status = 'review'; idle.pipeline = { stage: 'reviewing' } as never   // a review nobody waits on
  const ix = buildIndex(pl)
  const t = text(lead(ix, 0, 0, { listShown: false }))
  assert.match(t, /^Your turn: /)
  assert.match(t, /Settings screen/)
  assert.doesNotMatch(t, /Nothing needs you/)
})

test('the calm line beside a your-turn task never says "Nothing needs you"', () => {
  const ix = buildIndex(calmWho({ settings: 'you' }))
  assert.equal(needsActive(ix).length, 0)
  const line = nothingNeedsYou(ix)
  assert.doesNotMatch(line, /^Nothing needs you/)
  assert.match(line, /Nothing to check or answer\. 1 task of yours is ready below\./)
  assert.equal(nothingNeedsYou(buildIndex(calmWho({}))), 'Nothing needs you.')
})

// ---- paused (#7)
test('paused: "Workers are paused. Resume to send N." with a Resume action, never a Send', () => {
  const ix = buildIndex(calmWho({}))
  const sent = sendable(ix).length
  assert.ok(sent > 0)
  const n = lead(ix, 0, 0, { paused: true, listShown: false })
  assert.match(text(n), /Workers are paused\. Resume to send \d+ tasks?\./)
  assert.deepEqual([n.action?.kind, n.action?.label], ['resume', 'Resume'])
  const run = lead(ix, 0, 0, { listShown: false })
  assert.notEqual(run.action?.kind, 'resume')
})

// ---- stale: no "within a minute" promise (#8)
test('a quiet factory never promises "within a minute"; a running one may', () => {
  const pl = calmWho({})
  pl.meta.autonomy = 'auto'
  pl.summary.active = 0
  const ix = buildIndex(pl)
  const calm = text(lead(ix, 0, 0, { listShown: false }))
  const quiet = text(lead(ix, 0, 0, { quiet: true, listShown: false }))
  assert.match(calm, /within a minute/)
  assert.doesNotMatch(quiet, /within a minute/)
  assert.match(quiet, /ready for builders/)
})

// ---- liveness copy (#6)
const L = (o: Partial<Liveness>): Liveness => ({ state: 'ok', checked_ts: 1, age_s: 120, error: null, problem: null, ...o })
test('liveness: one clean sentence, joined with ". ", no "; " and no doubled stops', () => {
  const stale = liveLine(L({ state: 'stale', age_s: 3600, problem: { what: 'Nothing has looked at this plan for 1 hour.', waits: 'Nobody is waiting on you. Anything a builder finished since is sitting unchecked.', press: 'Check now' } }))!
  assert.equal(stale.text, 'Nothing has looked at this plan for 1 h.')
  assert.equal(stale.detail, 'Nothing needs you. Anything a builder finished since is sitting unchecked.')
  assert.doesNotMatch(stale.text + stale.detail, /;|\.\.|worker/)
  assert.equal(stale.tone, 'warn'); assert.ok(stale.checkNow)
  const never = liveLine(L({ state: 'never', age_s: null, problem: { what: 'w', waits: 'Nobody is waiting on you. It has simply never run here.', press: 'Check now' } }))!
  assert.equal(never.text, 'Nothing has looked at this plan yet.')
  assert.equal(never.detail, 'Nothing needs you. It has simply never run here.')
  assert.equal(sentences(['One.', 'Two; three', '', null]), 'One. Two; three.')
})

// ---- paused lead (#7)
test('paused: the lead says Workers are paused, Resume to send N, with a Resume action', () => {
  const pl = base()
  for (const n of pl.nodes) if (n.eff !== 'done') { n.need = undefined }
  const ix = buildIndex(pl)
  const free = lead(ix, 0, 0, { paused: true })
  if (/paused/.test(text(free))) {
    assert.match(text(free), /Workers are paused\. Resume to send \d+ tasks?\./)
    assert.equal(free.action?.kind, 'resume')
    assert.equal(free.action?.label, 'Resume')
  }
  const w = workersLine(ix, [], { mode: 'auto', paused: true } as never, 0)
  assert.equal(w!.head, 'Workers paused')
})

// ---- stale: no "within a minute" promise (#8)
test('a quiet factory never promises "within a minute"', () => {
  const pl = base()
  pl.meta.autonomy = 'auto'
  const ix = buildIndex(pl)
  const calm = text(lead(ix, 0, 0, {}))
  const quiet = text(lead(ix, 0, 0, { quiet: true }))
  assert.doesNotMatch(quiet, /within a minute/)
  if (/within a minute/.test(calm)) assert.match(quiet, /ready for builders/)
})

// ---- ready words by who (#8)
test('ready work says who it waits for: only the owner\u2019s turn is "your turn"', () => {
  const pl = calmWho({ settings: 'you', tags: 'agent', widget: 'researcher' })
  const ix = buildIndex(pl)
  const word = (id: string) => readyWord(ix, ix.by.get(id)!)
  assert.equal(word('settings'), 'your turn')
  assert.equal(word('tags'), 'ready for your agent')
  assert.equal(word('widget'), 'ready for a researcher')
  assert.equal(word('sync'), 'ready for builders')
})

// ---- wording (#9)
test('wording: builders, not workers, for code workers; counts once', () => {
  const ix = buildIndex(base())
  const w = workersLine(ix, [{ lane: 'building' } as FItem], { mode: 'shadow', paused: false } as never, 2)!
  assert.equal(w.head, '2 builders working')
  assert.equal(busyWords([{ lane: 'building' }, { lane: 'checking' }, { lane: 'reviewing', needsYou: true }] as FItem[]), '1 building, 1 being checked')
})

// ---- fresh vault (new-project #1)
test('an empty vault is not "loading": loading ends when the first answer arrives', () => {
  assert.equal(plansLoading(false, null), true)
  assert.equal(plansLoading(true, null), false)      // empty list, answered
  assert.equal(plansLoading(false, 'offline'), false)
})

test('a builder task too big to send is the owner\'s to split, and counts', () => {
  const plan = base()
  plan.meta.autonomy = 'auto'; plan.meta.repo = plan.meta.repo || '/tmp/r'
  const leaf = plan.nodes.find((n) => !n.children.length && n.id !== plan.root && n.eff === 'ready' && !n.card)!
  assert.ok(leaf, 'fixture has a ready leaf')
  leaf.ready = true; leaf.who = 'builder'; leaf.waiting_on = []
  leaf.checks = [{ code: 'too-many-files', severity: 'warn', node: leaf.id, msg: 'too big' }]
  const got = needsActive(buildIndex(plan)).find((x) => x.id === leaf.id)
  assert.ok(got, 'listed'); assert.equal(got!.kind, 'split'); assert.equal(got!.cls, 'your_check')
  leaf.who = 'agent'; leaf.fields = { ...leaf.fields, who: ['agent'] }
  assert.equal(needsActive(buildIndex(plan)).find((x) => x.id === leaf.id), undefined, 'agent tasks are never sent, so never too big')
})
