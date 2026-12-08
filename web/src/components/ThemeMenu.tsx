import { useEffect, useRef, useState } from 'react'
import { Palette as PaletteIcon } from 'lucide-react'

/** Accent themes live in styles.css as :root[data-accent=…]; this only picks one and remembers it. */
export const ACCENTS = [
  { id: 'mint', label: 'Mint', swatch: ['#00dc91', '#b58cff'], note: 'green + purple' },
  { id: 'blue', label: 'Blue', swatch: ['#4d86ff', '#ffd24a'], note: 'blue + yellow' },
  { id: 'violet', label: 'Violet', swatch: ['#8b7dff', '#ff9a6b'], note: 'violet + coral' },
  { id: 'ocean', label: 'Ocean', swatch: ['#3fb5c9', '#f0b45e'], note: 'teal + amber' },
  { id: 'mono', label: 'Mono', swatch: ['#e6e6ea', '#ff7a59'], note: 'white + orange' },
] as const

export const DEFAULT_ACCENT = 'mint'  // the default palette: green actions, purple for what needs you
/** The saved accent; 'mint' until the user picks another (an explicit 'blue' is kept). A saved id that is no longer a theme falls back to the default. */
export function storedAccent(): string {
  const a = localStorage.getItem('pg.accent')
  return a && ACCENTS.some((x) => x.id === a) ? a : DEFAULT_ACCENT
}

export function applyTheme() {
  const a = storedAccent()
  const m = localStorage.getItem('pg.mode') || 'dark'
  const el = document.documentElement
  if (a === 'blue') el.removeAttribute('data-accent'); else el.setAttribute('data-accent', a)
  el.classList.toggle('light', m === 'light')
}

export default function ThemeMenu() {
  const [open, setOpen] = useState(false)
  const [accent, setAccent] = useState(storedAccent)
  const [mode, setMode] = useState(() => localStorage.getItem('pg.mode') || 'dark')
  const box = useRef<HTMLDivElement>(null)
  useEffect(() => { localStorage.setItem('pg.accent', accent); localStorage.setItem('pg.mode', mode); applyTheme() }, [accent, mode])
  useEffect(() => {
    if (!open) return
    const off = (e: MouseEvent) => { if (!box.current?.contains(e.target as Node)) setOpen(false) }
    window.addEventListener('mousedown', off)
    return () => window.removeEventListener('mousedown', off)
  }, [open])
  return (
    <div ref={box}>
      <button className="tool" onClick={() => setOpen((x) => !x)} aria-label="Theme" title="Theme" data-testid="theme"><PaletteIcon size={14} /></button>
      {open && (
        <div className="theme-pop" data-testid="theme-pop">
          <h4>Accent: action colour, then “needs you”</h4>
          {ACCENTS.map((a) => (
            <button key={a.id} className={'theme-opt' + (accent === a.id ? ' on' : '')} onClick={() => setAccent(a.id)} data-testid={'accent-' + a.id}>
              <span className="sw">{a.swatch.map((c) => <i key={c} style={{ background: c }} />)}</span>{a.label}<small>{a.note}</small>
            </button>
          ))}
          <h4 style={{ marginTop: 10 }}>Mode</h4>
          {(['dark', 'light'] as const).map((m) => (
            <button key={m} className={'theme-opt' + (mode === m ? ' on' : '')} onClick={() => setMode(m)}>{m === 'dark' ? 'Dark' : 'Light'}</button>
          ))}
        </div>
      )}
    </div>
  )
}
