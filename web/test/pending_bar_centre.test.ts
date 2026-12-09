import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'

// (run from web/, as npm test does)
// #21: the pending "Answered ... Apply" bar is a framer-motion element whose slide-in sets `transform`, which replaced
// a CSS translateX(-50%). The bar then started at the map's centre and ran over the open sheet's Decide button.
// Checked in a real browser at 1100 px: before, elementFromPoint at Decide hit .pending; after, Decide.
const css = readFileSync(resolve(process.cwd(), 'src/styles.css'), 'utf8')
const app = readFileSync(resolve(process.cwd(), 'src/App.tsx'), 'utf8')

test('the pending bar is centred without transform, because its animation owns transform', () => {
  const rule = (css.match(/\n\.pending \{([^}]*)\}/) || [])[1] || ''
  assert.ok(rule, 'the .pending rule exists')
  assert.doesNotMatch(rule, /transform/)
  assert.match(rule, /left: 20px; right: 20px; margin: 0 auto/)
  assert.match(app, /<motion\.div className="pending"[^>]*animate=\{\{ y: 0/, 'still animated by framer-motion (why the rule above matters)')
})
