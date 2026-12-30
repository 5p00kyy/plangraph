import { useEffect, useMemo, useRef, useState } from 'react'
import { ChevronDown, ChevronRight, Plus } from 'lucide-react'
import type { Index } from '../graph'
import type { Op } from '../types'
import { HUMAN_KINDS, isEmptyPlan, kindLabel, readyWord, statusLabel } from '../plan-text'
import { Glyph } from './ui'

interface Props {
  ix: Index; selected: string | null; onSelect: (id: string) => void
  folded: Set<string>; onFold: (id: string) => void
  edit: (label: string, ops: Op[], opts?: { instant?: boolean; inverse?: Op[] | ((r: { effects: { added: string[] } }) => Op[]) }) => void
}

interface Row { id: string; depth: number; hasKids: boolean }

/** The plan as an editable outline: the same tree as the markdown headings. */
export default function Outline({ ix, selected, onSelect, folded, onFold, edit }: Props) {
  const [renaming, setRenaming] = useState<string | null>(null)
  const [adding, setAdding] = useState<{ parent: string; after?: string; depth: number } | null>(null)
  const list = useRef<HTMLDivElement>(null)

  const rows = useMemo(() => {
    const out: Row[] = []
    const walk = (id: string, depth: number) => {
      const n = ix.by.get(id)!
      out.push({ id, depth, hasKids: n.children.length > 0 })
      if (!folded.has(id)) n.children.forEach((c) => walk(c, depth + 1))
    }
    ix.by.get(ix.plan.root)!.children.forEach((c) => walk(c, 0))
    return out
  }, [ix, folded])

  useEffect(() => {
    if (!selected) return
    list.current?.querySelector(`[data-row="${CSS.escape(selected)}"]`)?.scrollIntoView({ block: 'nearest' })
  }, [selected])

  const move = (id: string, dir: 'in' | 'out') => {
    const n = ix.by.get(id)!
    const parent = n.parent ? ix.by.get(n.parent)! : null
    if (!parent) return
    if (dir === 'in') {
      const sibs = parent.children, i = sibs.indexOf(id)
      if (i <= 0) return
      const target = sibs[i - 1]
      edit(`Move “${n.title}” under “${ix.title(target)}”`, [{ op: 'move', node: id, parent: target }], { inverse: [{ op: 'move', node: id, parent: parent.id }] })
    } else {
      if (!parent.parent) return
      edit(`Move “${n.title}” out of “${parent.title}”`, [{ op: 'move', node: id, parent: parent.parent }], { inverse: [{ op: 'move', node: id, parent: parent.id }] })
    }
  }

  const onKey = (e: React.KeyboardEvent) => {
    if (renaming || adding) return
    const i = rows.findIndex((r) => r.id === selected)
    const cur = i >= 0 ? rows[i] : null
    const go = (j: number) => { const r = rows[Math.max(0, Math.min(rows.length - 1, j))]; if (r) onSelect(r.id) }
    switch (e.key) {
      case 'ArrowDown': e.preventDefault(); go(i + 1); break
      case 'ArrowUp': e.preventDefault(); go(i - 1); break
      case 'ArrowRight': if (cur?.hasKids && folded.has(cur.id)) { e.preventDefault(); onFold(cur.id) } break
      case 'ArrowLeft':
        if (cur?.hasKids && !folded.has(cur.id)) { e.preventDefault(); onFold(cur.id) }
        else if (cur) { const par = ix.by.get(cur.id)!.parent; if (par && par !== ix.plan.root) { e.preventDefault(); onSelect(par) } }
        break
      case 'Enter':
        if (!cur) break
        e.preventDefault()
        if (e.shiftKey) setAdding({ parent: cur.id, depth: cur.depth + 1 })
        else setAdding({ parent: ix.by.get(cur.id)!.parent ?? ix.plan.root, after: cur.id, depth: cur.depth })
        break
      case 'F2': if (cur) { e.preventDefault(); setRenaming(cur.id) } break
      case 'Tab': if (cur) { e.preventDefault(); move(cur.id, e.shiftKey ? 'out' : 'in') } break
    }
  }

  const rootKids = ix.by.get(ix.plan.root)!.children

  return (
    <nav className="outline" aria-label="Plan outline">
      <div className="ol-head">
        <span>Outline</span><span className="grow" />
        {isEmptyPlan(ix)
          ? <button className="tool sm" data-testid="outline-add-task" aria-label="Add a task" title="Add a task" onClick={() => setAdding({ parent: ix.plan.root, depth: 0 })}><Plus size={14} aria-hidden /> Add a task</button>
          : <button className="tool sm" title="Add a top-level item" onClick={() => setAdding({ parent: ix.plan.root, after: rootKids[rootKids.length - 1], depth: 0 })}><Plus size={14} /></button>}
      </div>
      <div className="ol-list" ref={list} tabIndex={0} onKeyDown={onKey} role="tree" data-testid="outline">
        {rows.map((r) => {
          const n = ix.by.get(r.id)!
          const pr = n.progress
          return (
            <div key={r.id}>
              <div className={'ol-row' + (selected === r.id ? ' sel' : '') + (r.hasKids ? ' branch' : '')} data-row={r.id} role="treeitem"
                aria-selected={selected === r.id} aria-expanded={r.hasKids ? !folded.has(r.id) : undefined}
                style={{ paddingLeft: 8 + r.depth * 16 }} onClick={() => onSelect(r.id)} onDoubleClick={() => setRenaming(r.id)}>
                {r.hasKids
                  ? <button className="chev" onClick={(e) => { e.stopPropagation(); onFold(r.id) }} aria-label={folded.has(r.id) ? 'Expand' : 'Collapse'}>{folded.has(r.id) ? <ChevronRight size={13} /> : <ChevronDown size={13} />}</button>
                  : <span className="ol-g" title={n.eff === 'ready' ? readyWord(ix, n) : statusLabel(n.eff)}><Glyph s={n.eff} size={11} /></span>}
                {renaming === r.id ? (
                  <input className="ol-input" autoFocus defaultValue={n.title}
                    onBlur={() => setRenaming(null)}
                    onKeyDown={(e) => {
                      e.stopPropagation()
                      if (e.key === 'Escape') setRenaming(null)
                      if (e.key === 'Enter') {
                        const v = (e.target as HTMLInputElement).value.trim()
                        setRenaming(null)
                        if (v && v !== n.title) edit(`Renamed to “${v}”`, [{ op: 'rename', node: r.id, title: v }], { instant: true, inverse: [{ op: 'rename', node: r.id, title: n.title }] })
                      }
                    }} />
                ) : (() => { const m = /^((?:Phase|Slice|Part|Stage|Step|Wave|Round|Spike)\s+[A-Za-z0-9.]+):\s+(.+)$/.exec(n.title)
                  return <span className={'ol-t' + (n.eff === 'dropped' ? ' struck' : '')} title={n.title}>{m ? <><span className="ol-pre">{m[1]}:</span> {m[2]}</> : n.title}</span> })()}
                <span className="grow" />
                {HUMAN_KINDS.has(n.kind) && n.eff !== 'done' && <span className="ol-you">{kindLabel(n.kind)}</span>}
                {r.hasKids && pr ? <span className="ol-n num">{pr.done}/{pr.total}</span> : n.size ? <span className="ol-n">{n.size}</span> : null}
              </div>
              {adding && (adding.after === r.id || (!adding.after && adding.parent === r.id)) && (
                <AddRow depth={adding.depth} onCancel={() => setAdding(null)} onSubmit={(t) => {
                  const a = adding; setAdding(null)
                  edit(`Added “${t}”`, [{ op: 'add', parent: a.parent, title: t, ...(a.after && a.parent !== a.after ? { after: a.after } : {}) }],
                    { instant: true, inverse: (res) => res.effects.added.map((id) => ({ op: 'remove', node: id })) })
                }} />
              )}
            </div>
          )
        })}
        {adding && adding.parent === ix.plan.root && !rows.some((r) => r.id === adding.after) && (
          <AddRow depth={0} onCancel={() => setAdding(null)} onSubmit={(t) => { setAdding(null); edit(`Added “${t}”`, [{ op: 'add', parent: ix.plan.root, title: t }], { instant: true }) }} />
        )}
      </div>
      <div className="ol-foot" title="↑↓ move · ↵ new item · ⇧↵ new child · Tab indent · F2 rename"><span>↑↓ move</span><span>↵ add</span><span>Tab indent</span><span>F2 rename</span></div>
    </nav>
  )
}

function AddRow({ depth, onSubmit, onCancel }: { depth: number; onSubmit: (t: string) => void; onCancel: () => void }) {
  return (
    <div className="ol-row adding" style={{ paddingLeft: 8 + depth * 16 }}>
      <span className="ol-g"><Glyph s="idea" size={11} /></span>
      <input className="ol-input" autoFocus placeholder="New item…" data-testid="outline-add"
        onBlur={(e) => { const v = e.target.value.trim(); if (v) onSubmit(v); else onCancel() }}
        onKeyDown={(e) => {
          e.stopPropagation()
          if (e.key === 'Escape') onCancel()
          if (e.key === 'Enter') { const v = (e.target as HTMLInputElement).value.trim(); if (v) onSubmit(v); else onCancel() }
        }} />
    </div>
  )
}
