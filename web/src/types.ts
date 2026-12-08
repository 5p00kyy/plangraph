export type Status = 'idea' | 'next' | 'active' | 'review' | 'blocked' | 'done' | 'dropped'
export const STATUSES: Status[] = ['idea', 'next', 'active', 'review', 'blocked', 'done', 'dropped']
export const KINDS = ['task', 'decision', 'milestone', 'gate', 'risk', 'research'] as const
export const SIZES = ['', 'XS', 'S', 'M', 'L', 'XL'] as const
/** effective status adds derived values on top of declared ones */
export type Eff = Status | 'waiting' | 'ready' | string

export interface Check { code: string; severity: 'error' | 'warn' | 'info'; node?: string; msg: string }

export interface KanbanLive {
  missing?: boolean; board?: string; title?: string; status?: string; assignee?: string | null
  branch?: string | null; completed_at?: number | null; started_at?: number | null; result?: string
  last_run?: { status?: string; outcome?: string; summary?: string; ended_at?: number | null } | null
}
export interface GitLive { branch: string; exists: boolean; ahead?: number; behind?: number; merged?: boolean; last?: string | null }
export interface Live {
  kanban?: KanbanLive; git?: GitLive; drift?: string; missing_anchors?: string[]; code_moved?: string[]; worker_done?: boolean
}
export interface Progress { done: number; total: number; weight_done: number; weight_total: number }

export interface PNode {
  id: string; title: string; parent: string | null; children: string[]; depth: number
  file: string; line: number; status: Status; eff: Eff; kind: string; size: string; owner: string
  needs: string[]; code: string[]; accept: string[]; card: string; branch: string; subplan: string
  answer: string; option: string[]; options: DecisionOption[]
  /** The server sends each field as a list of lines; older fixtures use a bare string. Read with `fieldLines`. */
  fields: Record<string, string[]>; desc: string; progress: Progress | null; ready: boolean
  waiting_on: string[]; critical: boolean; slack: number | null; checks: Check[]; live?: Live
  wave?: number | null; held?: { wave: number; because: string | null; reason: string; files: string[] } | null
  /** Factory state from the engine (absent on older servers: the UI derives a stage from status and the live worker). */
  pipeline?: Pipeline | null
  /** Server verdict for a ready, unsent task: would dispatch send it (`go`) or hold it (`held`, with a plain `why`). */
  send?: SendVerdict
  /** Server class of an owner item: a problem, your check, or parked (blocked by a parked section; carries that section's reason). */
  need?: NeedClass
}
export interface SendVerdict { state: 'go' | 'held'; code: string; why: string }
/** `agent`: a check whose legwork the agent still owes (`turn:: agent`); `waiting`: one waiting on a date or an undecided choice
 *  (`turn:: waiting`). Neither is the owner's today; `reason` is the card's first “what you do” line. */
export interface NeedClass { class: 'problem' | 'your_check' | 'parked' | 'agent' | 'waiting'; parked_by?: { id: string; title: string; reason: string }; reason?: string }

export type Stage = 'planned' | 'queued' | 'building' | 'verifying' | 'reviewing' | 'rework' | 'landed' | 'stopped'
export type Tier = 'T0' | 'T1' | 'T2' | 'T3'
export interface VerifyCriterion { kind: string; source_line: string; cmd?: string | null; ok: boolean | null; exit?: number | null; dur_s?: number | null; out_tail?: string }
export interface VerifyResult {
  ok: boolean; at?: string; criteria?: VerifyCriterion[]; manual?: string[]; notes?: string[]
  scope?: { ok: boolean; outside?: string[]; owned_changed?: string[] }
  tamper?: { ok: boolean; files?: string[]; why?: string[] }
  regression?: { ok: boolean | null; cmd?: string | null; baseline?: { exit: number; passed: number | null; failed: number | null } | null; now?: { exit: number; passed: number | null; failed: number | null } | null }
  summary?: string
}
export interface ReviewResult { verdict: 'approve' | 'changes' | 'block'; lines?: string[]; card?: string; model?: string }
export interface Pipeline {
  stage: Stage; tier: Tier | null; reasons: string[]; summary: string | null
  verify: VerifyResult | null; review: ReviewResult | null; commit: string | null; landed_at: string | null; since: string | null
  /** PNG paths the last build, the screen check or the lead reported; show them through /api/shot. */
  shots?: string[]
}
export interface DigestItem { node: string; title: string; commit: string | null; tier: Tier | null; summary: string | null; verdict: string | null; at: string; undone: boolean }
export interface Digest { items: DigestItem[]; since?: string }
/** `flow: 'lane'` only on lane-flow plans (the only ones that can Stop now); `pause: 'now'` only while Stop now is on.
 *  paused with no `pause` is Stop sending (also what an older server's plain true means). */
