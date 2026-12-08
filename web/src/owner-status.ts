/** The one sentence Home says about a plan's factory, and the state its dot is coloured for.
 *
 *  Pure: it reads no clock and does no fetching. The caller passes the plan's autopilot and liveness (each null until its
 *  fetch lands), how many builders are at work, and whether the plan has code at all. */
import type { Autopilot } from './types'
import type { Liveness } from './liveness'
import { plural } from './plan-text'

export type OwnerState = 'working' | 'paused' | 'idle' | 'fault'

export interface OwnerStatus {
  /** working: builders are going; paused: the owner stopped it; idle: nothing is going; fault: the last run failed */
  state: OwnerState
  /** one sentence, more only when paused (what is still finishing, and whether the last run failed) */
  text: string
}

export interface OwnerStatusInput {
  /** the plan's autopilot, or null before its fetch lands */
  auto: Autopilot | null
  /** the plan's liveness, or null before its fetch lands */
  live: Liveness | null
  /** how many builders are at work right now */
  working: number
  /** false for a plan with no code (nothing is ever built for it, so it gets no line) */
  code: boolean
}

const PAUSED = 'You paused it.'
const FAULT = 'Something went wrong the last time the factory ran.'
const IDLE = 'Nothing is being built right now.'

/** "1 builder is finishing what it started." / "3 builders are finishing what they started." */
const finishing = (n: number) => n === 1
  ? '1 builder is finishing what it started.'
  : `${n} builders are finishing what they started.`

/** "1 builder working." / "3 builders working." */
const workingText = (n: number) => `${plural(n, 'builder')} working.`

/** First match wins: nothing loaded yet, then no code, then paused, then a fault, then builders at work, then idle.
 *
 *  Paused wins over a fault on purpose: the owner stopped it, so it must never read red while he has it paused. The fault
 *  still gets said, as a second sentence after "You paused it.".
 *
 *  Paused is known from either side, because the engine derives both from the same flag (`plangraph/needs.py` `liveness`
 *  reads `factory.autopilot(rel)["paused"]`, and a paused factory can never be `erroring` there either): `auto.paused`,
 *  or `live.state === 'paused'` when the autopilot fetch has not landed yet. Silence is never a lie: without this, a
 *  paused plan whose autopilot was still loading would read idle. */
export function ownerStatus({ auto, live, working, code }: OwnerStatusInput): OwnerStatus | null {
  if (auto === null && live === null) return null   // nothing has loaded: say nothing rather than guess
  if (!code) return null                            // no code, so nothing is ever built for this plan
  if (auto?.paused || live?.state === 'paused') {
    const parts = [PAUSED]
    if (live?.state === 'erroring') parts.push(FAULT)
    if (working > 0) parts.push(finishing(working))
    return { state: 'paused', text: parts.join(' ') }
  }
  if (live?.state === 'erroring') return { state: 'fault', text: FAULT }
  if (working > 0) return { state: 'working', text: workingText(working) }
  return { state: 'idle', text: IDLE }
}
