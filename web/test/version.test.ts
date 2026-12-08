import { test } from 'node:test'
import assert from 'node:assert/strict'
import { isStale, servedBuild } from '../src/version'

test('same build is not stale; a different one is', () => {
  assert.equal(isStale('abc', 'abc'), false)
  assert.equal(isStale('abc', 'def'), true)
})

test('an unknown side never nags: dev build, empty or missing served id', () => {
  assert.equal(isStale('dev', 'def'), false)
  assert.equal(isStale('abc', null), false)
  assert.equal(isStale('abc', ''), false)
  assert.equal(isStale('abc', undefined), false)
  assert.equal(isStale('abc', 42), false)
  assert.equal(isStale('', 'def'), false)
})

const reply = (ok: boolean, body: unknown) => (async () => ({ ok, json: async () => body })) as unknown as typeof fetch

test('servedBuild reads {build} and asks without the HTTP cache', async () => {
  let init: RequestInit | undefined
  const get = (async (_u: string, i?: RequestInit) => { init = i; return { ok: true, json: async () => ({ build: 'abc123' }) } }) as unknown as typeof fetch
  assert.equal(await servedBuild(get), 'abc123')
  assert.equal(init?.cache, 'no-store')
})

test('servedBuild gives null when the answer is bad, empty or the request fails', async () => {
  assert.equal(await servedBuild(reply(false, { build: 'x' })), null)
  assert.equal(await servedBuild(reply(true, { build: null })), null)
  assert.equal(await servedBuild(reply(true, {})), null)
  assert.equal(await servedBuild((async () => { throw new Error('offline') }) as unknown as typeof fetch), null)
})
