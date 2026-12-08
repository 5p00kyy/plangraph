import { useEffect, useRef, useState, type ReactNode } from 'react'
import Markdown from './Markdown'
import { copyText } from '../util'

export function Modal({ title, onClose, children, wide, actions, testid }: { title: string; onClose: () => void; children: ReactNode; wide?: boolean; actions?: ReactNode; testid?: string }) {
  const ref = useRef<HTMLDivElement>(null)
  useEffect(() => { ref.current?.focus() }, [])
  // Esc closes the dialog, wherever focus is. Capture phase + stop, so the page's own Esc handling doesn't also fire.
  const close = useRef(onClose)
  close.current = onClose
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key !== 'Escape' || e.defaultPrevented) return
      if ((e.target as HTMLElement | null)?.closest?.('[data-no-esc]')) return
      e.preventDefault(); e.stopPropagation(); close.current()
    }
    window.addEventListener('keydown', onKey, true)
    return () => window.removeEventListener('keydown', onKey, true)
  }, [])
  return (
    <div className="modal-back" onMouseDown={(e) => { if (e.target === e.currentTarget) onClose() }}>
      <div className={'modal' + (wide ? ' wide' : '')} role="dialog" aria-label={title} ref={ref} tabIndex={-1} data-testid={testid}>
        <div className="modal-head">
          <h3>{title}</h3>
          <span className="grow" />
          {actions}
          <button className="icon-btn" onClick={onClose} aria-label="Close">×</button>
        </div>
        <div className="modal-body">{children}</div>
      </div>
    </div>
  )
}

export function CopyButton({ text, label = 'Copy' }: { text: string; label?: string }) {
  const [done, setDone] = useState(false)
  return (
    <button className="btn sm" onClick={() => { void copyText(text); setDone(true); setTimeout(() => setDone(false), 1400) }} data-testid="copy">
      {done ? 'Copied ✓' : label}
    </button>
  )
}

export function SpecModal({ text, onClose }: { text: string; onClose: () => void }) {
  const [raw, setRaw] = useState(false)
  return (
    <Modal title="Spec" onClose={onClose} wide testid="spec-modal"
      actions={<><button className="btn sm" onClick={() => setRaw((r) => !r)}>{raw ? 'Rendered' : 'Markdown'}</button><CopyButton text={text} /></>}>
      {raw ? <pre className="rawmd">{text}</pre> : <Markdown text={text} />}
    </Modal>
  )
}

const KEYS: [string, string][] = [
  ['Ctrl/⌘ K', 'Search tasks, switch plans, run actions'],
  ['Double-click · Enter', 'Drill into the selected node'],
  ['Esc · Backspace', 'Close / deselect, then go up a level'],
  ['Arrow keys', 'Move selection between visible nodes'],
  ['N', 'Add a child to the selected (or zoomed) node'],
  ['Shift N', 'Add a sibling after the selected node'],
  ['Drag right handle → node', 'Create a dependency (needs)'],
  ['Click edge · Delete', 'Remove a dependency'],
  ['1 – 5', 'Lens: status, waves, critical path, code, health'],
  ['W · H', 'Toggle the waves / health panel'],
  ['E', 'Expanded mode: show children inside parents'],
  ['S', 'Show soft file overlaps'],
  ['[ · ]', 'Collapse plans rail / inspector'],
  ['Enter in a preview', 'Apply the edit'],
  ['?', 'This help'],
]
export function Shortcuts({ onClose }: { onClose: () => void }) {
  return (
    <Modal title="Keyboard shortcuts" onClose={onClose} testid="shortcuts">
      <div className="keys">{KEYS.map(([k, d]) => <div key={k} className="keyrow"><span className="keycap">{k}</span><span>{d}</span></div>)}</div>
    </Modal>
  )
}