export interface Autopilot { mode: 'off' | 'shadow' | 'auto'; paused: boolean; flow?: 'lane'; pause?: 'now' }
/** What the pause buttons ask for: false resumes. */
export type PauseLevel = false | 'sending' | 'now'
export interface DecisionOption { label: string; detail: string; text: string }
export interface Wave { index: number; nodes: string[]; deferred: { node: string; because: string | null; reason?: string }[]; weight: number }
export interface Conflict { a: string; b: string; kind: 'hard' | 'soft'; files: string[] }
export interface RepoGit { repo: string; head: string; branch: string; main: string; dirty_files: number; head_time: number }
export interface RepoGraph {
  available: boolean; reason?: string; path?: string; built?: number; age_s?: number
  commits_since?: number; stale?: boolean; dirty_files?: number; nodes?: number; edges?: number
}
export interface PlanView {
  path: string; title: string; meta: Record<string, string>; root: string; base: Record<string, string>
  vault?: string   // the plans folder's own name, which is what Obsidian calls the vault
  superseded_by?: string
  files: string[]; nodes: PNode[]; edges: { source: string; target: string }[]
  leaf_deps: Record<string, string[]>; critical: string[]; critical_weight: number
  waves: Wave[]; conflicts: Conflict[]; checks: Check[]; cycles: string[][]
  repo: { git: RepoGit | null; graph: RepoGraph | null } | null
  summary: { leaves: number; done: number; active: number; ready: number; errors: number; warnings: number; waves: number; conflicts: number }
  generated: number
}
export interface PlanListItem {
  path: string; title: string; project?: string; mtime: number; leaves?: number; done?: number
  ready?: number; errors?: number; warnings?: number; error?: string
  /** the plan's repo, when the server says (it does not yet): lets the switcher group code plans apart from the rest */
  repo?: string
  /** path of the plan that replaced this one; empty or missing for a live plan */
  superseded_by?: string
}
export interface NodeDetail {
  node: PNode
  impact?: {
    files: string[]; dependents: string[][]; uses: string[]
    symbols: Record<string, { label: string; loc: string }[]>; unresolved: string[]
  }
  downstream: string[]; upstream: string[]; conflicts: Conflict[]; path_to_root: { id: string; title: string }[]
}
export interface Effects {
  added: string[]; removed: string[]; status_changed: { id: string; from: string; to: string }[]
  newly_ready: string[]; newly_ready_held?: string[]; no_longer_ready: string[]; critical_before: string[]; critical_after: string[]
  critical_weight: [number, number]; waves: [number, number]; new_checks: string[]; cleared_checks: string[]; new_check_details?: { code: string; severity: string; node?: string; msg: string }[]
}
export interface ApplyResult { dry_run?: boolean; diff: string; log: string[]; effects: Effects; base?: Record<string, string>; written?: string[]; gates?: string[] }
/** A real apply the server held back (HTTP 202): nothing was written; the edit waits as a proposal for the owner. */
export interface HeldApply { applied: false; proposal_id: string; message: string; gates: string[]; proposal?: Proposal }
export const isHeld = (r: ApplyResult | HeldApply): r is HeldApply => (r as HeldApply).applied === false
export type Op = Record<string, unknown> & { op: string }
export interface SuggestChild { title: string; desc?: string; fields: { id?: string; size?: string; accept?: string[]; code?: string[]; needs?: string[] } }
export interface SuggestResult {
  ok: boolean; error?: string; raw?: string; reason?: string; children?: SuggestChild[]; ops?: Op[]
  preview?: ApplyResult | null; model?: string; usage?: unknown
}
export type Lens = 'status' | 'waves' | 'critical' | 'code' | 'health'
export const LENSES: { id: Lens; label: string; key: string }[] = [
  { id: 'status', label: 'Status', key: '1' },
  { id: 'waves', label: 'Rounds', key: '2' },
  { id: 'critical', label: 'Longest chain', key: '3' },
  { id: 'code', label: 'Code', key: '4' },
  { id: 'health', label: 'Health', key: '5' },
]

