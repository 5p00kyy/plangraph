/** The shared plan's board: the shape of `GET /api/together` (plangraph/together.py) and the pure wording
 *  and grouping behind the panel at the top of Home. Nothing here touches the DOM: the data is what the
 *  route answers, and the functions take `now` as epoch seconds so a test can pin the clock. The three
 *  thin calls at the bottom are the only side effects. */
import { jsonHeaders } from './api'

export interface TogetherTask { id: string; title: string; since: string | null; stage: string; quiet_days?: number }
export interface TogetherPerson { name: string; tasks: TogetherTask[] }
export interface TogetherFree { id: string; title: string; stage: string; suggested: string }
export interface TogetherWaiting { id: string; title: string; on: string[] }
export interface TogetherOutside {
  kind: string; who?: string; title: string; url: string
  files?: number; touches?: string[]; wide?: boolean
}
export interface TogetherBoard {
  shared: boolean
  me?: string
  people?: TogetherPerson[]
  free?: TogetherFree[]
  waiting?: TogetherWaiting[]
  outside?: TogetherOutside[] | null
  reached_at?: number | null
  offline_since?: number | null
  kept?: string | null
}

/** Names compare without case: Bo and bo are one person. */
export const sameName = (a: string | null | undefined, b: string | null | undefined): boolean =>
  !!a && !!b && a.trim().toLowerCase() === b.trim().toLowerCase()

/** The other person's name: the first person on the board who is not `me`, or '' when there is no one else. */
export function otherName(board: TogetherBoard): string {
  const me = (board.me ?? '').trim()
  return (board.people ?? []).find((p) => !sameName(p.name, me))?.name ?? ''
}

/** How long a task has been held: "held just now", "held 12 min", "held 3 h", "held 2 d". '' when `since`
 *  is missing or unreadable; a time in the future (clock skew) reads as just now. */
export function heldFor(since: string | null | undefined, now: number): string {
  const t = since ? Date.parse(since) : NaN
  if (!Number.isFinite(t)) return ''
  const s = Math.max(0, now - t / 1000)
  if (s < 60) return 'held just now'
  if (s < 3600) return `held ${Math.round(s / 60)} min`
  if (s < 86400) return `held ${Math.round(s / 3600)} h`
  return `held ${Math.round(s / 86400)} d`
}

/** "no activity for 4 days" when the server marked a held task quiet (quiet_days), else ''. It is only
 *  shown: nothing takes a task back by itself. */
export function quietNote(task: TogetherTask): string {
  const d = task.quiet_days
  if (typeof d !== 'number' || !Number.isFinite(d) || d < 1) return ''
  const n = Math.floor(d)
  return `no activity for ${n} ${n === 1 ? 'day' : 'days'}`
}

/** The line a suggested free task carries: "bo suggests you take this" when the suggestion names you; a
 *  suggestion for the other person reads "suggested for bo" because it is theirs to take. '' when nobody
 *  is suggested. */
export function suggestLine(suggested: string, me: string, other: string): string {
  const s = (suggested ?? '').trim()
  if (!s) return ''
  if (sameName(s, me)) return `${other || 'Someone'} suggests you take this`
  return `suggested for ${s}`
}

/** A time of day in the person's own clock: 14:05. */
export function hhmm(epochSeconds: number): string {
  const d = new Date(epochSeconds * 1000)
  return `${String(d.getHours()).padStart(2, '0')}:${String(d.getMinutes()).padStart(2, '0')}`
}

/** True when the remote could not be reached on the last attempt (shared.json's offline_since). */
export const isOffline = (board: TogetherBoard): boolean => board.offline_since != null

/** "Last checked 14:05. You can look, but taking waits until GitHub answers" while GitHub can't be
 *  reached; '' otherwise. The time is the last good look (reached_at); never reached reads without one. */
