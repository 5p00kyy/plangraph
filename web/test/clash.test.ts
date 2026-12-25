import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { CLASH_TITLE, OLD_CLASH_BODY, OLD_CLASH_TITLE, clashBody, clashToast } from '../src/clash'

// The shared-plan sentence plangraph/service.py sends in a 409 detail.
const SENTENCE = 'Ship the export button changed since you read it: its description is now "Exports the plan to CSV". Nothing was saved. Look at it, then send your change again if you still want it.'

test('a 409 that names the task and what changed is shown as the toast body under the clash title', () => {
  assert.deepEqual(clashToast(SENTENCE), { title: CLASH_TITLE, body: SENTENCE })
  assert.equal(CLASH_TITLE, 'Not saved: someone changed this first')
})

test('the old sentence or no text keeps today\'s toast so a plain plan reads as before', () => {
  const today = { title: OLD_CLASH_TITLE, body: OLD_CLASH_BODY }
  assert.deepEqual(clashToast('Changed on disk since you read it: PLAN.md. Re-read and retry.'), today)
  assert.deepEqual(clashToast(''), today)
  assert.deepEqual(clashToast('   \n '), today)
  assert.deepEqual(clashToast(undefined), today)
  assert.deepEqual(clashToast(null), today)
  assert.equal(OLD_CLASH_TITLE, 'Changed on disk, reloaded')
  assert.equal(OLD_CLASH_BODY, 'Someone else edited the plan. Your change was not written; try again.')
})

test('a sentence carrying a long field value arrives whole, retry hint included', () => {
  const value = ('a long description of the export button ' + 'word '.repeat(30)).slice(0, 120)
  assert.equal(value.length, 120)
  const sentence = `Ship the export button changed since you read it: its description is now "${value}". Nothing was saved. Look at it, then send your change again if you still want it.`
  assert.ok(sentence.length > 250, `sentence is ${sentence.length} chars`)
  const { title, body } = clashToast(sentence)
  assert.equal(title, CLASH_TITLE)
  assert.equal(body, sentence)
  assert.ok(body.includes('Nothing was saved.'))
  assert.ok(body.endsWith('if you still want it.'))
  // a long unbroken value is kept too; the toast scrolls rather than cutting the sentence
  const solid = 'Task changed since you read it: its description is now "' + 'x'.repeat(5000) + '". Nothing was saved.'
  assert.equal(clashToast(solid).body, solid)
})

test('newlines and runs of spaces in the sentence fold to one line', () => {
  assert.equal(clashBody('  Task\r\n  changed\tsince   you read it  '), 'Task changed since you read it')
  const { body } = clashToast('Task changed since you read it: its description is now "line one\nline two". Nothing was saved.')
  assert.equal(body, 'Task changed since you read it: its description is now "line one line two". Nothing was saved.')
})

test('text from the plan is kept as literal text, never markup or entities', () => {
  const evil = 'Task <b>bold</b> changed since you read it: its description is now "<img src=x onerror=alert(1)>&amp;<script>alert(2)</script>". Nothing was saved.'
  const { body } = clashToast(evil)
  assert.equal(body, evil)
  assert.ok(body.includes('<img src=x onerror=alert(1)>'))
  assert.ok(!body.includes('&lt;'))
})

test('applyNow on a 409 shows clashToast(message) and still reloads; the toast body is a text child', () => {
  const app = readFileSync(resolve(process.cwd(), 'src/App.tsx'), 'utf8')
  const branch = app.split('\n').find((l) => l.includes('e.status === 409')) ?? ''
  assert.match(branch, /toast\(\{ kind: 'warn', \.\.\.clashToast\(e\.message\) \}\)/)
  assert.match(branch, /await loadPlan\(path\)/)
  assert.ok(!branch.includes('Changed on disk, reloaded'))
  assert.ok(!app.includes('dangerouslySetInnerHTML'), 'the app never sets HTML')
  const toasts = readFileSync(resolve(process.cwd(), 'src/components/Toasts.tsx'), 'utf8')
  assert.match(toasts, /\{t\.body && <div className="t-body">\{t\.body\}<\/div>\}/)
  assert.ok(!toasts.includes('dangerouslySetInnerHTML'))
})
