import { useEffect, useState } from 'react'
import type { Effects, Op } from '../types'
import type { Index } from '../graph'
import { EffectsSummary } from './EffectsPreview'

export interface ToastItem {
  id: number; kind: 'info' | 'warn' | 'error' | 'effects'; title: string; body?: string
  effects?: Effects; diff?: string; undo?: { ops: Op[]; label: string }; ix?: Index
  /** one extra button (a held edit offers 'Open proposal') */
  action?: { label: string; run: () => void }
}

export default function Toasts({ items, onClose, onUndo, onFocus }: {
  items: ToastItem[]; onClose: (id: number) => void; onUndo: (u: { ops: Op[]; label: string }, id: number) => void; onFocus: (id: string) => void
}) {
  // Escape closes the newest notice, so one can always be cleared from the keyboard
  useEffect(() => {
    if (!items.length) return
    const k = (e: KeyboardEvent) => { if (e.key === 'Escape' && !document.querySelector('[role=dialog]')) onClose(items[items.length - 1].id) }
    window.addEventListener('keydown', k)
    return () => window.removeEventListener('keydown', k)
  }, [items, onClose])
  return (
    <div className="toasts" aria-live="polite">
      {items.map((t) => <Toast key={t.id} t={t} onClose={onClose} onUndo={onUndo} onFocus={onFocus} />)}
    </div>
  )
}

function Toast({ t, onClose, onUndo, onFocus }: { t: ToastItem; onClose: (id: number) => void; onUndo: (u: { ops: Op[]; label: string }, id: number) => void; onFocus: (id: string) => void }) {
  const [hold, setHold] = useState(false)
  useEffect(() => {
    if (hold) { const h = setTimeout(() => onClose(t.id), 60000); return () => clearTimeout(h) }
    const ms = t.action ? 14000 : t.kind === 'effects' ? 12000 : t.kind === 'error' ? 9000 : 5000
    const h = setTimeout(() => onClose(t.id), ms)
    return () => clearTimeout(h)
  }, [hold, t.id, t.kind, onClose])
  return (
    <div className={'toast ' + t.kind} role="status" onMouseEnter={() => setHold(true)} onMouseLeave={() => setHold(false)} data-testid={'toast-' + t.kind}>
      <div className="t-head">
        <span className={'t-ico ' + t.kind} />
        <span className="t-title">{t.title}</span>
        <span className="grow" />
        {t.action && <button className="btn sm" onClick={() => { t.action!.run(); onClose(t.id) }} data-testid="toast-action">{t.action.label}</button>}
        {t.undo && <button className="btn sm" onClick={() => onUndo(t.undo!, t.id)} data-testid="undo">Undo</button>}
        <button className="icon-btn sm" onClick={() => onClose(t.id)} aria-label="Dismiss">×</button>
      </div>
      {t.body && <div className="t-body">{t.body}</div>}
      {t.effects && t.ix && <EffectsSummary e={t.effects} ix={t.ix} compact onFocus={onFocus} />}
      {t.diff && <Diff diff={t.diff} />}
    </div>
  )
}

export function Diff({ diff, open }: { diff: string; open?: boolean }) {
  if (!diff.trim()) return null
  return (
    <details className="diff" open={open}>
      <summary>Markdown diff</summary>
      <pre>{diff.split('\n').map((l, i) => <div key={i} className={l.startsWith('+') && !l.startsWith('+++') ? 'add' : l.startsWith('-') && !l.startsWith('---') ? 'del' : l.startsWith('@@') ? 'hunk' : ''}>{l || ' '}</div>)}</pre>
    </details>
  )
}
