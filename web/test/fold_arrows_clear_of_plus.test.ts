import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'

// (run from web/, as npm test does)
// On a 412px phone the floating New plan + sits at right: 16px, width 52px,
// so it covers x 344-396, y 718-770. A plan group or factory lane heading
// scrolled to the bottom edge put its fold arrow at 369-387 and its count
// at 327-359, under the +: a tap meant for the fold opened New plan.
// The heading must keep its count and arrow left of the + only while it is
// in the + zone. Everywhere else the count and arrow stay where they were
// (12px heading padding), or the heading looks shifted at normal scroll.
const css = readFileSync(resolve(process.cwd(), 'src/styles.css'), 'utf8')
const app = readFileSync(resolve(process.cwd(), 'src/App.tsx'), 'utf8')
const phone = readFileSync(resolve(process.cwd(), 'src/components/Phone.tsx'), 'utf8')
const fabClear = readFileSync(resolve(process.cwd(), 'src/phone.ts'), 'utf8')
// Load the real function from its source, not a copy: on code without it
// this fails as a test, not as a build error.
const loadInFabZone = () => {
  const m = fabClear.match(/export function inFabZone\(heading: RectLike, fab: RectLike \| null\): boolean \{([\s\S]*?)\n\}/)
  assert.ok(m, 'inFabZone is defined in src/phone.ts')
  return new Function(`return function inFabZone(heading, fab) {${m[1]} }`)() as (h: { top: number; bottom: number; left: number; right: number }, f: { top: number; bottom: number; left: number; right: number } | null) => boolean
}

const FAB = { top: 718, bottom: 770, left: 344, right: 396 }

test('inFabZone only when the heading overlaps the + vertically and reaches its x', () => {
  const inFabZone = loadInFabZone()
  // Parked at the bottom edge: the reported case.
  assert.equal(inFabZone({ top: 718, bottom: 770, left: 13, right: 399 }, FAB), true)
  // Partial overlap at either edge of the + still covers the arrow.
  assert.equal(inFabZone({ top: 700, bottom: 730, left: 13, right: 399 }, FAB), true)
  assert.equal(inFabZone({ top: 760, bottom: 800, left: 13, right: 399 }, FAB), true)
  // Normal scrolling: fully above or below the +, no reserve.
  assert.equal(inFabZone({ top: 100, bottom: 152, left: 13, right: 399 }, FAB), false)
  assert.equal(inFabZone({ top: 780, bottom: 832, left: 13, right: 399 }, FAB), false)
  // A heading that ends left of the + cannot be covered by it.
  assert.equal(inFabZone({ top: 718, bottom: 770, left: 13, right: 300 }, FAB), false)
  // No + (desktop): the caller passes null and nothing clears.
  assert.equal(inFabZone({ top: 718, bottom: 770, left: 13, right: 399 }, null), false)
})

test('the reserve is conditional, phone-only, and not applied to .ph-small', () => {
  // No unconditional rule may carry the reserve: that moved every heading
  // at every scroll, which the fault says must not change.
  assert.doesNotMatch(css, /\.ph-group > summary\s*\{[^}]*padding-right:\s*76px/)
  assert.doesNotMatch(css, /\.ph-lane > summary\s*\{[^}]*padding-right:\s*76px/)
  assert.doesNotMatch(css, /\.ph-lane-none\s*\{[^}]*padding-right:\s*76px/)
  // The reserve lives only on .fab-clear headings, inside the phone media
  // query, for plan groups and factory lanes (including empty lanes).
  const block = css.match(/@media \(max-width: 700px\) \{[\s\S]*?\.fab-clear[^{]*\{([^}]*)\}/)
  assert.ok(block, 'a .fab-clear rule exists in a phone media block')
  const padding = Number((block[1].match(/padding-right:\s*(\d+)px/) || [])[1])
  assert.ok(padding >= 68, `padding-right ${padding}px must clear the + (right 16px + 52px wide)`)
  assert.match(block[0], /\.ph-group > summary\.fab-clear/)
  assert.match(block[0], /\.ph-lane > summary\.fab-clear/)
  assert.match(block[0], /\.ph-lane-none\.fab-clear/)
  // .ph-small was never named by the fault and was never seen rendered:
  // it gets no reserve at all.
  assert.doesNotMatch(css, /\.ph-small[^\n]*fab-clear/)
  // The hook toggles the class from measured rects, not from scroll depth.
  assert.match(phone, /inFabZone\(/)
  assert.match(phone, /classList\.toggle\('fab-clear'/)
  assert.match(phone, /getBoundingClientRect\(\)/)
  assert.match(fabClear, /export function inFabZone/)
})

test('the + and count order are unchanged', () => {
  assert.match(app, /right: 16, bottom: 'calc\(var\(--tabh, 58px\)/)
  assert.match(app, /width: 52, height: 52/)
  assert.match(app, /onClick=\{\(\) => setNewPlanOpen\(true\)\} data-testid="new-plan-fab"/)
  assert.match(phone, /<span className="ph-pill num">\{count\}<\/span>\}?\s*<ChevronRight size=\{18\} className="ph-gchev"/)
  const phoneFactory = readFileSync(resolve(process.cwd(), 'src/components/PhoneFactory.tsx'), 'utf8')
  assert.match(phoneFactory, /<span className="ph-pill num">\{n\}<\/span><ChevronRight size=\{18\} className="ph-gchev"/)
})
