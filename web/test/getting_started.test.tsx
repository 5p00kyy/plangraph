import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { renderToStaticMarkup } from 'react-dom/server'
import { createElement } from 'react'
import { newer, offerFor, recheckAfter, shouldAutoOpen, tickedWord } from '../src/getting-started'
import { GatewayDown } from '../src/components/Settings'
import { GettingStartedView } from '../src/components/GettingStarted'
import type { GettingStarted, GettingStep } from '../src/api'

const step = (id: string, ok: boolean, extra: Partial<GettingStep> = {}): GettingStep =>
  ({ id, title: 'Title ' + id, ok, say: ok ? 'fine' : 'Not there: ' + id, fix: '', action: '', ...extra })
const IDS = ['hermes', 'gateway', 'provider', 'setup', 'git', 'runner']
const doc = (over: Partial<GettingStarted> = {}, ...bad: [string, Partial<GettingStep>][]): GettingStarted => {
  const steps = IDS.map((id) => { const b = bad.find(([i]) => i === id); return b ? step(id, false, b[1]) : step(id, true) })
  return { steps, all_ok: !bad.length, dismissed: false, checked_at: 1, ...over }
}
const noop = () => {}
const view = (d: GettingStarted, o: { embedded?: boolean; busy?: boolean; copied?: string | null } = {}) => renderToStaticMarkup(createElement(GettingStartedView, {
  doc: d, embedded: !!o.embedded, busy: !!o.busy, copied: o.copied ?? null, onCopy: noop, onRecheck: noop, onSkip: noop, onScreen: noop, onMakePlan: noop, onShowAgain: noop,
}))

test('every step shows its title; a ticked one shows a tick, an unticked one an empty circle', () => {
  const h = view(doc({}, ['gateway', { fix: 'hermes gateway install' }]))
  for (const id of IDS) assert.match(h, new RegExp('data-testid="gs-step-' + id + '"'))
  assert.equal((h.match(/data-ok="true"/g) ?? []).length, 5)
  assert.equal((h.match(/data-ok="false"/g) ?? []).length, 1)
  assert.equal((h.match(/lucide-circle-check/g) ?? []).length, 5)
  assert.equal((h.match(/lucide-circle(?!-)/g) ?? []).length, 1)
  assert.match(h, /5 of 6 done/)
})

test('an unticked step shows its one sentence and the exact command with a copy button', () => {
  const h = view(doc({}, ['git', { fix: 'git config --global user.name "Your Name" && git config --global user.email "you@example.com"' }]))
  assert.match(h, /Not there: git/)
  assert.match(h, /<code[^>]*>git config --global user\.name &quot;Your Name&quot;/)
  assert.match(h, /data-testid="gs-copy-git"[^>]*aria-label="Copy the command"/)
  assert.ok(!/gs-copy-hermes/.test(h), 'a ticked step has no command')
})

test('a step the app can do itself shows a button, not a command', () => {
  const h = view(doc({}, ['provider', { action: 'settings:agent' }]))
  assert.match(h, /data-testid="gs-open-provider"/)
  assert.ok(!/gs-copy-provider/.test(h))
  assert.deepEqual(offerFor(step('provider', false, { action: 'settings:agent' })), { kind: 'screen', screen: 'agent', label: 'Add a model provider' })
  assert.deepEqual(offerFor(step('provider', false, { action: 'settings:agent:add' })), { kind: 'screen', screen: 'agent:add', label: 'Add a model provider' })
  assert.deepEqual(offerFor(step('setup', false, { action: 'settings:agent:add' })), { kind: 'screen', screen: 'agent:add', label: 'Add a model first' })
  assert.deepEqual(offerFor(step('git', false, { fix: 'x' })), { kind: 'command', command: 'x' })
  assert.deepEqual(offerFor(step('git', true, { fix: 'x' })), { kind: 'none' })
  assert.deepEqual(offerFor(step('runner', false)), { kind: 'none' })
})

test('with everything ticked there is a primary Make your first plan button; with a gap there is not', () => {
  const done = view(doc())
  assert.match(done, /<button[^>]*class="btn primary"[^>]*data-testid="gs-make-plan"[^>]*>Make your first plan<\/button>/)
  assert.ok(!/gs-make-plan/.test(view(doc({}, ['hermes', { fix: 'curl' }]))))
})

test('Check again is always there, Skip for now only in the first-run panel', () => {
  assert.match(view(doc()), /data-testid="gs-recheck"[^>]*>Check again/)
  assert.match(view(doc()), /data-testid="gs-skip"[^>]*>Skip for now/)
  assert.ok(!/gs-skip/.test(view(doc(), { embedded: true })))
  assert.match(view(doc()), /stays under Settings &gt; Getting started/)
  assert.match(view(doc(), { busy: true }), /data-testid="gs-recheck"[^>]*disabled/)
})

test('in Settings a skipped panel says so and offers to show it on start again', () => {
  assert.match(view(doc({ dismissed: true }), { embedded: true }), /data-testid="gs-show-again"/)
  assert.ok(!/gs-show-again/.test(view(doc({ dismissed: false }), { embedded: true })))
  assert.ok(!/gs-show-again/.test(view(doc({ dismissed: true }))))
})

test('the copy button says Copied once the text is on the clipboard', () => {
  assert.match(view(doc({}, ['git', { fix: 'git x' }]), { copied: 'git' }), /data-testid="gs-copy-git"[^>]*aria-label="Copied"/)
})

