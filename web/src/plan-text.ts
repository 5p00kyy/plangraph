import type { Index } from './graph'
import { chainOf } from './graph'
import type { JournalEntry, Pipeline, PlanView, PNode, Tier } from './types'
import { isFinished, isLeafTask } from './done-count'
import { WHO_CAN, planHasRepo, serverHasWho, whoIsExplicit, whoOf, type Who } from './who'
import { waitsOnThis } from './vocab'
import { factorySends } from './send'
import { heldCardOf } from './hold'

/** Does the engine say this task is waiting on the owner (stopped, or a T2/T3 that a reviewer has read)? */
export function ownerNeed(n: PNode, autonomy = ''): { kind: 'stop' | 'look'; tier: Tier | null } | null {
  const p = n.pipeline
  if (!p || n.children.length || ['done', 'dropped'].includes(n.eff)) return null
  // an approved task held only for a test change is the owner's accept, not a stop
  if (p.stage === 'stopped') return { kind: approvedHold(p) ? 'look' : 'stop', tier: p.tier }
  if (p.stage !== 'reviewing' || !p.review) return null  // still being built, checked or read by a reviewer
  if (p.tier === 'T3') return { kind: approvedHold(p) ? 'look' : 'stop', tier: p.tier }
  if (p.tier === 'T2') return { kind: 'look', tier: p.tier }
  // T0/T1 land themselves only when the factory is in auto; otherwise (off, watching only) you accept everything
  return autonomy.trim().toLowerCase() === 'auto' ? null : { kind: 'look', tier: p.tier }
}
/** Reasons that are only bookkeeping, or the two ways a test change holds work for the owner. */
const HOLD_REASON = /^(only a person can check|risk \d|no risk score|no reviewer verdict|reviewer approved|tamper:?|changed tests:)/i
/** `verification is red` with nothing after it is the verifier's overall flag; tamper alone turns it red. */
const BARE_RED = /^verification is red$/i
/** The sentence shown for work a reviewer approved that waits only for the owner's accept. */
export const APPROVED_WAIT = 'Reviewer approved, waiting on your accept'

/** A reviewer approved it and the only thing holding it is that it changed a test that was already there (or a part
 *  only a person can check). No check failed, nothing strayed outside its files, no regression. False when any
 *  `run:` check failed, even if the reviewer approved: that is a real stop. */
export function approvedHold(p: Pipeline | null | undefined): boolean {
  if (!p || p.review?.verdict !== 'approve' || !p.verify) return false
  const v = p.verify
  if ((v.criteria ?? []).some((c) => c.ok === false) || v.scope?.ok === false || v.regression?.ok === false) return false
  const rs = p.reasons ?? []
  if (!rs.some((x) => /^(tamper:?|changed tests:)/i.test(x))) return false
  return rs.every((x) => HOLD_REASON.test(x) || (BARE_RED.test(x) && v.tamper?.ok === false))
}
/** Why an approved task still waits for the owner, in words. */
export const APPROVED_WHY = 'It changed a test file that was already there, so the checks hold it for you to look at. No check failed.'
export const OPEN = (n: PNode) => !['done', 'dropped'].includes(n.eff)
export const HUMAN_KINDS = new Set(['decision', 'gate', 'milestone'])

/** Is this the owner's (not someone else's, not the agent's)? An empty owner, you, me or owner all mean the owner. */
export const isMine = (n: PNode) => !n.owner || /^(you|me|owner)$/i.test(n.owner)

/** The agent's own lane: status review, a branch, and no board ticket. The agent merges it; it is never waiting on the owner. */
export const agentLane = (n: PNode) => n.eff === 'review' && !!n.branch && !n.card && !n.children.length && !n.live?.worker_done && n.live?.kanban?.status !== 'review'

/** The one count of how far the plan has got: every leaf task, whoever's it is, dropped ones counted as finished like the server does (done-count.ts).
 *  The phone header, the status line and the list headings all read this. */
export function progress(ix: Index) {
  const leaves = ix.plan.nodes.filter((n) => isLeafTask(n, ix.plan.root))
  const mine = leaves.filter((n) => HUMAN_KINDS.has(n.kind) && isMine(n))
  const work = leaves.filter((n) => !mine.includes(n))
  const done = (xs: PNode[]) => xs.filter(isFinished).length
  return { done: done(leaves), total: leaves.length, workDone: done(work), workTotal: work.length, mineDone: done(mine), mineTotal: mine.length }
}

/** No tasks at all: the root has no children, so there is nothing to open, count or send. */
export const isEmptyPlan = (ix: Index): boolean => (ix.by.get(ix.plan.root)?.children.length ?? 0) === 0

export const STATUS_LABEL: Record<string, string> = {
  done: 'Done', dropped: 'Dropped', active: 'Running', review: 'Ready for your look', blocked: 'Stopped',
  ready: 'Ready', waiting: 'Waiting', next: 'Next', idea: 'Idea', projected: 'Finished (preview)',
}
export const statusLabel = (s: string) => STATUS_LABEL[s] ?? s

/** The status word for a node, following the factory while it owns the task (so "Ready for your look" only shows when it is). */
export function nodeStatusWord(n: PNode, autonomy = ''): string {
  const p = n.pipeline
  if (agentLane(n)) return 'On the agent’s branch'
  if (p && n.card && OPEN(n)) {
    const on = ownerNeed(n, autonomy)
    if (on) return on.kind === 'stop' ? 'Stopped' : approvedHold(p) ? APPROVED_WAIT : 'Ready for your look'
    const w: Record<string, string> = { queued: 'Queued', building: 'Building', rework: 'Second try', verifying: 'Being checked', reviewing: 'Being reviewed' }
    if (w[p.stage]) return w[p.stage]
  }
  if (n.need?.class === 'parked' || n.need?.class === 'waiting') return n.need.class === 'waiting' ? 'Waiting' : 'Parked'
  if (n.need?.class === 'agent') return 'Your agent’s turn'
  return statusLabel(n.eff)
}

/** The words the owner sees for node kinds. The file keeps `decision` and `gate`. */
export const KIND_LABEL: Record<string, string> = { decision: 'question', gate: 'your check', milestone: 'milestone', risk: 'risk', research: 'research', task: 'task' }
export const kindLabel = (k: string) => KIND_LABEL[k] ?? k

const base = (p: string) => p.replace(/\/$/, '').split('/').pop() ?? p
/** "2d", "21h", "5m", "now": the compact age used in dense lists. */
export const shortSecs = (secs: number): string => {
  const s = Math.max(0, Math.round(secs))
  if (s < 60) return 'now'
  if (s < 3600) return `${Math.floor(s / 60)}m`
  if (s < 86400) return `${Math.floor(s / 3600)}h`
  return `${Math.floor(s / 86400)}d`
}
export const agoShort = (ts: number): string => shortSecs(Date.now() / 1000 - ts)
/** The lead line when the Needs list beside it already shows the item: a status sentence, not the task's name again.
 *  Only a lead that points at one of those items is rewritten; a lead about something else (a task of yours that frees
 *  others) keeps its own words and gains the count of what else waits, so the banner never hides the real next step. */
export function leadShort(next: NextStep, needs: Need[], props: number): NextStep {
  const owner = needs.filter(isOwnerAct)
  const act = owner.length + props
  if (!next.you || !act) return next
  const targets = next.action?.kind === 'proposals' || owner.some((x) => x.id === next.action?.id)
  // props are already named by nextStep when the lead is about something else; only the owner items are the "more"
  if (!targets) return owner.length ? { ...next, parts: [...next.parts, { t: ` ${owner.length === 1 ? '1 more needs you' : `${owner.length} more need you`}.` }] } : next
  const head = act === 1 ? 'One thing needs you' : `${act} things need you`
  const counts = needCountsText(needs, props)
  const parked = needs.filter((x) => x.cls === 'parked').length
  const act1 = next.action && next.action.kind === 'open' && act > 1 ? { ...next.action, label: 'Open the first' } : next.action
  return { ...next, action: act1, parts: [{ t: head + (counts ? `: ${counts}.` : '.') + (parked ? ` ${parked} more are parked on purpose.` : '') }] }
}
export const plural = (n: number, one: string, many = one + 's') => `${n} ${n === 1 ? one : many}`

