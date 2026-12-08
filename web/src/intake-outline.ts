// A held intake draft as an outline: sections > tasks, with the decisions the owner still has to make.
// Pure (no React, no CSS): built from the proposal's `add` ops, so web tests import it directly.
import type { Op, Proposal } from './types'
import { checkedLine, criticRows, type DraftFindings } from './proposal-findings'
import { WHOS, WHO_LABEL, inferWho, isWho, type Who } from './who'

export interface OutlineTask { id: string; title: string; size: string; kind: string; who: Who; done: string; owner: string; needs: string[]; desc: string }
export interface OutlineDecision { id: string; title: string; question: string; options: string[] }
export interface OutlineSection { id: string; title: string; tasks: OutlineTask[] }
export interface Outline {
  decisions: OutlineDecision[]
  sections: OutlineSection[]
  counts: { sections: number; tasks: number; decisions: number; who: Record<Who, number> }
}

const arr = (v: unknown): string[] => (Array.isArray(v) ? v.map(String) : typeof v === 'string' && v ? [v] : [])
const str = (v: unknown): string => (Array.isArray(v) ? String(v[0] ?? '') : typeof v === 'string' ? v : '')
/** "you: deposit refund received" → "deposit refund received"; a run: line keeps its command, a file: line its path. */
export const doneLine = (accept: string): string => accept.replace(/^(you|manual|screen):\s*/i, '').replace(/^run:\s*/i, 'command succeeds: ').replace(/^file:\s*/i, 'file exists: ')

/** `hasRepo`: the plan has a repo, which is what makes a task with code a builder's when the draft names nobody. */
export function buildOutline(ops: Op[], hasRepo = false): Outline {
  const adds = (ops ?? []).filter((o) => o.op === 'add' && typeof o.title === 'string')
  const info = adds.map((o, i) => {
    const f = (o.fields ?? {}) as Record<string, unknown>
    return { i, id: str(f.id) || `n${i}`, title: String(o.title), parent: String(o.parent ?? 'root'), kind: str(f.kind), f, desc: str(o.desc) }
  })
  const byId = new Map(info.map((n) => [n.id, n]))
  const kids = new Map<string, typeof info>()
  for (const n of info) kids.set(n.parent, [...(kids.get(n.parent) ?? []), n])
  const isDecision = (n: (typeof info)[number]) => n.kind === 'decision'
  const task = (n: (typeof info)[number]): OutlineTask => ({
    id: n.id, title: n.title, size: str(n.f.size), kind: n.kind || 'task', desc: n.desc,
    who: isWho(str(n.f.who).toLowerCase()) ? (str(n.f.who).toLowerCase() as Who) : inferWho({ kind: n.kind, owner: str(n.f.owner), code: arr(n.f.code) }, hasRepo),
    done: doneLine(str(n.f.accept)), owner: str(n.f.owner), needs: arr(n.f.needs),
  })

  const decisions: OutlineDecision[] = info.filter(isDecision).map((n) => ({
    id: n.id, title: n.title, question: n.desc, options: arr(n.f.option),
  }))

  // a section is a non-decision node that has children; everything else is a task
  const sections: OutlineSection[] = []
  const loose: OutlineTask[] = []
  const walkTasks = (parent: string, out: OutlineTask[]) => {
    for (const c of kids.get(parent) ?? []) {
      if (isDecision(c)) continue
      out.push(task(c))
      walkTasks(c.id, out)   // a task nested under a task stays in its section, in order
    }
  }
  for (const n of kids.get('root') ?? []) {
    if (isDecision(n)) continue
    if ((kids.get(n.id) ?? []).some((c) => !isDecision(c))) {
      const tasks: OutlineTask[] = []
      walkTasks(n.id, tasks)
      sections.push({ id: n.id, title: n.title, tasks })
    } else loose.push(task(n))
  }
  // nodes whose parent is neither root nor another new node (an existing node): show them under "Other"
  for (const n of info) {
    if (n.parent !== 'root' && !byId.has(n.parent) && !isDecision(n)) loose.push(task(n))
  }
  if (loose.length) sections.push({ id: '_other', title: sections.length ? 'Other' : 'Tasks', tasks: loose })

  const all = sections.flatMap((s) => s.tasks)
  return {
    decisions, sections,
    counts: {
      sections: sections.length, decisions: decisions.length,
      tasks: all.length,
      who: Object.fromEntries(WHOS.map((w) => [w, all.filter((t) => t.who === w).length])) as Record<Who, number>,
    },
  }
}

const n = (x: number, w: string) => `${x} ${w}${x === 1 ? '' : 's'}`
/** \"4 sections · 12 tasks · 2 decisions for you\" */
export function countsLine(c: Outline['counts']): string {
  return [n(c.sections, 'section'), n(c.tasks, 'task'), c.decisions ? `${n(c.decisions, 'decision')} for you` : ''].filter(Boolean).join(' · ')
}
/** \"You 5 · Your agent 3 · Researcher 1 · Builder 4\": only the whos that have a task. */
export function whoCountsLine(w: Outline['counts']['who']): string {
  return WHOS.filter((k) => w[k] > 0).map((k) => `${WHO_LABEL[k]} ${w[k]}`).join(' · ')
}

export interface DraftSummary { counts: string; checked: string; problems: string[]; critic: { id: string; title: string }[] }
/** What the owner should know about the draft before accepting: the counts, the gate's one line, open problems, the critic's pointers. */
export function summarise(p: Proposal): DraftSummary {
  const o = buildOutline(p.ops, !!((p.intake as { repo?: string } | undefined)?.repo))
  const title = (id: string) => [...o.sections.flatMap((s) => s.tasks), ...o.decisions].find((t) => t.id === id)?.title ?? null
  return {
    counts: countsLine(o.counts), checked: checkedLine(p),
    problems: (p.problems ?? []).slice(0, 5),
    critic: criticRows((p as DraftFindings).critic_findings, title),
  }
}
