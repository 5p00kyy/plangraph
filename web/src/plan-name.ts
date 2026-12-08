// A plan's short name for tight places (header, switcher, Home rows). The full title stays in a tooltip.
// Pure: the tests import it.

/** "Demo Plan v3: a factory that sees, judges and fixes its own" becomes "Demo Plan v3". A title with no colon uses the project
 *  name when that is shorter, else its first words. */
export function shortName(title: string, project?: string): string {
  const t = (title ?? '').trim()
  if (!t) return ''
  const c = t.indexOf(':')
  if (c > 0 && c <= 40) return t.slice(0, c).trim()
  if (t.length <= 32) return t
  const p = (project ?? '').trim()
  if (p && p.length < t.length && p.length >= 3) return p
  const cut = t.slice(0, 32).replace(/\s+\S*$/, '').replace(/[,.;:\s]+$/, '')
  return (cut || t.slice(0, 32)) + '…'
}

/** Short names for a whole list: two plans that would read the same keep their full titles, so the list never shows the same name twice. */
export function shortNames<T extends { path: string; title: string; project?: string }>(plans: T[]): Map<string, string> {
  const short = new Map(plans.map((p) => [p.path, shortName(p.title, p.project)]))
  const count = new Map<string, number>()
  for (const s of short.values()) count.set(s, (count.get(s) ?? 0) + 1)
  for (const p of plans) if ((count.get(short.get(p.path)!) ?? 0) > 1) short.set(p.path, p.title || p.path)
  return short
}
