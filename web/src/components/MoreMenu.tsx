import { useEffect, useRef, useState } from 'react'
import { BookOpen, GitBranch, HelpCircle, MessageSquare, MoreHorizontal, Plus, RefreshCw, Settings2, Share2, ShieldCheck } from 'lucide-react'
import { ACCENTS, applyTheme, storedAccent } from './ThemeMenu'

export interface MoreItem { id: string; label: string; icon?: 'canvas' | 'ask' | 'help' | 'intro' | 'graph' | 'settings' | 'safety' | 'plus'; hint?: string; run: () => void }

const ICON = { canvas: Share2, ask: MessageSquare, help: HelpCircle, intro: BookOpen, graph: RefreshCw, settings: Settings2, safety: ShieldCheck, plus: Plus }

/** Everything that isn't needed every minute: tools, the repo line, the theme. One button, one popover. */
export default function MoreMenu({ items, repo }: { items: MoreItem[]; repo?: string | null }) {
  const [open, setOpen] = useState(false)
  const [accent, setAccent] = useState(storedAccent)
  const [mode, setMode] = useState(() => localStorage.getItem('pg.mode') || 'dark')
  const box = useRef<HTMLDivElement>(null)
  useEffect(() => { localStorage.setItem('pg.accent', accent); localStorage.setItem('pg.mode', mode); applyTheme() }, [accent, mode])
  useEffect(() => {
    if (!open) return
    const off = (e: MouseEvent) => { if (!box.current?.contains(e.target as Node)) setOpen(false) }
    const esc = (e: KeyboardEvent) => { if (e.key === 'Escape') { e.stopPropagation(); setOpen(false) } }
    window.addEventListener('mousedown', off); window.addEventListener('keydown', esc, true)
    return () => { window.removeEventListener('mousedown', off); window.removeEventListener('keydown', esc, true) }
  }, [open])
  return (
    <div ref={box} className="more-menu">
      <button className={'tool' + (open ? ' on' : '')} onClick={() => setOpen((x) => !x)} aria-label="More" aria-expanded={open} title="More: tools, theme, shortcuts" data-testid="more">
        <MoreHorizontal size={16} />
      </button>
      {open && (
        <div className="more-pop" role="menu" data-testid="more-pop">
          {items.map((it) => {
            const I = it.icon ? ICON[it.icon] : null
            return (
              <button key={it.id} role="menuitem" className="mm-item" data-testid={'more-' + it.id} onClick={() => { setOpen(false); it.run() }}>
                {I ? <I size={14} /> : <span aria-hidden />}<span>{it.label}</span>{it.hint && <small>{it.hint}</small>}
              </button>
            )
          })}
          {repo && <div className="mm-repo mono" title="The project's git state"><GitBranch size={12} />{repo}</div>}
          <div className="mm-sep" />
          <div className="mm-h">Theme</div>
          <div className="mm-swatches">
            {ACCENTS.map((a) => (
              <button key={a.id} className={'mm-sw' + (accent === a.id ? ' on' : '')} title={`${a.label} (${a.note})`} aria-label={a.label} onClick={() => setAccent(a.id)} data-testid={'accent-' + a.id}>
                {a.swatch.map((c) => <i key={c} style={{ background: c }} />)}
              </button>
            ))}
            <span className="grow" />
            <button className={'mm-mode' + (mode === 'dark' ? ' on' : '')} onClick={() => setMode('dark')}>Dark</button>
            <button className={'mm-mode' + (mode === 'light' ? ' on' : '')} onClick={() => setMode('light')}>Light</button>
          </div>
        </div>
      )}
    </div>
  )
}
