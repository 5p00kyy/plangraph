/** The shared plan's board: the shape of `GET /api/together` (plangraph/together.py) and the pure wording
 *  and grouping behind the panel at the top of Home and the Take or Hand back line on a task's sheet.
 *  Nothing here touches the DOM: the data is what the route answers, and the functions take `now` as
 *  epoch seconds so a test can pin the clock. The thin calls at the bottom are the only side effects. */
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

// ---- the task sheet -----------------------------------------------------------------------------------
// The sheet of a shared plan shows who holds the task, the commands Take will run (the list taking.commands
// builds) and what changed when the commands differ from the ones seen when the task was taken.

const WEEKDAYS = ['Sunday', 'Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday']

/** A `taken_at::` stamp (`2026-12-22T14:05Z`, UTC) as the person's own clock says it: "Tuesday 14:05". The
 *  text itself when unreadable, '' when empty. The same words as taking._when, so a refusal and the sheet
 *  say the time alike. */
export function tookAt(stamp: string | null | undefined): string {
  const s = (stamp ?? '').trim()
  if (!s) return ''
  const iso = /[zZ]$/.test(s) ? s.slice(0, -1) + '+00:00' : s
  const t = Date.parse(iso)
  if (!Number.isFinite(t)) return s
  return `${WEEKDAYS[new Date(t).getDay()]} ${hhmm(t / 1000)}`
}

/** The plan frontmatter keys whose value reaches a shell, in the order taking.commands lists them. */
export const PLAN_COMMANDS = ['test', 'typecheck', 'precheck', 'ci_check', 'setup', 'rebuild'] as const

const SHELL_COMMANDS = new Set(['node', 'npm', 'npx', 'pnpm', 'yarn', 'bun', 'deno', 'pytest', 'py.test', 'python', 'python3',
  'pip', 'pip3', 'uv', 'tox', 'black', 'ruff', 'mypy', 'flake8', 'isort', 'cargo', 'go', 'make', 'just', 'rake', 'bundle',
  'rspec', 'composer', 'dotnet', 'gradle', 'mvn', 'mix', 'swift', 'cmake', 'gcc', 'clang', 'git', 'docker', 'bash', 'sh',
  'zsh', 'php', 'perl', 'ruby', 'jest', 'vitest', 'playwright', 'tsc', 'eslint', 'prettier'])
