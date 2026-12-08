import type { Proposal, ProposalAccepted, ProposalList, ProposalPreview, NeedItem, Autopilot, PauseLevel, Digest, ApplyResult, HeldApply, DispatchResult, JournalEntry, KanbanInfo, WorkerActivity, WorkerModel, NodeDetail, Op, PlanListItem, PlanView, SuggestResult, TimelineRound } from './types'
import type { Liveness } from './liveness'

export class ApiError extends Error {
  status: number
  /** the parsed JSON error body when there was one (a stale proposal's 409 carries {detail, can_redraft}) */
  body?: Record<string, unknown>
  constructor(status: number, msg: string, body?: Record<string, unknown>) { super(msg); this.status = status; this.body = body }
}

/** An intake job as GET /api/new/{job} reports it (plangraph/intake.py). */
export interface IntakeJob {
  state: 'drafting' | 'checking' | 'critiquing' | 'ready' | 'failed'
  proposal: Proposal | null
  error: string | null
  seconds: number
}

/** One question the intake asks before drafting (POST /api/new/questions), with tappable suggested answers. */
export interface IntakeQuestion { id: string; q: string; suggestions: string[] }
/** A git repo the picker offers (GET /api/new/repos). */
export interface IntakeRepo { name: string; path: string; last_commit_age: string }
export type IntakeKind = 'software' | 'project' | 'research'
export interface IntakeAnswer { q: string; a: string }
export type IntakePlanner = '' | 'planner' | 'reviewer'
export interface IntakeOptions { kind?: IntakeKind; notes?: string[]; answers?: IntakeAnswer[]; planner?: IntakePlanner; title?: string }
/** A refine job (GET /api/proposal/refine/{job}); on `ready`, `proposal` is the new draft (the old one is dropped). */
export interface RefineJob { state: 'refining' | 'checking' | 'ready' | 'failed'; proposal: Proposal | null; error: string | null; seconds: number }

/** Off loopback the server wants its token on every write. The page it served set it in a same-site cookie;
 *  read it once and send it as X-Plangraph-Token (a cross-site form carries the cookie but can't set a header). */
const TOKEN = (() => {
  try { const m = document.cookie.match(/(?:^|;\s*)plangraph_token=([^;]*)/); return m ? decodeURIComponent(m[1]) : '' } catch { return '' }
})()
/** Headers for a JSON write: the content type the server insists on, plus the token when there is one. */
export const jsonHeaders = (): Record<string, string> =>
  TOKEN ? { 'Content-Type': 'application/json', 'X-Plangraph-Token': TOKEN } : { 'Content-Type': 'application/json' }

async function call(url: string, init?: RequestInit): Promise<Response> {
  let r: Response
  try { r = await fetch(url, init) } catch (e) { throw new ApiError(0, 'Cannot reach the plangraph API') }
  if (!r.ok) {
    let msg = r.statusText
    let body: Record<string, unknown> | undefined
    try { const j = await r.json(); body = j; msg = typeof j.detail === 'string' ? j.detail : JSON.stringify(j.detail ?? j) } catch { /* not json */ }
    throw new ApiError(r.status, msg, body)
  }
  return r
}
const q = (o: Record<string, string>) => new URLSearchParams(o).toString()
/** For endpoints an older server doesn't have: anything but a JSON 200 (a 404, or the SPA's index.html) means "not available". */
async function optional<T>(url: string, init?: RequestInit): Promise<T | null> {
  try {
    const r = await fetch(url, init)
    if (!r.ok || !/json/i.test(r.headers.get('content-type') ?? '')) return null
    return (await r.json()) as T
  } catch { return null }
}
/** URL of a screenshot the plan's journal recorded (the server serves nothing else). */
export const shotUrl = (path: string, file: string) => '/api/shot?' + q({ path, file })

/** The server's Send back result (plangraph/factory.py): what it did to the card. On a lane-flow card in triage
 *  with a stop question, the answer lands as a comment and `needs_promote` says the card must be promoted in
 *  Kanban before it takes the answer and starts again. */
export interface SendBackResult {
  ok: boolean; errors?: string[]
  did?: string; from_status?: string; needs_promote?: boolean; question?: string; card?: string | null
}

/** The last two stop reasons the factory raised for this node, oldest first (plangraph/factory.py journals one
 *  `factory.raised` per stop, `reason` in the card's own words). [] when the journal has none: the "last two stops
 *  share a reason" test needs two to compare. `/api/journal` answers newest-first, so the newest are the head.
 *  The newest is this card's current stop only when `stopIsCurrent` (plan-text) says so — stops the factory never
 *  journals leave older entries behind. */