test('it opens on its own only when not skipped and there is something to do', () => {
  assert.equal(shouldAutoOpen(null, 0), false)
  assert.equal(shouldAutoOpen(doc({}, ['gateway', {}]), 3), true, 'a gap')
  assert.equal(shouldAutoOpen(doc(), 0), true, 'all ticked, nothing made yet')
  assert.equal(shouldAutoOpen(doc(), 2), false, 'all ticked and plans exist')
  assert.equal(shouldAutoOpen(doc({ dismissed: true }, ['gateway', {}]), 0), false, 'skipped')
  assert.equal(tickedWord(doc({}, ['gateway', {}]).steps), '5 of 6')
})

test('skipping is saved in plangraph settings, never only in this browser', () => {
  const src = readFileSync(resolve(process.cwd(), 'src/components/GettingStarted.tsx'), 'utf8')
  const api = readFileSync(resolve(process.cwd(), 'src/api.ts'), 'utf8')
  assert.ok(!/localStorage/.test(src), 'no localStorage in the panel')
  assert.match(api, /ui\.getting_started_dismissed/)
  assert.match(src, /setGettingStartedDismissed\(true\)/)
})

test('the panel is reachable from Settings and from the app shell', () => {
  const st = readFileSync(resolve(process.cwd(), 'src/components/Settings.tsx'), 'utf8')
  const app = readFileSync(resolve(process.cwd(), 'src/App.tsx'), 'utf8')
  assert.match(st, /id: 'start', label: 'Getting started'/)
  assert.match(st, /<GettingStarted embedded/)
  assert.match(app, /shouldAutoOpen/)
  assert.match(app, /<GettingStarted /)
})

test('the panel stays plain: no accent bars, glows, gradients, emoji or tour bubbles in its styles or markup', () => {
  const css = readFileSync(resolve(process.cwd(), 'src/getting-started.css'), 'utf8')
  assert.ok(css.includes('.gs-'), 'the stylesheet is the panel\'s')
  assert.ok(!/border-left|border-inline-start|gradient|box-shadow|text-shadow|filter:\s*drop-shadow|animation|@keyframes/i.test(css), css)
  assert.ok(!/border-radius:\s*(999|9999|50%)/.test(css.replace(/\.gs-mark[^}]*}/g, '')), 'no pill chips')
  const tsx = readFileSync(resolve(process.cwd(), 'src/components/GettingStarted.tsx'), 'utf8')
  assert.ok(!/\p{Extended_Pictographic}/u.test(tsx + css), 'no emoji')
  assert.ok(!/Let.s get|Welcome|Awesome|Congrat|🎉|confetti|sparkle|Popover|tour/i.test(tsx))
})

test('the checklist opens by itself on a fresh host, but never on top of Settings', () => {
  const d = doc({}, ['provider', { action: 'settings:agent:add' }])
  assert.equal(shouldAutoOpen(d, 0), true)
  assert.equal(shouldAutoOpen(d, 0, true), false, '#/settings/start already shows the list')
  assert.equal(shouldAutoOpen(doc({ dismissed: true }, ['git', {}]), 0), false)
  assert.equal(shouldAutoOpen(doc(), 3), false, 'a set-up host with plans has nothing to be told')
})

test('a quick answer is replaced by the full check, and never replaces it', () => {
  const quick = doc({ quick: true }, ['gateway', { fix: 'hermes gateway install' }])
  const full = doc({ quick: false }, ['gateway', { fix: 'hermes gateway start' }])
  assert.equal(newer(null, quick), quick)
  assert.equal(newer(quick, full), full)
  assert.equal(newer(full, quick), full)
})

test('while only the quick answer is in, the panel says it is still checking', () => {
  const html = view(doc({ quick: true }, ['gateway', { fix: 'hermes gateway install' }]))
  assert.match(html, /gs-checking/)
  assert.doesNotMatch(view(doc()), /gs-checking/)
})

test('a gateway step that is only starting is looked at again by itself; a stalled or finished one is not', () => {
  const starting = doc({ quick: false }, ['gateway', { say: 'The Hermes gateway is starting.', fix: '', retry: 4 }])
  assert.equal(recheckAfter(starting), 4000)
  assert.equal(recheckAfter({ ...starting, quick: true }), null, 'a quick read is replaced by the full one anyway')
  assert.equal(recheckAfter(doc({ quick: false }, ['gateway', { fix: 'hermes gateway restart' }])), null)
  assert.equal(recheckAfter(doc({ quick: false })), null)
  assert.equal(recheckAfter(null), null)
  const h = view(starting)
  assert.match(h, /gateway is starting/)
  assert.ok(!/gs-copy-gateway/.test(h), 'no command while it is starting')
})

test('the hosted form says the gateway is starting, with no install command and a Check now button', () => {
  const h = renderToStaticMarkup(createElement(GatewayDown, { gw: { up: false, starting: true, retry: 4, fix: '', say: 'The Hermes gateway is starting. That can take a minute.' }, onRecheck: noop }))
  assert.match(h, /data-testid="st-gateway-starting"/)
  assert.match(h, /is starting/)
  assert.ok(!/<code/.test(h) && !/isn&#x27;t running|isn't running/.test(h))
  assert.match(h, /data-testid="st-gateway-recheck"/)
  const down = renderToStaticMarkup(createElement(GatewayDown, { gw: { up: false, say: "The Hermes gateway isn't running.", fix: 'hermes gateway install' }, onRecheck: noop }))
  assert.match(down, /<code>hermes gateway install<\/code>/)
})
