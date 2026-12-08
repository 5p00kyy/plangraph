import { test } from 'node:test'
import assert from 'node:assert/strict'
import { ownerStatus, type OwnerState, type OwnerStatusInput } from '../src/owner-status'
import type { Autopilot } from '../src/types'
import type { Liveness } from '../src/liveness'

const auto = (o: Partial<Autopilot> = {}): Autopilot => ({ mode: 'auto', paused: false, ...o })
const live = (state: Liveness['state']): Liveness => ({ state, checked_ts: 1, age_s: 120, error: null, problem: null })
const run = (o: Partial<OwnerStatusInput>) => ownerStatus({ auto: null, live: null, working: 0, code: true, ...o })

const PAUSED = 'You paused it.'
const FAULT = 'Something went wrong the last time the factory ran.'
const IDLE = 'Nothing is being built right now.'

test('nothing loaded says nothing, whichever half is missing', () => {
  assert.equal(run({}), null)
  assert.equal(run({ auto: null, live: null, working: 5, code: true }), null)
  // one side loaded is enough to answer
  assert.notEqual(run({ auto: auto() }), null)
  assert.notEqual(run({ live: live('ok') }), null)
})

test('a plan with no code gets no line, loaded or not', () => {
  assert.equal(run({ code: false }), null)
  assert.equal(run({ code: false, auto: auto(), live: live('erroring'), working: 3 }), null)
  assert.equal(run({ code: false, auto: null, live: null }), null)
})

test('paused reads paused, never red, and adds the fault as a second sentence', () => {
  assert.deepEqual(run({ auto: auto({ paused: true }) }), { state: 'paused', text: PAUSED })
  assert.deepEqual(run({ auto: auto({ paused: true }), live: live('erroring') }), { state: 'paused', text: `${PAUSED} ${FAULT}` })
  // the whole point: a paused plan that faulted must not read 'fault'
  assert.equal(run({ auto: auto({ paused: true }), live: live('erroring') })!.state, 'paused')
  assert.deepEqual(run({ auto: auto({ paused: true, pause: 'now' }), live: live('erroring') }), { state: 'paused', text: `${PAUSED} ${FAULT}` })
  assert.deepEqual(run({ auto: auto({ mode: 'off', paused: true }) }), { state: 'paused', text: PAUSED })
  // paused is known from liveness too: the engine reads both from the same flag, so a fetch that has not landed yet still must not read idle
  assert.deepEqual(run({ live: live('paused') }), { state: 'paused', text: PAUSED })
  assert.deepEqual(run({ auto: auto(), live: live('paused') }), { state: 'paused', text: PAUSED })
  assert.deepEqual(run({ auto: null, live: live('erroring'), working: 0 }), { state: 'fault', text: FAULT })
})

test('paused says what is still finishing, singular and plural', () => {
  assert.deepEqual(run({ auto: auto({ paused: true }), working: 1 }), { state: 'paused', text: `${PAUSED} 1 builder is finishing what it started.` })
  assert.deepEqual(run({ auto: auto({ paused: true }), working: 3 }), { state: 'paused', text: `${PAUSED} 3 builders are finishing what they started.` })
  // fault before the finishing sentence: it is the second sentence the adversarial calls for
  assert.deepEqual(run({ auto: auto({ paused: true }), live: live('erroring'), working: 2 }), { state: 'paused', text: `${PAUSED} ${FAULT} 2 builders are finishing what they started.` })
})

test('an erroring factory reads fault, whatever is left', () => {
  assert.deepEqual(run({ auto: auto(), live: live('erroring') }), { state: 'fault', text: FAULT })
  assert.deepEqual(run({ auto: auto(), live: live('erroring'), working: 0 }), { state: 'fault', text: FAULT })
  // a fault outranks builders at work: it is the more important thing to say
  assert.equal(run({ auto: auto(), live: live('erroring'), working: 3 })!.state, 'fault')
  // liveness 'stale' and 'paused' are not this card's faults
  assert.notEqual(run({ auto: auto(), live: live('stale') })!.state, 'fault')
  assert.notEqual(run({ auto: auto(), live: live('paused') })!.state, 'fault')
})

test('builders at work read working with the count, singular and plural', () => {
  assert.deepEqual(run({ auto: auto(), working: 1 }), { state: 'working', text: '1 builder working.' })
  assert.deepEqual(run({ auto: auto(), working: 3 }), { state: 'working', text: '3 builders working.' })
  assert.deepEqual(run({ auto: auto({ mode: 'shadow' }), live: live('ok'), working: 2 }), { state: 'working', text: '2 builders working.' })
  assert.deepEqual(run({ auto: auto({ mode: 'off' }), live: live('ok'), working: 2 }), { state: 'working', text: '2 builders working.' })
})

test('otherwise idle', () => {
  assert.deepEqual(run({ auto: auto() }), { state: 'idle', text: IDLE })
  assert.deepEqual(run({ auto: auto(), live: live('ok'), working: 0 }), { state: 'idle', text: IDLE })
  assert.deepEqual(run({ auto: auto(), live: live('never') }), { state: 'idle', text: IDLE })
  assert.deepEqual(run({ auto: auto(), live: live('off') }), { state: 'idle', text: IDLE })
})

// ---- every combination, checked against the rules rather than a copy of the switch ----

test('every combination of auto, liveness, working and code obeys the rules', () => {
  const autos: (Autopilot | null)[] = [null, auto({ mode: 'off' }), auto({ mode: 'shadow' }), auto({ mode: 'auto' }), auto({ paused: true }), auto({ paused: true, pause: 'now' })]
  const lives: (Liveness | null)[] = [null, live('ok'), live('stale'), live('erroring'), live('never'), live('paused'), live('off')]
  const works = [0, 1, 3]
  let n = 0
  for (const a of autos) for (const l of lives) for (const w of works) for (const code of [true, false]) {
    n++
    const r = ownerStatus({ auto: a, live: l, working: w, code })
    const unloaded = a === null && l === null
    if (unloaded || !code) { assert.equal(r, null, `${a?.mode} ${l?.state} ${w} ${code}: nothing to say`); continue }
    assert.ok(r, `${a?.mode} ${l?.state} ${w} ${code}: a line`)
    const paused = !!a?.paused || l?.state === 'paused'
    const expected: OwnerState = paused ? 'paused' : l?.state === 'erroring' ? 'fault' : w > 0 ? 'working' : 'idle'
    assert.equal(r!.state, expected, `${a?.mode}/${a?.paused} ${l?.state} ${w}: state`)
    assert.equal(r!.text.slice(-1), '.', 'ends with a full stop')
    assert.doesNotMatch(r!.text, /\.\.| {2,}/, 'no doubled stop or space')
    switch (r!.state) {
      case 'paused':
        assert.ok(r!.text.startsWith(PAUSED), 'starts with what he did')
        assert.equal(r!.text.includes(FAULT), l?.state === 'erroring', 'the fault only when it faulted')
        assert.equal(r!.text.includes('is finishing') || r!.text.includes('are finishing'), w > 0, 'finishing only when builders remain')
        break
      case 'fault': assert.equal(r!.text, FAULT); break
      case 'working': {
        const m = /^(\d+) builders? working\.$/.exec(r!.text)
        assert.ok(m, `working text: ${r!.text}`)
        assert.equal(+m![1], w)
        break
      }
      case 'idle': assert.equal(r!.text, IDLE); break
    }
  }
  assert.equal(n, 6 * 7 * 3 * 2, 'covered every combination')
})
