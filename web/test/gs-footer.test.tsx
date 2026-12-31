import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { renderToStaticMarkup } from 'react-dom/server'
import { createElement } from 'react'
import { GettingStartedView } from '../src/components/GettingStarted'
import type { GettingStarted, GettingStep } from '../src/api'

const step = (id: string, ok: boolean, extra: Partial<GettingStep> = {}): GettingStep =>
  ({ id, title: 'Title ' + id, ok, say: ok ? 'fine' : 'Not there: ' + id, fix: '', action: '', ...extra })
const IDS = ['hermes', 'gateway', 'provider', 'setup', 'git', 'runner']
const doc = (): GettingStarted => ({
  steps: IDS.map((id) => step(id, true)), all_ok: true, dismissed: false, checked_at: 1,
})
const noop = () => {}
const view = (o: { actions?: boolean } = {}) => renderToStaticMarkup(createElement(GettingStartedView, {
  doc: doc(), embedded: false, busy: false, copied: null, onCopy: noop, onRecheck: noop, onSkip: noop,
  onScreen: noop, onMakePlan: noop, onShowAgain: noop, actions: o.actions,
}))

test('the dialog footer is a sibling of the scrolling body, not inside it', () => {
  const src = readFileSync(resolve(process.cwd(), 'src/components/GettingStarted.tsx'), 'utf8')
  const bodyOpen = src.indexOf('<div className="modal-body">')
  assert.ok(bodyOpen >= 0, 'the dialog has a modal-body')
  const bodyClose = src.indexOf('</div>', bodyOpen)
  const footer = src.indexOf('pinned />', bodyClose)
  assert.ok(footer > bodyClose, 'a pinned GsActions footer follows the closed modal-body, so it cannot scroll away')
  assert.ok(src.includes("'gs-actions gs-footer'"), 'the pinned footer carries the gs-footer class')
  assert.ok(!/modal-body[^>]*>[\s\S]{0,400}gs-skip/.test(src), 'Skip is not rendered inside modal-body markup')
})

test('the footer is pinned: the body shrinks and scrolls, the footer does not', () => {
  const css = readFileSync(resolve(process.cwd(), 'src/getting-started.css'), 'utf8')
  const body = css.match(/\.gs-modal \.modal-body\s*\{([^}]*)\}/)
  assert.ok(body, 'the dialog body has its own rule')
  assert.match(body[1], /flex:\s*1/, 'the body takes the space left by head and footer')
  assert.match(body[1], /min-height:\s*0/, 'the body may shrink below its content and scroll')
  assert.match(body[1], /overflow:\s*auto/, 'the steps scroll inside the body')
  const footer = css.match(/\.gs-footer\s*\{([^}]*)\}/)
  assert.ok(footer, 'the pinned footer has its own rule')
  assert.match(footer[1], /flex:\s*none/, 'the footer keeps its height')
  assert.match(footer[1], /background:\s*var\(--raised\)/, 'the footer covers steps scrolling under it')
})

test('actions stay inline by default, and can be held out for the dialog footer', () => {
  assert.match(view(), /data-testid="gs-skip"[^>]*>Skip for now/)
  assert.match(view(), /data-testid="gs-recheck"[^>]*>Check again/)
  const heldOut = view({ actions: false })
  assert.ok(!/gs-skip|gs-recheck|gs-make-plan/.test(heldOut), 'with actions held out, the body alone has no footer buttons')
})
