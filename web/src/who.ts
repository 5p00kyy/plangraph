// Who does a task: the owner (you), the owner's own agent, a cold local researcher, or a builder (code through the factory).
// Pure (no React, no CSS): web tests import it directly. The server sends `who` (effective) and `who_explicit` on every
// node; an older server sends neither, and then the same rules are applied here (see inferWho).
import type { PNode } from './types'

export type Who = 'you' | 'agent' | 'researcher' | 'builder'
export const WHOS: Who[] = ['you', 'agent', 'researcher', 'builder']

/** The words on chips and buttons. */
export const WHO_LABEL: Record<Who, string> = { you: 'You', agent: 'Your agent', researcher: 'Researcher', builder: 'Builder' }
/** One line each, for the selector on a task. */
export const WHO_HINT: Record<Who, string> = {
  you: 'You do it and tick it off.',
  agent: 'Your own agent, with your notes. It reads and reports back; it does not change anything. Starts when you press the button.',
  researcher: 'A local helper that knows nothing private. Looks something up and writes what it found.',
  builder: 'Writes code in the repo, through the factory.',
}
/** The button that starts an agent or researcher task. */
export const WHO_ASK: Partial<Record<Who, string>> = { agent: 'Ask your agent to look into this', researcher: 'Ask a researcher' }
/** Said about the group on the home panel and in the lead line: \"Your agent can do 3\". */
export const WHO_CAN: Partial<Record<Who, string>> = { agent: 'Your agent can do', researcher: 'Researchers can do' }

export const isWho = (v: unknown): v is Who => typeof v === 'string' && (WHOS as string[]).includes(v)

const OWNER_SELF = /^(you|me|owner)$/i
export interface WhoFacts { kind?: string; owner?: string; code?: string[] }

/** Who does a task that names nobody, in the server's order: a decision, a check or `owner:: you` is yours; research is a
 *  researcher's; code in a plan that has a repo is a builder's; anything else is yours. */
export function inferWho(n: WhoFacts, hasRepo: boolean): Who {
  const kind = (n.kind ?? 'task').toLowerCase()
  if (kind === 'decision' || kind === 'gate' || OWNER_SELF.test((n.owner ?? '').trim())) return 'you'
  if (kind === 'research') return 'researcher'
  if (hasRepo && (n.code?.length ?? 0) > 0) return 'builder'
  return 'you'
}

export const planHasRepo = (meta: Record<string, string> | undefined): boolean => !!(meta?.repo ?? '').trim()

type WithWho = PNode & { who?: unknown; who_explicit?: unknown }
/** The effective who of a node: what the server says, else inferred with the same rules. */
export function whoOf(n: PNode, hasRepo: boolean): Who {
  const w = (n as WithWho).who
  return isWho(w) ? w : inferWho(n, hasRepo)
}
/** True when the owner (or the planner) wrote `who::` on the task itself. Without the server's flag: the field is in the node's own fields. */
export function whoIsExplicit(n: PNode): boolean {
  const e = (n as WithWho).who_explicit
  return typeof e === 'boolean' ? e : isWho([n.fields?.who].flat()[0])
}
/** Does this server send who at all? An older one does not, and some behaviour then stays as it was. */
export const serverHasWho = (nodes: PNode[]): boolean => nodes.some((n) => isWho((n as WithWho).who))

/** The finding note a researcher or agent wrote for this task (a vault path), or ''. */
/** The server keeps every field as a list (`finding::` is repeatable), so take the first non-empty line, whatever the shape. */
export const findingOf = (n: PNode): string => {
  const raw = (n.fields as Record<string, unknown> | undefined)?.finding
  const arr = Array.isArray(raw) ? raw : raw == null ? [] : [raw]
  return arr.map((x) => String(x).trim()).find(Boolean) ?? ''
}

export type WhoCounts = Record<Who, { ready: number; total: number }>
/** Counts by who for the plan: what the server says (`who_counts`), else worked out here the same way (open leaves; ready = its waits are done). */
export function whoCounts(plan: { nodes: PNode[]; root: string; meta: Record<string, string> }, server?: Partial<WhoCounts> | null): WhoCounts {
  const out = Object.fromEntries(WHOS.map((w) => [w, { ready: 0, total: 0 }])) as WhoCounts
  if (server && WHOS.every((w) => server[w])) { for (const w of WHOS) out[w] = { ready: server[w]!.ready, total: server[w]!.total }; return out }
  const repo = planHasRepo(plan.meta)
  for (const n of plan.nodes) {
    if (n.children.length || n.id === plan.root || n.eff === 'dropped') continue
    const c = out[whoOf(n, repo)]
    c.total++
    if (n.ready && n.eff !== 'done') c.ready++
  }
  return out
}
