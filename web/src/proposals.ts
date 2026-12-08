// Proposal state logic with no React in it, so test/proposals.test.ts can run it under node.
// A proposal is a set of ops the owner accepts or drops as a whole (plangraph/proposals.py); the words here
// turn its fields into the short lines the list, the Needs rows and the sheet show.
import { api, ApiError } from './api'
import type { HeldApply, Op, Proposal, ProposalCounts, ProposalPreview } from './types'

// ------------------------------------------------------------------------------------------------ words
const EMPTY: ProposalCounts = { open: 0, accepted: 0, dropped: 0 }
const MAX_TITLE = 110
const plural = (n: number, one: string, many = one + 's') => `${n} ${n === 1 ? one : many}`
const cap = (s: string) => (s ? s.charAt(0).toUpperCase() + s.slice(1) : s)

/** First sentence of a reason, one line, trimmed to a readable length. */
export function firstSentence(text: string, max = MAX_TITLE): string {
  const t = (text ?? '').trim().replace(/\s+/g, ' ')
  if (!t) return ''
  const m = /^(.+?[.!?])(\s|$)/.exec(t)
  const s = m ? m[1] : t
  return s.length > max ? s.slice(0, max - 1).trimEnd() + '…' : s
}

/** What is left of the reason once its first sentence is the title ('' when it was all title). */
export function reasonRest(text: string): string {
  const t = (text ?? '').trim().replace(/\s+/g, ' ')
  const s = firstSentence(t, Infinity)
  return t.length > s.length ? t.slice(s.length).trim() : ''
}

/** Title: the first sentence of the reason, else what the first op is about. `titleOf` names an existing node. */
export function proposalTitle(p: Pick<Proposal, 'id' | 'reason' | 'ops'>, titleOf: (id: string) => string = (x) => x): string {
  const r = firstSentence(p.reason)
  if (r) return r
  const op = p.ops?.[0]
  if (op) {
    if (op.op === 'add' && typeof op.title === 'string') return `Add “${op.title}”`
    if (op.op === 'split' && typeof op.node === 'string') return `Break down “${titleOf(op.node)}”`
    const ref = [op.node, op.from, op.parent].find((x) => typeof x === 'string') as string | undefined
    if (ref) return `${cap(opVerb(op.op))} “${titleOf(ref)}”`
  }
  return `Proposal ${p.id}`
}
const opVerb = (o: string) => ({ status: 'change', set: 'change', desc: 'rewrite', rename: 'rename', remove: 'remove', move: 'move', link: 'link', unlink: 'unlink', undo: 'undo' } as Record<string, string>)[o] ?? 'change'

export interface OpCounts { added: number; sections: number; removed: number; changed: number }
/** Added tasks (add + split children), the sections among them counted apart, removed tasks, and distinct existing
 *  tasks changed. An added node that another added node sits under is a section, not a task: the plan's own
 *  "done" count (0/6) only counts tasks, so "adds 8 tasks" for 6 tasks and 2 sections read as a mismatch. */
export function opCounts(ops: Op[]): OpCounts {
  let added = 0, removed = 0
  const changed = new Set<string>()
  const adds = (ops ?? []).filter((o) => o.op === 'add')
  const newIds = new Set(adds.map((o) => String(((o.fields ?? {}) as Record<string, unknown>).id ?? '')).filter(Boolean))
  const parents = new Set(adds.map((o) => String(o.parent ?? '')).filter((x) => newIds.has(x)))
  let sections = 0
  for (const o of adds) {
    const id = String(((o.fields ?? {}) as Record<string, unknown>).id ?? '')
    if (id && parents.has(id)) sections++
    else added++
  }
  for (const o of ops ?? []) {
    if (o.op === 'split') { added += Array.isArray(o.children) ? o.children.length : 0; if (typeof o.node === 'string') changed.add(o.node) }
    else if (o.op === 'remove') removed++
    else if (o.op !== 'add') { const ref = [o.node, o.from].find((x) => typeof x === 'string') as string | undefined; if (ref) changed.add(ref) }
  }
  return { added, sections, removed, changed: changed.size }
}

