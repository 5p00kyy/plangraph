import { test } from 'node:test'
import assert from 'node:assert/strict'
import { PAUSE_WORDS, STOP_NOW_CONFIRM } from '../src/pipeline'

// A paused lane plan keeps reviewing and landing the cards that already finished,
// so the Stop sending hint must not read as if everything simply stops.

test('the Stop sending hint says finished work is still reviewed and landed', () => {
  const h = PAUSE_WORDS.sending.hint
  // what is paused: new work
  assert.match(h, /nothing new goes to builders/i)
  // what still happens: the work already out there is carried home
  assert.match(h, /finish/i)
  assert.match(h, /review/i)
  assert.match(h, /land/i)
})

test('the Stop sending hint no longer implies nothing else happens', () => {
  const h = PAUSE_WORDS.sending.hint
  // the old wording, which said only the running step completes
  assert.ok(!/finishes its step/i.test(h), h)
  assert.ok(!/nothing (else|more) (happens|moves|runs)/i.test(h), h)
  assert.ok(!/nothing moves/i.test(h), h)
})

test('the Stop sending hint reads as one or two plain sentences', () => {
  const h = PAUSE_WORDS.sending.hint
  const sentences = h.split(/(?<=[.!?])\s+/).filter(Boolean)
  assert.ok(sentences.length >= 1 && sentences.length <= 2, `${sentences.length} sentences: ${h}`)
  for (const s of sentences) {
    assert.match(s, /^[A-Z]/, s)
    assert.match(s, /[.!?]$/, s)
  }
  // plain words only: no code, no dashes, no arrows
  assert.ok(!/[`{}<>\[\]()=]|::|\/|—|–|→|\bhttp/i.test(h), h)
})

test('the other pause words are unchanged', () => {
  assert.equal(PAUSE_WORDS.sending.button, 'Stop sending new work')
  assert.equal(PAUSE_WORDS.sending.on, 'Not sending new work')
  assert.equal(PAUSE_WORDS.now.button, 'Stop now')
  assert.equal(PAUSE_WORDS.now.on, 'Stopped now')
  assert.equal(PAUSE_WORDS.now.hint, 'Running tasks are parked and their builders stopped.')
  assert.equal(STOP_NOW_CONFIRM, 'Parks running tasks and stops their builders')
})
