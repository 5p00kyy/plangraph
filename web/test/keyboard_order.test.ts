import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'

// (run from web/, as npm test does)
// Tab order is DOM order. Checked in a real browser (first stops: skip link, the amber line's action, then the header);
// this guards the structure so a refactor does not quietly put the header first again.
const app = readFileSync(resolve(process.cwd(), 'src/App.tsx'), 'utf8')
const css = readFileSync(resolve(process.cwd(), 'src/styles.css'), 'utf8')
const home = readFileSync(resolve(process.cwd(), 'src/components/Home.tsx'), 'utf8')

test('the render order is skip link, amber line, then the header', () => {
  const render = app.slice(app.indexOf('{phone ? phoneShell : <>'))
  const skip = render.indexOf('data-testid="skip-needs"'), lead = render.indexOf('{leadLine}'), head = render.indexOf('<header className="top">')
  assert.ok(skip > 0 && skip < lead && lead < head, `${skip} ${lead} ${head}`)
})

test('the amber line is drawn under the header and the skip link is hidden until focused', () => {
  assert.match(css, /\.app > \.top \{ order: -3 \}[^\n]*\.app > \.lead \{ order: -1 \}/)
  assert.match(css, /\.skip-link \{[^}]*transform: translateY\(-200%\)/)
  assert.match(css, /\.skip-link:focus[^{]*\{ transform: none/)
})

test('screenshot thumbnails are not tab stops', () => {
  assert.match(home, /className="si-shot" tabIndex=\{-1\}/)
})
