import { test } from 'node:test'
import assert from 'node:assert/strict'
import { obsidianUrl } from '../src/util'

test('the link names the plans folder, which is what Obsidian calls the vault', () => {
  assert.equal(obsidianUrl('Projects/A.md', 'my plans'), 'obsidian://open?vault=my%20plans&file=Projects%2FA.md')
  assert.equal(obsidianUrl('A.md', 'plangraph'), 'obsidian://open?vault=plangraph&file=A.md')
})

test('an older server that sends no folder name keeps the old link', () => {
  assert.equal(obsidianUrl('A.md'), 'obsidian://open?vault=vault&file=A.md')
})