const downCache = new WeakMap<Index, Map<string, number>>()
export function unlocks(ix: Index, id: string): number {
  let m = downCache.get(ix)
  if (!m) downCache.set(ix, (m = new Map()))
  if (!m.has(id)) m.set(id, chainOf(ix, id).down.size)
  return m.get(id)!
}

/** Plan titles are written in lowercase; lists show them as sentences. */
export const sentenceCase = (s: string) => (s ? s.charAt(0).toUpperCase() + s.slice(1) : s)

/** A worker's live step in words a person can read, without the shell line itself. */
export function plainStep(s: string | null | undefined): string | null {
  if (!s) return null
  const t = s.trim()
  if (!t) return null
  if (/^(thinking|reading|writing|editing)/i.test(t)) return t.charAt(0).toLowerCase() + t.slice(1)
  if (/tests?\b|pytest|vitest|jest|npm run|npm test/i.test(t)) return 'running tests'
  if (/^git (diff|show|log|status|grep)\b/i.test(t)) return 'reading its changes'
  if (/^git (add|commit|merge|rebase|push)\b/i.test(t)) return 'saving its work'
  if (/^git checkout|^git switch/i.test(t)) return 'switching branch'
  if (/^(cat|head|tail|sed|grep|rg|find|ls|tree|wc)\b/i.test(t)) return 'reading the code'
  if (/^(python|node|cargo|go|make|bash|sh|curl|pip|uv)\b/i.test(t)) return 'running a command'
  if (/^(cd|export|source|echo|mkdir|touch|rm|mv|cp)\b/i.test(t)) return 'working in its workspace'
  if (/^\$\s|^[a-z]+ -|^--|^[A-Z_]+=/i.test(t)) return 'running a command'
  return t.length > 90 ? t.slice(0, 88).trimEnd() + '…' : t
}

/** "Waiting its turn: …": why a ready task is not in the current round. */
export function heldText(ix: Index, n: PNode): string {
  const h = n.held
  if (!h) return ''
  if (h.reason === 'clash' && h.because) return `waiting its turn: shares ${base(h.files[0] ?? 'a file')} with ${ix.title(h.because)}`
  const w = ix.plan.waves[h.wave - 1]
  const k = w ? w.nodes.filter((x) => !HUMAN_KINDS.has(ix.by.get(x)?.kind ?? '')).length : 4
  return `goes in the next round (this one already has ${k})`
}

/** The same reason, short, for lists: a clash keeps its detail, the wave reason is boilerplate and the
 *  section header explains it once. */
export function heldShort(ix: Index, n: PNode): string {
  const h = n.held
  if (!h) return ''
  if (h.reason === 'clash' && h.because) return `waiting its turn: shares ${base(h.files[0] ?? 'a file')} with ${ix.title(h.because)}`
  return 'next round'
}

/** "Waiting on X": names the open task a waiting one is stuck behind. */
export function blockedByText(ix: Index, n: PNode): string {
  const ids = (n.waiting_on ?? []).filter((x) => ix.by.has(x))
  if (!ids.length) return statusLabel('waiting')
  return `Waiting on ${ix.title(ids[0])}${ids.length > 1 ? ` +${ids.length - 1}` : ''}`
}

/** Does the server say what it would send? (`node.send` is set on every ready, unsent task by plangraph/pipeline.py;
 *  an older server leaves it off and the rules below are the browser's own guess.) */
const serverVerdicts = (ix: Index): boolean => ix.plan.nodes.some((n) => !!n.send)
/** Ready and a worker would actually take it: what the dispatcher itself would send, as the server computed it
 *  (same clash, size, owner and check rules). The one definition used by the status line, the next-step strip, the
 *  right column, the phone and the send dialog. */
export function sendable(ix: Index): PNode[] {
  // a server that knows who does what only ever sends a builder's task; the page says the same even if an older verdict slips through
  if (serverHasWho(ix.plan.nodes)) return legacySendable(ix).filter((n) => whoOf(n, planHasRepo(ix.plan.meta)) === 'builder')
  return legacySendable(ix)
}
function legacySendable(ix: Index): PNode[] {
  if (serverVerdicts(ix)) return ix.plan.nodes.filter((n) => n.send?.state === 'go')
  return ix.plan.nodes.filter((n) => n.ready && !n.children.length && !HUMAN_KINDS.has(n.kind) && !ownerDoes(n) && !n.held && !n.card && n.accept.length > 0)
}
/** A task that names the owner (owner:: you / me / owner) is done by hand, never by a worker; the server skips it the same way. */
export const ownerDoes = (n: PNode) => /^(you|me|owner)$/i.test((n.owner ?? '').trim())
/** Ready tasks that will not go out yet, each with the server's plain reason (shares files with in-flight X; too big with
 *  no check a machine can run; yours to do by hand; ...). Gates, decisions and milestones are yours and shown under Needs you. */
export function notSendable(ix: Index): { n: PNode; why: string }[] {
  const out: { n: PNode; why: string }[] = []
  const server = serverVerdicts(ix)
  const whoMode = serverHasWho(ix.plan.nodes)
  for (const n of ix.plan.nodes) {
    if (!n.ready || n.children.length || HUMAN_KINDS.has(n.kind) || n.card) continue
    if (whoMode && whoOf(n, planHasRepo(ix.plan.meta)) !== 'builder') continue   // yours, your agent's or a researcher's: nothing waits to be sent
    if (server) { if (n.send?.state === 'held') out.push({ n, why: n.send.why }); continue }
    if (ownerDoes(n)) out.push({ n, why: 'yours to do by hand' })
    else if (n.held) out.push({ n, why: heldShort(ix, n) })
    else if (!n.accept.length) out.push({ n, why: 'add a “done when” line first' })
  }
  return out
}

/** Ready tasks held back from sending, restricted to `readyAll` (the leaves the phone is already
 *  counting as ready, with Needs, running and coming-up work taken out). This is `notSendable`
 *  and nothing else: when the server says who, that already leaves out your, your agent's and a
 *  researcher's tasks, which WhoReady lists by who. Listing held back again on top of WhoReady
 *  counted each of those tasks twice and made the headings add up past the number of tasks. */
export function heldBack(ix: Index, readyAll?: PNode[]): { n: PNode; why: string }[] {
  const ids = readyAll
    ? new Set(readyAll.map((n) => n.id))
    : new Set(ix.plan.nodes.filter((n) => !n.children.length && n.eff === 'ready' && n.id !== ix.plan.root).map((n) => n.id))
  return notSendable(ix).filter((w) => ids.has(w.n.id))
}

/** Does this task still wait on open work (so nothing can be done with it yet)? */
export const stillWaits = (ix: Index, n: PNode): boolean => (n.waiting_on ?? []).some((id) => { const d = ix.by.get(id); return !!d && OPEN(d) })

/** Why a "coming up" task is not the owner's yet: only the reason it waits, never "nothing to do" next to a control. */
export function comingUpSub(ix: Index, n: PNode): string {
  const w = (n.waiting_on ?? []).filter((id) => ix.by.has(id))
  return w.length ? `waits for ${ix.title(w[0])}${w.length > 1 ? ` +${w.length - 1}` : ''} to land` : 'later'
}