export function offlineLine(board: TogetherBoard): string {
  if (!isOffline(board)) return ''
  const time = typeof board.reached_at === 'number' ? `Last checked ${hhmm(board.reached_at)}. ` : ''
  return `${time}You can look, but taking waits until GitHub answers`
}

export interface KeptNotice { who: string; file: string; text: string }

/** When a hand edit lost the race, the other person changed the plan first and the edit was saved beside
 *  it: names who went first and the file the edit was saved to. null when nothing was kept. */
export function keptNotice(board: TogetherBoard): KeptNotice | null {
  const file = (board.kept ?? '').trim()
  if (!file) return null
  const other = otherName(board)
  const who = other || 'The other person'
  return { who, file, text: `${who} changed the plan first. Your edit was saved to ${file}.` }
}

export const OUTSIDE_SHOWN = 4
export interface OutsideRow { key: string; title: string; sub: string; url: string }

const OUTSIDE_WHAT: Record<string, string> = {
  pr: 'opened a pull request',
  merged: 'merged a pull request',
  branch: 'pushed a branch',
}

/** "Not from the plan": work in the repository that no task of the plan made. A short list: at most
 *  OUTSIDE_SHOWN rows, the rest counted in `more`. `titleOf` names the plan's tasks the files fall under. */
export function outsideRows(items: TogetherOutside[] | null | undefined, titleOf: (id: string) => string = (id) => id):
  { rows: OutsideRow[]; more: number } {
  const list = Array.isArray(items) ? items : []
  const rows = list.slice(0, OUTSIDE_SHOWN).map((it, i) => {
    const who = (it.who ?? '').trim()
    const what = OUTSIDE_WHAT[it.kind] ?? 'changed the repository'
    const head = who ? `${who} ${what}` : `Someone ${what}`
    const touches = it.wide
      ? 'touches too many files to tell which tasks'
      : (it.touches && it.touches.length ? `touches ${it.touches.map(titleOf).join(', ')}` : '')
    return {
      key: `${it.kind}:${it.url || it.title}:${i}`,
      title: it.title || it.url || 'Outside work',
      sub: [head, touches].filter(Boolean).join(' · '),
      url: it.url || '',
    }
  })
  return { rows, more: Math.max(0, list.length - rows.length) }
}

export const PANEL_TITLE = 'Shared plan'

/** How often the panel asks for the board again: the same 30 s as the factory's last-check line. */
export const BOARD_POLL_MS = 30000

/** Call `load` on a timer while `isVisible()` says the page is on screen; `onTick` runs on every tick either
 *  way so "held 12 min" moves on. The panel has to refetch on the timer and not only when the plan's stamp
 *  changes: GitHub being back (or gone) lives in shared.json's offline state, which is not part of the live
 *  events stamp, so otherwise it would stay "offline" with every button off once GitHub answers. Returns the
 *  stop function. */
export function startPolling(load: () => void, isVisible: () => boolean, onTick?: () => void, ms: number = BOARD_POLL_MS): () => void {
  const t = setInterval(() => { onTick?.(); if (isVisible()) load() }, ms)
  return () => clearInterval(t)
}

export type RowAction = 'take' | 'hand-back'
export interface BoardRow {
  id: string
  title: string
  /** how long it has been held, or the suggestion; '' when there is nothing worth a line */
  sub: string
  action: RowAction | null
  /** the button's word: Take or Hand back; '' when the row has no button (the other person's task) */
  button: string
  /** off when GitHub can't be reached: you can look, but taking waits until GitHub answers */
  disabled: boolean
}
export interface BoardGroup { key: 'yours' | 'theirs' | 'free'; title: string; rows: BoardRow[]; empty: string }
export interface TogetherView {
  title: string
  count: number
  groups: BoardGroup[]
  outside: OutsideRow[]
  outsideMore: number
  offline: boolean
  offlineLine: string
  kept: KeptNotice | null
  canAct: boolean
}

/** The whole panel as words: the three groups in order (Yours, <name>'s, Free to take), then the short
 *  "Not from the plan" list, the offline notice and the kept notice. null for a plan that isn't shared:
 *  nothing appears for it. */
