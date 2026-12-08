import type { HomeNeed } from './plan-text'

/** Seconds in a day. `HomeNeed.since` and `now` are epoch seconds (see `homeNeeds`). */
export const DAY_S = 86400

export interface AgeSplit { current: HomeNeed[]; older: HomeNeed[] }

/**
 * Split the owner's rows into the ones from this week and the ones that have been stuck longer.
 *
 * `since` is epoch seconds, `now` is the same clock, `days` the cut-off (7 by default). A row is
 * `older` only when it is strictly more than `days` days old: exactly 7 days is still current,
 * 7 days and one second is older.
 *
 * A row we cannot date (since 0, missing, or not a number) is never hidden: it counts as current.
 * We only fold away what we can actually put a date on.
 */
export function splitByAge(rows: HomeNeed[], now: number, days = 7): AgeSplit {
  const current: HomeNeed[] = []
  const older: HomeNeed[] = []
  const cutoff = days * DAY_S
  for (const r of rows) {
    const since = r.since
    const dated = Number.isFinite(since) && since > 0
    if (dated && now - since > cutoff) older.push(r)
    else current.push(r)
  }
  return { current, older }
}
