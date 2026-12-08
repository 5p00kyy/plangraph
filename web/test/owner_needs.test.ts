import { test } from 'node:test'
import assert from 'node:assert/strict'
import { splitByAge } from '../src/owner-needs'
import type { HomeNeed } from '../src/plan-text'

const DAY = 86400
/** a fixed clock in epoch seconds, so the tests never move */
const NOW = 1_700_000_000

let seq = 0
const row = (since: number): HomeNeed => ({ plan: 'p', plan_title: 'P', node: 'n' + seq++, title: 't', word: 'Stopped', bad: true, since })

test('exactly a week old is current; a week and one second is older', () => {
  const week = row(NOW - 7 * DAY)
  const weekPlus = row(NOW - 7 * DAY - 1)
  const { current, older } = splitByAge([week, weekPlus], NOW)
  assert.deepEqual(current.map((r) => r.since), [week.since])
  assert.deepEqual(older.map((r) => r.since), [weekPlus.since])
})

test('seven days is the default cut-off', () => {
  const just = row(NOW - 8 * DAY)
  assert.equal(splitByAge([just], NOW).older.length, 1)
  assert.equal(splitByAge([just], NOW, 9).older.length, 0)
  assert.equal(splitByAge([just], NOW, 8).older.length, 0)   // exactly the cut-off is current
})

test('a row with no usable date counts as current, never hidden', () => {
  const rows = [
    row(0),
    row(undefined as unknown as number),
    row(Number.NaN),
    row('a while ago' as unknown as number),
    row(null as unknown as number),
    row(-10),                                   // a clock skew, not a date: not older
  ]
  const { current, older } = splitByAge(rows, NOW)
  assert.equal(older.length, 0)
  assert.equal(current.length, rows.length)
})

test('a future date is never older', () => {
  const { current, older } = splitByAge([row(NOW + 5 * DAY)], NOW)
  assert.equal(older.length, 0)
  assert.equal(current.length, 1)
})

test('every row lands in exactly one side, in its input order', () => {
  const rows = [row(NOW - 1), row(NOW - 9 * DAY), row(NOW - 2), row(NOW - 30 * DAY)]
  const { current, older } = splitByAge(rows, NOW)
  assert.deepEqual(current.map((r) => r.since), [NOW - 1, NOW - 2])
  assert.deepEqual(older.map((r) => r.since), [NOW - 9 * DAY, NOW - 30 * DAY])
  assert.equal(current.length + older.length, rows.length)
})

test('no rows splits into two empty lists', () => {
  assert.deepEqual(splitByAge([], NOW), { current: [], older: [] })
})
