import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'

// The floating + (52px, right: 16, 12px above the tab bar) sits over the scroll list. A count pill
// right-anchored in a heading therefore lands under the + whenever that heading is scrolled to the
// bottom edge. On a phone the count now sits directly behind the heading words, on the left, like the
// All plans count already does. A short name keeps that position; a long plan title shrinks and
// wraps inside the heading, which keeps 64px on the right, so the count still ends left of the +.
// Fold chevrons keep margin-left: auto, so they stay at the right edge.
const css = readFileSync(resolve(process.cwd(), 'src/styles.css'), 'utf8')
const app = readFileSync(resolve(process.cwd(), 'src/App.tsx'), 'utf8')
const factory = readFileSync(resolve(process.cwd(), 'src/components/PhoneFactory.tsx'), 'utf8')

/** Bodies of every rule whose selector list contains exactly `selector` as one entry. */
const ruleBodies = (selector: string) => {
  const out: string[] = []
  let i = 0
  while (true) {
    const open = css.indexOf('{', i)
    if (open === -1) break
    const close = css.indexOf('}', open)
    if (close === -1) break
    const selectors = css.slice(i, open).replace(/\/\*[\s\S]*?\*\//g, '').split(',').map((s) => s.trim())
    if (selectors.includes(selector)) out.push(css.slice(open + 1, close))
    i = close + 1
  }
  return out
}
const lastBody = (selector: string) => ruleBodies(selector).at(-1) ?? ''
const inPhoneMedia = (selector: string) => {
  const idx = css.lastIndexOf(selector)
  assert.ok(idx !== -1, `${selector} is present`)
  const media = css.lastIndexOf('@media', idx)
  assert.ok(css.slice(media, media + 30).startsWith('@media (max-width: 700px)'), `${selector} sits in a phone media query`)
  // brace-balance from the media block: the selector must appear before the block closes
  let depth = 0
  for (let j = css.indexOf('{', media); j < idx; j++) {
    if (css[j] === '{') depth++
    if (css[j] === '}') depth--
    assert.ok(depth > 0, `${selector} is inside the phone media block, not after it`)
  }
}

test('no summary row keeps a right gutter for the floating +', () => {
  for (const selector of ['.ph-group > summary', '.ph-lane > summary', '.ph-lane-none']) {
    for (const body of ruleBodies(selector)) {
      assert.ok(!/padding-right\s*:/.test(body), `${selector} sets no padding-right`)
    }
  }
})

test('a long Home heading name gives up room before its count', () => {
  // A plan title is user text, so it can fill the heading. The name must shrink
  // and wrap instead of pushing the count to the right edge, where the floating +
  // (left edge 344 at 412px) covers it when the heading is parked at the bottom.
  // The heading therefore keeps 64px on the right (pill right edge 396 - 64 = 332,
  // clear of 344), and the name is a shrinkable flex item. A short name is
  // unaffected: its count still sits directly behind the word.
  const pad = /padding-right:\s*(\d+)px/.exec(lastBody('.ph-sh2'))
  assert.ok(pad && Number(pad[1]) >= 60, '.ph-sh2 keeps at least 60px clear of the right edge')
  inPhoneMedia('.ph-sh2')
  assert.match(lastBody('.ph-sh2 .ph-gname'), /flex:\s*0 1 auto/, 'the long name shrinks instead of pushing the count')
  assert.match(lastBody('.ph-sh2 .ph-gname'), /min-width:\s*0/, 'the long name can shrink below its longest word')
  assert.match(lastBody('.ph-sh2 .ph-gname'), /overflow-wrap:\s*anywhere/, 'the long name wraps')
  assert.match(lastBody('.ph-sh .ph-pill'), /margin-left:\s*0(px)?/, 'the short-heading count still sits behind the word')
})

test('Home heading counts sit behind the heading words, on the left', () => {
  const body = lastBody('.ph-sh .ph-pill')
  assert.match(body, /margin-left:\s*0(px)?/, 'the .ph-sh pill is not pushed right')
  inPhoneMedia('.ph-sh .ph-pill')
  // the same rule covers .ph-sh2; confirm it is a shared rule, not a right-anchored one
  assert.ok(ruleBodies('.ph-sh2 .ph-pill').length > 0, '.ph-sh2 pill rule exists')
  assert.ok(!/margin-left:\s*auto/.test(lastBody('.ph-sh2 .ph-pill')), 'the .ph-sh2 pill is not pushed right')
})

test('plan group headings put the count behind the title and keep the chevron at the right edge', () => {
  assert.match(lastBody('.ph-group > summary .ph-gt'), /flex:\s*0 1 auto/, 'the title no longer grows to push the count right')
  inPhoneMedia('.ph-group > summary .ph-gt')
  assert.match(lastBody('.ph-group > summary .ph-pill'), /margin-left:\s*0(px)?/, 'the group count sits behind the title')
  assert.match(lastBody('.ph-group > summary .ph-gchev'), /margin-left:\s*auto/, 'the group chevron stays at the right edge')
  inPhoneMedia('.ph-group > summary .ph-gchev')
})

test('factory lane headings put the count behind the lane name and keep the chevron at the right edge', () => {
  assert.match(lastBody('.ph-lane-has > summary .ph-pill'), /margin-left:\s*0(px)?/, 'the lane count sits behind the lane name')
  assert.ok(ruleBodies('.ph-lane-has > summary .ph-gchev').some((b) => /margin-left:\s*auto/.test(b)), 'the lane chevron stays at the right edge')
  // empty lanes: the count comes before the quiet nil text, so it too sits behind the name
  const empty = factory.slice(factory.indexOf('ph-lane-none'), factory.indexOf('ph-lane-none') + 400)
  assert.ok(empty.indexOf('.ph-pill') < empty.indexOf('ph-lane-nil'), 'an empty lane shows its count before the nil text')
  assert.ok(!/margin-left:\s*auto/.test(lastBody('.ph-lane-none .ph-pill')), 'the empty-lane count is not pushed right')
})

test('the list can scroll far enough for the last row to clear the floating +', () => {
  // the + occupies 52px starting 12px above the tab bar, so the pad needs at least 64px above
  // the tab bar (plus safe area) before its last row can stand clear of it
  // the last bare `.ph-pad {` rule (child/pseudo rules such as `.ph-pad > ...` do not count)
  const padIdx = css.lastIndexOf('.ph-pad {')
  assert.match(css.slice(padIdx, css.indexOf('}', padIdx)), /padding-bottom:\s*calc\(var\(--tabh[^)]*\) \+ env\(safe-area-inset-bottom\) \+ (6[5-9]|[7-9]\d|\d{3,})px\)/, 'the pad leaves room above the tab bar beyond the + height')
  inPhoneMedia('.ph-pad {')
  assert.match(lastBody('.ph-main'), /scroll-padding-bottom:\s*(1[2-9]\d|[2-9]\d\d)px/, 'scroll padding keeps the last row clear too')
})

test('the + keeps its place and action', () => {
  assert.match(app, /data-testid="new-plan-fab"[^>]*right: 16, bottom: 'calc\(var\(--tabh, 58px\) \+ env\(safe-area-inset-bottom\) \+ 12px\)', width: 52, height: 52/, 'the + is where it was, sized as before')
  assert.match(app, /onClick=\{\(\) => setNewPlanOpen\(true\)\} data-testid="new-plan-fab"/, 'tapping it still opens New plan')
})
