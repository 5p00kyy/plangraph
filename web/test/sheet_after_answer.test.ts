import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { sheetAfterAnswer } from '../src/sheet'

test('answering a question closes its own sheet so Home shows what is now ready', () => {
  assert.equal(sheetAfterAnswer('limit', 'limit'), null)
})

test('a sheet opened for another task meanwhile, or none, is left as it is', () => {
  assert.equal(sheetAfterAnswer('search', 'limit'), 'search')
  assert.equal(sheetAfterAnswer(null, 'limit'), null)
})

test('the first answer asks for the close; changing an answer does not', () => {
  const src = readFileSync(new URL('../../../src/components/Decision.tsx', import.meta.url), 'utf8')
  assert.match(src, /answered \? \{\} : \{ closeSheet: n\.id \}/)
  const app = readFileSync(new URL('../../../src/App.tsx', import.meta.url), 'utf8')
  assert.match(app, /opts\.closeSheet/)
})
