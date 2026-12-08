// The New plan form's state and its two background jobs (draft, refine). Module scope on purpose: closing the
// panel loses nothing and never cancels a job; the pollers keep running and the panel picks the state back up.
import { useSyncExternalStore } from 'react'
import { api, ApiError, newPlanTitle, newPlanWithContext, newQuestionsWithContext, type ContextNote, type IntakeAnswer, type IntakeKind, type IntakePlanner, type WhoQuestion } from './api'
import type { Proposal } from './types'
import { buildAnswers, cleanName, cleanPath, defaultPath, deriveName, effectiveKind, kebab, nextName, parseNotes, prefillState, repoLabel, repoNameProblem, toggleExcluded, type AnswerState } from './intake-form'

export type Step = 'ideas' | 'questions' | 'drafting' | 'review'
export interface DraftJob { id: string; path: string; state: string; error: string | null; proposalId: string | null; startedAt: number }
export interface RefineRun { job: string; state: string; startedAt: number; error: string | null; text: string }

export interface NP {
  step: Step
  ideas: string; repoSel: string; repoOther: string; repoHost: string; notes: string; planner: IntakePlanner
  /** repoSel '__new': the folder to create under the projects folder (git init + a README), edited by the owner; '' follows the plan name */
  repoNew: string
  /** also read project notes the ideas do not name */
  includeProjects: boolean
  /** a plan name the planner proposed with its questions; used while the owner has typed none */
  proposedName: string
  /** the review step's editable name: set when the draft arrives, applied as the plan's title on accept */
  reviewName: string
  /** the answers the last draft was started with, so Retry can send the same request again */
  lastAnswers: IntakeAnswer[]
  name: string; path: string
  questions: WhoQuestion[]; qstate: Record<string, AnswerState>; round: 1 | 2; committed: IntakeAnswer[]
  /** the notes the planner read before asking (from the vault's context config), and the ones the owner took out */
  context: ContextNote[]; excluded: string[]
  asking: null | { what: 'first' | 'followup'; startedAt: number }
  job: DraftJob | null
  draft: { path: string; proposal: Proposal } | null
  refine: RefineRun | null; refineText: string
  error: string | null
}

const blank = (): NP => ({
  step: 'ideas', ideas: '', repoSel: '', repoOther: '', repoHost: '', notes: '', planner: '', repoNew: '', includeProjects: false, proposedName: '', reviewName: '', lastAnswers: [], name: '', path: '',
  questions: [], qstate: {}, round: 1, committed: [], context: [], excluded: [], asking: null, job: null, draft: null, refine: null, refineText: '', error: null,
})

// The form survives a page reload too (a phone discards background tabs): everything but the in-flight request
// markers is kept in localStorage, and a draft or refine job that was running is picked up again by its id.
const KEY = 'plangraph.newplan.v2'
export const stripForSave = (s: NP): Partial<NP> => ({ ...s, asking: null })
function load(): NP {
  try {
    const raw = typeof localStorage !== 'undefined' ? localStorage.getItem(KEY) : null
    if (!raw) return blank()
    const saved = JSON.parse(raw) as Partial<NP> & { kind?: string; where?: string }
    const d = { ...blank(), ...saved, asking: null }
    // a form saved when it still asked "where does the work happen": only a repo plan keeps its repo
    if (saved.where && saved.where !== 'repo') { d.repoSel = ''; d.repoOther = '' }
    delete (d as { where?: string }).where
    // a step that was waiting on a request no job id covers goes back to where the owner can press the button again
    if (d.step === 'drafting' && !d.job) d.step = d.questions.length ? 'questions' : 'ideas'
    return d
  } catch { return blank() }
}
function save() { try { localStorage.setItem(KEY, JSON.stringify(stripForSave(np))) } catch { /* private mode / full: fine */ } }

