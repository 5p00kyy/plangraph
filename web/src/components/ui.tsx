import type { ReactNode } from 'react'
import type { PlanListItem } from '../types'
import { statusLabel } from '../plan-text'

/** Status as shape + colour; the word is always shown next to it or in its tooltip. */
export function Glyph({ s, size = 12 }: { s: string; size?: number }) {
  const r = size / 2
  const c = r
  const common = { width: size, height: size, viewBox: `0 0 ${size} ${size}`, 'aria-hidden': true, className: 'glyph g-' + s }
  switch (s) {
    case 'done':
      return <svg {...common}><circle cx={c} cy={c} r={r - 0.5} className="fill" /><path d={`M${size * 0.28},${size * 0.52} L${size * 0.44},${size * 0.67} L${size * 0.73},${size * 0.36}`} className="tick" /></svg>
    case 'active':
      return <svg {...common}><circle cx={c} cy={c} r={r - 1} className="ring" /><path d={`M${c},${1} A${r - 1},${r - 1} 0 0 1 ${c},${size - 1} Z`} className="fill" /></svg>
    case 'review':
      return <svg {...common}><rect x={size * 0.2} y={size * 0.2} width={size * 0.6} height={size * 0.6} transform={`rotate(45 ${c} ${c})`} className="fill" /></svg>
    case 'blocked':
      return <svg {...common}><rect x={1.5} y={1.5} width={size - 3} height={size - 3} className="fill" /></svg>
    case 'ready':
      return <svg {...common}><circle cx={c} cy={c} r={r - 1.25} className="ring thick" /></svg>
    case 'dropped':
      return <svg {...common}><path d={`M2,${c} L${size - 2},${c}`} className="ring" /></svg>
    case 'idea':
      return <svg {...common}><circle cx={c} cy={c} r={1.6} className="fill" /></svg>
    case 'projected':
      return <svg {...common}><circle cx={c} cy={c} r={r - 1} className="ring dash" /><path d={`M${size * 0.3},${size * 0.52} L${size * 0.45},${size * 0.66} L${size * 0.72},${size * 0.38}`} className="tick" /></svg>
    default: // waiting, next
      return <svg {...common}><circle cx={c} cy={c} r={r - 1} className="ring dash" /></svg>
  }
}

export function StatusTag({ s, label }: { s: string; label?: string }) {
  return <span className={'stag s-' + s}><Glyph s={s} size={10} />{label ?? statusLabel(s)}</span>
}

export function Section({ title, count, children, action }: { title: string; count?: number; children: ReactNode; action?: ReactNode }) {
  return (
    <section className="sec">
      <header className="sec-h"><h3>{title}</h3>{count !== undefined && <span className="count">{count}</span>}<span className="grow" />{action}</header>
      {children}
    </section>
  )
}

export function Kbd({ children }: { children: ReactNode }) { return <kbd className="kbd">{children}</kbd> }

export const base = (p: string) => p.replace(/\/$/, '').split('/').pop() ?? p

/** One line under the map: what the shapes mean. */
export function Legend() {
  return (
    <div className="legend" data-testid="legend" aria-label="Legend">
      <span><Glyph s="ready" size={12} /> ready</span>
      <span><Glyph s="waiting" size={12} /> blocked: waits on another</span>
      <span><Glyph s="active" size={12} /> running</span>
      <span><Glyph s="done" size={12} /> done</span>
      <span><i className="lg-you" /> question / your check: yours</span>
      <span><i className="lg-dash" /> waiting its turn (shares a file)</span>
      <span><i className="lg-crit" /> holds up the finish</span>
    </div>
  )
}

/** Replaced plans stay on disk but are not live work: lists hide them unless asked. */
export const liveOnly = (plans: PlanListItem[], showReplaced: boolean, keep?: string): PlanListItem[] =>
  showReplaced ? plans : plans.filter((p) => !p.superseded_by || p.path === keep)

export function ReplacedToggle({ plans, on, onChange }: { plans: PlanListItem[]; on: boolean; onChange: (v: boolean) => void }) {
  const n = plans.filter((p) => p.superseded_by).length
  if (!n) return null
  return (
    <label className="replaced-toggle" data-testid="replaced-toggle">
      <input type="checkbox" checked={on} onChange={(e) => onChange(e.target.checked)} /> Show replaced plans <span className="num">({n})</span>
    </label>
  )
}

/** Shown on a replaced plan's page: says so, and links to the plan that took over. */
/** The bundled example plan says what it is, so a first run doesn't read as work already under way. */
export function ExampleBanner({ example, onNew }: { example?: unknown; onNew: () => void }) {
  if (example !== true && example !== 'true') return null
  return (
    <div className="example-banner" role="status" data-testid="example-banner">
      <span><b>This is an example plan.</b> Look around: click a task to read it, or edit the file and watch the graph change. Nothing in it runs.</span>
      <button className="btn sm primary" onClick={onNew} data-testid="example-new-plan">Make your own plan</button>
    </div>
  )
}

export function ReplacedBanner({ by, plans, onOpen }: { by?: string; plans: PlanListItem[]; onOpen: (path: string) => void }) {
  if (!by) return null
  const target = plans.find((p) => p.path === by)
  const name = target?.title || base(by).replace(/\.md$/, '')
  return (
    <div className="replaced-banner" role="status" data-testid="replaced-banner">
      <span>Replaced by{' '}
        {target ? <button className="link" onClick={() => onOpen(by)} data-testid="replaced-link">{name}</button> : <b>{name}</b>}
      </span>
    </div>
  )
}