export type NeedKind = 'stop' | 'look' | 'review' | 'answer' | 'check' | 'unblock' | 'split'
/** `problem`: a stopped or blocked task. `your_check`: a question, a check or a finished task waiting on your look.
 *  `parked`: blocked only because its section was parked on purpose, or a check waiting on a date or a choice you have not
 *  made (`turn:: waiting`); the factory needs nothing from you today. `agent`: a check whose legwork the agent still owes. */
export type NeedClass = 'problem' | 'your_check' | 'parked' | 'agent'
export interface Need { id: string; why: string; kind: NeedKind; now: boolean; unlocks: number; cls: NeedClass; parkedBy?: { id: string; title: string; reason: string }; reason?: string }
export const NEED_CLASS_WORD: Record<NeedClass, string> = { problem: 'Problems', your_check: 'Checks for you', parked: 'Parked', agent: 'Your agent’s turn' }
/** What each of the two quiet groups is, on a line of its own under its heading. */
export const NEED_CLASS_NOTE: Partial<Record<NeedClass, string>> = { agent: 'Checks your agent has to prepare before they reach you.', parked: 'On purpose. Nothing here needs you.' }
/** Only problems and your checks are the owner's to act on; parked and agent-turn items are listed, never counted. */
export const isOwnerAct = (x: Pick<Need, 'cls'>): boolean => x.cls === 'problem' || x.cls === 'your_check'
/** The one group every check waiting on a date or an undecided choice sits in under Parked. */
export const WAITING_GROUP = { id: 'waiting', title: 'Waiting on a date or a choice you have not made', reason: '' }

/** Which class an owner item is in. The server says (`node.need`, with the parked section's own reason); an older server
 *  leaves it off, and then a stop is a problem, anything blocked is a problem, the rest is yours to check. */
function needClass(n: PNode, kind: NeedKind): Pick<Need, 'cls' | 'parkedBy' | 'reason'> {
  if (kind === 'stop') return { cls: 'problem' }
  if (kind === 'unblock') return n.need?.class === 'parked' ? { cls: 'parked', parkedBy: n.need.parked_by } : { cls: 'problem' }
  if (n.need?.class === 'agent') return { cls: 'agent', reason: n.need.reason }
  if (n.need?.class === 'waiting') return { cls: 'parked', parkedBy: WAITING_GROUP, reason: n.need.reason }
  return { cls: 'your_check' }
}

/** An auto plan's next builder task that the factory will not send because it is too big for one sitting: the
 *  owner has to split it (or allow more files), or that line of work stops with nothing on screen. */
const TOO_BIG_CODES = new Set(['too-big', 'too-many-files'])
function tooBigToSend(ix: Index, n: PNode): boolean {
  if ((ix.plan.meta.autonomy ?? '').trim() !== 'auto' || n.card || n.eff !== 'ready' || !n.ready) return false
  if (whoIsExplicit(n) && whoOf(n, planHasRepo(ix.plan.meta)) !== 'builder') return false  // set to you or your agent: never sent
  return (n.checks ?? []).some((c) => TOO_BIG_CODES.has(c.code))
}

/** What is waiting on the owner, in two groups: things to do now, and things that will come up later. */
export function needsAll(ix: Index): Need[] {
  const out: Need[] = []
  for (const n of ix.plan.nodes) {
    if (n.children.length || !OPEN(n) || n.id === ix.plan.root) continue
    const mine = isMine(n)
    if (agentLane(n)) continue  // the agent's own branch: it merges it, so it is not waiting on the owner
    let why = '', kind: NeedKind | null = null
    const on = ownerNeed(n, ix.plan.meta.autonomy)
    if (n.pipeline && !on && n.eff === 'review') continue  // the factory has it: checking or being reviewed
    if (on) { kind = on.kind === 'stop' ? 'stop' : 'look'; why = on.kind === 'stop' ? 'Stopped' : 'Look' }
    else if (n.eff === 'review') { const w = n.live?.worker_done || n.live?.kanban?.status === 'review'; kind = w ? 'look' : 'review'; why = w ? 'Look' : 'Review' }
    else if (n.kind === 'decision' && mine) { kind = 'answer'; why = 'Answer' }
    else if (n.kind === 'gate' && mine) { kind = 'check'; why = 'Your check' }
    else if (n.eff === 'blocked') {
      // sent held (and starting a moment later, or waiting for Start): queued, never a problem
      if (heldCardOf(n)) continue
      kind = 'unblock'; why = 'Unblock'
    }
    else if (tooBigToSend(ix, n)) { kind = 'split'; why = 'Split it' }
    if (!kind) continue
    // a question or check that still waits on open work cannot be answered yet: it is "coming up", never a thing to do now
    const early = (kind === 'answer' || kind === 'check') && stillWaits(ix, n)
    const now = !early && (!!on || n.eff === 'review' || n.eff === 'ready' || n.eff === 'blocked')
    out.push({ id: n.id, why, kind, now, unlocks: unlocks(ix, n.id), ...needClass(n, kind) })
  }
  // problems first, then your checks, then parked; inside a class the one that frees the most work
  const rank: Record<NeedClass, number> = { problem: 0, your_check: 1, agent: 2, parked: 3 }
  return out.sort((a, b) => rank[a.cls] - rank[b.cls] || b.unlocks - a.unlocks)
}
export const needsYou = (ix: Index): Need[] => needsAll(ix).filter((x) => x.now)
/** The items the owner has to do something about (not parked, not the agent's turn). */
export const needsActive = (ix: Index): Need[] => needsYou(ix).filter(isOwnerAct)
/** How many of each class, for the one-line summary and the group headings. */
export function needCounts(needs: Need[]): Record<NeedClass, number> {
  const c: Record<NeedClass, number> = { problem: 0, your_check: 0, parked: 0, agent: 0 }
  for (const x of needs) c[x.cls]++
  return c
}
/** "2 problems, 6 checks for you": the same words everywhere a count by class is said. */
export function needCountsText(needs: Need[], props = 0): string {
  const c = needCounts(needs)
  return [c.problem ? plural(c.problem, 'problem') : '', c.your_check ? `${c.your_check} ${c.your_check === 1 ? 'check' : 'checks'} for you` : '', props ? plural(props, 'proposal') : ''].filter(Boolean).join(', ')
}
/** THE owner count. Home, the phone Home, the plan list rows, the tab badge, the banner and the Needs panel all call this:
 *  what the owner has to act on (problems and checks, never the agent's turn, never parked, never a factory warning) plus open
 *  proposals. */
export const ownerCount = (ix: Index, props = 0): number => needsActive(ix).length + props

/** The word on a Needs row for one item. One place, so the desktop panel and the phone say the same thing. */
export function needWord(x: Need, n: PNode | undefined): string {
  if (x.cls === 'agent') return 'Your agent’s turn'
  if (x.cls === 'parked' && x.kind === 'check') return 'Waiting'
  if (x.kind === 'look' && n && approvedHold(n.pipeline)) return 'Approved, your accept'
  return ({ stop: 'Stopped', look: 'Look', review: 'Review', answer: 'Answer', check: 'Your check', unblock: x.cls === 'parked' ? 'Parked' : 'Blocked' } as Record<string, string>)[x.kind] ?? x.why
}

