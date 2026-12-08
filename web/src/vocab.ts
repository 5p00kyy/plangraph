// Plan-aware words. A plan with a repo is a code plan: builders, workers, a factory, landing. A plan without one is a plain
// to-do plan (a house move, a trip), and none of that vocabulary means anything there. Every word a screen says about who
// does a task, where it sits on the board and what "done" means can go through here, so a screen picks the right set with
// one flag (`isCodePlan(plan.meta)`) instead of its own `if`.
// Pure (no React, no CSS): web tests import it directly.
import type { Index } from './graph'
import type { FItem, Lane } from './pipeline'
import type { Op, PNode } from './types'
import { WHOS, WHO_ASK, WHO_HINT, planHasRepo, type Who } from './who'

/** True when the plan names a repo: something can build code for it. Without one it is a plain to-do plan. */
export const isCodePlan = (meta: Record<string, string> | undefined): boolean => planHasRepo(meta)

// ---------------------------------------------------------------------------------------------- who does it

/** The who choices for the selector. With no repo nobody can build, so Builder is not offered (unless the task already says
 *  builder: then it stays, so the lit choice is never missing from the row). */
export const whosFor = (code: boolean, current?: Who): Who[] => (code ? WHOS : WHOS.filter((w) => w !== 'builder' || current === 'builder'))

/** One line for the selector; on a plain plan a researcher is just your agent looking something up. */
export const whoHint = (w: Who, code: boolean): string =>
  !code && w === 'researcher' ? 'Your agent looks something up and writes down what it found. It only knows what is in the task.' : WHO_HINT[w]

/** The button that starts an agent or researcher task. */
export function whoAsk(w: Who, code: boolean, again = false): string | undefined {
  if (!code && w === 'researcher') return again ? 'Ask your agent to look again' : 'Ask your agent to look this up'
  if (!WHO_ASK[w]) return undefined
  return again ? (w === 'agent' ? 'Ask your agent to look again' : 'Ask a researcher again') : WHO_ASK[w]
}

/** What is said while it runs. */
export const whoWorking = (w: Who, code: boolean): string => (w === 'agent' ? 'Your agent is working on it' : code ? 'A researcher is working on it' : 'Your agent is looking it up')

/** The task text says the owner does it ("done by you on Tue", "you call the shop", "Contact Acme Telecom"). Deliberately narrow:
 *  `by you`, `you` that starts a sentence or says will/should/need to, or a sentence that opens with call / contact / ring. */
const OWNER_TEXT = /\bby you\b|\byou (?:will|should|must|need to|call|ring|contact|on (?:mon|tue|wed|thu|fri|sat|sun))\b|(?:^|[.!?:]\s+|\n\s*(?:[-*]|\d+[.)])?\s*)(?:you\b|call\b|ring\b|contact\b(?! (?:details|info|list|number|page)))/i
export function textSaysOwnerDoes(n: { title: string; desc?: string }): boolean {
  return OWNER_TEXT.test(`${n.title}\n${(n.desc ?? '').slice(0, 800)}`)
}
/** Show the "The task text says you do this" note: the text says the owner does it, but an agent or a researcher is set. */
export const ownerMismatch = (who: Who, n: { title: string; desc?: string }): boolean => (who === 'agent' || who === 'researcher') && textSaysOwnerDoes(n)

/** Tick a task of yours: the ops and the exact undo. A task with no `status::` line goes back to having none. */
export function markDoneOps(n: Pick<PNode, 'id' | 'status' | 'fields'>): { ops: Op[]; inverse: Op[] } {
  const hadStatus = !!(n.fields ?? {}).status
  return {
    ops: [{ op: 'status', node: n.id, value: 'done' }],
    inverse: [n.status === 'idea' && !hadStatus ? { op: 'set', node: n.id, field: 'status', value: null } : { op: 'status', node: n.id, value: n.status }],
  }
}

// ---------------------------------------------------------------------------------------------- the board

/** A plain plan's board column. `lane` is the code board's lane it borrows its look from. */
export interface PlainColumn { id: 'notstarted' | 'waiting' | 'doing' | 'look' | 'done'; label: string; hint: string; items: FItem[]; lane: Lane }

/** A plain plan's board: Not started / Waiting / Needs your look / Done (plus In progress, only while something is). Nothing is
 *  "built", "checked" or "landed" here: a task has not started, is waiting on something, needs you, or is done. */