export async function stopReasons(path: string, node: string, card?: string): Promise<string[]> {
  try {
    const r = await call('/api/journal?' + q({ path, limit: '200' }))
    const js = (await r.json()) as (JournalEntry & { reason?: string })[]
    const mine = js.filter((j) => j.kind === 'factory.raised' && (j.node === node || (!!card && j.card === card)))
      .map((j) => j.reason ?? '').filter(Boolean)
    return mine.slice(0, 2).reverse()
  } catch { return [] }
}
const post = (url: string, body: unknown) => call(url, { method: 'POST', headers: jsonHeaders(), body: JSON.stringify(body) })

export const api = {
  plans: async (): Promise<PlanListItem[]> => (await call('/api/plans')).json(),
  plan: async (path: string): Promise<PlanView> => (await call('/api/plan?' + q({ path }))).json(),
  node: async (path: string, id: string): Promise<NodeDetail> => (await call('/api/node?' + q({ path, id }))).json(),
  brief: async (path: string, id: string): Promise<string> => (await call('/api/brief?' + q({ path, id }))).text(),
  spec: async (path: string): Promise<string> => (await call('/api/spec?' + q({ path }))).text(),
  apply: async (path: string, ops: Op[], base: Record<string, string> | undefined, dry_run: boolean): Promise<ApplyResult | HeldApply> =>
    (await post('/api/apply', { path, ops, base, dry_run })).json(),
  canvas: async (path: string): Promise<{ written: string; nodes: number; edges: number }> => (await post('/api/canvas', { path })).json(),
  refreshGraph: async (path: string): Promise<{ ok: boolean; seconds?: number; error?: string; log?: string[] }> =>
    (await post('/api/refresh-graph', { path })).json(),
  journal: async (path: string): Promise<JournalEntry[]> => (await call('/api/journal?' + q({ path, limit: '60' }))).json(),
  kanban: async (): Promise<KanbanInfo> => (await call('/api/kanban')).json(),
  dispatch: async (path: string, board: string, assignee: string, nodes: string[], dry_run: boolean, hold: boolean, model?: WorkerModel): Promise<DispatchResult> =>
    (await post('/api/dispatch', { path, board, assignee, nodes, dry_run, hold, model: model?.id ?? '', provider: model?.provider ?? '' })).json(),
  activity: async (path: string): Promise<Record<string, WorkerActivity>> => (await call('/api/activity?' + q({ path }))).json(),
  changes: async (path: string, id: string): Promise<{ files: { file: string; state: string }[]; diff: string; truncated?: boolean; note?: string }> =>
    (await call('/api/changes?' + q({ path, id }))).json(),
  start: async (cards: string[]): Promise<{ started: string[]; skipped: { card: string; why: string }[]; errors: { board: string; error: string }[] }> =>
    (await post('/api/start', { cards })).json(),
  accept: async (path: string, id: string): Promise<ApplyResult & { commit: string | { error: string } | null }> => (await post('/api/accept', { path, id })).json(),
  /** What landed, newest first. null when this server has no digest. */
  digest: async (path: string): Promise<Digest | null> => optional<Digest>('/api/digest?' + q({ path })),
  /** Revert a landed task's commit and reopen it. */
  undo: async (path: string, node: string): Promise<{ ok: boolean; commit?: string }> => (await post('/api/undo', { path, node })).json(),
  /** When the factory last checked this plan, and whether it has gone quiet or is failing. null on a server without it. */
  liveness: async (path: string): Promise<Liveness | null> => optional<Liveness>('/api/liveness?' + q({ path })),
  /** One factory pass over this plan now (the same call the runner makes). Skipped when another pass is already running. */
  tick: async (path: string): Promise<{ skipped?: string; [k: string]: unknown }> => (await post('/api/tick', { path })).json(),
  /** Stop-the-line state. null when this server has no autopilot. */
  autopilot: async (path: string): Promise<Autopilot | null> => optional<Autopilot>('/api/autopilot?' + q({ path })),
  /** The new state, or {error} with the server's own sentence when it refuses (Stop now on a plan that cannot), or null when it cannot be reached. */
  setPaused: async (path: string, paused: PauseLevel): Promise<Autopilot | { error: string } | null> => {
    try {
      const r = await fetch('/api/autopilot', { method: 'POST', headers: jsonHeaders(), body: JSON.stringify({ path, paused }) })
      const json = /json/i.test(r.headers.get('content-type') ?? '') ? await r.json() : null
      if (r.ok) return json as Autopilot | null
      return typeof json?.detail === 'string' ? { error: json.detail } : null
    } catch { return { error: 'Cannot reach the plangraph server. Nothing changed.' } }
  },
  /** Ask a worker to redo a finished task. null when this server can't (not in the contract yet). */
  sendBack: async (path: string, node: string, reason: string): Promise<SendBackResult | null> =>
    optional<SendBackResult>('/api/send-back', { method: 'POST', headers: jsonHeaders(), body: JSON.stringify({ path, node, reason }) }),
  /** Rounds of one task, oldest first. null when this server has no timeline. */
  timeline: async (path: string, node: string): Promise<TimelineRound[] | null> => optional<TimelineRound[]>('/api/timeline?' + q({ path, node })),
  /** Every plan's open owner items, oldest first. null when this server has none or won't tell this address. */
  needs: async (): Promise<NeedItem[] | null> => optional<NeedItem[]>('/api/needs'),
  suggest: async (path: string, id: string, hint: string): Promise<SuggestResult> => (await post('/api/suggest', { path, id, hint })).json(),
  /** A plan's proposals (open by default; 'all' adds the decided ones). null when this server has none. */
  proposals: async (path: string, status?: 'all' | 'open' | 'accepted' | 'dropped'): Promise<ProposalList | null> =>
    optional<ProposalList>('/api/proposals?' + q(status ? { path, status } : { path })),
  proposal: async (path: string, id: string): Promise<ProposalPreview> => (await call('/api/proposal?' + q({ path, id }))).json(),
  /** `override` accepts a proposal that still has problems; the server records it. A stale one is a 409 ApiError (body.can_redraft). */
  proposalAccept: async (path: string, id: string, override = false, note = ''): Promise<ProposalAccepted> =>
    (await post('/api/proposal/accept', { path, id, override, note })).json(),
  proposalDrop: async (path: string, id: string, reason: string): Promise<Proposal> => (await post('/api/proposal/drop', { path, id, reason })).json(),
  /** Slow: the planner is asked again. Returns the new proposal; the old one is dropped. */
  proposalRedraft: async (path: string, id: string): Promise<Proposal> => (await post('/api/proposal/redraft', { path, id })).json(),
  /** Start a plan from a goal (no chat): the server writes the plan file and drafts, checks and critiques a first proposal in the background. */
  newPlan: async (path: string, goal: string, repo?: string, repoHost?: string, project?: string, opts: IntakeOptions = {}): Promise<{ plan: string; job: string }> =>
    (await post('/api/new', { path, goal, repo: repo || undefined, repo_host: repoHost || undefined, project: project || undefined,
      kind: opts.kind || undefined, notes: opts.notes?.length ? opts.notes : undefined, answers: opts.answers?.length ? opts.answers : undefined, planner: opts.planner || undefined, title: opts.title || undefined })).json(),
  /** 3-5 questions about the ideas, each with suggested answers; with `answers` it is the one follow-up round (0-3, [] = go and draft). Slow: one planner call. */
  newQuestions: async (goal: string, o: { kind?: IntakeKind; repo?: string; notes?: string[]; answers?: IntakeAnswer[]; planner?: IntakePlanner } = {}): Promise<IntakeQuestion[]> =>
    ((await post('/api/new/questions', { goal, kind: o.kind || undefined, repo: o.repo || undefined, notes: o.notes?.length ? o.notes : undefined, answers: o.answers?.length ? o.answers : undefined, planner: o.planner || undefined })).json() as Promise<{ questions: IntakeQuestion[] }>).then((r) => r.questions ?? []),
  /** Git repos under the server's repos root, newest commit first. */
  newRepos: async (): Promise<IntakeRepo[]> => (await call('/api/new/repos')).json(),
  /** The planner choices that exist in Hermes, and the one used when none is picked. */
  newProfiles: async (): Promise<{ profiles: string[]; default: string }> => (await call('/api/new/profiles')).json(),
  /** Redraft an open intake draft with the owner's words. A job: poll `refineJob`; on ready the old draft is dropped and `proposal` is the new one. */
  refineStart: async (path: string, id: string, feedback: string): Promise<{ job: string }> => (await post('/api/proposal/refine', { path, id, feedback })).json(),
  refineJob: async (job: string): Promise<RefineJob> => (await call('/api/proposal/refine/' + encodeURIComponent(job))).json(),
  /** Poll an intake job. `state` walks drafting → checking → critiquing → ready|failed; `proposal` is the held draft (present on ready, and on failed once it got far enough to hold one). */
  newJob: async (job: string): Promise<IntakeJob> => (await call('/api/new/' + encodeURIComponent(job))).json(),
  gettingStarted: (refresh = false, quick = false): Promise<GettingStarted> => gettingStarted(refresh, quick),
}

