import { useMemo } from 'react'
import { ChevronRight, Undo2 } from 'lucide-react'
import type { Index } from '../graph'
import type { DigestItem, JournalEntry } from '../types'
import { isCodePlan } from '../vocab'
import { actorLabel, describeEntry, friendlySummary, isNoise } from '../plan-text'

const dayWord = (ts: number) => {
  const d = new Date(ts * 1000), t = new Date()
  const k = (x: Date) => x.getFullYear() * 400 + x.getMonth() * 32 + x.getDate()
  if (k(d) === k(t)) return 'Today'
  if (k(d) === k(new Date(t.getTime() - 864e5))) return 'Yesterday'
  return d.toLocaleDateString([], { weekday: 'long', day: 'numeric', month: 'short' })
}
const clock = (ts: number) => new Date(ts * 1000).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })
const iso = (s: string | null | undefined) => { const t = s ? Date.parse(s) : NaN; return Number.isNaN(t) ? 0 : t / 1000 }
const since = (ts: number) => {
  const s = Math.max(0, Date.now() / 1000 - ts)
  if (s < 90) return 'just now'
  if (s < 5400) return `${Math.round(s / 60)} min ago`
  if (s < 172800) return `${Math.round(s / 3600)} h ago`
  return `${Math.round(s / 86400)} d ago`
}

/** One row per thing that happened. Edits that say the same thing a few entries apart (the work board and the plan both log a hand-off) show once. */
export function historyRows(journal: JournalEntry[], title: (id: string) => string) {
  const rows = journal.filter((e) => !isNoise(e)).map((e) => ({ e, t: describeEntry(e, title) }))
    .filter((x, i, a) => !a.slice(Math.max(0, i - 3), i).some((y) => y.t === x.t))
  const days: { day: string; rows: typeof rows }[] = []
  for (const r of rows) {
    const d = dayWord(r.e.ts)
    const last = days[days.length - 1]
    if (last?.day === d) last.rows.push(r); else days.push({ day: d, rows: [r] })
  }
  return days
}

/** History: what landed since you last looked (with Undo), and how the plan changed, in plain words. Colour: only the green dot on landed work. */
export default function PlanHistory({ ix, journal, landed, onSelect, onUndo, onSeen, limit = 14 }: {
  ix: Index; journal: JournalEntry[]; landed: DigestItem[]
  onSelect: (id: string) => void; onUndo: (i: DigestItem) => void; onSeen: () => void; limit?: number
}) {
  const title = (id: string) => (ix.by.has(id) ? ix.title(id) : id)
  const days = useMemo(() => historyRows(journal.slice(0, 40), title).map((d) => d).slice(0, 4), [journal, ix]) // eslint-disable-line react-hooks/exhaustive-deps
  let left = limit
  return (
    <div className="phist" data-testid="plan-history">
      {landed.length > 0 && (
        <section className="ph-hblock" aria-label="Landed since you last looked">
          <h3 className="ph-sh2"><span>Landed since you last looked</span><span className="count num">{landed.length}</span></h3>
          <ul className="ph-list digest" data-testid="digest">
            {landed.map((i) => (
              <li key={i.node} className={'dg-row' + (i.undone ? ' undone' : '')}>
                <button className="ph-row dg-open" onClick={() => onSelect(i.node)}>
                  <span className="ph-dot d-landed" aria-hidden />
                  <span className="ph-rt"><b>{i.title}</b><small>{[i.undone ? 'undone' : 'landed', since(iso(i.at)), friendlySummary(i.summary)].filter(Boolean).join(' · ')}</small></span>
                </button>
                {!i.undone && <button className="btn ghost dg-undo" onClick={() => onUndo(i)} data-testid={'undo-' + i.node}><Undo2 size={14} /> Undo</button>}
              </li>
            ))}
          </ul>
          <button className="ph-link-row" onClick={onSeen} data-testid="digest-seen">Mark as seen</button>
        </section>
      )}
      <section className="ph-hblock" aria-label="How the plan changed">
        <h3 className="ph-sh2"><span>How the plan changed</span></h3>
        {!days.length && <p className="hint ph-none">Edits by you, your agent and workers appear here.</p>}
        {days.map((d) => {
          const rows = d.rows.slice(0, Math.max(0, left)); left -= rows.length
          if (!rows.length) return null
          return (
            <div key={d.day} className="ph-day">
              <h4 className="ph-dayh">{d.day}</h4>
              <ul className="ph-list">
                {rows.map(({ e, t }, i) => (
                  <li key={d.day + i}>
                    <button className="ph-row ph-hrow" onClick={() => e.node && ix.by.has(e.node) && onSelect(e.node)} disabled={!e.node || !ix.by.has(e.node)}>
                      <span className="ph-rt"><b>{t.charAt(0).toUpperCase() + t.slice(1)}</b><small>{actorLabel(e.actor, isCodePlan(ix.plan.meta))} · {clock(e.ts)}</small></span>
                      {e.node && ix.by.has(e.node) && <ChevronRight size={18} className="ph-chev" />}
                    </button>
                  </li>
                ))}
              </ul>
            </div>
          )
        })}
      </section>
    </div>
  )
}
