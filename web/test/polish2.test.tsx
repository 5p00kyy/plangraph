import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { renderToStaticMarkup } from 'react-dom/server'
import { createElement } from 'react'
import { ExampleBanner } from '../src/components/ui'
import { helpWithCode } from '../src/components/Settings'
import { ACCENTS } from '../src/components/ThemeMenu'

const src = (f: string) => readFileSync(resolve(process.cwd(), 'src', f), 'utf8')

test('every More menu row has an icon, so no title lands in the icon column and overprints its hint', () => {
  const app = src('App.tsx')
  const menu = app.slice(app.indexOf('<MoreMenu'), app.indexOf('/>', app.indexOf('items={[')))
  const rows = menu.split(/\{ id: '/).slice(1)
  assert.ok(rows.length >= 5, 'found the rows')
  for (const r of rows) assert.match(r, /icon: '/, `row ${r.slice(0, 12)} has an icon`)
  assert.match(src('components/MoreMenu.tsx'), /\? <I size=\{14\} \/> : <span aria-hidden \/>/, 'a row without one still reserves the column')
})

test('the More menu hints and the theme names are plain words', () => {
  const app = src('App.tsx')
  assert.ok(!/stop the line|trust:/.test(app), 'no factory slang in a menu hint')
  assert.ok(!/hint: '\?'/.test(app), 'no bare "?" as a hint')
  assert.deepEqual(ACCENTS.map((a) => a.label).filter((l) => /hermes|agent name/i.test(l)), [], 'no product or agent names as colour names')
  assert.equal(ACCENTS.find((a) => a.id === 'mint')?.label, 'Mint', 'the default theme is called Mint')
})

test('the example banner reaches the phone: This plan renders it and App hands it a way to start a plan', () => {
  assert.match(src('components/Phone.tsx'), /<ExampleBanner example=\{plan\.meta\.example\}/)
  assert.match(src('App.tsx'), /onMakePlan: \(\) => setNewPlanOpen\(true\)/)
  const h = renderToStaticMarkup(createElement(ExampleBanner, { example: true, onNew: () => {} }))
  assert.match(h, /This is an example plan/)
  assert.match(h, /Make your own plan/)
  assert.equal(renderToStaticMarkup(createElement(ExampleBanner, { example: undefined, onNew: () => {} })), '')
})

test('setting help written with `backticks` shows as code, not as stray backticks', () => {
  const h = renderToStaticMarkup(createElement('p', null, helpWithCode('Any file with `type: plan` at the top is a plan.')))
  assert.equal(h, '<p>Any file with <code>type: plan</code> at the top is a plan.</p>')
  assert.equal(renderToStaticMarkup(createElement('p', null, helpWithCode('no code here'))), '<p>no code here</p>')
})

test('a profile that does not exist yet is not shown as a red fault before the first Apply', () => {
  const st = src('components/Settings.tsx')
  assert.match(st, /const fresh = !r\.exists && !!r\.profile/)
  assert.match(st, /r\.ok \|\| noProvider \|\| fresh \? '' : 'bad'/)
  assert.match(st, /new: created when you apply/)
})

test('no private paths or addresses in the shipped UI source (tests/test_no_owner_traces.py covers the names)', () => {
  const files = ['styles.css', 'components/NewPlan.tsx', 'components/Floor.tsx', 'components/Guide.tsx', 'components/Home.tsx', 'components/Phone.tsx', 'App.tsx']
  for (const f of files) assert.ok(!new RegExp('\\b192\\.' + '168\\.|/ro' + 'ot/', 'i').test(src(f)), `${f} is clean`)
})