/** One owner item as the phone Home lists it, from the same Need the desktop panel lists. */
export interface HomeNeed { plan: string; plan_title: string; node: string; title: string; word: string; bad: boolean; since: number }
export function homeNeeds(ix: Index, since?: (id: string) => number): HomeNeed[] {
  return needsActive(ix).map((x) => {
    const n = ix.by.get(x.id)
    const ps = n?.pipeline?.since ? Date.parse(n.pipeline.since) / 1000 : NaN
    return { plan: ix.plan.path, plan_title: ix.plan.title, node: x.id, title: n?.title ?? x.id, word: needWord(x, n), bad: x.kind === 'stop' || x.kind === 'unblock', since: since?.(x.id) || (Number.isNaN(ps) ? 0 : ps) }
  })
}
/** The calm line for an empty Needs list. Never \"Nothing needs you\" beside a task that is the owner's turn. */
export function nothingNeedsYou(ix: Index | null, where = 'below'): string {
  const mine = ix ? whoGroups(ix)?.you ?? [] : []
  return mine.length ? `Nothing to check or answer. ${plural(mine.length, 'task')} of yours ${mine.length === 1 ? 'is' : 'are'} ready ${where}.` : 'Nothing needs you.'
}

/** Is the first load of the plan list still going? Only until the first answer (or an error) comes back: an empty vault is not \"loading\". */
export const plansLoading = (loaded: boolean, down: string | null): boolean => !loaded && !down

export const comingUp = (ix: Index): Need[] => needsAll(ix).filter((x) => !x.now)

/** The open leaf holding up the most other work. */
export function bottleneck(ix: Index): { id: string; n: number } | null {
  let best: { id: string; n: number } | null = null
  for (const n of ix.plan.nodes) {
    if (n.children.length || !OPEN(n) || n.id === ix.plan.root) continue
    const k = unlocks(ix, n.id)
    if (k >= 2 && (!best || k > best.n)) best = { id: n.id, n: k }
  }
  return best
}

export type Phrase = { t: string; id?: string; tone?: string }

/** Cut to at most n chars on a word boundary, with "…". Shorter strings come back unchanged (no ellipsis);
 *  a single word longer than the cap is cut at the cap, not returned whole. */
export function clipWords(s: string, n: number): string {
  const t = s.trim()
  if (t.length <= n) return t
  const cut = t.slice(0, n)
  const last = cut.lastIndexOf(' ')
  return (last > 0 ? cut.slice(0, last) : cut).trimEnd() + '…'
}
/** The line already says "was stopped"; the worker's own "stopped:" / "the worker stopped" opening is the same word twice. */
const STOP_ECHO = /^(?:stopped:|the worker stopped\b)\s*:?\s*/i
const stripStopEcho = (s: string): string => { let t = s.trim(); while (STOP_ECHO.test(t)) t = t.replace(STOP_ECHO, '').trim(); return t }

/** Why a task stopped, in full words: skip background reasons (risk score, manual-check floor) and name the real
 *  one. The "stopped:" / "the worker stopped" echo is dropped (an echo-only reason comes back empty). `stopWhy` is
 *  this cut at 140 for a status line; the question a stopped card asks is this uncut. */
