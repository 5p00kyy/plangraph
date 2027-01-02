import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import * as phone from '../src/phone'

const css = readFileSync(resolve(process.cwd(), 'src/styles.css'), 'utf8')
const map = readFileSync(resolve(process.cwd(), 'src/components/Map.tsx'), 'utf8')

// Namespace import on purpose: on the old code the module still builds, and
// this test then fails on the missing decision instead of on an import.
const graphPanHint = (phone as unknown as Record<string, unknown>).graphPanHint as
  ((p: boolean, v: { x: number; k: number; w: number }, e: { x0: number; x1: number } | null) => boolean) | undefined

test('graphPanHint shows only on a phone when content runs past an edge', () => {
  assert.equal(typeof graphPanHint, 'function', 'phone.ts decides whether the hint shows')
  const hint = graphPanHint!
  // A 1900px scene fitted at a readable size on a 412px phone: both edges cut.
  assert.equal(hint(true, { x: -200, k: 0.46, w: 412 }, { x0: 0, x1: 1900 }), true)
  // Only the right edge cut, and only the left edge cut, both count.
  assert.equal(hint(true, { x: 0, k: 1, w: 412 }, { x0: 0, x1: 500 }), true)
  assert.equal(hint(true, { x: -50, k: 1, w: 412 }, { x0: 0, x1: 300 }), true)
  // Everything on screen: no hint, however wide the viewport.
  assert.equal(hint(true, { x: 0, k: 1, w: 412 }, { x0: 0, x1: 412 }), false)
  assert.equal(hint(true, { x: 10, k: 0.5, w: 412 }, { x0: 0, x1: 700 }), false)
  // Desktop never shows it, even with content past the edge.
  assert.equal(hint(false, { x: -200, k: 0.46, w: 1280 }, { x0: 0, x1: 1900 }), false)
  // No layout yet: nothing is known to be cut.
  assert.equal(hint(true, { x: 0, k: 1, w: 0 }, { x0: 0, x1: 1900 }), false)
  assert.equal(hint(true, { x: 0, k: 1, w: 412 }, null), false)
})

test('the hint is rendered beside the graph, only when graphPanHint says so', () => {
  assert.match(map, /import \{[^}]*graphPanHint[^}]*\} from '\.\.\/phone'/, 'Map uses the shared decision')
  assert.match(map, /graphPanHint\(phone, \{ x: view\.x, k: view\.k, w: view\.w \},[\s\S]*?\)/, 'the decision reads the live view')
  assert.match(map, /data-testid="graph-pan-hint"/)
  assert.match(map, /Drag sideways to see the rest/, 'plain words for the sideways move')
  // The hint sits inside the map, over its right edge, not over the map tools.
  const hintAt = map.indexOf('data-testid="graph-pan-hint"')
  assert.ok(hintAt > map.indexOf('className="stage-mask"') && hintAt < map.indexOf('className="map-tools"'), 'hint is beside the stage, before the tools')
})

test('the hint is phone-only CSS, so a desktop layout cannot pick it up', () => {
  const phoneBlock = css.match(/@media \(max-width: 700px\) \{[\s\S]*?\.graph-pan-hint \{([^}]*)\}/)
  assert.ok(phoneBlock, 'the hint is styled inside a phone media query')
  assert.match(phoneBlock[1], /position:\s*absolute/, 'it floats beside the graph')
  assert.match(phoneBlock[1], /right:\s*10px/, 'it sits at the right edge, where content is cut')
  assert.doesNotMatch(css, /^\.graph-pan-hint/m, 'no unguarded desktop rule for the hint')
})
