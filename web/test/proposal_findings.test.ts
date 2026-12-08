import { test } from 'node:test'
import assert from 'node:assert/strict'
import { checkedLine, criticRows } from '../src/proposal-findings'

const cc = (o: Record<string, { warnings: number; errors: number }>) => ({ check_counts: o })

test('the gate’s line lists the warnings left, by check code, in stored order', () => {
  assert.equal(checkedLine(cc({ 'too-big': { warnings: 1, errors: 0 }, 'prose-accept': { warnings: 1, errors: 0 } })),
    'Checked: 2 warnings left: too-big ×1, prose-accept ×1')
  assert.equal(checkedLine(cc({ 'too-big': { warnings: 3, errors: 0 } })), 'Checked: 3 warnings left: too-big ×3')
  assert.equal(checkedLine(cc({ 'too-big': { warnings: 1, errors: 0 } })), 'Checked: 1 warning left: too-big ×1')
})

test('the gate’s line says clean when the stored counts hold nothing', () => {
  assert.equal(checkedLine(cc({})), 'Checked: clean')
  assert.equal(checkedLine(cc({ 'prose-accept': { warnings: 0, errors: 0 } })), 'Checked: clean')
})

test('a proposal with no check_counts shows no line, not “Checked: clean”', () => {
  assert.equal(checkedLine({}), '')
  assert.equal(checkedLine(undefined), '')
  assert.equal(checkedLine(null), '')
  assert.equal(checkedLine({ check_counts: undefined }), '')
})

test('the gate’s line says errors, and both when a draft carries both', () => {
  assert.equal(checkedLine(cc({ 'unknown-value': { warnings: 0, errors: 1 } })), 'Checked: 1 error left: unknown-value ×1')
  assert.equal(checkedLine(cc({ 'unknown-value': { warnings: 0, errors: 1 }, 'too-big': { warnings: 1, errors: 0 }, 'prose-accept': { warnings: 1, errors: 0 } })),
    'Checked: 1 error and 2 warnings left: unknown-value ×1, too-big ×1, prose-accept ×1')
  assert.equal(checkedLine(cc({ 'spans-components': { warnings: 1, errors: 2 } })), 'Checked: 2 errors and 1 warning left: spans-components ×3')
})

test('the critic’s findings come back as short rows, titled where the plan knows the node', () => {
  const titleOf = (id: string): string | null => ({ 'buffer-bound': 'Bound the buffer', root: null } as Record<string, string | null>)[id] ?? null
  assert.deepEqual(criticRows(['buffer-bound', 'root'], titleOf), [{ id: 'buffer-bound', title: 'Bound the buffer' }, { id: 'root', title: 'root' }])
  assert.deepEqual(criticRows(['fresh-node'], (x) => null), [{ id: 'fresh-node', title: 'fresh-node' }])
  assert.deepEqual(criticRows(undefined, titleOf), [])
  assert.deepEqual(criticRows([], titleOf), [])
})

test('a reviewer whose notes could not be applied never reads as clean', () => {
  assert.equal(checkedLine({ check_counts: {}, critic_unapplied: 2 }), 'Checked: no problems found. The reviewer had notes I could not apply')
  assert.equal(checkedLine({ check_counts: {}, critic_error: 'did not apply' }), 'Checked: no problems found. The reviewer had notes I could not apply')
  assert.match(checkedLine({ check_counts: { 'too-big': { warnings: 1, errors: 0 } }, critic_unapplied: 1 }), /too-big ×1\. The reviewer had notes I could not apply$/)
  assert.equal(checkedLine({ check_counts: {}, critic_unapplied: 0, critic_error: '' }), 'Checked: clean')
})