/** \"adds 6 tasks in 2 sections, changes 1\": what the ops do, in the fewest words. */
export function opsWords(ops: Op[]): string {
  const c = opCounts(ops)
  const adds = c.added || c.sections ? `adds ${plural(c.added, 'task')}${c.sections ? ` in ${plural(c.sections, 'section')}` : ''}` : ''
  const parts = [adds, c.removed ? `removes ${plural(c.removed, 'task')}` : '', c.changed ? `changes ${c.changed}` : ''].filter(Boolean)
  return parts.length ? parts.join(', ') : plural((ops ?? []).length, 'edit')
}

/** Where it came from, in words. */
export function sourceWords(p: Pick<Proposal, 'source' | 'actor' | 'inbox_item' | 'gates'>): string {
  if (p.inbox_item) return 'from the inbox'
  if (['draft', 'model', 'planner'].includes((p.source ?? '').toLowerCase()) || (p.actor ?? '').toLowerCase().startsWith('planner')) return 'from the planner'
  if (p.actor === 'web') return 'held from your edit'
  if (p.actor === 'cli') return 'from the terminal'
  if (p.actor && p.actor !== 'proposal') return `from ${p.actor}`
  return 'held for your review'
}

/** The one line under a title: `adds 4 tasks, changes 1 · from the planner`. */
export const proposalSub = (p: Proposal): string => [opsWords(p.ops), sourceWords(p)].join(' · ')

/** Gates as sentences, work that was finished first: "It reopens finished work: X is done and would become 'next'". */
export function gateSentences(gates: string[]): string[] {
  const s = (gates ?? []).map(cap)
  return [...s.filter((g) => /reopens finished work/i.test(g)), ...s.filter((g) => !/reopens finished work/i.test(g))]
}

/** Impact lines for the summary: the server's, minus the "Needs your say because" ones (those are the gates, shown first). */
export const impactLines = (impact: string[] | undefined): string[] => (impact ?? []).filter((l) => !/^needs your say because/i.test(l))

