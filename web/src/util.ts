import type { Index } from './graph'
import type { PNode } from './types'

export const fmtW = (n: number | null | undefined) => (n === null || n === undefined ? '–' : Number.isInteger(n) ? String(n) : n.toFixed(1))

export function ago(sec: number): string {
  if (sec < 90) return `${Math.max(1, Math.round(sec))}s`
  if (sec < 5400) return `${Math.round(sec / 60)}m`
  if (sec < 172800) return `${Math.round(sec / 3600)}h`
  return `${Math.round(sec / 86400)}d`
}

export function slug(s: string): string {
  return s.toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-+|-+$/g, '')
}

/** Resolve a `needs::` token (id, title or slug) to a node id. */
export function resolveNeed(ix: Index, token: string): string | null {
  if (ix.by.has(token)) return token
  const s = slug(token)
  for (const n of ix.plan.nodes) if (n.id === s || slug(n.title) === s || n.title.toLowerCase() === token.toLowerCase()) return n.id
  return null
}

/** Fuzzy subsequence score; higher is better, -1 when no match. */
export function fuzzy(query: string, text: string): number {
  if (!query) return 0
  const q = query.toLowerCase(), t = text.toLowerCase()
  const at = t.indexOf(q)
  if (at >= 0) return 1000 - at * 4 - (t.length - q.length) + (at === 0 || /\W/.test(t[at - 1]) ? 120 : 0)
  let qi = 0, score = 0, last = -2
  for (let i = 0; i < t.length && qi < q.length; i++) {
    if (t[i] === q[qi]) {
      score += 10 + (i === last + 1 ? 14 : 0) + (i === 0 || /\W/.test(t[i - 1]) ? 18 : 0)
      last = i; qi++
    }
  }
  return qi === q.length ? score - (t.length - q.length) * 0.5 : -1
}

export function subtreeIds(ix: Index, id: string): string[] {
  const out: string[] = [id]
  const walk = (x: string) => { for (const c of ix.by.get(x)?.children ?? []) { out.push(c); walk(c) } }
  walk(id)
  return out
}

export function worstSeverity(ix: Index, id: string): 'error' | 'warn' | 'info' | null {
  let worst: 'error' | 'warn' | 'info' | null = null
  const rank = { error: 3, warn: 2, info: 1 } as const
  for (const x of subtreeIds(ix, id)) for (const c of ix.by.get(x)?.checks ?? []) if (!worst || rank[c.severity] > rank[worst]) worst = c.severity
  return worst
}

export function lensEff(n: PNode): string { return n.eff }

export const KIND_ICON: Record<string, string> = { task: '◻', decision: '◇', milestone: '⚑', gate: '▥', risk: '△', research: '◎' }

export function copyText(t: string): Promise<void> {
  if (navigator.clipboard?.writeText) return navigator.clipboard.writeText(t).catch(() => legacyCopy(t))
  return Promise.resolve(legacyCopy(t))
}
function legacyCopy(t: string) {
  const ta = document.createElement('textarea')
  ta.value = t; ta.style.position = 'fixed'; ta.style.opacity = '0'
  document.body.appendChild(ta); ta.select()
  try { document.execCommand('copy') } catch { /* ignore */ }
  ta.remove()
}

/** Obsidian names a vault after its folder, so the link needs the plans folder's own name (the server sends it with each plan). */
export const obsidianUrl = (file: string, vault?: string) => `obsidian://open?vault=${encodeURIComponent(vault || 'vault')}&file=${encodeURIComponent(file)}`

export interface Route { path: string | null; node: string | null; zoom: string | null; lens: string | null; expanded: boolean }
export function parseHash(h: string): Route {
  const r: Route = { path: null, node: null, zoom: null, lens: null, expanded: false }
  const [main, qs] = h.replace(/^#\/?/, '').split('?')
  if (qs) {
    const p = new URLSearchParams(qs)
    r.zoom = p.get('z'); r.lens = p.get('lens'); r.expanded = p.get('x') === '1'
  }
  let dec = main
  try { dec = decodeURIComponent(main) } catch { /* keep raw */ }
  const m = dec.match(/^plan\/(.+?\.md)(?:\/(.*))?$/)
  if (m) { r.path = m[1]; r.node = m[2] || null }
  return r
}
/** The Settings tab a `#/settings/<tab>` link names (`start`, `agent`, `agent:add`, ...), or null when the hash is not a settings link.
 *  A bare `#/settings` opens the default tab. Read once on load and again on every hash change, so the link works both ways. */
export function settingsFromHash(h: string): string | null {
  const m = h.replace(/^#\/?/, '').split('?')[0].match(/^settings(?:\/([^/]*))?\/?$/)
  if (!m) return null
  let tab = m[1] ?? ''
  try { tab = decodeURIComponent(tab) } catch { /* keep raw */ }
  return tab.trim() || 'agent'
}
export function buildHash(r: Route): string {
  if (!r.path) return ''
  const q = new URLSearchParams()
  if (r.zoom) q.set('z', r.zoom)
  if (r.lens && r.lens !== 'status') q.set('lens', r.lens)
  if (r.expanded) q.set('x', '1')
  const qs = q.toString()
  return `#/plan/${encodeURI(r.path)}${r.node ? '/' + encodeURIComponent(r.node) : ''}${qs ? '?' + qs : ''}`
}
