import { test } from 'node:test'
import assert from 'node:assert/strict'
import { NO_PICK, rowValue, switchRows } from '../src/components/Palette'
import type { PlanListItem } from '../src/types'

const P = (path: string, title: string, extra: Partial<PlanListItem> = {}): PlanListItem =>
  ({ path, title, mtime: 0, ...extra })

test('the plan you are in is first and tagged current', () => {
  const plans = [P('Projects/a/Plan.md', 'A'), P('Projects/b/Plan.md', 'B'), P('Projects/c/Plan.md', 'C')]
  const rows = switchRows(plans, 'Projects/b/Plan.md', false)
  assert.deepEqual(rows.map((r) => r.path), ['Projects/b/Plan.md', 'Projects/a/Plan.md', 'Projects/c/Plan.md'])
  assert.deepEqual(rows.map((r) => r.current), [true, false, false])
  assert.equal(rows[0].sub, 'current')
})

test('the current tag keeps the done count', () => {
  const rows = switchRows([P('a', 'A', { done: 2, leaves: 5 })], 'a', false)
  assert.equal(rows[0].sub, 'current · 2/5 done')
  assert.equal(rows[0].current, true)
})

test('a current replaced plan reads current and replaced', () => {
  const rows = switchRows([P('old', 'Old', { superseded_by: 'new' }), P('new', 'New')], 'old', true)
  assert.equal(rows[0].path, 'old')
  assert.equal(rows[0].sub, 'current · replaced')
})

test('replaced plans stay hidden unless asked for', () => {
  const plans = [P('a', 'A'), P('old', 'Old', { superseded_by: 'a' })]
  assert.deepEqual(switchRows(plans, 'a', false).map((r) => r.path), ['a'])
  assert.deepEqual(switchRows(plans, 'a', true).map((r) => r.path), ['a', 'old'])
})

test('a current plan that is already first stays first', () => {
  const rows = switchRows([P('a', 'A'), P('b', 'B')], 'a', false)
  assert.deepEqual(rows.map((r) => r.path), ['a', 'b'])
})

test('a current plan missing from the list: original order, no crash', () => {
  const rows = switchRows([P('a', 'A')], 'zzz', false)
  assert.deepEqual(rows.map((r) => r.path), ['a'])
  assert.deepEqual(rows.map((r) => r.current), [false])
})

test('other rows keep their plain meta', () => {
  const rows = switchRows([P('a', 'A', { done: 1, leaves: 4 }), P('old', 'Old', { superseded_by: 'a' })], 'a', true)
  assert.equal(rows.find((r) => r.path === 'old')?.sub, 'replaced')
  const noCount = switchRows([P('b', 'B')], 'a', false)
  assert.equal(noCount[0].sub, '')
})

test('on open no row reads as selected: the start value is non-empty and matches no row', () => {
  // cmdk auto-selects the first visible row whenever <Command value> is empty, so the start value
  // must be non-empty; and it must not equal any row's value, or that row would open highlighted.
  assert.ok(NO_PICK.length > 0, 'an empty start value makes cmdk auto-select the first row')
  const plans = [P('a', 'A'), P('b', 'B', { done: 1, leaves: 3 }), P('old', 'Old', { superseded_by: 'a' })]
  const values = [...switchRows(plans, 'b', true).map(rowValue), 'new plan']
  for (const v of values) assert.notEqual(v, NO_PICK)
})
