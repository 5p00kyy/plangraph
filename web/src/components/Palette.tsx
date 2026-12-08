import { Command } from 'cmdk'
import type { Index } from '../graph'
import type { PlanListItem } from '../types'
import { statusLabel } from '../plan-text'
import { useState } from 'react'
import type { WorkerActivity } from '../types'
import { doneCount, doneLabel } from '../done-count'
import { STATUS_HEAD, STATUS_PREFIX, palFilter, searchTasks } from '../search-status'
import { Glyph, ReplacedToggle, liveOnly } from './ui'
import { shortNames } from '../plan-name'
import { Check } from 'lucide-react'

/** Code plans first, then the rest, when the server says which is which; otherwise one list (the current plan stays on top either way). */
export function groupRows(rows: PlanRow[]): { heading: string | null; rows: PlanRow[] }[] {
  if (!rows.some((r) => r.code !== undefined)) return [{ heading: null, rows }]
  const code = rows.filter((r) => r.code), other = rows.filter((r) => !r.code)
  return [{ heading: 'Code plans', rows: code }, { heading: 'Other plans', rows: other }].filter((g) => g.rows.length)
}

export { palFilter }

export interface Action { id: string; label: string; key?: string; run: () => void }

export interface PlanRow { path: string; title: string; /** the short name shown; `title` is the full one (search matches it, the tooltip shows it) */ short: string; sub: string; current: boolean; code?: boolean }

/** The item's value string: what cmdk matches in, and what it compares against <Command value> to decide
 *  which row is "selected". */
export const rowValue = (r: PlanRow): string => `plan ${r.title} ${r.path}`

/** The switcher's selection before the user moves. cmdk marks a row selected when its value equals
 *  <Command value>, and when that value is empty it auto-selects the first visible row on mount (and after
 *  every keystroke) — so the starting value must be non-empty. NO_PICK equals no row's value, so the
 *  switcher opens with no highlighted row; an arrow key, a pointer, or typing changes it through
 *  onValueChange, which is when a highlight first appears. */
export const NO_PICK = "\u0000"

/** Switcher rows in order: the plan you are in first, tagged `current`, the others in plan order.
 *  'New plan' is not a row here — the component renders it last in the group, so the top of the list
 *  always reads "you are here" and the first row can never read as the selected one. */
export function switchRows(plans: PlanListItem[], current: string, showReplaced: boolean, live?: { done: number; total: number }): PlanRow[] {
  const shown = liveOnly(plans, showReplaced, current)
  const names = shortNames(shown)
  const rows = shown.map((p) => {
    const isCur = p.path === current
    // the open plan is counted from its own nodes (the list row can be a refresh behind); both use done-count.ts's definition
    const count = isCur && live ? doneLabel(live) : doneLabel(p)
    const sub = [isCur ? 'current' : '', p.superseded_by ? 'replaced' : '', count].filter(Boolean).join(' · ')
    return { path: p.path, title: p.title || p.path, short: names.get(p.path) || p.title || p.path, sub, current: isCur, code: p.repo === undefined ? undefined : !!p.repo.trim() }
  })
  const i = rows.findIndex((r) => r.current)
  if (i > 0) rows.unshift(rows.splice(i, 1)[0])
  return rows
}

