/** What GET /api/liveness says (plangraph/needs.py `liveness`), and the one line Home shows for it. */
export type LiveState = 'ok' | 'stale' | 'erroring' | 'never' | 'paused' | 'off'
export interface Liveness {
  state: LiveState; mode?: string; paused?: boolean; checked_ts: number | null; age_s: number | null; stale_after_s?: number
  error: { ts?: number | null; error?: string | null } | null
  problem: { what: string; waits: string; press: string } | null
}

/** "just now", "2 min ago", "3 h ago", "2 days ago". */
export function agoWords(secs: number): string {
  const s = Math.max(0, Math.round(secs))
  if (s < 60) return 'just now'
  if (s < 3600) return `${Math.floor(s / 60)} min ago`
  if (s < 86400) return `${Math.floor(s / 3600)} h ago`
  const d = Math.floor(s / 86400)
  return `${d} ${d === 1 ? 'day' : 'days'} ago`
}

export interface LiveLine {
  /** calm: a quiet fact; warn: it has gone quiet, nobody is told otherwise; bad: the last check failed */
  tone: 'calm' | 'warn' | 'bad'
  text: string
  /** the second part: what happened / whether it waits on the owner (only when something is wrong); sentences joined with ". " */
  detail: string
  /** offer the Check now button */
  checkNow: boolean
}

/** Join sentences with ". ", whatever each one already ends with, and end the whole with one full stop. */
export function sentences(parts: (string | null | undefined)[]): string {
  const ps = parts.map((x) => (x ?? '').trim().replace(/[.;:,\s]+$/, '')).filter(Boolean)
  return ps.length ? ps.join('. ') + '.' : ''
}

/** The text the Check now row says when nothing is wrong with the plan, only that nobody has looked at it. One sentence, no
 *  repeats: the age is said once. */
const quietText = (a: string | null) => a ? `Nothing has looked at this plan for ${a.replace(/ ago$/, '')}.` : 'Nothing has looked at this plan lately.'

/** One honest line. Silence never reads as calm: stale, erroring and never-run each say so in their own words and style.
 *  `age` is the age in seconds right now (the fetched age plus the time since it was fetched). null for plans no tick is expected for.
 *  A stale or never-run factory is a status banner (never a Needs-you item), so it says only the one sentence and what to press;
 *  the server's long `what` repeats the age, so it is dropped when the sentence already says it. */
export function liveLine(l: Liveness | null | undefined, age: number | null = l?.age_s ?? null): LiveLine | null {
  if (!l || l.state === 'off') return null
  const a = age == null ? null : agoWords(age)
  switch (l.state) {
    case 'ok': return { tone: 'calm', text: `Factory checked ${a ?? 'just now'}`, detail: '', checkNow: true }
    case 'paused': return { tone: 'calm', text: 'Factory is paused' + (a ? `; last checked ${a}` : ''), detail: 'Nothing is checked until you resume it.', checkNow: false }
    case 'erroring': return { tone: 'bad', text: `The last check failed${a ? ' ' + a : ''}.`, detail: sentences([errorDetail(l), l.problem?.waits]), checkNow: true }
    case 'stale': return { tone: 'warn', text: a && age != null && age >= 60 ? quietText(a) : 'Nothing has looked at this plan lately.', detail: sentences([staleDetail(l)]), checkNow: true }
    case 'never': return { tone: 'warn', text: 'Nothing has looked at this plan yet.', detail: sentences([l.problem?.waits ? neverDetail(l.problem.waits) : '']), checkNow: true }
    default: return null
  }
}

/** The error text after "The last check failed 3 min ago: ", or the raw error when the sentence has no colon. */
function errorDetail(l: Liveness): string {
  const w = l.problem?.what ?? l.error?.error ?? ''
  const i = w.indexOf(': ')
  return i >= 0 && /^The last check failed/i.test(w) ? w.slice(i + 2) : /^The last check failed/i.test(w) ? '' : w
}

/** The server's stale `waits` (\"Nobody is waiting on you: anything a worker finished since is sitting unchecked.\") as plain words. */
function staleDetail(l: Liveness): string {
  const w = (l.problem?.waits ?? '').replace(/^Nobody is waiting on you[:.]?\s*/i, '').replace(/\bworker\b/gi, 'builder')
  const body = w ? w.charAt(0).toUpperCase() + w.slice(1) : ''
  return ['Nothing needs you', body].filter(Boolean).join('. ')
}
function neverDetail(waits: string): string {
  const w = waits.replace(/^Nobody is waiting on you[:.]?\s*/i, '')
  return ['Nothing needs you', w ? w.charAt(0).toUpperCase() + w.slice(1) : ''].filter(Boolean).join('. ')
}
