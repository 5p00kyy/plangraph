import { test } from 'node:test'
import assert from 'node:assert/strict'
import { FIT_PAD, fitScale } from '../src/fit'

test('a wide plan is fitted by width, a tall one by height', () => {
  assert.equal(fitScale(1000, 800, 2000, 400, 2 * FIT_PAD, 2 * FIT_PAD), (1000 - 32) / 2000)
  assert.equal(fitScale(1000, 800, 400, 2000, 2 * FIT_PAD, 2 * FIT_PAD), (800 - 32) / 2000)
})

test('a small plan grows to fill the canvas, up to 1.3', () => {
  assert.equal(fitScale(1000, 700, 600, 300, 32, 32), 1.3)
  const k = fitScale(1000, 700, 800, 600, 32, 32)
  assert.ok(k > 1 && k < 1.3 && Math.abs(600 * k - 668) < 1e-6)
})

test('never zooms out past the lower limit', () => {
  assert.equal(fitScale(300, 300, 9000, 9000, 32, 32), 0.15)
})