export default function Palette({ mode, plans, ix, actions, acts, onClose, onPlan, onNode, onNew }: {
  mode: 'all' | 'plans'; plans: PlanListItem[]; ix: Index; actions: Action[]; acts?: Record<string, WorkerActivity>
  onClose: () => void; onPlan: (p: string) => void; onNode: (id: string) => void; onNew?: () => void
}) {
  const nodes = ix.plan.nodes.filter((n) => n.id !== ix.plan.root)
  const [showReplaced, setShowReplaced] = useState(false)
  const [picked, setPicked] = useState(NO_PICK)
  const [query, setQuery] = useState('')
  // "stopped", "why did it stop", "what needs me", "building", "waiting": list the tasks in that state, each with its reason
  const status = mode === 'all' ? searchTasks(ix, query, acts) : { kind: null, found: [] }
  const said = new Set(status.found.filter((f) => f.why !== null).map((f) => f.id))
  return (
    <div className="pal-back" onMouseDown={(e) => { if (e.target === e.currentTarget) onClose() }}>
      <Command className="pal" label="Command palette" loop filter={palFilter} value={picked} onValueChange={setPicked} data-testid="palette"
        onKeyDown={(e) => { if (e.key === 'Escape') { e.preventDefault(); onClose() } }}>
        <div className="pal-head">
          <Command.Input autoFocus value={query} onValueChange={setQuery} placeholder={mode === 'plans' ? 'Switch plan…' : 'Find a task, plan or action…'} />
          <button className="pal-x" onClick={onClose} data-testid="palette-close" aria-label="Close search">Cancel</button>
        </div>
        <Command.List>
          <Command.Empty>{status.kind && !said.size ? STATUS_HEAD[status.kind].empty : 'Nothing matches.'}</Command.Empty>
          {status.kind && said.size > 0 && (
            <Command.Group heading={STATUS_HEAD[status.kind].heading} data-testid="palette-status">
              {status.found.filter((f) => f.why !== null).map((f) => (
                <Command.Item key={'s:' + f.id} value={`${STATUS_PREFIX}${status.kind} ${query} ${f.id}`} onSelect={() => onNode(f.id)} data-testid={'palette-status-' + f.id}>
                  <Glyph s={ix.by.get(f.id)?.eff ?? 'idea'} /><span className="pi-t">{f.title}</span><span className="pi-s">{f.why}</span>
                </Command.Item>
              ))}
            </Command.Group>
          )}
          {mode === 'all' && (
            <Command.Group heading="Tasks">
              {nodes.filter((n) => !said.has(n.id)).map((n) => (
                <Command.Item key={n.id} value={`${n.title} ${n.id}`} onSelect={() => onNode(n.id)}>
                  <Glyph s={n.eff} /><span className="pi-t">{n.title}</span>
                  <span className="pi-s">{ix.ancestors(n.id).filter((a) => a !== ix.plan.root).map((a) => ix.title(a)).reverse().join(' › ') || statusLabel(n.eff)}</span>
                </Command.Item>
              ))}
            </Command.Group>
          )}
          {groupRows(switchRows(plans, ix.plan.path, showReplaced, doneCount(ix.plan))).map((g, gi, all) => (
            <Command.Group key={g.heading ?? 'plans'} heading={g.heading ?? 'Plans'}>
              {g.rows.map((r) => (
                <Command.Item key={r.path} value={rowValue(r)} onSelect={() => onPlan(r.path)} data-current={r.current ? 'true' : undefined} title={r.title}>
                  {r.current ? <Check size={14} className="pi-tick" aria-label="Open now" /> : <span className="pi-tick" aria-hidden />}
                  <span className="pi-t" style={r.current ? { fontWeight: 600 } : undefined}>{r.short}</span>
                  <span className="pi-s">{r.sub}</span>
                </Command.Item>
              ))}
              {gi === all.length - 1 && mode === 'plans' && onNew && (
                <Command.Item value="new plan" onSelect={onNew} data-testid="new-plan"><span className="pi-t">New plan</span></Command.Item>
              )}
            </Command.Group>
          ))}
          {mode === 'all' && (
            <Command.Group heading="Actions">
              {actions.map((a) => (
                <Command.Item key={a.id} value={'action ' + a.label} onSelect={() => { onClose(); a.run() }}>
                  <span className="pi-t">{a.label}</span>{a.key && <kbd className="kbd">{a.key}</kbd>}
                </Command.Item>
              ))}
            </Command.Group>
          )}
        </Command.List>
        <ReplacedToggle plans={plans} on={showReplaced} onChange={setShowReplaced} />
      </Command>
    </div>
  )
}