let np: NP = load()
const subs = new Set<() => void>()
export const getNP = (): NP => np
export function setNP(patch: Partial<NP>) { np = { ...np, ...patch }; save(); subs.forEach((f) => f()) }
/** After a reload: poll again for a draft or refine that was running. Call once when the panel mounts. */
export function resume() {
  if (np.job && RUNNING.has(np.job.state)) beginDraftPoll()
  if (np.refine && !np.refine.error && np.refine.job) beginRefinePoll()
}
export function useNP(): NP {
  return useSyncExternalStore((f) => { subs.add(f); return () => { subs.delete(f) } }, getNP)
}
/** Change one question's answer from the latest state (not from a render's copy: two quick taps must both land). */
export function updateAnswer(id: string, f: (a: AnswerState | undefined) => AnswerState) {
  setNP({ qstate: { ...np.qstate, [id]: f(np.qstate[id]) } })
}
/** Tests and "done": forget everything. */
export function resetNP() { stopDraftPoll(); stopRefinePoll(); asked++; np = blank(); save(); subs.forEach((f) => f()) }

// ---------------------------------------------------------------------------------------------- derived
export const planName = (s: NP): string => cleanName(s.name) || cleanName(s.proposedName) || deriveName(s.ideas)
export const planPath = (s: NP): string => (s.path.trim() ? cleanPath(s.path) : defaultPath(planName(s)))
/** The new repo's folder name: what the owner typed, else the plan name in kebab case. */
export const newRepoName = (s: NP): string => s.repoNew.trim() || kebab(planName(s))
const rawRepo = (s: NP): string => (s.repoSel === '__other' ? s.repoOther.trim() : s.repoSel === '__new' ? newRepoName(s) : s.repoSel)
/** The repo to send: a path, or (with `isNewRepo`) the name of a folder for the server to create; '' when none (the plan is then about anything, not code in a repo). */
export const repoPath = (s: NP): string => rawRepo(s)
export const isNewRepo = (s: NP): boolean => s.repoSel === '__new'
export const kindOf = (s: NP): IntakeKind => effectiveKind(repoPath(s))
/** "Repo: star-hop" / "No repo": the plan's one setting, in the owner's words. */
export const sortOf = (s: NP): string => (isNewRepo(s) ? `New repo: ${newRepoName(s)}` : repoPath(s) ? `Repo: ${repoLabel(repoPath(s))}` : 'No repo')

/** The server's lines are written for logs; the form says them in plain words. */
export function plainError(msg: string | null | undefined, path: string): string {
  if (!msg) return 'It did not finish. Retry, or open the plan to see what it has so far.'
  const m = msg.replace(/^[A-Za-z_]+(?:Error|Exception):\s*/, '')
  if (/plan already exists/i.test(m)) return `There is already a plan at ${path}. Open it instead, or pick another name.`
  const t = m.match(/(?:planner|critic) '([\w.-]+)' did not answer within (\d+) s/i)
  if (t) return `The planner (${t[1]}) took longer than ${t[2]} seconds and gave up. Nothing was kept. Try again. If it keeps happening, raise Settings > Limits > Plan writer time limit: a local model can need ten minutes or more.`
  const [first] = refusal(m)
  if (first !== undefined) return `${first.replace(/[.;\s]+$/, '')}. Nothing was kept. Try again.`
  if (/did not give ops that apply/i.test(m)) return 'The planner answered, but not in a form that could be turned into a plan. Nothing was kept. Try again.'
  return m.charAt(0).toUpperCase() + m.slice(1)
}
/** The reasons a draft was refused, as the server wrote them ("…did not give ops that apply: a; b; c"): the first is the headline. */
function refusal(m: string): string[] {
  const r = m.match(/did not give ops that apply(?: to this plan)?:\s*([\s\S]*)$/i)
  return r ? r[1].split(/;\s+/).map((x) => x.trim()).filter(Boolean) : []
}
/** The refusal reasons after the first: the form folds them into a "details" expander. */
export function errorDetails(msg: string | null | undefined): string[] {
  return msg ? refusal(msg).slice(1) : []
}
export const isExists = (msg: string | null | undefined) => /plan already exists/i.test(msg ?? '')

const say = (e: unknown) => (e instanceof ApiError ? e.message : 'Could not reach the plangraph server. Nothing was created.')

// -------------------------------------------------------------------------------------------- questions
let asked = 0   // a token: a reply for a form the owner has since left is ignored

