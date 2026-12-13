import type { Index } from './graph'
import type { Autopilot, PNode, Pipeline, Stage, Tier, WorkerActivity, WorkerStep } from './types'
import { heldCardOf } from './hold'
import { autosendOff } from './send'
import { APPROVED_WAIT, HUMAN_KINDS, agentLane, approvedHold, blockedByText, heldText, ownerNeed, plural, progress, sendable } from './plan-text'

/** The factory's six lanes. Several engine stages share one lane (queued sits in Planned, rework back in Building). */
export type Lane = 'planned' | 'building' | 'checking' | 'reviewing' | 'landed' | 'stopped'
export const LANES: { id: Lane; label: string; empty: string; hint?: string }[] = [
  { id: 'planned', label: 'Planned', empty: '—' },
  { id: 'building', label: 'Building', empty: '—' },
  { id: 'checking', label: 'Checking', empty: '—', hint: 'Its tests run here. No AI.' },
  { id: 'reviewing', label: 'Reviewing', empty: '—', hint: 'Opus reads the work and tries it.' },
  { id: 'landed', label: 'Landed', empty: 'Nothing has landed yet.' },
  { id: 'stopped', label: 'Stopped', empty: '—' },
]

/** Tiers in words, never the code alone. */
export const TIER_WORD: Record<Tier, string> = { T0: 'lands itself', T1: 'lands, spot check', T2: 'your turn', T3: 'stopped' }
export const tierWord = (t: Tier | null | undefined) => (t ? TIER_WORD[t] : '')

export const MODE_WORD: Record<string, string> = { off: 'nothing lands without your OK', shadow: 'watching only', auto: 'safe work lands itself' }

const LANE_OF: Record<Stage, Lane> = {
  planned: 'planned', queued: 'planned', building: 'building', rework: 'building', verifying: 'checking',
  reviewing: 'reviewing', landed: 'landed', stopped: 'stopped',
}

/** What a card sent held (queued, never started) says, on the board and in the lists. The server's pipeline says the same words. */
export const QUEUED_WORDS = 'queued, not started: press Start'

export interface FItem {
  id: string; title: string; lane: Lane; stage: Stage; tier: Tier | null
  /** the first reason, or what the task is waiting for */
  reason: string
  /** building: the worker's current step, from the live trace */
  step: string | null
  working: boolean; rework: boolean; derived: boolean
  /** planned: can it go out now, is it queued with a worker, or does it still wait on something */
  ready: 'ready' | 'queued' | 'waiting' | null
  act?: WorkerActivity; commit: string | null; landedAt: number | null; sinceAt: number | null
  needsYou: boolean
  /** the ticket to press Start on when this task was sent held and never ran; null otherwise */
  hold: string | null
  /** who has it right now, in words ("builder · my-model", "its tests run, no AI", "waiting for you"); null when nobody does */
  who: string | null
}

const ts = (s: string | null | undefined) => { const t = s ? Date.parse(s) : NaN; return Number.isNaN(t) ? null : t / 1000 }