// ------------------------------------------------------------------------------------------------ who-build
// Added for "every task has a who" (see the who-build contract). Each of these degrades on an older server.

/** An answer the server already found in the owner's notes, and the note it came from. */
export interface PrefillAnswer { answer: string; source: string }
/** A question as the newer server sends it: `prefill` is absent on an older one. */
export interface WhoQuestion extends IntakeQuestion { prefill?: PrefillAnswer }
/** A note the planner read before asking (vault path, short name, size in characters). */
export interface ContextNote { path: string; name: string; chars: number; why?: string }
export interface QuestionsReply { questions: WhoQuestion[]; context: ContextNote[]; title: string }

/** Like `api.newQuestions`, but keeps the prefilled answers and the list of notes used. `context` is [] on an older server. */
export async function newQuestionsWithContext(goal: string, o: { kind?: IntakeKind; repo?: string; notes?: string[]; answers?: IntakeAnswer[]; planner?: IntakePlanner; includeProjects?: boolean; contextExclude?: string[] } = {}): Promise<QuestionsReply> {
  const r = (await (await post('/api/new/questions', { goal, kind: o.kind || undefined, repo: o.repo || undefined, notes: o.notes?.length ? o.notes : undefined, answers: o.answers?.length ? o.answers : undefined, planner: o.planner || undefined, include_projects: o.includeProjects || undefined, context_exclude: o.contextExclude?.length ? o.contextExclude : undefined })).json()) as Partial<QuestionsReply>
  return { questions: r.questions ?? [], context: Array.isArray(r.context) ? r.context : [], title: typeof r.title === 'string' ? r.title : '' }
}