export interface JournalEntry {
  ts: number; time: string; plan: string; actor: string
  /** absent on the newer event entries (card.dispatched, run.finished, owner.action, ...) */
  kind?: string; node?: string; card?: string; outcome?: string; action?: string; verdict?: string; ok?: boolean
  commit?: string; revert?: string; nodes?: string[]
  ops?: Op[]
  statuses?: { node: string; from: string | null; to: string | null }[]
  effects?: Partial<Effects>; written?: string[]
}
export interface WorkerStep { t: number; kind: 'think' | 'tool' | 'say'; tool?: string; text: string; result?: string; ok?: boolean }
export interface WorkerActivity {
  card: string; status: string; board: string; session: string; model: string | null; tools: number
  tokens_in: number; tokens_out: number; started: number | null; last: number | null; steps: WorkerStep[]; error?: string
}
export interface WorkerModel { id: string; provider: string; label: string }
export interface KanbanInfo { boards: string[]; assignees: string[]; models?: Record<string, WorkerModel[]>; hermes?: boolean; hermes_note?: string }
export interface DispatchCard { node: string; title: string; skip: string | null; parents: string[]; brief: string | null }
export interface DispatchResult {
  dry_run: boolean; cards?: DispatchCard[]; board?: string; held?: boolean; workspace?: string
  created?: { node: string; card: string }[]; errors?: { node: string; error: string }[]; skipped?: { node: string; why: string }[]
}

export interface TimelineRound {
  card: string; started: number; ended: number | null; by: 'first' | 'checks' | 'lead' | 'owner'; note: string
  built: { summary: string; minutes: number | null; rate_limited_minutes: number }
  looked: { line: string; shots: string[] }
  checked: { ok: boolean; passed: number; failed: number; lines: string[] } | null
  lead: { verdict: string; lines: string[]; fixes: string[]; add_checks: string[]; card: string } | null
  you: { action: string; note: string } | null
  outcome: 'landed' | 'reworked' | 'stopped' | 'in progress'
  comments: { author: string; body: string; at: number }[]
  attachments: { name: string; at: number }[]
}

/** One row of GET /api/needs: something in some plan that waits for the owner. */
export interface NeedItem { kind: string; plan: string; plan_title: string; node: string; title: string; reason: string; since: number; url: string }

// ------------------------------------------------------------------------------------------------ proposals
export type ProposalStatus = 'open' | 'accepted' | 'dropped'
/** One stored proposal (GET /api/proposals items, and `proposal` of GET /api/proposal): a set of ops the owner accepts or drops as a whole. */
export interface Proposal {
  id: string; status: ProposalStatus; plan: string; ops: Op[]; reason: string; diff: string
  /** what accepting does, one plain sentence per line */
  impact: string[]
  /** unresolved problems a model draft left open; accepting needs an explicit override */
  problems: string[]
  /** why this is a proposal at all ("it reopens finished work: ...") */
  gates: string[]
  source: string; actor: string; warnings?: string[]
  /** what was asked of the planner; its presence is what lets the server redraft a stale proposal */
  request: string; node: string | null; hint: string; inbox_item?: string; supersedes?: string
  created: number; updated: number
  decided?: number; decided_by?: string; drop_reason?: string; decision_note?: string; rev?: string | null; overridden?: boolean
  stale: boolean; can_accept: boolean; needs_override: boolean
  /** intake drafts: what the owner told the form (kind, answers, notes), and the feedback given to refine it, oldest first */
  intake?: { kind?: string; answers?: { q: string; a: string }[]; notes?: string[] }
  refinements?: { feedback: string; from: string; at: number }[]
}
export interface ProposalCounts { open: number; accepted: number; dropped: number }
export interface ProposalList { items: Proposal[]; counts: ProposalCounts }
/** GET /api/proposal: the proposal with a fresh dry run against the plan as it stands now. */
export interface ProposalPreview {
  proposal: Proposal; stale: boolean; diff: string; impact: string[]; problems: string[]; gates: string[]
  can_accept: boolean; needs_override: boolean; now: { diff: string; impact: string[] } | null; error?: string
}
export interface ProposalAccepted { proposal: Proposal; result: ApplyResult & { revision?: string } }