/** Step 1 → 2: ask the planner what it needs to know. No questions back (or none readable) means go straight to drafting. */
export async function askQuestions(): Promise<void> {
  const s = np
  if (!s.ideas.trim()) { setNP({ error: 'Throw in at least a line about what you want.' }); return }
  if (s.repoSel === '__other' && !s.repoOther.trim()) { setNP({ error: 'Type the repo path, or choose “No repo”.' }); return }
  if (isNewRepo(s) && repoNameProblem(newRepoName(s))) { setNP({ error: repoNameProblem(newRepoName(s)) }); return }
  if (!planName(s)) { setNP({ error: 'Give the plan a name.' }); return }
  const my = ++asked
  setNP({ error: null, asking: { what: 'first', startedAt: Date.now() }, round: 1, committed: [], qstate: {}, questions: [], context: [], excluded: [] })
  try {
    const r = await newQuestionsWithContext(s.ideas.trim(), { kind: kindOf(s), repo: isNewRepo(s) ? undefined : repoPath(s) || undefined, notes: parseNotes(s.notes), planner: s.planner || undefined, includeProjects: s.includeProjects })
    if (my !== asked) return
    const proposedName = cleanName(r.title)   // the planner's short name for the plan; the owner's own typing still wins
    if (!r.questions.length) { setNP({ asking: null, context: r.context, proposedName }); await startDraft([]); return }
    // an answer the server already found in the owner's notes starts filled in (editable); nothing is sent until they continue
    const qstate: Record<string, AnswerState> = {}
    for (const q of r.questions) { const p = prefillState(q.prefill); if (p) qstate[q.id] = p }
    setNP({ asking: null, questions: r.questions, qstate, context: r.context, step: 'questions', proposedName })
  } catch (e) {
    if (my !== asked) return
    setNP({ asking: null, error: say(e) })
  }
}

/** Step 2: the answers so far. After the first round the planner may ask a few follow-ups; none means draft now. */
export async function submitAnswers(): Promise<void> {
  const s = np
  const mine = buildAnswers(s.questions, s.qstate)
  if (s.round === 2) { await startDraft([...s.committed, ...mine]); return }
  if (!mine.length) { await startDraft([]); return }
  const my = ++asked
  setNP({ error: null, asking: { what: 'followup', startedAt: Date.now() } })
  try {
    const r = await newQuestionsWithContext(s.ideas.trim(), { kind: kindOf(s), repo: isNewRepo(s) ? undefined : repoPath(s) || undefined, notes: parseNotes(s.notes), answers: mine, planner: s.planner || undefined, includeProjects: s.includeProjects, contextExclude: s.excluded })
    if (my !== asked) return
    if (r.questions.length) { setNP({ asking: null, committed: mine, questions: r.questions, qstate: {}, round: 2 }); return }
  } catch { if (my !== asked) return /* the follow-up is optional: draft with what we have */ }
  setNP({ asking: null })
  await startDraft(mine)
}

/** "Skip questions": draft from the ideas (and whatever was already committed in round one). */
/** Take one of the notes the planner read out of what it may use (or put it back). */
export const toggleNote = (path: string) => setNP({ excluded: toggleExcluded(np.excluded, path) })

export const skipQuestions = () => startDraft(np.step === 'questions' && np.round === 2 ? np.committed : [])

// ------------------------------------------------------------------------------------------------ draft
let draftTimer: ReturnType<typeof setInterval> | null = null
let draftBusy = false
const stopDraftPoll = () => { if (draftTimer) { clearInterval(draftTimer); draftTimer = null } }
const RUNNING = new Set(['drafting', 'checking', 'critiquing'])

export async function startDraft(answers: IntakeAnswer[]): Promise<void> {
  const s = np
  const path = planPath(s), name = planName(s)
  asked++
  setNP({ error: null, asking: { what: 'first', startedAt: Date.now() }, step: 'drafting', lastAnswers: answers })
  try {
    const r = await newPlanWithContext(path, s.ideas.trim(), repoPath(s) || undefined, s.repoHost.trim() || undefined, name,
      { kind: kindOf(s), notes: parseNotes(s.notes), answers, planner: s.planner || undefined, title: name, contextExclude: s.excluded, includeProjects: s.includeProjects, newRepo: isNewRepo(s) })
    setNP({ asking: null, job: { id: r.job, path: r.plan, state: 'drafting', error: null, proposalId: null, startedAt: Date.now() } })
    beginDraftPoll()
  } catch (e) {
    // refused before any job started (a bad note path, a plan already there): back to the first step with the reason
    setNP({ asking: null, step: 'ideas', error: say(e) })
  }
}

