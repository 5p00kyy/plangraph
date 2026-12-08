import { test } from 'node:test'
import assert from 'node:assert/strict'
import { centreEnds } from '../src/route-geometry'
import type { Route } from '../src/layout'

const box = (id: string, x: number, y: number, w = 264, h = 78) => ({ id, x, y, w, h, container: false, depth: 1 })

test('an arrow leaves and enters card centres, however ELK spread its ends', () => {
  const s = box('a', 0, 0), t = box('b', 0, 200)
  const r = { source: 'a', target: 'b', count: 1, points: [{ x: 60, y: 78 }, { x: 60, y: 140 }, { x: 190, y: 140 }, { x: 190, y: 200 }] } as unknown as Route
  centreEnds(r, s, t)
  const p = r.points
  assert.equal(p[0].x, 132); assert.equal(p[p.length - 1].x, 132)
  assert.equal(p.length, 2, 'both ends on one centre line: a straight drop, no dogleg')
})

test('a fan-in from two columns meets the target centre', () => {
  const s = box('a', 0, 0), t = box('b', 200, 200, 264)
  const r = { source: 'a', target: 'b', count: 1, points: [{ x: 40, y: 78 }, { x: 40, y: 150 }, { x: 300, y: 150 }, { x: 300, y: 200 }] } as unknown as Route
  centreEnds(r, s, t)
  const p = r.points
  assert.equal(p[0].x, 132); assert.equal(p[p.length - 1].x, 332)
  for (let i = 1; i < p.length; i++) assert.ok(p[i].x === p[i - 1].x || p[i].y === p[i - 1].y, 'segments stay orthogonal')
})

// ---- a finished decision wears "Done" only, and is tall enough for what it shows
import { DONE_H, LEAF_H, PHONE_DONE_EXTRA_H, PHONE_EXTRA_H, cardHeight } from '../src/card-size'
import { showsKindBadge } from '../src/human'

const leaf = (eff: string, extra: object = {}) => ({ children: [], eff, ...extra })

test('a done decision shows no "question" badge: Done is the one status it wears', () => {
  assert.equal(showsKindBadge('decision', 'done', true), false)
  assert.equal(showsKindBadge('decision', 'dropped', true), false)
})

test('a decision still waiting on you keeps its badge, and so do other human kinds', () => {
  for (const eff of ['waiting', 'ready', 'idea', 'blocked']) assert.equal(showsKindBadge('decision', eff, true), true, eff)
  assert.equal(showsKindBadge('gate', 'done', true), true, 'a finished check still says it was yours')
  assert.equal(showsKindBadge('task', 'ready', false), false, 'ordinary tasks never carry one')
})

test('a finished card is tall enough for its title row and its status row (the 42px card sliced both)', () => {
  const TITLE_ROW = 17, STATUS_ROW = 19, PADDING = 16, GAP = 4  // measured on the rendered card at 1500px
  const need = TITLE_ROW + STATUS_ROW + PADDING + GAP
  assert.ok(DONE_H >= need, `DONE_H ${DONE_H} must hold ${need}px of content`)
  assert.equal(cardHeight(leaf('done'), 'RIGHT', false), DONE_H)
  assert.equal(cardHeight(leaf('dropped'), 'DOWN', true), DONE_H + PHONE_DONE_EXTRA_H)
})

test('a done decision is laid out exactly as tall as any other done card, on desktop and phone', () => {
  const t = leaf('done'), q = leaf('done', { kind: 'decision' })
  for (const phone of [false, true]) for (const dir of ['RIGHT', 'DOWN'] as const) assert.equal(cardHeight(q, dir, phone), cardHeight(t, dir, phone))
})

test('open phone cards are taller than desktop ones, so a two-line far-zoom title keeps its status word', () => {
  assert.equal(cardHeight(leaf('ready'), 'RIGHT', false), LEAF_H)
  assert.equal(cardHeight(leaf('ready'), 'RIGHT', true), LEAF_H + PHONE_EXTRA_H)
  assert.equal(cardHeight(leaf('ready', { held: {}, card: 't_1' }), 'RIGHT', true), LEAF_H + PHONE_EXTRA_H + 36)
})
