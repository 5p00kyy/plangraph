import { useEffect, useState } from 'react'
import { api } from '../api'
import type { Index } from '../graph'
import type { KanbanInfo, PlanView } from '../types'
import { KEEP_GOING, START_NOW_KEY, defaultBoard, keepGoingNotice, offersKeepGoing, sendButton, startNowDefault } from '../send'
import { setAutosend } from '../hold'
import { Glyph } from './ui'
import { Modal } from './Modals'
import type { ToastItem } from './Toasts'

/** The server's skip reasons are written for logs ("is owner:: me: ..."); the dialog says them in plain words. */
const skipWords = (why: string) => 'Not sent: ' + (/^is owner::/.test(why) ? 'you do this one yourself' : why.replace(/^is a (\w+) \(human-owned\), not worker work$/, 'a $1 is yours to settle').replace(/^has no accept:: lines; .*/, 'it has no “done when” line yet').replace(/^already has card .*/, 'it already has a ticket'))

export default function SendModal({ plan, ix, ids, onClose, toast, onDone }: { plan: PlanView; ix: Index; ids: string[]; onClose: () => void; toast: (t: Omit<ToastItem, 'id'>) => void; onDone: () => void }) {
  const [kb, setKb] = useState<KanbanInfo | null>(null)
  const [pick, setPick] = useState<string | null>(null)          // a board the owner chose under Advanced
  const [who, setWho] = useState(() => plan.meta.assignee?.trim() || localStorage.getItem('pg.assignee') || 'builder')
  const [modelIx, setModelIx] = useState(-1)
  const [startNow, setStartNow] = useState(() => startNowDefault(localStorage.getItem(START_NOW_KEY)))
  const keepOffer = offersKeepGoing(plan.meta)       // autonomy is auto, but this plan was drafted with autosend off
  const [keepGoing, setKeepGoing] = useState(true)
  const [prev, setPrev] = useState<Awaited<ReturnType<typeof api.dispatch>> | null>(null)
  const [busy, setBusy] = useState(false)
  useEffect(() => { api.kanban().then(setKb).catch(() => setKb({ boards: [], assignees: [] })) }, [])
  const planBoard = plan.meta.board?.trim() || ''
  const board = pick ?? defaultBoard({ planBoard, remembered: localStorage.getItem('pg.board') ?? '', title: plan.meta.project || plan.title, boards: kb?.boards ?? [] })
  useEffect(() => { if (!board) return; setPrev(null); api.dispatch(plan.path, board, who, ids, true, true).then(setPrev).catch(() => {}) }, [board, who, ids, plan.path])
  const models = kb?.models?.[who] ?? [{ id: '', provider: '', label: 'Profile default' }]
  // the plan can name a default worker model in its frontmatter (model: …)
  useEffect(() => { if (kb) setModelIx(Math.max(0, models.findIndex((m) => m.id === (plan.meta.model ?? '').trim()))) }, [kb, who]) // eslint-disable-line react-hooks/exhaustive-deps
  const mi = Math.min(Math.max(0, modelIx), models.length - 1)
  const ok = prev?.cards?.filter((c) => !c.skip) ?? []
  const count = prev ? ok.length : ids.length
  const ws = prev?.workspace || 'a scratch folder per card'
  const noBoard = !board
  return (
    <Modal title={`Send ${prev && ok.length !== ids.length ? `${ok.length} of ${ids.length}` : ids.length} task${count === 1 ? '' : 's'} to builders`} onClose={onClose} testid="send-modal"
      actions={<><button className="btn ghost" onClick={onClose}>Cancel</button>
        <button className="btn primary" disabled={busy || !ok.length || noBoard || kb?.hermes === false} data-testid="send-go" onClick={async () => {
          setBusy(true)
          try {
            const r = await api.dispatch(plan.path, board, who, ids, false, true, models[mi])
            localStorage.setItem('pg.board', board); localStorage.setItem('pg.assignee', who); localStorage.setItem(START_NOW_KEY, String(startNow))
            const made = (r.created ?? []).map((c) => c.card)
            if (startNow && made.length) {
              const st = await api.start(made)
              toast({ kind: 'info', title: `${st.started.length} task${st.started.length === 1 ? '' : 's'} started`, body: 'Builders pick them up within about a minute. Progress shows here live.' })
            } else {
              toast({ kind: made.length ? 'info' : 'error', title: made.length ? `${made.length} task${made.length === 1 ? '' : 's'} queued, not started` : 'Nothing queued',
                body: made.length ? 'Nothing runs yet. Press Start on a task when you want a builder to begin.' : (r.errors ?? []).map((e) => e.error).join('\n') })
            }
            if (keepOffer && keepGoing && made.length) {
              // the first Send is the switch: the cards are already out, so a refusal here only costs the "carry on"
              try { await setAutosend(plan.path, true); toast({ kind: 'info', title: 'The factory will now carry on', body: 'It sends the rest of this plan as tasks become ready. Switch it off under Ready for builders.' }) }
              catch (e) { toast({ kind: 'warn', title: 'Sent, but the factory will not carry on yet', body: (e as Error).message }) }
            }
            onDone()
          } catch (e) { toast({ kind: 'error', title: 'Could not send', body: (e as Error).message }); setBusy(false) }
        }}>{sendButton(ok.length || (prev ? 0 : ids.length), startNow)}</button></>}>
      <ul className="dispatch-list">
        {(prev?.cards ?? ids.map((id) => ({ node: id, title: ix.title(id), skip: null, parents: [] as string[] }))).map((c) => (
          <li key={c.node} className={c.skip ? 'skip' : ''}><Glyph s={c.skip ? 'idea' : 'ready'} /><b>{c.title}</b>
            <span className="dim">{c.skip ? skipWords(c.skip) : c.parents.length ? `after ${c.parents.join(', ')}` : board ? 'instructions ready' : ''}</span></li>))}
      </ul>
      <label className="check"><input type="checkbox" checked={startNow} onChange={(e) => setStartNow(e.target.checked)} data-testid="send-start" /> Start right away <span className="dim">(otherwise they wait, and nothing runs until you press Start)</span></label>
      {keepOffer && <label className="check"><input type="checkbox" checked={keepGoing} onChange={(e) => setKeepGoing(e.target.checked)} data-testid="send-keep-going" /> {KEEP_GOING}</label>}
      {keepOffer && keepGoing && <p className="hint" data-testid="send-keep-going-note">{keepGoingNotice(plan.meta)}</p>}
      {noBoard && <p className="hint warn" data-testid="send-noboard">No work board is chosen yet. Open Advanced and pick one.</p>}
      <details className="more send-adv" open={noBoard} data-testid="send-advanced"><summary>Advanced: work board, worker, model</summary>
        <div className="row gap">
          <label className="mini grow" title="The list of tickets your builders pick up from (Hermes Kanban)">Work board<select value={board} onChange={(e) => setPick(e.target.value)} data-testid="send-board"><option value="">Choose…</option>{[...new Set([...(planBoard ? [planBoard] : []), ...(kb?.boards ?? [])])].map((b) => <option key={b} value={b}>{b}{b === planBoard ? ' (this plan\u2019s)' : ''}</option>)}</select></label>
          <label className="mini grow">Worker<select value={who} onChange={(e) => setWho(e.target.value)}>{(kb?.assignees ?? ['builder']).map((a) => <option key={a}>{a}</option>)}</select></label>
          <label className="mini grow">Model<select value={mi} onChange={(e) => setModelIx(+e.target.value)} data-testid="send-model">{models.map((m, i) => <option key={i} value={i}>{m.label}</option>)}</select></label>
        </div>
      </details>
      {kb?.hermes === false && <p className="hint" data-testid="no-hermes">{kb.hermes_note}</p>}
      <p className="hint">Each task becomes a ticket on the work board, with written instructions: what done looks like, the files it owns, the files other work owns, and when to stop. Builders work in {ws}. Ticket ids are written back into the plan so progress shows here live.</p>
    </Modal>
  )
}
