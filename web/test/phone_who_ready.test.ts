import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import * as pt from '../src/plan-text'
const { whoListShown, whoMoreHint } = pt as unknown as { whoListShown: <T>(list: readonly T[], phone: boolean) => T[]; whoMoreHint: (count: number, phone: boolean) => string | null }

const src = (f: string) => readFileSync(resolve(process.cwd(), 'src', f), 'utf8')

test('on a phone every task in a WhoReady group is shown, so the list scrolls', () => {
  const tasks = Array.from({ length: 60 }, (_, i) => `task-${i + 1}`)
  assert.deepEqual(whoListShown(tasks, true), tasks)
  assert.equal(whoMoreHint(tasks.length, true), null)
  assert.equal(whoMoreHint(60, true), null)
})

test('on desktop the group still caps at six and the hint names the outline', () => {
  const tasks = Array.from({ length: 60 }, (_, i) => `task-${i + 1}`)
  assert.deepEqual(whoListShown(tasks, false), tasks.slice(0, 6))
  assert.equal(whoMoreHint(60, false), 'and 54 more. They are all in the outline.')
  assert.deepEqual(whoListShown(tasks.slice(0, 6), false), tasks.slice(0, 6))
  assert.equal(whoMoreHint(6, false), null)
})

test('small groups are unchanged on both layouts', () => {
  assert.deepEqual(whoListShown([], true), [])
  assert.deepEqual(whoListShown([], false), [])
  assert.equal(whoMoreHint(0, true), null)
  assert.equal(whoMoreHint(1, false), null)
  assert.equal(whoMoreHint(7, false), 'and 1 more. They are all in the outline.')
})

test('WhoReady uses the helper and the phone passes phone, the desktop does not', () => {
  const home = src('components/Home.tsx')
  assert.match(home, /whoListShown\(list, phone\)/)
  assert.match(home, /whoMoreHint\(list\.length, phone\)/)
  assert.doesNotMatch(home, /list\.slice\(0, 6\)/)
  assert.doesNotMatch(home, /They are all in the outline\./, 'the wording now comes from the helper')
  assert.match(src('components/Phone.tsx'), /<WhoReady[^>]*phone/)
  const app = src('App.tsx')
  assert.match(app, /<WhoReady ix=\{ix\} onSelect=\{onSelect\} onSend=\{onSend\} previewing=\{previewing\}/)
})
