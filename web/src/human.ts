/** Small, pure helpers that turn plan internals into words a person reads: no React, no DOM. */

/** The "Question" / "Your check" chip on a card says "this waits on a person". Once the card is finished (or dropped) the
 *  status word already says so; carrying the chip as well is two badges for one fact and squeezes the title. */
export function showsKindBadge(kind: string, eff: string, human: boolean): boolean {
  if (!human) return false
  return !(kind === 'decision' && (eff === 'done' || eff === 'dropped'))
}

// ------------------------------------------------------------------ far-view card titles (phone)

/** Fit a title into about `budget` characters (two lines of a small card) without losing what tells it apart:
 *  the leading words up to and including the first one with a digit ("Slice 2", "Phase 3"), and a trailing
 *  number ("... round 4"). Cuts at a word, never mid-word, and says so with an ellipsis. */
export function fitTitle(title: string, budget: number): string {
  const t = title.trim().replace(/\s+/g, ' ')
  if (t.length <= budget || budget < 4) return t
  const words = t.split(' ')
  const has = (w: string) => /\d/.test(w)
  // the first word that carries a digit, if it is near the front, is part of the name and must stay
  const keyAt = words.slice(0, 4).findIndex(has)
  const must = keyAt >= 0 ? keyAt + 1 : 1
  const last = words[words.length - 1]
  const tail = words.length > must + 1 && has(last) && last.length <= 4 ? last : ''
  const room = budget - 1 - (tail ? tail.length + 3 : 0) // 1 for the ellipsis, 3 for " … "
  let n = must
  while (n < words.length - (tail ? 1 : 0) && words.slice(0, n + 1).join(' ').length <= room) n++
  let head = words.slice(0, n).join(' ')
  const clipped = head.length > room && n === 1  // one enormous word: cut inside it, there is nothing else to keep
  if (clipped) head = head.slice(0, Math.max(1, room))
  head = head.replace(/[\s,;·\-–—]+$/, '')
  if (!clipped && n >= words.length - (tail ? 1 : 0) && !tail) return t
  return tail ? `${head} … ${tail}` : `${head}…`
}

/** Characters that fit in two lines of a card title at this zoom: the card is `cardW` wide in plan units, its text is held
 *  at about `fontPx` on screen, and an average letter is about half as wide as the font is tall. */
export function farTitleBudget(cardW: number, k: number, fontPx = 13): number {
  const inner = Math.max(0, cardW - 21) * k
  const perLine = Math.floor(inner / (fontPx * 0.52))
  return Math.max(8, perLine * 2 - 2)
}

// ------------------------------------------------------------------ decision options

const WINDOWS: Record<string, string> = { five_hour: 'five-hour allowance', seven_day: 'seven-day allowance' }

/** "ship-decision" -> "ship decision": what an id reads like when the plan has no title for it. */
const slugWords = (id: string) => id.replace(/[-_]+/g, ' ').trim()

/** Option text as the plan author wrote it -> words for the person choosing. Nothing here changes what is saved.
 *  `titleOf` turns a node id into its title (null when it is not one), so a raw id never reaches the screen. */
export function humanWords(text: string, titleOf?: (id: string) => string | null): string {
  let s = text
  // "budget rail at 50% five_hour" -> "spending limit at 50% of the five-hour allowance" (a term swap: the author's meaning is kept)
  s = s.replace(/\bbudget rails?\s+(at|of|to)\s+(\d+\s*%)\s*(?:of\s+)?(?:the\s+)?(five_hour|seven_day)\b/gi,
    (_m, prep: string, pct: string, w: string) => `spending limit ${prep.toLowerCase()} ${pct.replace(/\s+/g, '')} of the ${WINDOWS[w.toLowerCase()]}`)
  s = s.replace(/\bbudget rails?\b/gi, 'spending limit')
  s = s.replace(/\b(five_hour|seven_day)\b/gi, (_m, w: string) => WINDOWS[w.toLowerCase()])
  // `id` and [[id]] are always node references; a bare kebab/snake token only when the plan knows it as a node
  s = s.replace(/`([^`]+)`|\[\[#?([^\]|]+)(?:\|[^\]]*)?\]\]|\b([A-Za-z0-9]+(?:[-_][A-Za-z0-9]+)+)\b/g, (m, a?: string, b?: string, c?: string) => {
    const id = (a ?? b ?? c ?? '').trim()
    const t = titleOf?.(id)
    if (t) return `“${t}”`
    return c ? m : slugWords(id)
  })
  // ticket ids (t_0174...) are nothing a person can use
  s = s.replace(/\s*\b[tT]_[0-9a-f]{6,}\b/g, '')
  // what is left of snake_case reads as words
  s = s.replace(/\b[A-Za-z][A-Za-z0-9]*(?:_[A-Za-z0-9]+)+\b/g, (m) => m.replace(/_/g, ' '))
  // the screen calls them tasks everywhere else
  s = s.replace(/\bplan nodes\b/gi, (m) => (m[0] === 'P' ? 'Plan tasks' : 'plan tasks')).replace(/\bnodes\b/gi, 'tasks').replace(/\bnode\b/gi, 'task')
  return s.replace(/\s{2,}/g, ' ').trim()
}

export interface Piece { t: string; nowrap: boolean }
/** Split text so clock times ("07:00", "7:30pm") can be held on one line: break between them, never inside. */
export function withTimes(text: string): Piece[] {
  const out: Piece[] = []
  const re = /\b\d{1,2}:\d{2}(?:\s?[ap]m)?\b/gi
  let at = 0
  for (let m = re.exec(text); m; m = re.exec(text)) {
    if (m.index > at) out.push({ t: text.slice(at, m.index), nowrap: false })
    out.push({ t: m[0], nowrap: true })
    at = m.index + m[0].length
  }
  if (at < text.length) out.push({ t: text.slice(at), nowrap: false })
  return out
}