function beginDraftPoll() {
  if (draftTimer) return
  const poll = async () => {
    const j = np.job
    if (draftBusy || !j || !RUNNING.has(j.state)) return
    draftBusy = true
    try {
      const r = await api.newJob(j.id)
      if (np.job !== j) return
      if (r.state === 'ready' && r.proposal) {
        stopDraftPoll()
        setNP({ job: null, draft: { path: j.path, proposal: r.proposal }, step: 'review', refine: null, reviewName: planName(np) })
      } else if (r.state === 'failed') {
        stopDraftPoll()
        setNP({ job: { ...j, state: 'failed', error: r.error, proposalId: r.proposal?.id ?? null } })
      } else if (r.state !== j.state) setNP({ job: { ...j, state: r.state } })
    } catch { /* a dropped poll: the next one comes in 3 s */ } finally { draftBusy = false }
  }
  void poll()
  draftTimer = setInterval(poll, 3000)
}

/** Retry a failed draft with the same ideas, kind, notes and answers (the server removed its empty stub, so the same name works). */
export const retryDraft = () => { stopDraftPoll(); setNP({ job: null }); return startDraft(np.lastAnswers) }

/** Leave the failed state and go back to the form (its text is still there). */
export function backToForm(bump = false) {
  stopDraftPoll()
  const s = np
  setNP({ job: null, step: 'ideas', error: null, ...(bump ? { name: nextName(planName(s)), path: '' } : {}) })
}

// ----------------------------------------------------------------------------------------------- refine
let refineTimer: ReturnType<typeof setInterval> | null = null
let refineBusy = false
const stopRefinePoll = () => { if (refineTimer) { clearInterval(refineTimer); refineTimer = null } }

export async function startRefine(): Promise<void> {
  const d = np.draft, text = np.refineText.trim()
  if (!d || !text || (np.refine && !np.refine.error)) return
  try {
    const r = await api.refineStart(d.path, d.proposal.id, text)
    setNP({ refine: { job: r.job, state: 'refining', startedAt: Date.now(), error: null, text } })
    beginRefinePoll()
  } catch (e) {
    setNP({ refine: { job: '', state: 'failed', startedAt: Date.now(), error: say(e), text } })
  }
}

function beginRefinePoll() {
  if (refineTimer) return
  const poll = async () => {
    const run = np.refine
    if (refineBusy || !run || run.error || !run.job || run.state === 'ready') return
    refineBusy = true
    try {
      const r = await api.refineJob(run.job)
      if (np.refine !== run) return
      if (r.state === 'ready' && r.proposal && np.draft) {
        stopRefinePoll()
        setNP({ draft: { ...np.draft, proposal: r.proposal }, refine: null, refineText: '' })
      } else if (r.state === 'failed') {
        stopRefinePoll()
        setNP({ refine: { ...run, state: 'failed', error: r.error || 'The planner could not apply that.' } })
      } else if (r.state !== run.state) setNP({ refine: { ...run, state: r.state } })
    } catch { /* next poll */ } finally { refineBusy = false }
  }
  void poll()
  refineTimer = setInterval(poll, 2500)
}

export const dismissRefineError = () => setNP({ refine: null })

// ----------------------------------------------------------------------------------------------- finish
/** Start over from a held draft: the draft is dropped (the plan file stays, empty), and the form comes back with its
 *  text and a fresh name so the next draft does not collide with the plan file left behind. */
export async function startOver(): Promise<void> {
  const d = np.draft
  stopRefinePoll()
  if (d) { try { await api.proposalDrop(d.path, d.proposal.id, 'Started over from the new plan form') } catch { /* already gone */ } }
  const s = np
  setNP({ step: 'ideas', draft: null, job: null, refine: null, refineText: '', questions: [], qstate: {}, committed: [], round: 1, error: null,
    name: nextName(planName(s)), path: '' })
}

/** The review step's name edit, applied once the draft is accepted (editing the plan file earlier would make the held draft stale). */
export async function applyReviewName(path: string, original: string, edited: string): Promise<void> {
  const t = cleanName(edited)
  if (t && t !== cleanName(original)) { try { await newPlanTitle(path, t) } catch { /* the plan keeps its first title: not worth failing the accept */ } }
}