/** A worker step as one short line. Paths are trimmed to the project; file contents are never shown. */
export function stepLine(s: WorkerStep | undefined): string | null {
  if (!s) return null
  if (s.kind === 'think') return 'thinking…'
  if (s.result) return `tests: ${s.result}`
  return s.text.replace(/\/root\/projects\/[^/\s]+\//g, '').replace(/^.*?\/star-hop\//, '').replace(/^\/[^\s]*\/(?=[^/\s]+\/[^/\s]+)/, '')
}

function failedRun(n: PNode): boolean {
  const k = n.live?.kanban
  return !!k && !k.missing && k.status === 'blocked' && !!k.last_run && /crash|fail|timed|gave|error/i.test(`${k.last_run.outcome ?? ''} ${k.last_run.status ?? ''}`)
}

/** One leaf task as a factory item, or null if it isn't factory work (a question, a group, finished-without-a-worker, dropped). */
export function factoryItem(ix: Index, n: PNode, act?: WorkerActivity): FItem | null {
  const f = factoryItemBase(ix, n, act)
  return f ? { ...f, who: whoFor(f, n, act) } : null
}

/** Who has this task right now, from what the board and the worker trace already say. */
function whoFor(f: FItem, n: PNode, act?: WorkerActivity): string | null {
  if (f.lane === 'building') {
    const name = n.live?.kanban?.assignee || 'a worker'
    const model = act?.model ? act.model.split('/').pop() : ''
    return model ? `${name} · ${model}` : name
  }
  if (f.lane === 'checking') return 'its tests run, no AI'
  if (f.lane === 'reviewing') return f.needsYou ? 'waiting for you' : 'a reviewer is reading it'
  if (f.lane === 'stopped') return 'waiting for you'
  return null
}

function factoryItemBase(ix: Index, n: PNode, act?: WorkerActivity): FItem | null {
  if (n.children.length || n.id === ix.plan.root || HUMAN_KINDS.has(n.kind)) return null
  const p: Pipeline | null | undefined = n.pipeline
  const k = n.live?.kanban
  const base = { id: n.id, title: n.title, step: null as string | null, working: false, rework: false, ready: null as FItem['ready'], act,
    commit: p?.commit ?? null, landedAt: ts(p?.landed_at), sinceAt: ts(p?.since), needsYou: false, who: null as string | null, hold: heldCardOf(n) }
  if (p) {
    const lane = LANE_OF[p.stage] ?? 'planned'
    const working = lane === 'building' && (act?.status === 'running' || k?.status === 'running' || p.stage === 'building' || p.stage === 'rework')
    const stepped = lane === 'building' ? stepLine(act?.steps?.[act.steps.length - 1]) : null
    const planned = lane === 'planned'
    let reason = approvedHold(p) && p.stage !== 'landed' ? APPROVED_WAIT : p.reasons?.[0] ?? ''
    if (!reason && planned) reason = n.held ? heldText(ix, n) : n.eff === 'waiting' ? blockedByText(ix, n) : p.stage === 'queued' ? 'queued, not started' : 'ready to send'
    if (!reason && lane === 'checking') reason = 'running its checks'
    if (!reason && lane === 'reviewing') reason = ownerNeed(n, ix.plan.meta.autonomy) ? 'a reviewer has read it; your turn' : 'a reviewer is reading it'
    return { ...base, lane, stage: p.stage, tier: p.tier, reason, step: stepped, working, rework: p.stage === 'rework', derived: false,
      ready: planned ? (p.stage === 'queued' ? 'queued' : n.eff === 'waiting' || n.held ? 'waiting' : 'ready') : null,
      needsYou: !!ownerNeed(n, ix.plan.meta.autonomy) }
  }
  // ---- no pipeline from the server: read the stage off status, the board ticket and the worker trace
  if (n.eff === 'dropped') return null
  if (n.eff === 'done' || n.status === 'done') return n.card ? { ...base, lane: 'landed', stage: 'landed', tier: null, reason: 'accepted', derived: true } : null
  const stepped = stepLine(act?.steps?.[act.steps.length - 1])
  if (n.card && k && !k.missing) {
    if (failedRun(n)) return { ...base, lane: 'stopped', stage: 'stopped', tier: 'T3', reason: k.last_run?.summary?.split('\n')[0] || 'the worker failed', derived: true, needsYou: true }
    if (act?.status === 'running' || k.status === 'running') return { ...base, lane: 'building', stage: 'building', tier: null, reason: 'worker is building', step: stepped, working: true, derived: true }
    if (n.live?.worker_done || k.status === 'review' || n.eff === 'review') return { ...base, lane: 'reviewing', stage: 'reviewing', tier: 'T2', reason: 'a worker finished it; you check it', derived: true, needsYou: true }
    if (k.status === 'blocked') return { ...base, lane: 'planned', stage: 'queued', tier: null, reason: QUEUED_WORDS, ready: 'queued', derived: true }
    return { ...base, lane: 'planned', stage: 'queued', tier: null, reason: 'waiting for a worker', ready: 'queued', derived: true }
  }
  if (n.eff === 'active') return { ...base, lane: 'building', stage: 'building', tier: null, reason: 'in progress', step: stepped, working: !!n.card, derived: true }
  if (agentLane(n)) return { ...base, lane: 'reviewing', stage: 'reviewing', tier: null, reason: `on its branch ${n.branch}; the agent merges it`, derived: true }
  if (n.eff === 'review') return { ...base, lane: 'reviewing', stage: 'reviewing', tier: 'T2', reason: 'ready for your look', derived: true, needsYou: true }
  if (n.eff === 'blocked') return { ...base, lane: 'stopped', stage: 'stopped', tier: 'T3', reason: 'marked blocked', derived: true, needsYou: true }
  const why = n.held ? heldText(ix, n) : n.eff === 'waiting' ? blockedByText(ix, n) : n.ready ? (n.accept.length ? 'ready to send' : 'needs a “done when” line first') : 'not started'
  return { ...base, lane: 'planned', stage: 'planned', tier: null, reason: why, ready: n.eff === 'waiting' || n.held || !n.ready ? 'waiting' : 'ready', derived: true }
}

export function factoryItems(ix: Index, acts: Record<string, WorkerActivity>): FItem[] {
  const out: FItem[] = []
  for (const n of ix.plan.nodes) { const f = factoryItem(ix, n, acts[n.id]); if (f) out.push(f) }
  return out
}

/** Is any work running right now? Decides the default tab. */
export function anyRunning(items: FItem[]): boolean {
  return items.some((f) => f.lane === 'building' || f.lane === 'checking' || f.lane === 'reviewing')
}

export const byLane = (items: FItem[]) => {
  const m: Record<Lane, FItem[]> = { planned: [], building: [], checking: [], reviewing: [], landed: [], stopped: [] }
  for (const f of items) m[f.lane].push(f)
  const rank = { queued: 0, ready: 1, waiting: 2 } as Record<string, number>
  m.planned.sort((a, b) => (rank[a.ready ?? 'waiting'] - rank[b.ready ?? 'waiting']) || (a.id < b.id ? -1 : 1))
  m.landed.sort((a, b) => (b.landedAt ?? 0) - (a.landedAt ?? 0))
  return m
}


// ------------------------------------------------------------------------------------------ phone factory

/** The phone's factory shows the desktop board's lanes, same names, same order (Stopped first, and only when something is stopped),
 *  stacked as sections. Built on byLane, so the board and the phone always agree on which lane a task is in. */
export const PHONE_ORDER: Lane[] = ['stopped', 'planned', 'building', 'checking', 'reviewing', 'landed']
export function phoneLanes(items: FItem[]): { id: Lane; label: string; items: FItem[] }[] {
  const l = byLane(items)
  return PHONE_ORDER.filter((id) => id !== 'stopped' || l.stopped.length).map((id) => ({ id, label: LANES.find((x) => x.id === id)!.label, items: l[id] }))
}

/** One word for where a card is, said the way its lane is named; the same word on every row of a lane. */
export function laneWord(f: FItem): string {
  switch (f.lane) {
    case 'building': return f.rework ? 'Building, second try' : 'Building'
    case 'checking': return 'Checking'
    case 'reviewing': return f.needsYou ? 'Your check' : 'Reviewing'
    case 'stopped': return 'Stopped'
    case 'landed': return 'Landed'
    default: return f.ready === 'ready' ? 'Ready to send' : f.ready === 'queued' ? 'Queued' : 'Waiting'
  }
}

/** A stopped card's first reason as a person would say it: a failing shell command becomes "a check failed". */
export const saidPlain = (r: string) => /^(run|test|file|screen):|^cd |&&|\bgrep\b|^verification is red/i.test(r) ? 'a check failed'
  : /^tamper/i.test(r) ? 'it changed an existing test file'
  : /^scope:/i.test(r) ? 'it touched files outside its task' : r

/** Cards that are moving on their own right now (the badge on the Factory tab). A review waiting on the owner is the owner's, not running. */
export const runningCount = (items: FItem[]): number =>
  items.filter((f) => f.lane === 'building' || f.lane === 'checking' || (f.lane === 'reviewing' && !f.needsYou)).length

/** "3 min", "1 h 12 min", "2 days": how long something has been where it is. */
export function sinceWord(secs: number): string {
  const s = Math.max(0, Math.round(secs))
  if (s < 60) return 'under a minute'
  const m = Math.floor(s / 60)
  if (m < 60) return `${m} min`
  const h = Math.floor(m / 60)
  if (h < 24) return m % 60 ? `${h} h ${m % 60} min` : `${h} h`
  const d = Math.floor(h / 24)
  return d === 1 ? '1 day' : `${d} days`
}

/** When this card got to where it is (nowSec = seconds since the epoch). */
export function ageSecs(f: FItem, nowSec: number): number | null {
  const from = f.lane === 'landed' ? f.landedAt : f.lane === 'building' ? (f.act?.started ?? f.sinceAt) : f.sinceAt
  return from ? Math.max(0, nowSec - from) : null
}

/** The stage in words an owner would say. */
export function stageWords(f: FItem): string {
  switch (f.lane) {
    case 'building': return f.rework ? 'Building, second try' : 'Building'
    case 'checking': return 'Being checked'
    case 'reviewing': return f.needsYou ? 'Your turn to look' : 'Being reviewed'
    case 'stopped': return 'Stopped, needs you'
    case 'landed': return 'Landed'
    default: return f.ready === 'ready' ? 'Ready to send' : f.ready === 'queued' ? 'Queued for a builder' : 'Waiting'
  }
}

/** Which pause is on: null (running), 'sending' (Stop sending new work) or 'now' (Stop now). */
export const pauseLevel = (a: Autopilot | null | undefined): 'sending' | 'now' | null => !a?.paused ? null : a.pause === 'now' ? 'now' : 'sending'
/** Stop now is offered only where the server says the plan is lane-flow. */
export const canStopNow = (a: Autopilot | null | undefined) => a?.flow === 'lane'
export const PAUSE_WORDS = {
  sending: { button: 'Stop sending new work', on: 'Not sending new work', hint: 'Nothing new goes to builders. Work already running still finishes, gets reviewed and lands.' },
  now: { button: 'Stop now', on: 'Stopped now', hint: 'Running tasks are parked and their builders stopped.' },
}
export const STOP_NOW_CONFIRM = 'Parks running tasks and stops their builders'

/** What the factory is doing right now, by stage, said once: \"1 building, 2 being checked\". A review that waits on the owner is not \"busy\" and is not counted. */
export function busyWords(items: FItem[]): string {
  const c = (l: Lane) => items.filter((f) => f.lane === l && !(l === 'reviewing' && f.needsYou)).length
  const b = c('building'), k = c('checking'), r = c('reviewing')
  return [b ? `${b} building` : '', k ? `${k} being checked` : '', r ? `${r} with a reviewer` : ''].filter(Boolean).join(', ')
}

/** Why workers are not working, or what they are doing, built from the plan, the autopilot state and the cards. */
export function workersLine(ix: Index, items: FItem[], auto: Autopilot | null, atWork: number, quiet = false): { head: string; why: string } | null {
  if (!auto) return null
  const sendN = sendable(ix).length
  const queued = items.filter((f) => f.lane === 'planned' && f.ready === 'queued').length
  if (pauseLevel(auto) === 'now') return { head: 'Workers stopped', why: 'Running tasks are parked and their builders stopped. Nothing moves until you resume.' }
  if (auto.paused) {
    const waiting = sendN + queued
    return { head: 'Workers paused', why: waiting ? `${plural(waiting, 'task')} ready, but nothing new starts until you resume.` : 'Nothing new starts until you resume.' }
  }
  if (atWork > 0) return { head: `${plural(atWork, 'builder')} working`, why: MODE_WORD[auto.mode] ?? auto.mode }
  const head = 'Builders ready, none working now'
  const autoSend = auto.mode === 'auto' && !autosendOff(ix.plan.meta)
  if (queued) return { head, why: `${plural(queued, 'task')} queued, waiting for a free builder.` }
  if (sendN && autoSend) return { head, why: quiet ? `${plural(sendN, 'task')} ready for builders, but nothing has looked at this plan lately. Send ${sendN === 1 ? 'it' : 'them'} yourself.` : `${plural(sendN, 'task')} ready; the factory sends ${sendN === 1 ? 'it' : 'them'} to builders itself within a minute.` }
  if (sendN) return { head, why: `${plural(sendN, 'task')} ready, but nothing has been sent. ${auto.mode === 'auto' ? 'Nothing is sent until you send it; tick Keep going in the Send dialog and the factory carries on.' : 'Builders only start when you send them.'}` }
  const busy = items.filter((f) => f.lane === 'checking' || (f.lane === 'reviewing' && !f.needsYou)).length
  if (busy) return { head, why: `${plural(busy, 'task')} being checked or reviewed; nothing is being built.` }
  const mine = items.filter((f) => f.needsYou).length
  const held = ix.plan.nodes.filter((n) => n.ready && n.held && !n.children.length).length
  if (held) return { head, why: `${plural(held, 'ready task')} waiting its turn because ${held === 1 ? 'it shares' : 'they share'} files with work in progress.` }
  if (mine) return { head, why: `Nothing to send: the rest is waiting on you.` }
  const pr = progress(ix)
  if (pr.total && pr.done >= pr.total) return { head: 'Everything is done', why: 'Nothing left for builders.' }
  return { head, why: 'Nothing ready to send: what is left waits on other tasks.' }
}
