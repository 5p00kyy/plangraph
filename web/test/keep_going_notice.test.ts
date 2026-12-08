import { test } from 'node:test'
import assert from 'node:assert/strict'
import { keepGoingNotice, landingBranch } from '../src/send'

test('the notice names the plan\'s branch when the plan has one', () => {
  assert.equal(landingBranch({ workspace: 'worktrees:factory' }), 'factory')
  assert.match(keepGoingNotice({ workspace: 'worktrees: feature/x' }), /merge into feature\/x without asking/)
})

test('without a branch it says your branch, and states both sides of the rule', () => {
  const t = keepGoingNotice({})
  assert.match(t, /low risk merge into your branch without asking/)
  assert.match(t, /pass their checks and review/)
  assert.match(t, /Riskier work waits for you to Accept/)
})
