import { test } from 'node:test'
import assert from 'node:assert/strict'
import { parseHash, settingsFromHash } from '../src/util'

test('a settings link names its tab, with agent as the default', () => {
  assert.equal(settingsFromHash('#/settings/start'), 'start')
  assert.equal(settingsFromHash('#/settings/agent:add'), 'agent:add')
  assert.equal(settingsFromHash('#/settings/agent%3Aadd'), 'agent:add')
  assert.equal(settingsFromHash('#/settings'), 'agent')
  assert.equal(settingsFromHash('#/settings/'), 'agent')
  assert.equal(settingsFromHash('#settings/general'), 'general')
})

test('a plan link, an empty hash or a lookalike is not a settings link', () => {
  for (const h of ['', '#', '#/', '#/plan/P/settings.md', '#/plan/P/x.md/settings', '#/settingsx/start', '#/settings/start/extra'])
    assert.equal(settingsFromHash(h), null, h)
  assert.equal(parseHash('#/settings/start').path, null)
})
