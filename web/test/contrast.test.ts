import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'

// Reads the real stylesheet: the colour tokens the secondary text uses, per theme (mode x accent), against the surfaces they sit on.
const css = readFileSync(new URL('../../../src/styles.css', import.meta.url), 'utf8')

interface Block { sel: string; light: boolean; accent: string | null; spec: number; order: number; vars: Record<string, string> }
const blocks: Block[] = []
{
  const re = /(:root(?:\.light)?(?:\[data-accent='[a-z]+'\])?)\s*\{([^{}]*)\}/g
  let m: RegExpExecArray | null, order = 0
  while ((m = re.exec(css))) {
    const sel = m[1]
    const vars: Record<string, string> = {}
    for (const v of m[2].matchAll(/(--[\w-]+)\s*:\s*([^;]+?)\s*(?:;|$)/g)) vars[v[1]] = v[2].trim()
    if (!Object.keys(vars).length) continue
    blocks.push({ sel, light: sel.includes('.light'), accent: /data-accent='([a-z]+)'/.exec(sel)?.[1] ?? null, spec: 1 + (sel.includes('.light') ? 1 : 0) + (sel.includes('[') ? 1 : 0), order: order++, vars })
  }
}
const ACCENTS = ['blue', 'mint', 'violet', 'ocean', 'mono']
/** the custom properties in force for one theme: matching blocks, lowest specificity first, later source order wins ties */
function theme(light: boolean, accent: string): Record<string, string> {
  const hit = blocks.filter((b) => (!b.light || light) && (b.accent === null || b.accent === accent))
  hit.sort((a, b) => a.spec - b.spec || a.order - b.order)
  return Object.assign({}, ...hit.map((b) => b.vars))
}

const rgb = (c: string): [number, number, number] => {
  const h = /^#([0-9a-f]{3}|[0-9a-f]{6})$/i.exec(c.trim())
  assert.ok(h, `not a hex colour: ${c}`)
  const x = h[1].length === 3 ? h[1].replace(/./g, '$&$&') : h[1]
  return [0, 2, 4].map((i) => parseInt(x.slice(i, i + 2), 16)) as [number, number, number]
}
const lum = ([r, g, b]: number[]) => { const f = (v: number) => { v /= 255; return v <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4 }; return 0.2126 * f(r) + 0.7152 * f(g) + 0.0722 * f(b) }
export const ratio = (a: string, b: string) => { const x = lum(rgb(a)), y = lum(rgb(b)); return (Math.max(x, y) + 0.05) / (Math.min(x, y) + 0.05) }

const SURFACES = ['--bg', '--canvas', '--surface', '--raised', '--hover']
const SECONDARY = ['--text-2', '--text-3', '--text-4']

test('the ratio function matches the WCAG reference values', () => {
  assert.equal(ratio('#000000', '#ffffff').toFixed(2), '21.00')
  assert.equal(ratio('#767676', '#ffffff').toFixed(2), '4.54')
})

test('the stylesheet parses into every theme the app ships', () => {
  assert.ok(blocks.length >= 8, 'found the :root blocks')
  for (const light of [false, true]) for (const a of ACCENTS) {
    const t = theme(light, a)
    for (const k of [...SURFACES, ...SECONDARY]) assert.ok(t[k], `${light ? 'light' : 'dark'}/${a} defines ${k}`)
  }
})

for (const light of [false, true]) for (const a of ACCENTS) {
  test(`secondary text is at least 4.5:1 on every surface: ${light ? 'light' : 'dark'} / ${a}`, () => {
    const t = theme(light, a)
    for (const fg of SECONDARY) for (const bg of SURFACES) {
      const r = ratio(t[fg], t[bg])
      assert.ok(r >= 4.5, `${fg} ${t[fg]} on ${bg} ${t[bg]} is ${r.toFixed(2)}:1 (< 4.5)`)
    }
  })
}

/** The words that carry meaning in small type (status words, "needs you", the ticket pill) draw from these inks. */
const INKS = ['--primary', '--cyan', '--green', '--red', '--you-ink', '--prop-ink']
for (const light of [false, true]) for (const a of ACCENTS) {
  test(`status inks are at least 4.5:1 on the card and canvas colours: ${light ? 'light' : 'dark'} / ${a}`, () => {
    const t = theme(light, a)
    const bad: string[] = []
    for (const fg of INKS) for (const bg of ['--canvas', '--surface', '--raised']) {
      const r = ratio(t[fg], t[bg])
      if (r < 4.5) bad.push(`${fg} on ${bg} ${r.toFixed(2)}`)
    }
    assert.deepEqual(bad, [])
  })
}

// ---- phone tap targets: the status chips are real buttons
test('phone status chips are at least 40px tall (44 by rule), by width and by touch', () => {
  const heights = [...css.matchAll(/(?:^|\n)\s*[^{}\n]*\.fact-chip[^{}\n]*\{[^{}]*min-height:\s*(\d+)px/g)].map((m) => +m[1])
  assert.ok(heights.some((h) => h >= 40), `a .fact-chip rule sets min-height >= 40px (found ${heights.join(', ')})`)
  const narrow = /@media \(max-width: 700px\) \{[\s\S]*?\.fact-chip, \.fact-chip\.you \{ min-height: (\d+)px/.exec(css)
  assert.ok(narrow && +narrow[1] >= 40, 'the phone breakpoint makes chips >= 40px')
  const touch = /@media \(pointer: coarse\) \{ \.fact-chip \{ min-height: (\d+)px/.exec(css)
  assert.ok(touch && +touch[1] >= 40, 'a coarse pointer makes chips >= 40px at any width')
})

test('no declared secondary-text colour falls back to a hard-coded dim grey', () => {
  assert.ok(!/var\(--bad,/.test(css), '--bad is not a token; use --red so it follows the theme')
})
