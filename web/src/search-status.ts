import type { Index } from './graph'
import type { PNode, WorkerActivity } from './types'
import { OPEN, agentLane, blockedByText, heldText, needsYou, ownerNeed, stopWhy, unlocks } from './plan-text'
import { factoryItem } from './pipeline'

/** Every typed word must appear in the row, as typed. cmdk's own scoring matches letters scattered across a long title,
 *  so "door" found tasks with no "door" in them. Rows made by the status search (value starts with STATUS_PREFIX) score
 *  above name matches, so "stopped" lists the stopped tasks before a task that merely has "stop" in its title. */
export const STATUS_PREFIX = 'status:'
export const palFilter = (value: string, search: string): number => {
  const v = value.toLowerCase(), words = search.toLowerCase().split(/\s+/).filter(Boolean)
  if (!words.length) return 1
  let score = 0
  for (const w of words) { const i = v.indexOf(w); if (i < 0) return 0; score += i === 0 || v[i - 1] === ' ' ? 1 : 0.6 }
  return score / words.length + (v.startsWith(STATUS_PREFIX) ? 1 : 0)
}

export type StatusKind = 'stopped' | 'needs' | 'building' | 'waiting'

const norm = (q: string) => {
  let s = q.toLowerCase().replace(/[?!.,]/g, '').replace(/['’]/g, '').replace(/\bwhats\b/g, 'what is').replace(/\s+/g, ' ').trim()
  for (let prev = ''; prev !== s;) { prev = s; s = s.replace(/^(show me|show|list|find|all|the|my|any|me) /, '') }
  return s
}

const PHRASES: [StatusKind, RegExp][] = [
  ['needs', /^(what|which|anything)( tasks?| things?)? (needs?|need) (me|you|my (attention|look|say)|your (attention|look|say))$/],
  ['needs', /^(what|which|anything) (is |are )?waiting (on|for) (me|you)$/],
  ['needs', /^(needs? (me|you)|needs? (my|your) (attention|look|say)|waiting (on|for) (me|you)|my turn|your turn|what do i (need|have) to do)$/],
  ['stopped', /^(why|what|which)( (did|has|have|is|are|was|were|does|do))?( the)?( (it|they|that|this|tasks?|things?|work|plan))? ?(stop|stops|stopped|failed|fail)( \w+)?$/],
  ['stopped', /^(why|what|which)( \w+){0,3} (stop|stops|stopped)( \w+)?$/],
  ['stopped', /^(stopped|stop|stops|failed|stopped tasks?|failed tasks?)$/],
  ['building', /^(what is )?(building|being built|in progress|running|working|at work|under way|underway|building now|running now)$/],
  ['building', /^what (is|are) (being built|running|building|in progress|workers doing)$/],
  ['waiting', /^(what is )?(waiting|blocked|queued|on hold|held up|waiting its turn)$/],
  ['waiting', /^what (is|are) (waiting|blocked|queued|held up)$/],
]

/** Does the whole query ask for a status ("stopped", "why did it stop", "what needs me", "building", "waiting")?
 *  Whole-query only: "stopped clock" is a task name, not a status question. */
export function parseStatusQuery(q: string): StatusKind | null {
  const s = norm(q)
  if (!s) return null
  for (const [k, re] of PHRASES) if (re.test(s)) return k
  return null
}

export const STATUS_HEAD: Record<StatusKind, { heading: string; empty: string }> = {
  stopped: { heading: 'Stopped', empty: 'Nothing is stopped.' },
  needs: { heading: 'Needs you', empty: 'Nothing needs you.' },
  building: { heading: 'Building now', empty: 'Nothing is being built.' },
  waiting: { heading: 'Waiting', empty: 'Nothing is waiting.' },
}

export interface StatusRow { id: string; title: string; why: string }

const tasks = (ix: Index): PNode[] => ix.plan.nodes.filter((n) => !n.children.length && n.id !== ix.plan.root && OPEN(n))

/** Why a stopped task stopped, in one line, from the same fields the Home list uses (pipeline reasons and review). */
export function stoppedWhy(n: PNode): string {
  const p = n.pipeline
  const r = stopWhy(p?.reasons ?? [])
  if (r) return r
  if (p?.review?.verdict === 'block') return 'the reviewer blocked it'
  if (p?.review?.verdict === 'changes') return 'the reviewer asked for changes'
  return p ? 'stopped; no reason recorded' : 'marked blocked'
}

const isStopped = (ix: Index, n: PNode) => !agentLane(n) && (n.pipeline ? n.pipeline.stage === 'stopped' || ownerNeed(n, ix.plan.meta.autonomy)?.kind === 'stop' : n.eff === 'blocked')

/** The tasks behind one status, each with a one-line reason; the ones holding up the most work first. */
export function statusRows(ix: Index, kind: StatusKind, acts: Record<string, WorkerActivity> = {}): StatusRow[] {
  const rows: StatusRow[] = []
  const add = (n: PNode, why: string) => rows.push({ id: n.id, title: n.title, why })
  if (kind === 'needs') {
    for (const x of needsYou(ix)) {
      const n = ix.by.get(x.id)!
      add(n, x.kind === 'stop' ? stoppedWhy(n) : x.kind === 'look' ? 'ready for your look' : x.kind === 'review' ? 'ready for your review'
        : x.kind === 'answer' ? 'a question only you can answer' : x.kind === 'check' ? 'a check only you can do' : blockedByText(ix, n))
    }
    return rows
  }
  for (const n of tasks(ix)) {
    if (kind === 'stopped') { if (isStopped(ix, n)) add(n, stoppedWhy(n)); continue }
    const f = factoryItem(ix, n, acts[n.id])
    if (kind === 'building') {
      if (!f || f.needsYou || !['building', 'checking', 'reviewing'].includes(f.lane)) continue
      add(n, f.step ?? (f.lane === 'checking' ? 'its checks are running' : f.lane === 'reviewing' ? 'a reviewer is reading it' : f.rework ? 'building, second try' : f.who ? `being built by ${f.who}` : 'being built'))
    } else if (f ? f.lane === 'planned' && f.ready !== 'ready' : n.eff === 'waiting') {
      add(n, f?.reason || (n.held ? heldText(ix, n) : blockedByText(ix, n)))
    }
  }
  return kind === 'stopped' ? rows.map((r, i) => ({ r, i, u: unlocks(ix, r.id) })).sort((a, b) => b.u - a.u || a.i - b.i).map((x) => x.r) : rows
}

export interface Found { id: string; title: string; /** the reason, for a status match; null for a name match */ why: string | null }

/** What the palette lists for a query, in order. A status query puts the tasks in that status first, each with its reason;
 *  tasks that only match by name (a title with "stop" in it) come after, and never before a task that really is stopped. */
export function searchTasks(ix: Index, query: string, acts: Record<string, WorkerActivity> = {}): { kind: StatusKind | null; found: Found[] } {
  const kind = parseStatusQuery(query)
  const byName = (skip: Set<string>): Found[] => ix.plan.nodes
    .filter((n) => n.id !== ix.plan.root && !skip.has(n.id) && palFilter(`${n.title} ${n.id}`, query) > 0 && query.trim())
    .map((n) => ({ id: n.id, title: n.title, why: null }))
  if (!kind) return { kind, found: byName(new Set()) }
  const rows = statusRows(ix, kind, acts)
  return { kind, found: [...rows, ...byName(new Set(rows.map((r) => r.id)))] }
}
