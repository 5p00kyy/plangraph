import { useEffect, useRef, useState } from 'react'
import { api } from '../api'
import type { Index } from '../graph'
import type { ApplyResult, Op, PlanView, SuggestChild, SuggestResult } from '../types'
import { SIZES, isHeld } from '../types'
import { Modal } from './Modals'
import { EffectsSummary } from './EffectsPreview'
import { Diff } from './Toasts'
import { isCodePlan } from '../vocab'

interface Row { title: string; id: string; size: string; accept: string; code: string; needs: string; desc: string }
const toRow = (c: SuggestChild): Row => ({
  title: c.title, id: c.fields.id ?? '', size: c.fields.size ?? '', accept: (c.fields.accept ?? []).join('\n'),
  code: (c.fields.code ?? []).join(', '), needs: (c.fields.needs ?? []).join(', '), desc: c.desc ?? '',
})
const list = (s: string, sep: RegExp) => s.split(sep).map((x) => x.trim()).filter(Boolean)
const rowOp = (code: boolean) => (r: Row) => ({
  title: r.title.trim() || 'Untitled',
  fields: { ...(r.id.trim() ? { id: r.id.trim() } : {}), ...(r.size ? { size: r.size } : {}), accept: list(r.accept, /\n/), ...(code ? { code: list(r.code, /[,\n]/) } : {}), needs: list(r.needs, /[,\n]/) },
  desc: r.desc.trim(),
})