const PASS_TAIL = /\b(?:passes|passed|pass)\b[ \t]*[.!]*[ \t]*$/i
const BACKTICK = /`([^`\n]+)`/
const TYPED_ACCEPT = /^(run|test|file|screen|look):[ \t]*(.*?)[ \t]*$/i
const TEST_PREFIX = /^(?:python(?:3)?[ \t]+-m[ \t]+|py\.test|pytest)[ \t]+(.+)$/

/** The target of a `test:` line (`tests/x.py::test_y`); a redundant `pytest ...` prefix is dropped the way
 *  verify._test_target does. '' when the line names none. */
function testTarget(value: string): string {
  const v = value.trim()
  const m = TEST_PREFIX.exec(v)
  return m ? m[1].trim() : v
}

/** The command behind a plain prose line that says "X passes" (verify._lift_legacy), or null. */
function liftLegacy(line: string): string | null {
  if (!PASS_TAIL.test(line)) return null
  const body = line.replace(PASS_TAIL, '').trim()
  const bt = BACKTICK.exec(body)
  if (bt) return bt[1].trim() || null
  if (!body) return null
  const head = body.split(/\s+/, 1)[0].replace(/[,;:]+$/, '')
  if (SHELL_COMMANDS.has(head) || head.startsWith('./') || head.startsWith('../') || head.startsWith('/') ||
      head.endsWith('.sh') || head.endsWith('.py') || head.endsWith('.js') || head.endsWith('.mjs')) return body
  return null
}

/** Everything from the plan that reaches a shell for a task, in the order plangraph.taking.commands gives
 *  it: the task's `run:` and `test:` accept lines (prose that verify lifts to `run:` included), then the
 *  plan's `test:`, `typecheck:`, `precheck:`, `ci_check:`, `setup:` and `rebuild:` commands. A command that
 *  appears twice is listed once, where it first appears, as the server lists it when the task is taken. */
export function sheetCommands(accept: string[] | null | undefined, meta: Record<string, string> | null | undefined): string[] {
  const out: string[] = []
  for (const raw of accept ?? []) {
    const line = String(raw ?? '').trim().replace(/^accept::[ \t]*/i, '').trim()
    if (!line) continue
    const m = TYPED_ACCEPT.exec(line)
    if (m) {
      const kind = m[1].toLowerCase()
      const val = m[2]
      if (kind === 'run' && val) out.push(val)
      else if (kind === 'test') {
        const target = testTarget(val)
        if (target) out.push(`python -m pytest ${target}`)
      }
      continue
    }
    const lifted = liftLegacy(line)
    if (lifted) out.push(lifted)
  }
  for (const key of PLAN_COMMANDS) {
    const value = String(meta?.[key] ?? '').trim()
    if (value) out.push(value)
  }
  return onceEach(out)
}

/** Each command once, in the order it first appears. */
function onceEach(cmds: string[]): string[] {
  return [...new Set(cmds.map(String))]
}

export interface CommandChange { before: string; after: string }

/** The commands that differ between `seen` and `now` as `{before, after}` pairs (taking._command_diff):
 *  a changed command is paired in place, an added one has `before` "", a removed one `after` "", in the
 *  order `now` has them. Equal lists give []. Repeats are dropped from both lists first: a list this browser
 *  kept before repeats were dropped must not read as a change someone made. */
export function commandChanges(seen: string[], now: string[]): CommandChange[] {
  const a = onceEach(seen), b = onceEach(now)
  const n = a.length, m = b.length
  const dp: number[][] = Array.from({ length: n + 1 }, () => new Array<number>(m + 1).fill(0))
  for (let i = n - 1; i >= 0; i--) {
    for (let j = m - 1; j >= 0; j--) {
      dp[i][j] = a[i] === b[j] ? dp[i + 1][j + 1] + 1 : Math.max(dp[i + 1][j], dp[i][j + 1])
    }
  }
  const out: CommandChange[] = []
  const old: string[] = [], neu: string[] = []
  const flush = () => {
    for (let k = 0; k < Math.max(old.length, neu.length); k++) out.push({ before: old[k] ?? '', after: neu[k] ?? '' })
    old.length = 0
    neu.length = 0
  }
  let i = 0, j = 0
  while (i < n && j < m) {
    if (a[i] === b[j]) { flush(); i++; j++ }
    else if (dp[i + 1][j] >= dp[i][j + 1]) old.push(a[i++])
    else neu.push(b[j++])
  }
  while (i < n) old.push(a[i++])
  while (j < m) neu.push(b[j++])
  flush()
  return out
}

export type SheetState = 'free' | 'mine' | 'theirs' | 'waiting'
export interface SheetShare {
  state: SheetState
  /** the name on `taken::`, '' when nobody holds it */
  holder: string
  /** the task's `taken_at::` as the plan holds it, null when nobody holds it or the stamp is missing */
  since: string | null
  /** one line: who has it and since when ("bo has had this since Tuesday 14:05", "You have had this since
   *  Tuesday 14:05"), or "Nobody has this task.", with the quiet note when there is one */
  line: string
  /** the suggestion on a free task ("bo suggests you take this"), '' when none */
  suggested: string
  action: RowAction | null
  button: string
  disabled: boolean
  offline: boolean
  offlineLine: string
}

/** What the task sheet shows for one task on a shared plan: who has it and since when, and the one button
 *  Take or Hand back. null for a plan that isn't shared and for a task the board does not list (finished,
 *  a decision, a group). The board is asked again while the sheet is open, so when the other person takes
 *  the task the line and the button follow without a reload. */
export function sheetShare(board: TogetherBoard | null | undefined, id: string): SheetShare | null {
  if (!board || board.shared !== true) return null
  const me = (board.me ?? '').trim()
  const offline = isOffline(board)
  const base = { disabled: offline, offline, offlineLine: offlineLine(board) }
  for (const p of board.people ?? []) {
    const t = (p.tasks ?? []).find((x) => x.id === id)
    if (!t) continue
    const mine = sameName(p.name, me)
    const when = tookAt(t.since)
    const who = mine ? 'You' : p.name
    const has = mine ? 'have' : 'has'
    const held = when ? `${who} ${has} had this since ${when}` : `${who} ${has} this task`
    return {
      ...base,
      state: mine ? 'mine' : 'theirs',
      holder: p.name,
      since: t.since ?? null,
      line: [held, quietNote(t)].filter(Boolean).join(' · '),
      suggested: '',
      action: mine ? 'hand-back' : null,
      button: mine ? 'Hand back' : '',
    }
  }
  const free = (board.free ?? []).find((x) => x.id === id)
  if (free) {
    return {
      ...base,
      state: 'free', holder: '', since: null,
      line: 'Nobody has this task.',
      suggested: suggestLine(free.suggested, me, otherName(board)),
      action: 'take', button: 'Take',
    }
  }
  if ((board.waiting ?? []).some((x) => x.id === id)) {
    return {
      ...base,
      state: 'waiting', holder: '', since: null,
      line: 'Nobody has this task yet. It waits on other tasks first.',
      suggested: '', action: null, button: '',
    }
  }
  return null
}

// ---- talking to the server ---------------------------------------------------------------------------
// Thin wrappers over the routes: GET /api/together, POST /api/take, /api/hand-back, /api/commands-seen.
// A refusal (409) carries a plain sentence in `detail`; it is thrown as the Error's message for the panel
// and the sheet.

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

// What this browser saw when the task was taken (or last said "Looks fine"), keyed `path::id`. The server
// keeps its own copy in the local notes; this is the same list the sheet showed before confirming Take, so
// a later change can be shown before and after. Kept in localStorage because it belongs to this screen,
// like the remembered board and assignee.
const CMD_STORE = 'pg.seen-commands'
const storeKey = (path: string, id: string) => `${path}::${id}`

function readCmdStore(): Record<string, string[]> {
  try {
    if (typeof localStorage === 'undefined') return {}
    const raw = localStorage.getItem(CMD_STORE)
    const v = raw ? JSON.parse(raw) : null
    return v && typeof v === 'object' && !Array.isArray(v) ? (v as Record<string, string[]>) : {}
  } catch { return {} }
}

function writeCmdStore(all: Record<string, string[]>) {
  try {
    if (typeof localStorage !== 'undefined') localStorage.setItem(CMD_STORE, JSON.stringify(all))
  } catch { /* private mode or full: fine */ }
}

/** The commands this browser has seen for task `id`, or null when it has none (taken somewhere else). */
export function rememberedCommands(path: string, id: string): string[] | null {
  const v = readCmdStore()[storeKey(path, id)]
  return Array.isArray(v) ? v.map(String) : null
}

/** Keep `cmds` as the commands seen for task `id` of `path`. */
export function rememberCommands(path: string, id: string, cmds: string[]): void {
  const all = readCmdStore()
  all[storeKey(path, id)] = cmds.map(String)
  writeCmdStore(all)
}

/** Drop the seen commands for task `id` (handed back). */
export function forgetCommands(path: string, id: string): void {
  const all = readCmdStore()
  delete all[storeKey(path, id)]
  writeCmdStore(all)
}

async function postBoard(url: string, path: string, id: string): Promise<unknown> {
  return jsonCall(url, { method: 'POST', headers: jsonHeaders(), body: JSON.stringify({ path, id }) })
}

export interface TakeResult { taken: string; taken_at: string; commands: string[] }

/** POST /api/take: take task `id` as this person. Rejects with the server's plain sentence when it isn't
 *  free. The server answers with the commands the task runs; they are kept as what this browser has seen
 *  so a later change can be shown before and after. */
export async function takeTask(path: string, id: string): Promise<TakeResult> {
  const r = (await postBoard('/api/take', path, id)) as { taken?: unknown; taken_at?: unknown; commands?: unknown } | null
  const commands = Array.isArray(r?.commands) ? r!.commands.map(String) : null
  if (commands) rememberCommands(path, id, commands)
  return {
    taken: typeof r?.taken === 'string' ? r.taken : '',
    taken_at: typeof r?.taken_at === 'string' ? r.taken_at : '',
    commands: commands ?? [],
  }
}

/** POST /api/hand-back: hand task `id` back. Rejects with the server's plain sentence when it isn't yours. */
export async function handBackTask(path: string, id: string): Promise<void> {
  await postBoard('/api/hand-back', path, id)
  forgetCommands(path, id)
}

/** POST /api/commands-seen: mark the commands a held task runs as looked at ("Looks fine"). Rejects with
 *  the server's plain sentence when the task isn't yours. Returns the commands the plan has now. */
export async function commandsSeen(path: string, id: string): Promise<string[]> {
  const r = (await postBoard('/api/commands-seen', path, id)) as { commands?: unknown } | null
  return Array.isArray(r?.commands) ? r!.commands.map(String) : []
}