export function plainColumns(items: FItem[]): PlainColumn[] {
  const col = (id: PlainColumn['id'], label: string, hint: string, lane: Lane, f: (x: FItem) => boolean): PlainColumn => ({ id, label, hint, lane, items: items.filter(f) })
  const done = col('done', 'Done', '', 'landed', (x) => x.lane === 'landed')
  done.items.sort((a, b) => (b.landedAt ?? 0) - (a.landedAt ?? 0))
  const out = [
    col('notstarted', 'Not started', 'Ready to begin.', 'planned', (x) => x.lane === 'planned' && x.ready !== 'waiting'),
    col('waiting', 'Waiting', 'Waiting for something else to finish first.', 'planned', (x) => x.lane === 'planned' && x.ready === 'waiting'),
    col('doing', 'In progress', '', 'building', (x) => x.lane === 'building' || x.lane === 'checking'),
    col('look', 'Needs your look', 'Finished, and waiting for you to check it.', 'reviewing', (x) => x.lane === 'reviewing' || x.lane === 'stopped'),
    done,
  ]
  return out.filter((c) => c.id !== 'doing' || c.items.length)
}
/** The phone lists what needs you first, then the flow. */
export const plainPhoneColumns = (items: FItem[]): PlainColumn[] => {
  const c = plainColumns(items)
  return [...c.filter((x) => x.id === 'look'), ...c.filter((x) => x.id !== 'look')]
}

/** The word on a card, plain plans: where this task is, in the board's own words. */
export function plainLaneWord(f: FItem): string {
  switch (f.lane) {
    case 'building': case 'checking': return 'In progress'
    case 'reviewing': case 'stopped': return 'Needs your look'
    case 'landed': return 'Done'
    default: return f.ready === 'waiting' ? 'Waiting' : 'Not started'
  }
}

/** One wording for an empty column, on the desktop board and on the phone. */
export const EMPTY_LANE = 'Nothing here'

/** A card's reason, said for the plan: on a plain plan "ready to send" and the done-when nag mean nothing. */
export function plainReason(reason: string, code: boolean): string {
  if (code) return reason
  const r = reason.trim()
  return /^(ready to send|not started|queued, (?:paused|not started).*|waiting for a worker)$/i.test(r) || /^needs a .done when. line first$/i.test(r) ? '' : reason
}

/** Tasks the board does not show (questions, checks, anything a worker never takes): open or finished leaf tasks that are not on
 *  the board, so the columns can be added up against the progress count. Dropped tasks are not counted anywhere. */
export function offBoardCount(ix: Index, items: FItem[]): number {
  const on = new Set(items.map((f) => f.id))
  let n = 0
  for (const t of ix.plan.nodes) if (!t.children.length && t.id !== ix.plan.root && t.eff !== 'dropped' && !on.has(t.id)) n++
  return n
}
export const offBoardText = (n: number): string => `${n} other ${n === 1 ? 'task' : 'tasks'} not on the board (questions, checks)`

/** The verb on a card that is waiting for your look. */
export const OPEN_TO_REVIEW = 'Open to review'

// ---------------------------------------------------------------------------------------------- tasks

/** "13 tasks wait on this": what "frees 13" meant. */
/** What one task frees, said for the plan: code plans keep "frees 13", a plain plan says "13 tasks wait on this". '' when nothing waits. */
export const unlocksWord = (n: number, code: boolean): string => (!n ? '' : code ? `frees ${n}` : waitsOnThis(n))
export const waitsOnThis = (n: number): string => `${n} ${n === 1 ? 'task waits' : 'tasks wait'} on this`

export const doneWhenPlaceholder = (code: boolean): string => (code ? 'Add a line a test or a person can check…' : 'Add what has to be true when this is done')
export const notesPlaceholder = (code: boolean): string => (code ? 'Context a worker would need…' : 'Anything worth remembering about this…')

/** A done-when line as the owner reads it: without the raw `you:` / `manual:` prefix the file keeps. */
export const plainAccept = (line: string): string => line.replace(/^\s*(?:manual|you):\s*/i, '').trim()
/** The same line standing alone (a list, the review step): "Done when: lay out the stove". */
export const doneWhen = (line: string): string => {
  const t = plainAccept(line)
  return t ? `Done when: ${t.charAt(0).toLowerCase() + t.slice(1)}` : ''
}

/** The tabs a task sheet offers. A plain plan has no code and nothing to send to workers, so it has only the plan. */
export type SheetTab = 'plan' | 'code' | 'handoff'
export const sheetTabs = (code: boolean): SheetTab[] => (code ? ['plan', 'code', 'handoff'] : ['plan'])

/** Plan-checker findings that only mean something when there is code to build. */
export const codeOnlyCheck = (msg: string): boolean => /^No code:: anchors|^No accept:: line/i.test(msg)

/** One status word for a task. The header word is the truth; a status chip is lit only when the saved status IS that word
 *  (a task saved as `idea` that is simply ready lights nothing), so the owner never sees "Not started" beside a lit "idea". */
export const litStatus = (n: Pick<PNode, 'status' | 'eff'>): string | null => (n.eff === n.status ? n.status : null)
export function statusHint(n: Pick<PNode, 'status' | 'eff'>, word: string): string {
  if (n.eff === n.status) return ''
  if (n.eff === 'waiting') return `${word}: something it waits for is still open. Pick a status below to set it by hand.`
  if (n.eff === 'ready') return `${word}: everything it waits for is done. Pick a status below to set it by hand.`
  return `Shown as ${word.toLowerCase()} because of its parent. Pick a status below to set it by hand.`
}
