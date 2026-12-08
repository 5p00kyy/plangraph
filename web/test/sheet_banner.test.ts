import { test } from 'node:test'
import assert from 'node:assert/strict'
import { nextForSheet, type NextStep } from '../src/plan-text'

const step: NextStep = {
  you: true,
  parts: [{ t: 'Your turn, your check: ' }, { t: 'New demo: Shove', id: 'shove' }, { t: '. Do it, then mark it done.' }],
  action: { label: 'Open it', kind: 'open', id: 'shove' },
}
const text = (n: NextStep | null) => (n ? n.parts.map((p) => p.t).join('') : '')

test('no sheet open: the line is unchanged', () => {
  assert.equal(nextForSheet(step, null), step)
})

test("another task's sheet: the line says it is the plan's next step", () => {
  const r = nextForSheet(step, 'mcp-budget')
  assert.ok(r)
  assert.match(text(r), /^Plan's next step: Your turn/)
  assert.equal(r!.action?.id, 'shove')
})

test('the sheet of the task the line names: hidden, not said twice', () => {
  assert.equal(nextForSheet(step, 'shove'), null)
})

test('a line naming no task, with a sheet open: labelled, never hidden', () => {
  const idle: NextStep = { you: false, parts: [{ t: 'Nothing needs you. 4 at work.' }] }
  assert.match(text(nextForSheet(idle, 'mcp-budget')), /^Plan's next step: Nothing needs you/)
})