function stopWhyFull(reasons: string[]): string {
  const real = reasons.filter((x) => !/^(only a person can check|risk \d|no risk score|no reviewer verdict|reviewer approved)/i.test(x))
  // a failed check is named: `verification is red: run: x; run: y` lists the ones that failed
  const red = real.map((x) => /^verification is red:\s*(.+)$/i.exec(x)).find(Boolean)
  if (red) return 'a check failed: ' + red[1]
  // bare `verification is red` only repeats the reason that follows it (tamper turns it red by itself)
  const r = (BARE_RED.test(real[0] ?? '') && real[1] ? real[1] : real[0]) ?? ''
  const t = stripStopEcho(r)
  if (/changes again/i.test(t)) return 'the reviewer found problems on the second try too, and it only gets one retry'
  if (/^tamper/i.test(t)) return 'it changed an existing test file'
  if (/verification is red|check(s)? failed/i.test(t)) return 'its checks failed'
  // a raw shell line from the reviewer is not a reason a person can read; the command itself is under the checks below
  if (/^(run|test|file|screen):|^cd |&&|\bgrep\b|\|\s*`?cd /i.test(t)) return /^reviewer blocked/i.test(t) ? 'the reviewer blocked it on a check that failed' : 'a check failed'
  if (/^reviewer blocked: run:|^reviewer blocked:.*(\/|&&)/i.test(t)) return 'the reviewer blocked it on a check that failed'
  if (/^scope:/i.test(t)) return 'it touched files outside its task'
  return t
}
/** Why a task stopped, as one short line for a status sentence: the first line of the reason, cut on a word boundary at
 *  140 with a visible "…". The whole reason is `stopQuestion`, shown once on the task's own page. */
export function stopWhy(reasons: string[]): string {
  const first = stopWhyFull(reasons).split('\n').map((l) => l.trim()).find(Boolean) ?? ''
  return clipWords(first, 140)
}

/** The question a stopped card asks, in plain words: its stop reason at full length (the status line's `stopWhy`
 *  is the same reason cut at 140). '' when there is no question: a card that is not stopped, or stopped with only
 *  bookkeeping reasons. Rendered as text, never as HTML (a reason with markdown fences stays plain text). */
export const stopQuestion = (reasons: string[] | undefined): string => {
  const rs = reasons ?? []
  return rs.length ? stopWhyFull(rs).trim() : ''
}

/** The question for display: whole up to 1500 chars (the engine keeps 2000), longer ones cut on a word boundary with the rest behind 'More'. */
export const stopQuestionShort = (q: string): string => clipWords(q.trim(), 1500)

/** Whether two stops share a reason (case- and punctuation-blind, one naming the other's question counts): the
 *  last two stops of a card, and when they do, a bare Start warns it will likely stop again. */
export function sameStopReason(a: string, b: string): boolean {
  const norm = (s: string) => s.toLowerCase().replace(/[^a-z0-9]+/g, ' ').trim()
  const x = norm(a)
  const y = norm(b)
  if (!x || !y) return false
  return x === y || (x.length >= 12 && y.length >= 12 && (x.includes(y) || y.includes(x)))
}

/** Whether a stop reason on the journal belongs to the card's CURRENT stop, not an older one: the pipeline's
 *  status line is the factory's reason cut at 140 (with the "the worker stopped:" echo when the worker itself
 *  stopped), so with the echo stripped it is a prefix of the journal's 300-char copy — or the two name the same
 *  stop in other words. Stops the factory never journals (a round cap, checks failed, a failed landing, a
 *  policy stop) never match, and the pipeline's own reason stands for those. */
export function stopIsCurrent(pipelineReasons: string[] | undefined, journalReason: string): boolean {
  const t = stripStopEcho((pipelineReasons ?? [])[0] ?? '')
  const j = (journalReason ?? '').trim()
  if (!t || !j) return false
  return t === j || j.startsWith(t) || sameStopReason(t, j)
}

/** A plain-language status line, built only from what the engine computed. */
export function statusLine(ix: Index): Phrase[] {
  const s = ix.plan.summary
  const pr = progress(ix)
  const out: Phrase[] = [{ t: `${pr.done} of ${pr.total} done.` }]
  const needsAll_ = needsYou(ix)
  const needs = needsAll_.filter(isOwnerAct)
  const parkedN = needsAll_.filter((x) => x.cls === 'parked').length
  const agentN = needsAll_.filter((x) => x.cls === 'agent').length
  const later = comingUp(ix).length
  const inFlight = ix.plan.nodes.filter((n) => !n.children.length && n.card && OPEN(n) && !ownerNeed(n, ix.plan.meta.autonomy) && (n.eff === 'active' || n.eff === 'review')).length
  if (inFlight) out.push({ t: ` ${inFlight} in progress.` })
  const b = bottleneck(ix)
  if (b && b.n > 1) out.push({ t: ' ' }, { t: ix.title(b.id), id: b.id }, { t: ` is holding up ${b.n} tasks.` })
  if (needs.length) out.push({ t: ` ${needs.length} ${needs.length === 1 ? 'thing needs' : 'things need'} you now${later ? `; ${later} more come${later === 1 ? 's' : ''} up later` : ''}.`, tone: 'you' })
  if (agentN) out.push({ t: ` ${agentN} waiting on your agent.` })
  if (parkedN) out.push({ t: ` ${parkedN} parked on purpose.` })
  const ready = sendable(ix).length
  if (ready) out.push({ t: ` ${ready} ready to send.` })
  if (s.errors) out.push({ t: ` ${s.errors} problem${s.errors === 1 ? '' : 's'} in the plan.`, tone: 'bad' })
  return out
}

/** The tasks a WhoReady group shows. The phone has no outline to point at, so it shows the whole list and
 *  the page scrolls; the desktop keeps the first six and names the outline for the rest. */
export function whoListShown<T>(list: readonly T[], phone: boolean): T[] {
  return phone ? [...list] : list.slice(0, 6)
}
/** The "and N more" sentence for a WhoReady group, or null when every task is shown. */
export function whoMoreHint(count: number, phone: boolean): string | null {
  return phone || count <= 6 ? null : `and ${count - 6} more. They are all in the outline.`
}
/** Ready work by who does it, for a server that says who (`serverHasWho`); null on an older one, where the lines stay as they were.
 *  `you` leaves out what Needs you already lists (questions, checks, finished work). */
export interface WhoGroups { you: PNode[]; agent: PNode[]; researcher: PNode[]; builder: PNode[] }
export function whoGroups(ix: Index): WhoGroups | null {
  if (!serverHasWho(ix.plan.nodes)) return null
  const repo = planHasRepo(ix.plan.meta)
  const asked = new Set(needsYou(ix).map((x) => x.id))
  const out: WhoGroups = { you: [], agent: [], researcher: [], builder: sendable(ix) }
  for (const n of ix.plan.nodes) {
    if (n.children.length || n.id === ix.plan.root || !n.ready || !OPEN(n) || n.card || asked.has(n.id) || HUMAN_KINDS.has(n.kind)) continue
    const w: Who = whoOf(n, repo)
    if (w === 'you' || w === 'agent' || w === 'researcher') out[w].push(n)
  }
  // yours to do: the one that frees the most work first (the lead line opens it)
  out.you.sort((a, b) => unlocks(ix, b.id) - unlocks(ix, a.id))
  return out
}
const countWord = (g: WhoGroups): string[] => [
  g.agent.length ? `${WHO_CAN.agent} ${g.agent.length}` : '',
  g.researcher.length ? `${WHO_CAN.researcher} ${g.researcher.length}` : '',
]
/** "Your agent can do 3. Researchers can do 1." (and "2 ready for builders." when `withBuilders`): the same words on the lead line and Home. */
export function whoLine(g: WhoGroups, withBuilders = false): string {
  return [...countWord(g), withBuilders && g.builder.length ? `${g.builder.length} ready for builders` : ''].filter(Boolean).join('. ') + (countWord(g).some(Boolean) || (withBuilders && g.builder.length) ? '.' : '')
}

/** What a ready task is waiting for, by who does it: purple ("your turn") is only the owner's. */
export function readyWord(ix: Index, n: PNode): string {
  if (HUMAN_KINDS.has(n.kind) && isMine(n)) return 'your turn'
  if (!serverHasWho(ix.plan.nodes)) return 'ready'
  switch (whoOf(n, planHasRepo(ix.plan.meta))) {
    case 'you': return 'your turn'
    case 'agent': return 'ready for your agent'
    case 'researcher': return 'ready for a researcher'
    default: return 'ready for builders'
  }
}

export interface NextAction { label: string; kind: 'open' | 'send' | 'workroom' | 'proposals' | 'resume'; id?: string; ids?: string[] }
/** `paused`: the factory is stopped, so a send is blocked and the line says to resume. `quiet`: nothing has checked this plan lately, so "it sends them itself within a minute" is not true. */
export interface LeadOpts { paused?: boolean; quiet?: boolean }
export interface NextStep { parts: Phrase[]; you: boolean; action?: NextAction }

/** The plan's next step while a task's sheet is open. Above another task's sheet the bare line ("Your turn, your
 *  check: X. Do it, then mark it done.") reads as that task's instruction, so it is labelled as the
 *  plan's; above the sheet of the very task it names it would only repeat the sheet, so it is hidden (null). */
export function nextForSheet(next: NextStep, selected: string | null): NextStep | null {
  if (!selected) return next
  if (next.parts.some((p) => p.id === selected) || next.action?.id === selected) return null
  return { ...next, parts: [{ t: "Plan's next step: " }, ...next.parts] }
}

/** "What happens next": one sentence and the one button that does it, derived from the same state as everything else. */
export function nextStep(ix: Index, atWork: number, props = 0, o: LeadOpts = {}): NextStep {
  const r = nextStepCore(ix, atWork, props, o)
  // a task for you plus open proposals: say both in the one sentence; the Needs list is the home of each
  if (r.you && props > 0 && r.action?.kind !== 'proposals') return { ...r, parts: [...r.parts, { t: ` ${plural(props, 'proposal')} also ${props === 1 ? 'waits' : 'wait'} for your say.` }] }
  // nothing else to do but proposals are open: the "nothing" lines below would be untrue
  return r
}

/** THE lead line: banner, phone and panel all read this. With the Needs list on screen (`listShown`) a lead that points at one of its
 *  items is the short count sentence; a lead about something else keeps its words and says how many more wait. */
export function lead(ix: Index, atWork: number, props: number, o: LeadOpts & { listShown?: boolean } = {}): NextStep {
  const next = nextStep(ix, atWork, props, o)
  return o.listShown === false ? next : leadShort(next, needsYou(ix), props)
}

function nextStepCore(ix: Index, atWork: number, props: number, o: LeadOpts): NextStep {
  const s = ix.plan.summary
  const needs = needsActive(ix)   // parked sections are never the next step
  const q = (id: string): Phrase => ({ t: `“${ix.title(id)}”`, id })
  const first = (k: NeedKind) => needs.find((x) => x.kind === k)
  const stop = first('stop')
  if (stop) {
    const why = stopWhy(ix.by.get(stop.id)?.pipeline?.reasons ?? [])
    return { you: true, parts: [{ t: 'Your turn: ' }, q(stop.id), { t: ` was stopped${why ? `: ${why}` : ''}. Open it to see what was found.` }],
      action: { label: 'Open it', kind: 'open', id: stop.id } }
  }
  const look = first('look')
  if (look) {
    const ln = ix.by.get(look.id)!
    // the Try button only exists with a preview and a thing only a person can try; the words must match it
    const tryIt = canTry(ix.plan, ln)
    const approved = approvedHold(ln.pipeline)
    return { you: true, parts: approved
      ? [{ t: 'Your turn: ' }, q(look.id), { t: ` was approved by the reviewer and waits on your accept: it changed a test file that was already there. Accept, or send back with what is wrong.` }]
      : tryIt
        ? [{ t: 'Your turn: try ' }, q(look.id), { t: '. It is built, checked and reviewed; only a person can tell if it works. Then Accept, or Send back with what is wrong.' }]
        : [{ t: 'Your turn: ' }, q(look.id), { t: look.unlocks ? ` is finished and waits for you. Accept or send back; ${planHasRepo(ix.plan.meta) ? `accepting it frees ${look.unlocks}.` : `${waitsOnThis(look.unlocks)}.`}` : ' is finished and waits for you. Accept or send back.' }],
      action: { label: tryIt ? 'Open it to try' : 'Open it', kind: 'open', id: look.id } }
  }
  const ans = first('answer')
  if (ans) {
    return { you: true, parts: [{ t: 'Your turn: answer ' }, q(ans.id), { t: ans.unlocks ? `. Then ${plural(ans.unlocks, 'more task')} can start.` : '.' }],
      action: { label: 'Answer it', kind: 'open', id: ans.id } }
  }
  const chk = first('check') ?? first('unblock') ?? first('review')
  // a review nobody waits on never outranks a task of yours that frees other work
  const mine = whoGroups(ix)?.you[0]
  const reviewIdle = !!chk && chk.kind === 'review' && !!mine && unlocks(ix, mine.id) > chk.unlocks
  if (chk && !reviewIdle) {
    const verb = chk.kind === 'check' ? 'your check: ' : chk.kind === 'unblock' ? 'unblock ' : 'review '
    return { you: true, parts: [{ t: `Your turn, ${verb}` }, q(chk.id), { t: chk.kind === 'check' ? '. Do it, then mark it done.' : '.' }], action: { label: 'Open it', kind: 'open', id: chk.id } }
  }
  // open proposals are the owner's too: never say nothing needs you while one waits
  const propWords = props > 0 ? `${plural(props, 'proposal')} ${props === 1 ? 'waits' : 'wait'} for your say.` : ''
  if (props > 0) return { you: true, parts: [{ t: `Your turn: ${propWords}` }], action: { label: props === 1 ? 'Look at it' : 'Look at them', kind: 'proposals' } }
  const send = sendable(ix)
  const wg = whoGroups(ix)
  if (wg && wg.you.length) {
    const f = wg.you[0]
    const frees = unlocks(ix, f.id)
    const builders = !o.paused
    return { you: true, parts: [{ t: 'Your turn: ' }, q(f.id), { t: (frees ? (planHasRepo(ix.plan.meta) ? `. Doing it frees ${plural(frees, 'task')}` : `. ${waitsOnThis(frees)}`) : '') + (wg.you.length > 1 ? `. ${wg.you.length - 1} more of yours are ready.` : '.') }, ...(whoLine(wg, builders) ? [{ t: ' ' + whoLine(wg, builders) }] : [])],
      action: { label: 'Open it', kind: 'open', id: f.id } }
  }
  // paused: sending is blocked, so the one thing to do is resume
  if (send.length && o.paused && !(wg && (wg.agent.length || wg.researcher.length))) {
    return { you: false, parts: [{ t: `Workers are paused. Resume to send ${plural(send.length, 'task')}.` }], action: { label: 'Resume', kind: 'resume' } }
  }
  if (wg && (wg.agent.length || wg.researcher.length) && !(send.length && factorySends(ix.plan.meta) && !atWork && !s.active)) {
    const f = wg.agent[0] ?? wg.researcher[0]
    const held = o.paused && send.length ? ` Workers are paused: resume to send ${plural(send.length, 'task')}.` : ''
    return { you: false, parts: [{ t: 'Next: ' + whoLine(wg, !o.paused) + ' Open one and press its button; nothing starts by itself.' + held }],
      action: { label: wg.agent.length ? 'Open the first for your agent' : 'Open the first for a researcher', kind: 'open', id: f.id } }
  }
  if (send.length && factorySends(ix.plan.meta) && !atWork && !s.active) {
    // "within a minute" is only true while something is checking the plan
    if (o.quiet) return { you: false, parts: [{ t: `Next: ${plural(send.length, 'task')} ${send.length === 1 ? 'is' : 'are'} ready for builders, but nothing has looked at this plan lately, so they may not go out by themselves. Send ${send.length === 1 ? 'it' : 'them'} now.` }],
      action: { label: `Send ${send.length} to builders`, kind: 'send', ids: send.map((n) => n.id) } }
    return { you: false, parts: [{ t: `Next: the factory sends ${plural(send.length, 'task')} to builders itself within a minute. Nothing needed from you.` }],
      action: { label: 'Send now', kind: 'send', ids: send.map((n) => n.id) } }
  }
  if (send.length) {
    const nx = (ix.plan.waves[1]?.nodes ?? []).filter((x) => !HUMAN_KINDS.has(ix.by.get(x)?.kind ?? '')).length
    return { you: false, parts: [{ t: `Next: send ${plural(send.length, 'task')} to builders. They run together${nx ? `, then ${nx} more open up.` : '.'}` }],
      action: { label: `Send ${send.length} to builders`, kind: 'send', ids: send.map((n) => n.id) } }
  }
  if (atWork > 0 || s.active > 0) {
    const k = atWork || s.active
    const auto = (ix.plan.meta.autonomy ?? '').trim().toLowerCase() === 'auto'
    const st = (x: string[]) => ix.plan.nodes.filter((n) => n.card && OPEN(n) && x.includes(n.pipeline?.stage ?? '')).length
    const b = st(['building', 'rework']), c = st(['verifying']), rv = st(['reviewing'])
    const what = [b ? `${b} building` : atWork && !c && !rv ? `${plural(k, 'builder')} working` : '', c ? `${c} being checked` : '', rv ? `${rv} with a reviewer` : ''].filter(Boolean).join(', ') || `${plural(k, 'task')} in progress`
    return { you: false, parts: [{ t: `Nothing needs you. ${what}` + (auto
      ? '; checks and a reviewer go over each one, and low-risk work lands by itself. This line changes colour when it is your turn.'
      : '. This line changes colour when one is ready for you to look at.') }],
      action: { label: 'Watch them work', kind: 'workroom' } }
  }
  if (s.leaves && s.done >= s.leaves) return { you: false, parts: [{ t: 'Everything is done.' }] }
  const later = comingUp(ix)
  if (later.length) return { you: false, parts: [{ t: 'Nothing needs you right now. Later: ' }, q(later[0].id), { t: '.' }] }
  if (isEmptyPlan(ix)) return { you: false, parts: [{ t: 'No tasks yet. Add the first one.' }] }
  return { you: false, parts: [{ t: 'Nothing to do right now. Open a task to see what it is waiting for.' }] }
}

const ACTOR: Record<string, string> = {
  web: 'You', cli: 'You', mcp: 'Your agent', agent: 'Your agent', dispatch: 'The factory', kanban: 'A builder',
  verify: 'The checks', reviewer: 'The reviewer', critic: 'The reviewer', integrate: 'The checks', factory: 'The factory', runner: 'The factory', harvest: 'The factory',
  'spec-writer': 'The planner', planner: 'The planner',
}
/** Who did it, in words a person would say. A run's own name ('lane-b-real-run') is a builder, whatever it is called. */
export const actorLabel = (a: string, code = true): string => {
  const w = ACTOR[a] ?? (/lane|run|build|worker/i.test(a) ? 'A builder' : a)
  return !code && w === 'A builder' ? 'Your agent' : w   // a plan with no repo has no builders: whoever ran it was your agent
}
/** Entries that are the machinery talking, not something that happened: a heartbeat, a graph refresh, a draft check that found nothing,
 *  or a plan edit that only touched the plan's own settings. They never reach the story. */
export function isNoise(e: JournalEntry): boolean {
  const k = e.kind ?? 'plan.apply'
  if (k === 'factory.heartbeat' || k === 'graph.refreshed' || k === 'plan.intake_checked' || k === 'inbox.added') return true
  if (k === 'plan.apply') {
    const ops = (e.ops ?? []) as { op?: string; field?: string }[]
    if (ops.length > 0 && ops.every((o) => o.op === 'meta')) return true
    // a run saving its finding: "finished X and wrote up what it found" already says it
    return ops.length > 0 && ops.some((o) => o.op === 'set' && o.field === 'finding') && ops.every((o) => o.op === 'status' || (o.op === 'set' && (o.field === 'finding' || o.field === 'status')))
  }
  return false
}

/** A factory summary in plain words. Older journal entries say "green", "in others' files" and so on. */
export function friendlySummary(s: string | null | undefined): string {
  if (!s) return ''
  return s.split(' · ').map((p) => p.trim())
    .filter((p) => !/in others' files$/.test(p) && !/^\(failures are/.test(p) && !/^\d+ manual$/.test(p))
    .map((p) => p.replace(/^(\d+) checks? green(, (\d+) red)?$/, (_, g, __, r) => r ? `${g} passed, ${r} failed` : `checks passed`)
      .replace(/^(\d+) checks? passed(, (\d+) failed)?$/, (_, g, __, r) => r ? `${g} passed, ${r} failed` : `checks passed`)
      .replace(/^tests (\d+) pass(?:, (\d+) fail)? \(was (\d+) pass\)(.*)$/, (_, n, f, w) => `${n} tests passing${f ? `, ${f} failing elsewhere` : ''}${w !== n ? ` (was ${w})` : ''}`)
      .replace(/^(\d+) files? changed$/, (_, n) => `${n} file${n === '1' ? '' : 's'} changed`))
    .join(' · ')
}

/** A "done when" line meant for a person, without the hints written for workers (ports, npm start, press Try it). */
export const manualText = (s: string) => s.replace(/^(?:manual|you):\s*/i, '')
  .replace(/\s*\((?:press Try it|npm start)\)\s*$/i, '').replace(/\s+at https?:\/\/(?:localhost|127\.0\.0\.1)(?::\d+)?\S*/gi, '').trim()


/** The plan opted into the old rule: every prose accept line is the owner's to check. */
export const legacyManual = (plan: PlanView): boolean => /^(true|yes|1)$/i.test(String(plan.meta.legacy_manual ?? '').trim())

/** Where the owner can try the plan's project, when the plan has a `preview:` line. */
export function tryUrl(plan: PlanView): string | null {
  if (!String(plan.meta.preview ?? '').trim()) return null
  const q = String(plan.meta.preview_query ?? '').trim()
  return '/try/' + plan.path.split('/').map(encodeURIComponent).join('/') + '/' + (q ? '?' + q.replace(/^\?/, '') : '')
}

/** The lines only the owner can check: the `you:` accept lines, prefix stripped. A plan with `legacy_manual: true`
 *  keeps the old rule (every line that is not a command is the owner's). */
export const manualLines = (n: PNode, legacy = false): string[] => {
  const you = n.accept.filter((a) => /^you:\s*\S/i.test(a.trim())).map(manualText)
  if (!legacy) return you
  const v = n.pipeline?.verify
  const fromCrit = (v?.criteria ?? []).filter((c) => c.kind === 'manual' || c.kind === 'you' || (c.ok == null && c.kind !== 'note')).map((c) => c.source_line)
  const extra = (v?.manual ?? []).filter((m) => !fromCrit.includes(m))
  const all = [...fromCrit, ...extra]
  return (all.length ? all : n.accept.filter((a) => !/^(run|test|file|screen):/i.test(a.trim()))).map(manualText)
}

/** Will a "Try it" button render for this task? Only when the plan has a preview and the task has a thing only a person can try.
 *  Every line or button that says "try" must ask this first (a stopped task never shows the button). */
export const canTry = (plan: PlanView, n: PNode | null | undefined): boolean =>
  !!n && !!tryUrl(plan) && n.pipeline?.stage !== 'stopped' && manualLines(n, legacyManual(plan)).length > 0

/** Factory reasons in words: drop the bookkeeping ones, explain the alarming ones. */
export const plainReasons = (rs: string[]): string[] => rs
  .filter((x) => !/^(no risk score|no reviewer verdict yet|verification is red|only a person can check part of this|risk \d+ \(< ?\d+\))$/.test(x))
  .map((x) => /changes again/i.test(x) ? 'the reviewer found problems on the second try too; a task only gets one retry before it comes to you' : x)
  .map((x) => x.replace(/^verification is red: (.+)$/i, 'a check failed: $1'))
  .map((x) => x.replace(/^changed tests: (.+)$/, 'it changed a test file that was already there ($1)'))
  .map((x) => x.replace(/^tamper: (.+)$/, 'it changed an existing test file ($1); the checks treat that as possibly weakening the tests')
    .replace(/^scope: /, 'it touched files outside its task: '))

const FIELD_WORD: Record<string, string> = { desc: 'notes', accept: '“done when” lines', code: 'files', needs: 'waits-for', size: 'size', owner: 'owner', kind: 'type', card: 'ticket', branch: 'branch', option: 'options' }

export function describeEntry(e: JournalEntry, title: (id: string) => string): string {
  const kind = e.kind ?? 'plan.apply'
  const node = e.node ? title(e.node) : ''
  switch (kind) {
    case 'card.dispatched': return `${node || 'a task'} sent ${(e as { role?: string }).role === 'review' ? 'to a reviewer' : 'to builders'}${e.card ? ` as ticket ${e.card}` : ''}`
    case 'run.finished': return `a builder finished ${node || 'a task'}${e.outcome ? ` (${e.outcome})` : ''}`
    case 'owner.action': return `${e.action === 'accept' ? 'accepted' : e.action === 'reject' ? 'rejected' : 'asked for changes to'} ${node || 'a task'}`
    case 'verify.result': return `checks ${e.ok ? 'passed' : 'failed'} for ${node || 'a task'}`
    case 'review.verdict': return `reviewer: ${e.verdict ?? 'verdict'} on ${node || 'a task'}`
    case 'decision.made': return `${node || 'a task'}: ${e.action === 'land' ? 'cleared to land' : e.action === 'rework' ? 'sent back for a second try' : e.action === 'stop' ? 'stopped for you' : e.action === 'ask' || e.action === 'you' ? 'waiting for your look' : String(e.action ?? 'decided')}`
    case 'factory.landed': return `${node || 'a task'} landed${e.commit ? ` as ${String(e.commit)}` : ''}`
    case 'factory.sent': { const ns = (e.nodes as string[] | undefined) ?? []; return `sent ${ns.length ? ns.map(title).join(', ') : 'the next round'} to builders` }
    case 'factory.rework': return `${node || 'a task'} went back to a builder with the reviewer's notes`
    case 'factory.undone': return `undid ${node || 'a task'}${e.revert ? ` (revert ${String(e.revert)})` : ''}`
    case 'factory.error': return `factory hit a problem on ${node || 'a task'}`
    case 'wave.integrated': return `round ${(e as { wave?: unknown }).wave ?? ''} ${e.ok ? 'fits together' : 'failed to fit together'}`
    case 'proposal.created': return 'proposed changes for you to look at'
    case 'proposal.accepted': return 'accepted the proposed changes'
    case 'proposal.dropped': return 'dropped a proposed change'
    case 'plan.drafted': return 'drafted the plan'
    case 'plan.critiqued': return 'checked the draft for gaps'
    case 'task.run.started': return `started on ${node || 'a task'}`
    case 'task.run.finished': return `finished ${node || 'a task'}${(e as { finding?: string }).finding ? ' and wrote up what it found' : ''}`
    case 'agent.reply': return 'replied'
    case 'lesson.proposed': return 'noted something to remember'
    case 'factory.paused': return 'stopped sending new work'
    case 'factory.resumed': return 'started sending work again'
    case 'plan.apply': break
    default: return kind.replace(/[._]/g, ' ')
  }
  const parts: string[] = []
  const all = (e.ops ?? []) as Record<string, unknown>[]
  // a sweep that only set who does what reads as one line, not a list of eighteen
  const whoSet = all.filter((o) => o.op === 'set' && o.field === 'who')
  if (whoSet.length > 1 && all.every((o) => o.op === 'set' && (o.field === 'who' || o.field === 'owner'))) return `chose who does ${whoSet.length} tasks`
  // a run writing up its finding sets `finding` and `status`: one line, not two raw field changes
  if (all.length && all.every((o) => o.op === 'status' || (o.op === 'set' && (o.field === 'finding' || o.field === 'status'))) && all.some((o) => o.op === 'set' && o.field === 'finding'))
    return `${typeof all[0].node === 'string' ? title(all[0].node) : 'a task'}: wrote up what it found`
  // an answer plus the status flip it causes reads as just the answer
  const answered = all.filter((o) => o.op === 'set' && o.field === 'answer')
  if (answered.length && all.every((o) => o.op === 'status' || (o.op === 'set' && o.field === 'answer'))) {
    const v = String(answered[0].value ?? '').trim()
    return `answered “${title(String(answered[0].node))}”${v ? `: ${v.length > 60 ? v.slice(0, 57).replace(/\s+\S*$/, '') + '…' : v}` : ''}`
  }
  for (const op of e.ops ?? []) {
    const o = op as Record<string, unknown>
    const nd = typeof o.node === 'string' ? title(o.node) : ''
    switch (o.op) {
      case 'status': parts.push(`${nd} → ${statusLabel(String(o.value))}`); break
      case 'add': parts.push(`added “${String(o.title)}”`); break
      case 'split': parts.push(`broke ${nd} into ${(o.children as unknown[] | undefined)?.length ?? 0} tasks`); break
      case 'link': parts.push(`${title(String(o.from))} now waits for ${title(String(o.to))}`); break
      case 'unlink': parts.push(`${title(String(o.from))} no longer waits for ${title(String(o.to))}`); break
      case 'rename': parts.push(`renamed to “${String(o.title)}”`); break
      case 'remove': parts.push(`removed ${nd}`); break
      case 'meta': break
      case 'desc': parts.push(`${nd}: edited the notes`); break
      case 'move': parts.push(`moved ${nd}`); break
      case 'set':
        if (o.field === 'card') parts.push(`${nd} sent to builders as ticket ${String(o.value)}`)
        else if (o.field === 'answer') parts.push(`answered “${nd}”${o.value ? `: ${String(o.value)}` : ''}`)
        else parts.push(`${nd}: changed ${FIELD_WORD[String(o.field)] ?? String(o.field)}`)
        break
      default: parts.push(`${String(o.op)} ${nd}`.trim())
    }
  }
  if (!parts.length) return 'edited the plan'
  return parts.slice(0, 3).join(', ') + (parts.length > 3 ? ` and ${parts.length - 3} more` : '')
}

