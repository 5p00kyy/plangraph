import { test } from 'node:test'
import assert from 'node:assert/strict'
import { defaultHosted, hostedBlocked, hostedChoices, pickable, signInOnly, usable, type Provider } from '../src/providers'

const p = (id: string, over: Partial<Provider> = {}): Provider => ({ id, name: id, models: ['m'], ready: false, local: false, url: '', source: '', user: false, ...over })
const catalogue: Provider[] = [p('openrouter'), p('anthropic'), p('deepseek', { ready: true }), p('lab', { user: true, ready: true, local: true, url: 'http://10.0.0.5:8080/v1' }),
  ...Array.from({ length: 46 }, (_, i) => p('other' + i))]

test('the catalogue has 50 entries but only keyed or user-defined ones are usable', () => {
  assert.equal(catalogue.length, 50)
  assert.deepEqual(usable(catalogue).map((x) => x.id), ['deepseek', 'lab'])
})

test('a job picker offers usable providers that list models', () => {
  const list = [...catalogue, p('keyed-empty', { ready: true, models: [] })]
  assert.deepEqual(pickable(list).map((x) => x.id), ['deepseek', 'lab'])
})

test('the hosted form lists the whole catalogue except local servers, and starts on a provider with no key', () => {
  assert.equal(hostedChoices(catalogue).length, 49)
  assert.ok(!hostedChoices(catalogue).some((x) => x.id === 'lab'))
  assert.equal(defaultHosted(hostedChoices(catalogue)), 'openrouter')
  assert.equal(defaultHosted([p('a', { ready: true })]), 'a')
  assert.equal(defaultHosted([]), '')
})

test('the hosted form is blocked, with the command, only when the gateway is down', () => {
  assert.equal(hostedBlocked(null), null)
  assert.equal(hostedBlocked({ up: true, say: '', fix: '' }), null)
  assert.equal(hostedBlocked({ up: false, say: 'down', fix: 'hermes gateway install' })?.fix, 'hermes gateway install')
})

test('the hosted form leaves out providers that cannot take a key here, and says why for the ones that sign in', () => {
  const list: Provider[] = [p('openrouter', { how: 'server' }), p('deepseek', { how: 'gateway' }), p('anthropic', { ready: true }),
    p('nous', { name: 'Nous Portal', how: '', why: 'Nous Portal uses oauth_device_code auth: run `hermes model` to configure' }),
    p('bedrock', { name: 'AWS Bedrock', how: '', why: 'AWS Bedrock uses aws_sdk auth: run `hermes model` to configure' }),
    p('custom', { how: '', why: '' }), p('lab', { how: '', user: true, ready: true }), p('box', { local: true, how: 'gateway' })]
  assert.deepEqual(hostedChoices(list).map((x) => x.id), ['openrouter', 'deepseek', 'anthropic'])
  assert.deepEqual(signInOnly(list).map((x) => x.name), ['Nous Portal', 'AWS Bedrock'])
  assert.equal(defaultHosted(hostedChoices(list)), 'openrouter')
})
