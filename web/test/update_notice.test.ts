import { test } from 'node:test'
import assert from 'node:assert/strict'
import { renderToStaticMarkup } from 'react-dom/server'
import { createElement } from 'react'
import { dismissUpdate, dismissedUpdate, updateNotice, UpdateNotice } from '../src/components/StatusLine'
import type { ServerVersion } from '../src/components/StatusLine'

// ---- the notice itself -----------------------------------------------------------------------------------
const srv = (latest?: { version?: string; tag?: string } | null): ServerVersion =>
  ({ version: '0.2.1', build: 'abc', latest })

test('no notice when the server said nothing: check off, offline or already current', () => {
  assert.equal(updateNotice(null, null), null)                       // the fetch failed or has not landed
  assert.equal(updateNotice(srv(undefined), null), null)             // the check is off: no `latest` key
  assert.equal(updateNotice(srv(null), null), null)
  assert.equal(updateNotice(srv({ tag: 'v0.3.0' }), null), null)     // a release without a version says nothing
})

test('a newer release gets the one quiet line, with the version in it', () => {
  assert.equal(updateNotice(srv({ version: '0.3.0', tag: 'v0.3.0' }), null),
    'plangraph 0.3.0 is out: run plangraph update')
})

test('dismissing is per version: that version stays quiet, a newer one asks again', () => {
  assert.equal(updateNotice(srv({ version: '0.3.0' }), '0.3.0'), null)
  assert.equal(updateNotice(srv({ version: '0.3.0' }), '0.2.9'), 'plangraph 0.3.0 is out: run plangraph update')
  assert.equal(updateNotice(srv({ version: '0.3.1' }), '0.3.0'), 'plangraph 0.3.1 is out: run plangraph update')
})

// ---- the dismissal is remembered per version ----------------------------------------------------------------
const withStorage = (fn: () => void) => {
  const store = new Map<string, string>()
  const saved = (globalThis as { localStorage?: unknown }).localStorage
  ;(globalThis as { localStorage?: unknown }).localStorage = {
    getItem: (k: string) => (store.has(k) ? store.get(k)! : null),
    setItem: (k: string, v: string) => { store.set(k, v) },
  }
  try { fn() } finally {
    if (saved === undefined) delete (globalThis as { localStorage?: unknown }).localStorage
    else (globalThis as { localStorage?: unknown }).localStorage = saved
  }
}

test('the dismissed version is stored and read back; clearing storage never throws', () => {
  withStorage(() => {
    assert.equal(dismissedUpdate(), null)
    dismissUpdate('0.3.0')
    assert.equal(dismissedUpdate(), '0.3.0')
    dismissUpdate('0.4.0')
    assert.equal(dismissedUpdate(), '0.4.0')
  })
  const saved = (globalThis as { localStorage?: unknown }).localStorage
  ;(globalThis as { localStorage?: unknown }).localStorage = {
    getItem: () => { throw new Error('storage off') },
    setItem: () => { throw new Error('storage off') },
  }
  try {
    assert.equal(dismissedUpdate(), null)          // a browser that refuses storage: the notice stays
    dismissUpdate('0.3.0')                          // and dismissing it must not throw either
  } finally {
    if (saved === undefined) delete (globalThis as { localStorage?: unknown }).localStorage
    else (globalThis as { localStorage?: unknown }).localStorage = saved
  }
})

// ---- the quiet line as rendered ------------------------------------------------------------------------------
test('the notice renders its sentence and a dismiss button', () => {
  const html = renderToStaticMarkup(createElement(UpdateNotice, {
    text: 'plangraph 0.3.0 is out: run plangraph update', onDismiss: () => {},
  }))
  assert.match(html, /plangraph 0\.3\.0 is out: run plangraph update/)
  assert.match(html, /data-testid="update-notice"/)
  assert.match(html, /data-testid="update-dismiss"[^>]*aria-label="Dismiss"/)
})