export function togetherView(board: TogetherBoard | null | undefined, now: number): TogetherView | null {
  if (!board || board.shared !== true) return null
  const me = (board.me ?? '').trim()
  const people = board.people ?? []
  const free = board.free ?? []
  const other = otherName(board)
  const offline = isOffline(board)
  const titleOf = (id: string): string => {
    for (const p of people) for (const t of p.tasks) if (t.id === id) return t.title
    for (const t of free) if (t.id === id) return t.title
    for (const t of board.waiting ?? []) if (t.id === id) return t.title
    return id
  }
  const heldRows = (tasks: TogetherTask[], mine: boolean): BoardRow[] => tasks.map((t) => ({
    id: t.id,
    title: t.title,
    sub: [heldFor(t.since, now), quietNote(t)].filter(Boolean).join(' · '),
    action: mine ? 'hand-back' : null,
    button: mine ? 'Hand back' : '',
    disabled: offline,
  }))
  const mineTasks = people.find((p) => sameName(p.name, me))?.tasks ?? []
  const them = people.filter((p) => !sameName(p.name, me))
  const freeRows: BoardRow[] = free.map((f) => ({
    id: f.id,
    title: f.title,
    sub: suggestLine(f.suggested, me, other),
    action: 'take',
    button: 'Take',
    disabled: offline,
  }))
  const groups: BoardGroup[] = [
    { key: 'yours', title: 'Yours', rows: heldRows(mineTasks, true), empty: 'Nothing taken by you.' },
  ]
  if (other) {
    groups.push({
      key: 'theirs',
      title: `${other}'s`,
      rows: them.flatMap((p) => heldRows(p.tasks, false)),
      empty: `${other} has nothing taken.`,
    })
  }
  groups.push({ key: 'free', title: 'Free to take', rows: freeRows, empty: 'Nothing free to take.' })
  const out = outsideRows(board.outside, titleOf)
  return {
    title: PANEL_TITLE,
    count: groups.reduce((n, g) => n + g.rows.length, 0) + out.rows.length + out.more,
    groups,
    outside: out.rows,
    outsideMore: out.more,
    offline,
    offlineLine: offlineLine(board),
    kept: keptNotice(board),
    canAct: !offline,
  }
}

// ---- talking to the server ---------------------------------------------------------------------------
// Thin wrappers over the routes board-api added: GET /api/together, POST /api/take, POST /api/hand-back.
// A refusal (409) carries a plain sentence in `detail`; it is thrown as the Error's message for the panel.

const qs = (o: Record<string, string>) => new URLSearchParams(o).toString()

async function jsonCall(url: string, init?: RequestInit): Promise<unknown> {
  const r = await fetch(url, init)
  let body: unknown = null
  try { body = await r.json() } catch { /* not json */ }
  if (!r.ok) {
    const detail = body && typeof body === 'object' && 'detail' in body ? (body as { detail?: unknown }).detail : null
    throw new Error(typeof detail === 'string' ? detail : r.statusText || 'The server did not answer')
  }
  return body
}

/** GET /api/together: the board for a shared plan, or `{shared: false}` for any other plan. */
export async function fetchBoard(path: string): Promise<TogetherBoard> {
  return (await jsonCall('/api/together?' + qs({ path }))) as TogetherBoard
}

async function postBoard(url: string, path: string, id: string): Promise<void> {
  await jsonCall(url, { method: 'POST', headers: jsonHeaders(), body: JSON.stringify({ path, id }) })
}

/** POST /api/take: take task `id` as this person. Rejects with the server's plain sentence when it isn't free. */
export const takeTask = (path: string, id: string): Promise<void> => postBoard('/api/take', path, id)
/** POST /api/hand-back: hand task `id` back. Rejects with the server's plain sentence when it isn't yours. */
export const handBackTask = (path: string, id: string): Promise<void> => postBoard('/api/hand-back', path, id)