export function ago(ts: number): string {
  const s = Date.now() / 1000 - ts
  if (s < 60) return 'just now'
  if (s < 3600) return `${Math.round(s / 60)} min ago`
  if (s < 86400) return `${Math.round(s / 3600)} h ago`
  return `${Math.round(s / 86400)} d ago`
}

/** The plan checker's words, said the way a person would. Unknown findings pass through, in sentence case. */
export function plainCheck(msg: string): string {
  let m = msg.trim()
  if (/^Size \w+ leaf\. Split before dispatch/i.test(m)) return 'Too big for one sitting. Split it.'
  if (/^Large node on the critical path/i.test(m)) return 'Big, and it holds up the finish. Splitting it shortens the plan.'
  if (/^No accept:: line/i.test(m)) return 'No “done when” line, so a worker cannot tell when it is finished.'
  if (/^No code:: anchors/i.test(m)) return 'No files listed, so clashes with parallel work cannot be worked out.'
  if (/^Decision without owner::/i.test(m)) return 'A question nobody is on the hook to answer.'
  m = m.replace(/::/g, ':')
  return m.charAt(0).toUpperCase() + m.slice(1)
}

// ---- Your-check cards: what it is for, what is already done, what you do (df-checks) ----

/** A node the owner is asked to check: a gate, or anything owned by them that is a leaf check (`gate` is the file's word, never shown). */
export const isCheckNode = (n: PNode): boolean => n.kind === 'gate' && n.children.length === 0

