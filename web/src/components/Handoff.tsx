import { useEffect, useState } from 'react'
import { Copy, Send, SquareKanban } from 'lucide-react'
import { api } from '../api'
import type { Index } from '../graph'
import type { DispatchResult, PlanView } from '../types'
import { HUMAN_KINDS } from '../plan-text'
import { copyText } from '../util'
import { agentName, ask, chatReady, prompts } from '../hermes'
import Markdown from './Markdown'
import { Section } from './ui'

/** Turn a node into work: the generated brief, a held Kanban card, or a request to the configured agent. */
export default function Handoff({ plan, ix, id, toast }: { plan: PlanView; ix: Index; id: string; toast: (t: { kind: 'info' | 'error'; title: string; body?: string }) => void }) {
  const n = ix.by.get(id)!
  const [brief, setBrief] = useState<string | null>(null)
  const [kb, setKb] = useState<{ boards: string[]; assignees: string[]; hermes?: boolean; hermes_note?: string } | null>(null)
  const [board, setBoard] = useState(() => localStorage.getItem('pg.board') ?? '')
  const [who, setWho] = useState(() => localStorage.getItem('pg.assignee') ?? 'builder')
  const [preview, setPreview] = useState<DispatchResult | null>(null)
  const [busy, setBusy] = useState(false)
  const [copied, setCopied] = useState(false)

  useEffect(() => { let l = true; api.brief(plan.path, id).then((b) => l && setBrief(b)).catch(() => l && setBrief('')); return () => { l = false } }, [plan.path, id, plan.generated])
  useEffect(() => { api.kanban().then(setKb).catch(() => setKb({ boards: [], assignees: [] })) }, [])
  useEffect(() => { setPreview(null) }, [id, board, who])

  if (HUMAN_KINDS.has(n.kind) && !n.children.length) {
    return <p className="hint">{n.kind === 'decision' ? 'This is a question for you, not something to send to a worker. Answer it on the Question tab; the answer goes into the instructions of every task that depends on it.' : `This is ${n.kind === 'gate' ? 'your check' : 'a milestone'}: yours to settle, not something to send to a worker. Mark it done when it is.`}</p>
  }
  const leaves = ix.leavesOf.get(id) ?? [id]

  const dry = async () => {
    if (!board) { toast({ kind: 'error', title: 'Pick a board first' }); return }
    setBusy(true)
    try { setPreview(await api.dispatch(plan.path, board, who, [id], true, true)) } catch (e) { toast({ kind: 'error', title: 'Could not prepare tickets', body: (e as Error).message }) }
    setBusy(false)
  }
  const go = async () => {
    setBusy(true)
    try {
      const r = await api.dispatch(plan.path, board, who, [id], false, true)
      localStorage.setItem('pg.board', board); localStorage.setItem('pg.assignee', who)
      const made = r.created?.length ?? 0
      toast({ kind: made ? 'info' : 'error', title: made ? `${made} task${made === 1 ? '' : 's'} queued (paused) on ${board}` : 'Nothing queued',
        body: made ? 'Nothing runs yet. Press Start on a task when you want a worker to begin.' : (r.errors?.map((e) => e.error).join('\n') || r.skipped?.map((s) => s.why).join('\n')) })
      setPreview(null)
    } catch (e) { toast({ kind: 'error', title: 'Dispatch failed', body: (e as Error).message }) }
    setBusy(false)
  }
  const ready = preview?.cards?.filter((c) => !c.skip) ?? []

  return (
    <>
      <Section title="Send to workers" action={<span className="dim sm">{leaves.length} task{leaves.length === 1 ? '' : 's'}</span>}>
        <div className="row gap">
          <label className="mini grow">Board
            <select value={board} onChange={(e) => setBoard(e.target.value)} data-testid="board">
              <option value="">Choose…</option>{kb?.boards.map((b) => <option key={b}>{b}</option>)}
            </select>
          </label>
          <label className="mini grow">Worker
            <select value={who} onChange={(e) => setWho(e.target.value)}>{(kb?.assignees ?? ['builder']).map((a) => <option key={a}>{a}</option>)}</select>
          </label>
        </div>
        {kb?.hermes === false && <p className="hint" data-testid="no-hermes">{kb.hermes_note}</p>}
        {!preview ? (
          <button className="btn wide" disabled={busy || !board || kb?.hermes === false} onClick={dry} data-testid="dispatch-preview"><SquareKanban size={14} /> Preview tickets</button>
        ) : (
          <div className="dispatch">
            <ul>
              {preview.cards?.map((c) => (
                <li key={c.node} className={c.skip ? 'skip' : ''}><b>{c.title}</b>{c.skip ? <span className="dim"> skipped: {c.skip}</span> : c.parents.length ? <span className="dim"> after {c.parents.join(', ')}</span> : null}</li>
              ))}
            </ul>
            <div className="row gap">
              <button className="btn ghost" onClick={() => setPreview(null)}>Cancel</button><span className="grow" />
              <button className="btn primary" disabled={busy || !ready.length} onClick={go} data-testid="dispatch-go">Queue {ready.length} task{ready.length === 1 ? '' : 's'} (paused)</button>
            </div>
            <p className="hint">Tickets are queued paused on the work board, with the instructions below attached and their waits-for mirrored. Nothing runs until you press Start.</p>
          </div>
        )}
      </Section>
      <Section title="Instructions for the worker" action={brief ? <span className="row gap-s">
        <button className="link" onClick={() => { void copyText(brief); setCopied(true); setTimeout(() => setCopied(false), 1200) }}><Copy size={13} /> {copied ? 'Copied' : 'Copy'}</button>
        {chatReady() && <button className="link" onClick={() => ask(prompts.brief(plan.nodes.find((x) => x.id === id)?.title ?? id), id, true)}><Send size={13} /> Give to {agentName()}</button>}
      </span> : null}>
        {brief === null ? <p className="hint">Writing the instructions…</p> : <div className="brief"><Markdown text={brief} /></div>}
      </Section>
    </>
  )
}