/** The same slug the plan file gives a heading (plangraph/model.py slugify). */
export const slugify = (t: string): string => t.toLowerCase().replace(/[`*_\[\]()]/g, '').replace(/[^a-z0-9]+/g, '-').replace(/^-+|-+$/g, '') || 'node'

/** The server's impact lines say nodes by quoted id ('add-a-proper-how-to-play-screen-…') and use the plan file's own words
 *  (node, warn, accept::). Say tasks by title and use the words the rest of the app uses. `title` maps an id to a title or null. */
export function plainImpact(line: string, title: (id: string) => string | null, check?: (msg: string) => string): string {
  const name = (id: string) => title(id) ?? id
  let t = line.replace(/'(.+?)' \(([a-z0-9][a-z0-9-]*)\)/g, (_, tt, id) => `“${title(id) ?? tt}”`)
    .replace(/'([a-z0-9][a-z0-9-]{2,})'/g, (m, id) => (title(id) ? `“${title(id)}”` : m))
  const w = /^New (warn|error|info) on ([a-z0-9-]+): (.*)$/i.exec(line)
  if (w) t = `${w[1].toLowerCase() === 'info' ? 'Note' : 'Heads up'} for “${name(w[2])}”: ${check ? check(w[3]) : w[3]}`
  return t.replace(/^Adds (\d+) nodes?:/i, (_, n) => `Adds ${n} ${n === '1' ? 'task' : 'tasks'}:`).replace(/^Removes (\d+) nodes?:/i, (_, n) => `Removes ${n} ${n === '1' ? 'task' : 'tasks'}:`)
    .replace(/^Becomes ready to build:/i, 'Can be sent to a worker straight away:').replace(/^No longer ready to build:/i, 'Can no longer be sent yet:')
    .replace(/ goes from (\w+) to (\w+)$/, ' goes from $1 to $2').replace(/; no node is added, removed or changes state/, '; no task is added, removed or changes state')
}

/** Impact lines split into what to read (changes, warnings) and background notes ("New info on x: no code:: anchors") that fold away.
 *  Lines come back as the server wrote them; the sheet words each one with plainImpact. */
export function splitImpact(impact: string[] | undefined): { main: string[]; notes: string[] } {
  const raw = impactLines(impact)
  return { main: raw.filter((l) => !/^new info\b/i.test(l)), notes: raw.filter((l) => /^new info\b/i.test(l)) }
}

/** Does accepting reopen finished work? Then that sentence comes first, not in a red box. */
export const reopensWork = (p: Pick<Proposal, 'gates'>): boolean => (p.gates ?? []).some((g) => /reopens finished work/i.test(g))

export interface NewTask { title: string; size: string; done: string; parent: string }
const first = (v: unknown): string => (Array.isArray(v) ? String(v[0] ?? '') : typeof v === 'string' ? v : '')
const doneWhen = (f: Record<string, unknown> | undefined): string => first(f?.accept).replace(/^(you|run|test|file|screen):\s*/i, () => '')
/** The tasks the ops would add (an add, or the children of a split), for the "new tasks" list. */
export function newTasks(ops: Op[]): NewTask[] {
  const out: NewTask[] = []
  for (const o of ops ?? []) {
    if (o.op === 'add' && typeof o.title === 'string') {
      const f = o.fields as Record<string, unknown> | undefined
      out.push({ title: o.title, size: first(f?.size), done: doneWhen(f), parent: String(o.parent ?? '') })
    } else if (o.op === 'split' && Array.isArray(o.children)) {
      for (const c of o.children as Record<string, unknown>[]) {
        const f = c.fields as Record<string, unknown> | undefined
        if (typeof c.title === 'string') out.push({ title: c.title, size: first(f?.size), done: doneWhen(f), parent: String(o.node ?? '') })
      }
    }
  }
  return out
}

/** Age or, for a stale proposal, "Out of date" (the plan moved on). */
export const ageWord = (p: Pick<Proposal, 'stale' | 'created'>, ago: (t: number) => string): string => (p.stale ? 'Out of date' : ago(p.created))

// ------------------------------------------------------------------------------------------------ what the sheet offers
export interface Actions {
  /** the violet Accept is pressable */
  accept: boolean
  /** a separate "Accept with problems" (it asks again before it does anything) */
  override: boolean
  /** Redraft is offered: the plan moved and the request was kept */
  redraft: boolean
  drop: boolean
  /** the sentence that explains why Accept is off */
  note: string | null
}
export const STALE_NOTE = 'The plan moved on since this was drafted.'
/** Which buttons an open/decided proposal gets. `can_redraft` is what the server said (a 409's body), else whether a request was kept. */
export function actionsFor(p: Pick<Proposal, 'status' | 'stale' | 'problems' | 'request'>, canRedraft?: boolean): Actions {
  if (p.status !== 'open') return { accept: false, override: false, redraft: false, drop: false, note: null }
  const problems = (p.problems ?? []).length > 0
  if (p.stale) return { accept: false, override: false, redraft: canRedraft ?? !!p.request, drop: true,
    note: STALE_NOTE + ((canRedraft ?? !!p.request) ? '' : ' Drop it and ask again; this one kept no request to redraft from.') }
  if (problems) return { accept: false, override: true, redraft: false, drop: true, note: `The draft left ${plural(p.problems.length, 'problem')} open.` }
  return { accept: true, override: false, redraft: false, drop: true, note: null }
}

export type AcceptFailure = { kind: 'stale'; canRedraft: boolean; message: string } | { kind: 'gone'; message: string } | { kind: 'problems'; message: string } | { kind: 'other'; message: string }
/** Sort an accept/drop/redraft error: a 409 is the plan moving on (body.can_redraft says if redraft works), a 404 means it is gone. */
export function classifyFailure(e: unknown): AcceptFailure {
  const msg = e instanceof Error ? e.message : String(e)
  if (e instanceof ApiError) {
    if (e.status === 409) return { kind: 'stale', canRedraft: e.body?.can_redraft === true, message: msg }
    if (e.status === 404) return { kind: 'gone', message: msg }
    if (e.status === 400 && /unresolved problem/i.test(msg)) return { kind: 'problems', message: msg }
  }
  return { kind: 'other', message: msg }
}

/** Toast text for an accepted proposal: "Added 4 tasks" when it added some, else a plain "Accepted". */
export function acceptedWords(p: Proposal): { title: string; body: string } {
  const c = opCounts(p.ops)
  const title = c.added ? `Added ${plural(c.added, 'task')}` : `Accepted ${p.id}`
  return { title, body: impactLines(p.impact).slice(0, 2).join('. ') }
}

// ------------------------------------------------------------------------------------------------ the store
export interface PanelState { id: string | null }
export interface PState { path: string | null; open: Proposal[]; counts: ProposalCounts; loaded: boolean; panel: PanelState | null }
const blank = (path: string | null): PState => ({ path, open: [], counts: EMPTY, loaded: false, panel: null })

/** One tiny store so the chip, the Needs rows, the toast and the panel agree; React reads it with useSyncExternalStore. */
export function createProposalStore(load: (path: string) => Promise<{ items: Proposal[]; counts: ProposalCounts } | null> = (p) => api.proposals(p)) {
  let state = blank(null)
  const subs = new Set<() => void>()
  const set = (s: PState) => { state = s; subs.forEach((f) => f()) }
  const sameList = (a: Proposal[], b: Proposal[]) => a.length === b.length && a.every((x, i) => x.id === b[i].id && x.stale === b[i].stale && x.updated === b[i].updated)
  return {
    get: () => state,
    subscribe: (f: () => void) => { subs.add(f); return () => { subs.delete(f) } },
    /** The plan on screen. Another plan starts empty with the panel shut. */
    setPath(path: string | null) { if (path !== state.path) set(blank(path)) },
    /** Take a list from the server; ignored when it is for a plan that is no longer on screen. */
    put(path: string, list: { items: Proposal[]; counts: ProposalCounts }) {
      if (path !== state.path) return
      const open = list.items.filter((p) => p.status === 'open')
      const counts = list.counts ?? { ...EMPTY, open: open.length }
      if (state.loaded && sameList(open, state.open) && counts.open === state.counts.open && counts.accepted === state.counts.accepted && counts.dropped === state.counts.dropped) return
      set({ ...state, open, counts, loaded: true })
    },
    /** Look again. A server that can't answer (down, or too old to have proposals) leaves what we have alone. */
    async refresh() {
      const path = state.path; if (!path) return
      const list = await load(path).catch(() => null)
      if (list) this.put(path, list)
      else if (path === state.path && !state.loaded) set({ ...state, loaded: true })
    },
    openList() { set({ ...state, panel: { id: null } }) },
    openDetail(id: string) { set({ ...state, panel: { id } }) },
    close() { if (state.panel) set({ ...state, panel: null }) },
    /** After an accept or a drop: back to the list while more wait, else shut the panel. */
    afterDecision() { set({ ...state, panel: state.open.length ? { id: null } : null }) },
  }
}
export const proposalStore = createProposalStore()

/** The toast for an apply the server held: says why, and offers the proposal. */
export function heldToast(r: HeldApply, toast: (t: { kind: 'warn'; title: string; body: string; action: { label: string; run: () => void } }) => void, label?: string) {
  toast({ kind: 'warn', title: 'Held for your review' + (label ? ': ' + label : ''), body: r.message,
    action: { label: 'Open proposal', run: () => proposalStore.openDetail(r.proposal_id) } })
  void proposalStore.refresh()
}

export type { ProposalPreview }