/** Like `api.newPlan`, plus the notes the owner took out of what the planner may read (`context_exclude`). */
export async function newPlanWithContext(path: string, goal: string, repo: string | undefined, repoHost: string | undefined, project: string | undefined, opts: IntakeOptions & { contextExclude?: string[]; includeProjects?: boolean; newRepo?: boolean } = {}): Promise<{ plan: string; job: string }> {
  return (await post('/api/new', { path, goal, repo: repo || undefined, repo_host: repoHost || undefined, project: project || undefined,
    kind: opts.kind || undefined, notes: opts.notes?.length ? opts.notes : undefined, answers: opts.answers?.length ? opts.answers : undefined, planner: opts.planner || undefined,
    title: opts.title || undefined, context_exclude: opts.contextExclude?.length ? opts.contextExclude : undefined,
    include_projects: opts.includeProjects || undefined, new_repo: opts.newRepo || undefined })).json()
}

/** A run of one task for the owner's agent or a researcher (POST /api/task/run, then poll the job). */
export interface TaskRunJob { state: 'running' | 'ready' | 'failed'; finding_path?: string; error?: string; seconds?: number }
export const runTask = async (path: string, node: string): Promise<{ job: string }> => (await post('/api/task/run', { path, node })).json()
export const taskRunJob = async (job: string): Promise<TaskRunJob> => (await call('/api/task/run/' + encodeURIComponent(job))).json()

/** The text of a vault note (the findings note a task run wrote). null when this server cannot hand notes out: the caller links to the file instead. */
export async function readNote(path: string): Promise<string | null> {
  try {
    const r = await fetch('/api/note?' + q({ path }))
    if (!r.ok) return null
    const ct = r.headers.get('content-type') ?? ''
    if (/json/i.test(ct)) { const j = await r.json(); return typeof j?.text === 'string' ? j.text : typeof j?.content === 'string' ? j.content : null }
    return /^text\/(plain|markdown)/i.test(ct) ? await r.text() : null
  } catch { return null }
}

/** What the server knows about a typed repo path (GET /api/new/repo-check): does it exist, can a new one be made there. */
export interface RepoCheck { path: string; exists: boolean; is_git: boolean; creatable: boolean; empty_scaffold: boolean; why: string }
export const newRepoCheck = async (name: string): Promise<RepoCheck | null> => {
  try { return (await call('/api/new/repo-check?name=' + encodeURIComponent(name))).json() } catch { return null }   // an older server: no check
}
/** Give a just-accepted new plan the name the owner settled on (its H1); the folder keeps the name it was made with. */
export const newPlanTitle = async (path: string, title: string): Promise<void> => { await post('/api/new/title', { path, title }) }

// ------------------------------------------------------------------------------------------------ getting started
/** One step of the first-run checklist (GET /api/getting-started). `fix` is the exact command for a step that is not
 *  ticked; `action` names a screen the app can open instead (`settings:agent`). */
export interface GettingStep { id: string; title: string; ok: boolean; say: string; fix: string; action: string; retry?: number }
export interface GettingStarted { steps: GettingStep[]; all_ok: boolean; dismissed: boolean; checked_at: number; quick?: boolean }
/** `quick` reads files only, so it answers at once on any host; the full check can take many seconds when `hermes` is slow. */
export const gettingStarted = async (refresh = false, quick = false): Promise<GettingStarted> =>
  (await call('/api/getting-started?' + [refresh && 'refresh=true', quick && 'quick=true'].filter(Boolean).join('&'))).json()
/** Remember (or forget) that the checklist was skipped: plangraph's own setting, not this browser's storage. */
export const setGettingStartedDismissed = async (dismissed: boolean): Promise<void> => {
  await post('/api/settings', { changes: { 'ui.getting_started_dismissed': dismissed } })
}
