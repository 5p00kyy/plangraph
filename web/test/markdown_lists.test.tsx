import { test } from 'node:test'
import assert from 'node:assert/strict'
import { renderToStaticMarkup } from 'react-dom/server'
import { createElement } from 'react'
import Markdown from '../src/components/Markdown'

const html = (t: string) => renderToStaticMarkup(createElement(Markdown, { text: t }))

test('Ask your agent answers: a numbered list is a list, not a run-on paragraph', () => {
  const h = html('Three reasons:\n1. It is slow.\n2. It is **big**.\n3. It repeats itself.\n\nWhat I need from you: pick one.')
  assert.match(h, /<ol start="1"><li>It is slow\.<\/li><li>It is <strong>big<\/strong>\.<\/li><li>It repeats itself\.<\/li><\/ol>/)
  assert.match(h, /<p>Three reasons:<\/p>/)
  assert.match(h, /<p>What I need from you: pick one\.<\/p>/)
})

test('bullets still work and a list item continues on an indented line', () => {
  const h = html('- a\n- b\n\n1) first\n   still first\n2) second')
  assert.match(h, /<ul><li>a<\/li><li>b<\/li><\/ul>/)
  assert.match(h, /<li>first still first<\/li><li>second<\/li>/)
})
