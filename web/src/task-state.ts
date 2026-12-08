import type { PNode, Pipeline, Stage, VerifyCriterion } from './types'
import { ownerNeed } from './plan-text'

/** One task, one status. The node's ticket chip, the panel header and the Rounds summary all read the pipeline stage
 *  (the engine's single answer), never the raw board ticket on its own, so they can't disagree. */

const norm = (s: string) => s.replace(/^(?:manual|you):\s*/i, '').replace(/\s+/g, ' ').trim().toLowerCase()

/** The latest check run's verdict for each "done when" line: true passed, false failed, null not run (or a line only a person can check). */
export function acceptResults(accept: string[], criteria: VerifyCriterion[] | undefined | null): (boolean | null)[] {
  const by = new Map<string, boolean | null>()
  for (const c of criteria ?? []) {
    if (c.kind === 'note' || c.kind === 'manual' || c.kind === 'you') continue
    by.set(norm(c.source_line), c.ok === true ? true : c.ok === false ? false : null)
  }
  return accept.map((a) => by.get(norm(a)) ?? null)
}

/** The word on a card's ticket chip. `board` is the raw ticket status; the pipeline stage wins when the engine has one. */
export function ticketWord(n: Pick<PNode, 'pipeline' | 'live' | 'eff' | 'card' | 'children'> & Partial<PNode>, autonomy = ''): string {
  const p = n.pipeline
  if (p && n.card) {
    const need = ownerNeed(n as PNode, autonomy)
    switch (p.stage) {
      case 'stopped': return 'stopped'
      case 'building': case 'rework': return 'working'
      case 'queued': return 'queued'
      case 'verifying': return 'checking'
      case 'reviewing': return need && need.kind === 'look' ? 'ready' : 'in review'
      case 'landed': return 'landed'
    }
  }
  const raw = n.live?.kanban?.status ?? ''
  return ({ blocked: 'queued', running: 'working', review: 'in review', done: 'landed' } as Record<string, string>)[raw] ?? (raw || n.card || '')
}

const BUILT: Stage[] = ['verifying', 'reviewing', 'stopped', 'landed']
/** True once the build itself is over (checks, a review, a stop or a landing came after it). */
export const buildOver = (stage: Stage | undefined | null): boolean => !!stage && BUILT.includes(stage)

/** The newest round's outcome in words, from the stage; older rounds keep their own word. */
export function roundWord(outcome: string, stage: Stage | undefined | null, needsYou = false): string | null {
  if (outcome !== 'in progress' || !stage) return null
  switch (stage) {
    case 'verifying': return 'checking'
    case 'reviewing': return needsYou ? 'your turn' : 'in review'
    case 'stopped': return 'stopped'
    default: return null
  }
}

/** Is a reviewer reading it right now? False while it waits for one to pick it up. */
export const reviewerReading = (p: Pick<Pipeline, 'reasons'> | null | undefined): boolean =>
  !/waiting for a (reviewer|lead)|your note is waiting/i.test(p?.reasons?.[0] ?? '')

/** Dimming is a focus aid for what you are not looking at; it never hides work that is moving or needs you. */
export const keepsBright = (n: Pick<PNode, 'eff' | 'pipeline'>, working = false): boolean =>
  working || ['active', 'review', 'blocked'].includes(n.eff) || (!!n.pipeline && ['building', 'rework', 'verifying', 'reviewing', 'stopped'].includes(n.pipeline.stage))

/** The shortcut on the Search button: ⌘K on a Mac, Ctrl K elsewhere. */
export const searchKeys = (platform: string): string => /mac|iphone|ipad/i.test(platform) ? '⌘K' : 'Ctrl K'