/** A node's field as clean lines: the API gives a list (repeated `key::` lines), older fixtures a string; a value with line breaks splits too. */
export function fieldLines(n: PNode, key: string): string[] {
  const raw = (n.fields as Record<string, string | string[] | undefined>)?.[key]
  const arr = raw === undefined ? [] : Array.isArray(raw) ? raw : [raw]
  return arr.flatMap((s) => String(s).split(/\r?\n/)).map((s) => s.trim()).filter(Boolean)
}

export const NOT_PREPARED = 'Your agent hasn\u2019t prepared this check yet.'

export interface CheckText {
  why: string            // one line: what this check is for
  whyFromNote: boolean   // no `why::`, so the first line of the node's own note stands in
  prepared: string[]     // evidence already put together for the owner
  youDo: string[]        // the concrete steps (with rough minutes)
  youDoFromAccept: boolean
  hasPrep: boolean       // `prepared::` is written
}

/** The three plain blocks of a check card, from `why::` / `prepared::` / `you_do::`. Missing fields fall back: the
 *  steps to the `you:` accept lines (or the note's first line), the reason to the note's first line. */
export function checkText(n: PNode, legacy = false): CheckText {
  const why = fieldLines(n, 'why').join(' ')
  const note = n.desc.trim().split('\n')[0]?.trim() ?? ''
  const prepared = fieldLines(n, 'prepared')
  const doLines = fieldLines(n, 'you_do')
  const acc = manualLines(n, legacy)
  const fallback = acc.length ? acc : [note].filter(Boolean)
  return {
    why: why || note, whyFromNote: !why && !!note,
    prepared, hasPrep: prepared.length > 0,
    youDo: doLines.length ? doLines : fallback, youDoFromAccept: !doLines.length,
  }
}

