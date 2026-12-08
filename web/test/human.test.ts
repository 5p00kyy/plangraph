import { test } from 'node:test'
import assert from 'node:assert/strict'
import { farTitleBudget, fitTitle, humanWords, withTimes } from '../src/human'

// ---- phone far-view titles
test('a title that fits is left alone', () => {
  assert.equal(fitTitle('Slice 2: widget', 30), 'Slice 2: widget')
  assert.equal(fitTitle('  Photo   log ', 30), 'Photo log')
})

test('a cut title keeps the part that tells siblings apart: "Slice 2" and "Slice 3" never collapse to "Slice…"', () => {
  const a = fitTitle('Slice 2: settings screen rework', 18), b = fitTitle('Slice 3: settings screen rework', 18)
  assert.match(a, /^Slice 2/); assert.match(b, /^Slice 3/)
  assert.notEqual(a, b)
  assert.ok(a.length <= 18, a)
})

test('it cuts between words, never inside one, and says so', () => {
  const t = fitTitle('Watering reminders for every plant in the garden', 20)
  assert.ok(t.endsWith('…'), t)
  const body = t.slice(0, -1)
  assert.ok('Watering reminders for every plant in the garden'.startsWith(body), t)
  assert.ok(/^Watering( reminders( for)?)?$/.test(body), t)
})

test('a number at the end survives: "Round 4" is not "Round…"', () => {
  const t = fitTitle('Prepare the long release candidate notes round 4', 24)
  assert.ok(t.endsWith('4'), t)
  assert.ok(t.includes('…'), t)
})

test('a very tight budget still gives the distinguishing words, not an empty title', () => {
  assert.equal(fitTitle('Slice 12: cloud sync layer', 8).startsWith('Slice 12'), true)
  assert.equal(fitTitle('Supercalifragilisticexpialidocious', 10).length <= 10, true)
})

test('the character budget grows with the card and the zoom, with a floor', () => {
  assert.ok(farTitleBudget(264, 0.46) > farTitleBudget(264, 0.3))
  assert.ok(farTitleBudget(300, 0.4) > farTitleBudget(200, 0.4))
  assert.equal(farTitleBudget(10, 0.1) >= 8, true)
})

// ---- decision options in human words
test('the plan-file wording from a review reads as a sentence', () => {
  const s = humanWords('work overnight on plan nodes only, no contact until 07:00, budget rail at 50% five_hour')
  assert.equal(s, 'work overnight on plan tasks only, no contact until 07:00, spending limit at 50% of the five-hour allowance')
})

test('no snake_case token, no "node", and no raw "five_hour" survives', () => {
  for (const raw of ['budget rail at 50% five_hour', 'stop at seven_day limit', 'use retry_with_backoff for plan nodes', 'a node and two nodes']) {
    const s = humanWords(raw)
    assert.ok(!/[a-z]_[a-z]/i.test(s), s)
    assert.ok(!/\bnodes?\b/i.test(s), s)
  }
})

test('a node id becomes its title; an unknown id in code marks reads as words; ticket ids vanish', () => {
  const titles: Record<string, string> = { 'ship-decision': 'Ship decision', launch: 'Launch' }
  const of = (id: string) => titles[id] ?? null
  assert.equal(humanWords('wait for `ship-decision` first', of), 'wait for “Ship decision” first')
  assert.equal(humanWords('after [[#launch]] lands', of), 'after “Launch” lands')
  assert.equal(humanWords('bare ship-decision here', of), 'bare “Ship decision” here')
  assert.equal(humanWords('hold `store-listing` back', of), 'hold store listing back')
  assert.equal(humanWords('ordinary well-known words stay', of), 'ordinary well-known words stay')
  assert.equal(humanWords('see t_01743dd4 for detail', of), 'see for detail')
})

test('times stay in one piece and the text around them can still wrap', () => {
  const p = withTimes('no contact until 07:00, back by 9:30pm')
  assert.deepEqual(p.filter((x) => x.nowrap).map((x) => x.t), ['07:00', '9:30pm'])
  assert.equal(p.map((x) => x.t).join(''), 'no contact until 07:00, back by 9:30pm')
  assert.deepEqual(withTimes('nothing timed'), [{ t: 'nothing timed', nowrap: false }])
})