export default function SplitModal({ plan, ix, id, onClose, onApply }: {
  plan: PlanView; ix: Index; id: string; onClose: () => void; onApply: (ops: Op[], title: string) => Promise<void>
}) {
  const n = ix.by.get(id)!
  const code = isCodePlan(plan.meta)
  const [hint, setHint] = useState('')
  const [phase, setPhase] = useState<'idle' | 'running' | 'done' | 'failed'>('idle')
  const [secs, setSecs] = useState(0)
  const [res, setRes] = useState<SuggestResult | null>(null)
  const [rows, setRows] = useState<Row[]>([])
  const [preview, setPreview] = useState<ApplyResult | null>(null)
  const [pbusy, setPbusy] = useState(false)
  const [err, setErr] = useState<string | null>(null)
  const [applying, setApplying] = useState(false)
  const abort = useRef(0)

  useEffect(() => {
    if (phase !== 'running') return
    const t0 = Date.now()
    const t = setInterval(() => setSecs(Math.floor((Date.now() - t0) / 1000)), 500)
    return () => clearInterval(t)
  }, [phase])

  const run = async () => {
    const my = ++abort.current
    setPhase('running'); setSecs(0); setErr(null); setRes(null); setPreview(null)
    try {
      const r = await api.suggest(plan.path, id, hint)
      if (abort.current !== my) return
      setRes(r)
      if (r.ok) { const rs = (r.children ?? []).map(toRow); dirty.current = !r.preview && rs.length > 0; setRows(rs); setPreview(r.preview ?? null); setPhase('done') } else setPhase('failed')
    } catch (e) { if (abort.current === my) { setErr((e as Error).message); setPhase('failed') } }
  }
  const cancel = () => { abort.current++; onClose() }

  // re-preview after the user edits proposed rows
  const timer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined)
  const dirty = useRef(false)
  const ops: Op[] = [{ op: 'split', node: id, children: rows.map(rowOp(code)) }]
  useEffect(() => {
    if (phase !== 'done' || !dirty.current) return
    clearTimeout(timer.current)
    timer.current = setTimeout(async () => {
      if (!rows.length) { setPreview(null); return }
      setPbusy(true)
      try { const r = await api.apply(plan.path, ops, plan.base, true); setPreview(isHeld(r) ? null : r); setErr(null) } catch (e) { setErr((e as Error).message); setPreview(null) }
      setPbusy(false)
    }, 450)
    return () => clearTimeout(timer.current)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [rows])
  const upd = (i: number, patch: Partial<Row>) => { dirty.current = true; setRows((rs) => rs.map((r, j) => (j === i ? { ...r, ...patch } : r))) }

  return (
    <Modal title={`Split “${n.title}” into smaller tasks`} onClose={cancel} wide testid="split-modal">
      <div className="split">
        {phase === 'idle' && (
          <div className="split-intro">
            <p>{code ? 'Your agent reads this task, the files it lists and the files around them, and proposes smaller tasks that one builder can finish in one sitting.' : 'Your agent reads this task and proposes smaller tasks you can finish one at a time.'} <b>Nothing is written</b> until you apply, and you can edit every row first.</p>
            <label className="field"><label>A hint for your agent (optional)</label>
              <input className="input" autoFocus value={hint} onChange={(e) => setHint(e.target.value)} placeholder={code ? 'e.g. keep the parser separate from the writer' : 'e.g. do the kitchen before the bedrooms'} data-testid="split-hint"
                onKeyDown={(e) => { if (e.key === 'Enter') void run() }} /></label>
            <div className="btnrow"><button className="btn primary" onClick={() => void run()} data-testid="split-run">Propose a split</button><button className="btn" onClick={cancel}>Cancel</button></div>
          </div>
        )}
        {phase === 'running' && (
          <div className="split-run" data-testid="split-running">
            <span className="spinner" />
            <div><b>Asking your agent…</b><div className="dim sm">{secs}s · usually 20–60 s. You can close this; nothing changes on disk.</div></div>
            <span className="grow" /><button className="btn sm" onClick={cancel}>Cancel</button>
          </div>
        )}
        {phase === 'failed' && (
          <div data-testid="split-failed">
            <div className="callout warn"><b>No usable proposal.</b> {err ?? res?.error ?? 'Your agent did not come back with a split.'}</div>
            {res?.raw && <details className="diff" open><summary>What came back</summary><pre>{res.raw}</pre></details>}
            <div className="btnrow"><button className="btn primary" onClick={() => void run()}>Try again</button><button className="btn" onClick={cancel}>Close</button></div>
          </div>
        )}
        {phase === 'done' && res && (
          <div data-testid="split-result">
            {res.reason && <div className="callout dimc"><b>Why</b> {res.reason}</div>}
            {rows.length === 0 ? <div className="callout good">Your agent thinks this task is already small enough to do in one go.</div> : (
              <>
                <div className="rows">
                  {rows.map((r, i) => (
                    <div key={i} className="srow">
                      <div className="srow-top">
                        <span className="idx">{i + 1}</span>
                        <input className="input t" value={r.title} onChange={(e) => upd(i, { title: e.target.value })} aria-label="Title" />
                        <select value={r.size} onChange={(e) => upd(i, { size: e.target.value })} aria-label="Size">{SIZES.map((s) => <option key={s} value={s}>{s || '—'}</option>)}</select>
                        <button className="nc-x" aria-label="Remove row" onClick={() => { dirty.current = true; setRows((rs) => rs.filter((_, j) => j !== i)) }}>×</button>
                      </div>
                      <div className="srow-grid">
                        <label>Done when<textarea className="input" rows={2} value={r.accept} onChange={(e) => upd(i, { accept: e.target.value })} placeholder="one per line" /></label>
                        {code && <label>Files<textarea className="input mono" rows={2} value={r.code} onChange={(e) => upd(i, { code: e.target.value })} placeholder="path, path" /></label>}
                        <label>Waits for<input className="input mono" value={r.needs} onChange={(e) => upd(i, { needs: e.target.value })} placeholder="id of another new task" /></label>
                      </div>
                    </div>
                  ))}
                </div>
                <div className="fx-box">
                  <div className="eyebrow">What changes {pbusy && <span className="spinner sm" />}</div>
                  {err && <div className="fx-err">{err}</div>}
                  {preview && <EffectsSummary e={preview.effects} ix={ix} />}
                  {preview && <Diff diff={preview.diff} />}
                </div>
              </>
            )}
            <div className="btnrow end">
              <span className="dim sm">{res.model}</span><span className="grow" />
              <button className="btn" onClick={cancel}>Discard</button>
              <button className="btn" onClick={() => void run()}>Regenerate</button>
              {rows.length > 0 && <button className="btn primary" disabled={applying || pbusy} data-testid="split-apply"
                onClick={async () => { setApplying(true); await onApply(ops, n.title); setApplying(false) }}>{applying ? 'Applying…' : `Add ${rows.length} smaller tasks`}</button>}
            </div>
          </div>
        )}
      </div>
    </Modal>
  )
}