export interface NeedRow { token: string; id: string | null; title: string; done: boolean }

/** What a check waits on, one row each, with whether it is finished. Dropped counts as finished (nothing is waited for). */
export function waitRows(ix: Index, n: PNode, resolve: (ix: Index, t: string) => string | null): NeedRow[] {
  return n.needs.map((token) => {
    const id = resolve(ix, token)
    const d = id ? ix.by.get(id) : undefined
    return { token, id, title: d ? d.title : token, done: !!d && !OPEN(d) }
  })
}

/** One badge word for a check, which never contradicts the rows under it: waiting rows say waiting, otherwise it is the owner's turn. */
export function checkStatusWord(n: PNode, rows: NeedRow[]): string {
  if (n.eff === 'done') return 'You checked this'
  if (n.eff === 'dropped') return 'Dropped'
  if (n.need?.class === 'parked') return 'Parked'
  if (n.need?.class === 'waiting') return 'Not yet: waiting on a date or a choice'
  if (n.need?.class === 'agent') return 'Your agent’s turn first'
  if (n.eff === 'waiting' || rows.some((r) => !r.done)) return 'Not ready: waiting on earlier work'
  return 'Ready for you'
}

export type RichPart = { t: string; href?: string; code?: boolean }

/** Splits a line into text, `code`, [label](url) and bare http(s) links, so prepared evidence can carry links. */
export function richParts(s: string): RichPart[] {
  const out: RichPart[] = []
  const re = /\[([^\]]+)\]\((https?:\/\/[^)\s]+|\/[^)\s]*)\)|(https?:\/\/[^\s)]+)|`([^`]+)`/g
  let last = 0, m: RegExpExecArray | null
  while ((m = re.exec(s))) {
    if (m.index > last) out.push({ t: s.slice(last, m.index) })
    if (m[1]) out.push({ t: m[1], href: m[2] })
    else if (m[3]) out.push({ t: m[3].replace(/[.,;:]+$/, ''), href: m[3].replace(/[.,;:]+$/, '') })
    else out.push({ t: m[4], code: true })
    last = m.index + m[0].length - (m[3] && /[.,;:]+$/.test(m[3]) ? (m[3].match(/[.,;:]+$/)![0].length) : 0)
    re.lastIndex = last
  }
  if (last < s.length) out.push({ t: s.slice(last) })
  return out
}
