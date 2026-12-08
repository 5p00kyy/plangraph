// Pure helpers for the New plan form (no React, no CSS): web tests import this directly.
import type { IntakeAnswer, IntakeKind, IntakeQuestion } from './api'

/** A name safe to use as a vault folder and file name: no slashes or characters the filesystem or links dislike. */
export function cleanName(s: string): string {
  return s.replace(/[\\/:*?"<>|#^[\]]+/g, ' ').replace(/\s+/g, ' ').trim().slice(0, 60).trim()
}

const DANGLING = new Set(['for', 'my', 'the', 'of', 'a', 'an', 'to', 'and', 'or', 'with', 'in', 'on', 'that', 'this', 'our', 'your', 'by', 'at', 'from', 'is', 'are', 'i', 'we', 'so', 'it', 'its', 'as', 'into', 'about'])
const LEAD = /^(?:(?:i (?:want|need|would like|'d like) to|i'm going to|let's|please|we (?:want|need) to)\s+)?(?:(?:plan|build|make|create|write|design|set up|start)(?:\s+(?:me|us))?\s+)?(?:(?:a|an|the|my|our)\s+)?/i

/** A short name from the first line of the ideas when the planner has not proposed one: cut at the first clause
 *  boundary (comma, colon, dash, \"that\", \"with\"...), at most six words, dangling words (for, my, the, of, a, to...)
 *  dropped from the end, capitalised. \"A tiny CLI that tracks my plant watering\" → \"Tiny CLI\". */
export function deriveName(ideas: string): string {
  const line = (ideas.split('\n').map((l) => l.replace(/^[\s>*•\-–—\d.)]+/, '').trim()).find((l) => l) ?? '').replace(/https?:\/\/\S+/g, '').trim().replace(LEAD, '')
  const clause = line.split(/[,;:.!?]| [-–—] |\s(?:that|which|so|because|using|with|where|and then)\s/i)[0] ?? ''
  const words = clause.split(/\s+/).filter(Boolean).slice(0, 6)
  while (words.length && DANGLING.has(words[words.length - 1].replace(/\W+/g, '').toLowerCase())) words.pop()
  const n = cleanName(words.join(' '))
  return n ? n.charAt(0).toUpperCase() + n.slice(1) : ''
}

/** A folder name for a new repo from a plan name: \"Plant watering CLI\" → \"plant-watering-cli\". */
export const kebab = (name: string): string => name.toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-+|-+$/g, '').slice(0, 40).replace(/-+$/, '')

/** Why a new repo's folder name cannot be used, in words; '' when it can (the server checks it again, and for a clash). */
export function repoNameProblem(n: string): string {
  const t = n.trim()
  if (!t) return 'Give the new project a folder name.'
  if (!/^[A-Za-z0-9][A-Za-z0-9._-]{0,59}$/.test(t) || t.endsWith('.') || t.endsWith('.lock') || t.includes('..')) return 'Use letters, numbers, dots, dashes and underscores for the folder name (no spaces or slashes).'
  return ''
}

/** The one-line summary of a draft: \"5 sections, 12 tasks, 9 for you\" (for you = the tasks and decisions that are yours). */
export function summaryLine(c: { sections: number; tasks: number; decisions: number; who: { you?: number } }): string {
  const n = (x: number, w: string) => `${x} ${w}${x === 1 ? '' : 's'}`
  return [n(c.sections, 'section'), n(c.tasks, 'task'), `${(c.who.you ?? 0) + c.decisions} for you`].join(', ')
}

/** Whole seconds since `since` (ms), from the clock rather than a count of timer ticks: a throttled background tab
 *  that fires its timer rarely still shows the true time once it fires. */
export const elapsedSecs = (since: number, now: number): number => Math.max(0, Math.round((now - since) / 1000))

/** Where the plan lands unless the owner edits it. */
export const defaultPath = (name: string): string => (name ? `Projects/${name}/Plan.md` : '')

/** A path the owner typed, made vault-relative and .md ("/Projects/x" → "Projects/x.md"); '' when nothing usable is left. */
export function cleanPath(p: string): string {
  const t = p.trim().replace(/\\/g, '/').replace(/^\/+/, '').replace(/\/{2,}/g, '/')
  if (!t) return ''
  return /\.md$/i.test(t) ? t : t + '.md'
}

/** Vault note paths from a box: one per line or comma-separated, blanks and repeats gone. */
export function parseNotes(s: string): string[] {
  return [...new Set(s.split(/[\n,]+/).map((x) => x.trim()).filter(Boolean))]
}

/** The same name with a number on it, for starting over when the first plan file is already in the vault. */
export function nextName(name: string): string {
  const m = name.match(/^(.*?)(?: (\d+))?$/)
  return `${(m?.[1] ?? name).trim()} ${(m?.[2] ? Number(m[2]) : 1) + 1}`
}

export interface AnswerState { picks: string[]; text: string }

/** The answer to one question: tapped suggestions then the free text, as one plain line. '' when neither is given. */
export function answerText(a: AnswerState | undefined): string {
  if (!a) return ''
  const t = a.text.trim()
  return [a.picks.join(', '), t].filter(Boolean).join(' — ')
}

/** The answered questions as the server wants them ([{q, a}]), blanks left out. */
export function buildAnswers(qs: IntakeQuestion[], state: Record<string, AnswerState>): IntakeAnswer[] {
  return qs.map((q) => ({ q: q.q, a: answerText(state[q.id]) })).filter((x) => x.a)
}

/** Tap a suggestion: on when off, off when on. */
export function togglePick(a: AnswerState | undefined, s: string): AnswerState {
  const cur = a ?? { picks: [], text: '' }
  return { ...cur, picks: cur.picks.includes(s) ? cur.picks.filter((x) => x !== s) : [...cur.picks, s] }
}

/** The server's `kind` (the API field is unchanged and now optional): a repo means 'software', no repo means 'project'.
 *  The owner never sees either word; an older server still wants one, a newer one works it out itself. */
export function effectiveKind(repo: string): IntakeKind {
  return repo.trim() ? 'software' : 'project'
}

/** The repo in the owner's words for the review and the progress recap: its folder name, or "no repo". */
export function repoLabel(repo: string): string {
  const r = repo.trim().replace(/\/+$/, '')
  return r ? r.split('/').pop() || 'repo' : 'No repo'
}

/** A question's answer to start from: the one the server found in the owner's notes (editable), as picks-and-text state. */
export function prefillState(prefill: { answer?: string } | undefined): AnswerState | undefined {
  const t = (prefill?.answer ?? '').trim()
  return t ? { picks: [], text: t } : undefined
}

/** \"From your notes: Notes/Network.md\", with \", edited\" once the owner has changed the text. '' when the question had no prefill. */
export function fromNotesLabel(prefill: { answer?: string; source?: string } | undefined, current: AnswerState | undefined): string {
  const t = (prefill?.answer ?? '').trim()
  if (!t) return ''
  const src = (prefill?.source ?? '').trim()
  const edited = (current?.text ?? '').trim() !== t || (current?.picks.length ?? 0) > 0
  return `From your notes${src ? ': ' + src : ''}${edited ? ' (edited)' : ''}`
}

/** The notes the planner read, minus the ones the owner took out: what to show, and what to send as `context_exclude`. */
export function notesShown<T extends { path: string }>(context: T[], excluded: string[]): T[] {
  return context.filter((c) => !excluded.includes(c.path))
}
export const toggleExcluded = (excluded: string[], path: string): string[] => (excluded.includes(path) ? excluded.filter((x) => x !== path) : [...excluded, path])

/** Why the first step cannot go on yet, in words; '' when it can. Only the ideas are required. */
export function ideasGate(ideas: string, repoSel: string, repoOther: string, repoNew = 'x'): string {
  if (!ideas.trim()) return 'Write your ideas to continue.'
  if (repoSel === '__other' && !repoOther.trim()) return 'Type the repo path, or choose “No repo”.'
  if (repoSel === '__new') return repoNameProblem(repoNew)
  return ''
}

/** The wording for a running refine/draft state. */
export const REFINE_WORD: Record<string, string> = { refining: 'Rewriting the draft', checking: 'Checking the new draft' }
export const DRAFT_WORD: Record<string, string> = { drafting: 'Drafting the plan', checking: 'Checking the draft', critiquing: 'Critiquing the draft' }

/** The one honest range, used wherever the form says how long a draft takes. */
export const DRAFT_TIME = 'about a minute'

/** "1 min 20 s" / "45 s". */
export function secs(n: number): string {
  const s = Math.max(0, Math.floor(n))
  return s >= 60 ? `${Math.floor(s / 60)} min ${String(s % 60).padStart(2, '0')} s` : `${s} s`
}
