// The Send dialog's rules, pure so tests can import them: which board is filled in, and what the button says.

/** A board name made from a plan's title: lowercase words joined with dashes ("Move house Nov 2026" -> "move-house-nov-2026"). */
export const slugBoard = (title: string): string => title.toLowerCase().replace(/&/g, ' and ').replace(/[^a-z0-9]+/g, '-').replace(/^-+|-+$/g, '')

/** The board to fill in: the plan's own `board:`, else the board last used (if it still exists), else a board named like the plan, else the only board there is. '' means ask. */
export function defaultBoard(o: { planBoard?: string; remembered?: string; title?: string; boards: string[] }): string {
  const has = (b: string) => !!b && o.boards.includes(b)
  const pb = (o.planBoard ?? '').trim()
  if (pb) return pb                       // the plan names it: trust it even before the board list has loaded
  if (has(o.remembered ?? '')) return o.remembered!
  const slug = slugBoard(o.title ?? '')
  if (slug && has(slug)) return slug
  if (o.boards.length === 1) return o.boards[0]
  return ''
}

/** The main button: "Start 3 now" / "Queue 3, start later"; with nothing to send it says so instead of "Queue 0". */
export function sendButton(n: number, startNow: boolean): string {
  if (n <= 0) return 'Nothing to send'
  return startNow ? `Start ${n} now` : `Queue ${n}, start later`
}

/** Send is for builders on a board that starts work by itself. A plan with no builder task never shows it. */
export const canSend = (builders: number): boolean => builders > 0

// ---- what a plan's `autosend:` switch means, said once so the dialog, Home and the status lines agree
/** `autosend:` is a switch whose absence means on. Anything that reads as false/no/0 is off. */
export const autosendOff = (meta: Record<string, string | undefined>): boolean => ['false', 'no', '0'].includes(String(meta.autosend ?? 'true').trim().toLowerCase())
/** The factory carries on by itself only when the plan is on auto AND its autosend switch is not off. */
export const factorySends = (meta: Record<string, string | undefined>): boolean => String(meta.autonomy ?? '').trim().toLowerCase() === 'auto' && !autosendOff(meta)
/** Show the "Keep going" tick in the Send dialog: the plan is on auto but nothing is sent on its own yet. */
export const offersKeepGoing = (meta: Record<string, string | undefined>): boolean => String(meta.autonomy ?? '').trim().toLowerCase() === 'auto' && autosendOff(meta)
export const KEEP_GOING = 'Keep going: send the rest of this plan as tasks become ready'
/** The branch a plan's finished work merges into: the base of `workspace: worktrees:<base>`, else a generic name. */
export const landingBranch = (meta: Record<string, string | undefined>): string => {
  const m = /^worktrees:\s*(\S+)/.exec(String(meta.workspace ?? '').trim())
  return m ? m[1] : 'your branch'
}
/** What "Keep going" lets happen without asking, said before the first Send. */
export const keepGoingNotice = (meta: Record<string, string | undefined>): string =>
  `Tasks that pass their checks and review and are judged low risk merge into ${landingBranch(meta)} without asking. Riskier work waits for you to Accept.`
export const START_NOW_KEY = 'pg.startNow'
/** "Start right away" starts ticked; after that the owner's last choice is remembered. */
export const startNowDefault = (stored: string | null | undefined): boolean => stored !== 'false'

/** The note under "Ready for builders" on Home, true to what the factory will do. */
export function builderNote(o: { paused: boolean; meta: Record<string, string | undefined> }): string {
  if (o.paused) return 'Workers are paused. Resume to send these.'
  if (factorySends(o.meta)) return 'The factory sends these itself. You can send them now.'
  if (offersKeepGoing(o.meta)) return 'Nothing is sent until you send it. Tick “Keep going” when you send, or switch it on here, and the factory carries on by itself.'
  return 'Builders write the code through the factory. Nothing is sent until you send it.'
}
