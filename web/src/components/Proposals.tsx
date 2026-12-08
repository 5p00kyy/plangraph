import { useCallback, useEffect, useState, useSyncExternalStore } from 'react'
import '../proposals.css'
import { ChevronRight, X } from 'lucide-react'
import { motion } from 'motion/react'
import { api } from '../api'
import type { Index } from '../graph'
import type { PlanView, Proposal, ProposalPreview } from '../types'
import { ago, plainCheck } from '../plan-text'
import { Glyph } from './ui'
import { useBackClose, useIsPhone } from '../phone'
import { Diff, type ToastItem } from './Toasts'
import { checkedLine, criticRows, type DraftFindings } from '../proposal-findings'
import { doneWhen } from '../vocab'
import {
  acceptedWords, actionsFor, ageWord, classifyFailure, gateSentences, newTasks, opsWords, proposalStore, proposalSub, proposalTitle, sourceWords,
  plainImpact, reasonRest, reopensWork, slugify, splitImpact, type AcceptFailure,
} from '../proposals'

type Toast = (t: Omit<ToastItem, 'id'>) => void

/** True while the panel is open (App gives the right column to it on desktop). */
export const useProposalPanelOpen = () => useProposals().panel !== null
export const useProposals = () => useSyncExternalStore(proposalStore.subscribe, proposalStore.get)
/** Proposals that wait on the owner's say: an out-of-date one (the plan moved on) can't be accepted, only dropped, so it
 *  is not counted as a thing that needs you. It stays in the proposals list, where Drop is. */
export const useLiveProposals = () => useProposals().open.filter((p) => !p.stale)

/** The one mount App needs: keeps the store on the plan on screen and shows the panel when something opens it. */
export default function ProposalsHost({ plan, ix, toast, onChanged }: { plan: PlanView; ix: Index; toast: Toast; onChanged: () => void }) {
  const s = useProposals()
  useEffect(() => { proposalStore.setPath(plan.path); void proposalStore.refresh() }, [plan.path])
  // the plan file changed (an edit, a landed task): the proposals may now be out of date
  useEffect(() => { void proposalStore.refresh() }, [plan.generated])
  // a proposal can arrive without the plan file changing (a held edit, a planner draft): look again every 20 s
  useEffect(() => { const t = setInterval(() => void proposalStore.refresh(), 20000); return () => clearInterval(t) }, [plan.path])
  const phone = useIsPhone()
  if (!phone || !s.panel || s.path !== plan.path) return null
  return <Panel plan={plan} ix={ix} toast={toast} onChanged={onChanged} />
}

/** Desktop: the panel IS the right column while it is open (mounted first in App's column chain), so the graph is never covered. */
export function ProposalsColumn({ plan, ix, toast, onChanged }: { plan: PlanView; ix: Index; toast: Toast; onChanged: () => void }) {
  return <Panel plan={plan} ix={ix} toast={toast} onChanged={onChanged} />
}

// ---------------------------------------------------------------------------------------------- entry points

/** "2 proposals": a chip beside the status facts; it opens the list. Nothing when none wait. */
export function ProposalChip() {
  const { open } = useProposals()
  if (!open.length) return null
  return (
    <button className="fact-chip prop" onClick={() => proposalStore.openList()} data-testid="fact-proposals">
      <Glyph s="proposed" size={13} />{open.length} {open.length === 1 ? 'proposal' : 'proposals'}<ChevronRight size={15} className="fc-go" aria-hidden />
    </button>
  )
}

/** One neutral row per open proposal, for the Needs lists: no buttons, no amber. */
export function ProposalRows({ ix }: { ix: Index }) {
  const open = useLiveProposals()
  return <>{open.map((p) => <ProposalRow key={p.id} p={p} ix={ix} where="need" />)}</>
}

function ProposalRow({ p, ix, where }: { p: Proposal; ix: Index; where: 'need' | 'list' }) {
  const phone = useIsPhone()
  const title = proposalTitle(p, (id) => (ix.by.has(id) ? ix.title(id) : id))
  const open = () => proposalStore.openDetail(p.id)
  const tid = (where === 'need' ? 'need-proposal-' : 'proposal-') + p.id
  // in the Needs lists a proposal is the same row as every other need: glyph, title, "Proposal · what it does · when", chevron.
  // Only the glyph (dashed) and the word "Proposal" (violet) tell it apart.
  if (where === 'need') {
    const sub = <><span className={'prop-word' + (p.stale ? ' stale' : '')}>{p.stale ? 'Proposal, out of date' : 'Proposal'}</span> · {opsWords(p.ops)}{p.stale ? '' : <> · {ageWord(p, ago)}</>}</>
    return phone ? (
      <li>
        <button className="ph-row you" onClick={open} data-testid={tid}>
          <Glyph s="proposed" size={18} />
          <span className="ph-rt"><b>{title}</b><small>{sub}</small></span>
          <ChevronRight size={18} className="ph-chev" />
        </button>
      </li>
    ) : (
      <li>
        <button className="nrow" onClick={open} data-testid={tid}>
          <span className="nr-i"><Glyph s="proposed" size={16} /></span>
          <span className="nr-t">{title}</span>
          <span className="nr-s">{sub}</span>
          <ChevronRight size={15} className="nr-c" aria-hidden />
        </button>
      </li>
    )
  }
  return (
    <li className="prop-li">
      <button className="prop-row" onClick={open} data-testid={tid}>
        <Glyph s="proposed" size={18} />
        <span className="prop-rt">
          <b>{title}</b>
          <small>{opsWords(p.ops)} · {sourceWords(p)}<span className="prop-age-in"> · <span className="nw">{ageWord(p, ago)}</span></span></small>
        </span>
        <span className={'prop-age' + (p.stale ? ' stale' : '')}>{ageWord(p, ago)}</span>
        <ChevronRight size={18} className="prop-chev" />
      </button>
    </li>
  )
}

// ---------------------------------------------------------------------------------------------- panel

function Panel({ plan, ix, toast, onChanged }: { plan: PlanView; ix: Index; toast: Toast; onChanged: () => void }) {
  const phone = useIsPhone()
  const s = useProposals()
  const close = useCallback(() => proposalStore.close(), [])
  useBackClose(phone, close)
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key !== 'Escape' || e.defaultPrevented) return
      if ((e.target as HTMLElement | null)?.closest?.('.modal-back, .pal-back')) return
      e.preventDefault(); e.stopPropagation(); close()
    }
    window.addEventListener('keydown', onKey, true)
    return () => window.removeEventListener('keydown', onKey, true)
  }, [close])
  const id = s.panel?.id ?? null
  const body = id
    ? <ProposalSheet key={id} plan={plan} ix={ix} id={id} toast={toast} onChanged={onChanged} onBack={() => proposalStore.openList()} onClose={close} />
    : <ProposalList ix={ix} onClose={close} />
  if (phone) {
    return (
      <>
        <div className="ph-scrim" onClick={close} />
        <div className="ph-drawer prop-drawer" role="dialog" aria-label="Proposals" data-testid="proposal-panel">
          <span className="ph-grab" aria-hidden />
          {body}
        </div>
      </>
    )
  }
  return <motion.div className="prop-desktop" role="dialog" aria-label="Proposals" data-testid="proposal-panel" initial={{ opacity: 0 }} animate={{ opacity: 1 }} exit={{ opacity: 0 }} transition={{ duration: 0.12 }}>{body}</motion.div>
}


function ProposalList({ ix, onClose }: { ix: Index; onClose: () => void }) {
  const { open, counts } = useProposals()
  const decided = counts.accepted + counts.dropped
  return (
    <aside className="sheet prop-sheet" data-testid="proposal-list">
      <header className="sh-head">
        <span className="prop-tag"><Glyph s="proposed" size={12} />Proposals</span>
        <span className="grow" />
        <button className="tool" onClick={onClose} aria-label="Close"><X size={15} /></button>
      </header>
      <div className="sh-body prop-body">
        <h2 className="prop-h">{open.length ? `${open.length} waiting for your say` : 'Nothing is waiting'}</h2>
        <p className="hint">A proposal is a change that has not been written to the plan. Accepting it writes all of it as one change; dropping it writes nothing.</p>
        {open.length > 0 && <ul className="prop-list">{open.map((p) => <ProposalRow key={p.id} p={p} ix={ix} where="list" />)}</ul>}
        {decided > 0 && <p className="hint prop-decided">Earlier: {counts.accepted} accepted, {counts.dropped} dropped.</p>}
      </div>
    </aside>
  )
}

// ---------------------------------------------------------------------------------------------- one proposal

type Step = 'idle' | 'drop' | 'override'

export function ProposalSheet({ plan, ix, id, toast, onChanged, onBack, onClose }: {
  plan: PlanView; ix: Index; id: string; toast: Toast; onChanged: () => void; onBack: () => void; onClose: () => void
}) {
  const [pv, setPv] = useState<ProposalPreview | null>(null)
  const [err, setErr] = useState<string | null>(null)
  const [step, setStep] = useState<Step>('idle')
  const [reason, setReason] = useState('')
  const [busy, setBusy] = useState<null | 'accept' | 'drop' | 'redraft'>(null)
  const [fail, setFail] = useState<AcceptFailure | null>(null)
  const titleOf = (x: string) => (ix.by.has(x) ? ix.title(x) : x)

  const load = useCallback(async () => {
    try { setPv(await api.proposal(plan.path, id)); setErr(null) } catch (e) { setErr((e as Error).message) }
  }, [plan.path, id])
  useEffect(() => { void load() }, [load, plan.generated])

  const p = pv?.proposal
  if (!p) {
    return (
      <aside className="sheet prop-sheet" data-testid="proposal-sheet">
        <SheetHead onBack={onBack} onClose={onClose} />
        <div className="sh-body prop-body">{err ? <p className="callout warn">{err}</p> : <p className="hint">Loading the proposal…</p>}</div>
      </aside>
    )
  }
  // the preview carries the fresh dry run; `stale` there is the truth now
  const view: Proposal = { ...p, stale: pv.stale, impact: pv.impact, diff: pv.diff }
  const a = actionsFor(view, fail?.kind === 'stale' ? fail.canRedraft : undefined)
  const title = proposalTitle(view, titleOf)
  const why = reasonRest(view.reason)
  const gates = gateSentences(view.gates)
  // a task this proposal would add has no title in the plan yet; its id is the slug of the title it brings
  const added = new Map(newTasks(view.ops).map((t) => [slugify(t.title), t.title]))
  const idTitle = (x: string) => (ix.by.has(x) ? ix.title(x) : added.get(x) ?? null)
  const sp = splitImpact(view.impact)
  const impact = sp.main.map((l) => plainImpact(l, idTitle, plainCheck)), notes = sp.notes.map((l) => plainImpact(l, idTitle, plainCheck))
  const tasks = newTasks(view.ops)
  const done = view.status !== 'open'
  const checked = checkedLine(view)
  const critic = criticRows((view as DraftFindings).critic_findings, idTitle)

  const after = (kind: 'accepted' | 'dropped' | 'redrafted') => { void proposalStore.refresh().then(() => proposalStore.afterDecision()); if (kind !== 'dropped') onChanged() }
  const doAccept = async (override: boolean) => {
    setBusy('accept'); setFail(null)
    try {
      const r = await api.proposalAccept(plan.path, id, override)
      const w = acceptedWords(r.proposal)
      const rev = r.result.revision
      toast({ kind: 'effects', title: w.title, body: w.body || undefined, effects: r.result.effects, ix,
        undo: rev ? { ops: [{ op: 'undo', rev }], label: 'Undo: ' + w.title } : undefined })
      after('accepted')
    } catch (e) {
      const f = classifyFailure(e)
      setFail(f); setStep('idle')
      if (f.kind === 'gone') { void proposalStore.refresh(); proposalStore.close() } else void load()
      if (f.kind === 'other') toast({ kind: 'error', title: 'Could not accept', body: f.message })
    }
    setBusy(null)
  }
  const doDrop = async () => {
    setBusy('drop')
    try {
      await api.proposalDrop(plan.path, id, reason.trim())
      toast({ kind: 'info', title: 'Dropped: ' + title, body: 'Nothing was written to the plan.' })
      after('dropped')
    } catch (e) { toast({ kind: 'error', title: 'Could not drop it', body: (e as Error).message }) }
    setBusy(null)
  }
  const doRedraft = async () => {
    setBusy('redraft'); setFail(null)
    try {
      const n = await api.proposalRedraft(plan.path, id)
      toast({ kind: 'info', title: 'Asked the planner again', body: `${n.id} replaces ${id}. Look it over before you accept.` })
      await proposalStore.refresh()
      proposalStore.openDetail(n.id)
    } catch (e) { toast({ kind: 'error', title: 'Could not redraft', body: (e as Error).message }) }
    setBusy(null)
  }

  return (
    <aside className="sheet prop-sheet" data-testid="proposal-sheet">
      <SheetHead onBack={onBack} onClose={onClose} />
      <div className="sh-body prop-body">
        <div className="prop-top">
          <span className="prop-tag" data-testid="proposal-tag"><Glyph s="proposed" size={12} />{done ? (view.status === 'accepted' ? 'Accepted proposal' : 'Dropped proposal') : view.stale ? 'Proposal · out of date' : 'Proposal'}</span>
          <span className="prop-meta">{proposalSub(view)}</span>
        </div>
        <h2 className="prop-title" data-testid="proposal-title">{title}</h2>
        {why && <p className="prop-why">{why}</p>}
        {checked && <p className="prop-note" data-testid="proposal-checked">{checked}</p>}

        {done && <p className="callout dimc">{view.status === 'accepted' ? 'Accepted' + (view.rev ? ` as revision ${view.rev}` : '') + (view.overridden ? ', with its problems' : '') + '.' : `Dropped: ${view.drop_reason ?? 'no reason kept'}`}</p>}

        {!done && (gates.length > 0 || impact.length > 0) && (
          <section className={'prop-sec impact' + (view.stale ? ' stale' : '')} data-testid="proposal-impact">
            <h3>{view.stale ? 'What accepting would have done' : 'What accepting does'}</h3>
            <ul className="prop-says">
              {gates.map((g, i) => <li key={'g' + i} className={'gate' + (reopensWork(view) && /reopens finished work/i.test(g) ? ' first' : '')}>{g}</li>)}
              {impact.map((l, i) => <li key={'i' + i}>{l}</li>)}
            </ul>
            {notes.length > 0 && <details className="prop-notes"><summary>{notes.length} background {notes.length === 1 ? 'note' : 'notes'}</summary>
              <ul className="prop-says">{notes.map((l, i) => <li key={i}>{l}</li>)}</ul></details>}
          </section>
        )}

        {view.problems.length > 0 && (
          <section className="prop-sec problems" data-testid="proposal-problems">
            <h3>Problems the draft left open <span className="count">{view.problems.length}</span></h3>
            <ul className="prop-says">{view.problems.map((x, i) => <li key={i}>{x}</li>)}</ul>
          </section>
        )}

        {critic.length > 0 && (
          <section className="prop-sec critic" data-testid="proposal-critic">
            <h3>Critic findings <span className="count">{critic.length}</span></h3>
            <ul className="prop-new">
              {critic.map((f, i) => (
                <li key={f.id + i} data-testid={'proposal-critic-' + i}>
                  <Glyph s="proposed" size={16} />
                  <span className="prop-rt"><b>{f.title}</b><small>the critic’s pass found it</small></span>
                </li>
              ))}
            </ul>
          </section>
        )}

        {tasks.length > 0 && (
          <section className="prop-sec" data-testid="proposal-tasks">
            <h3>New tasks <span className="count">{tasks.length}</span></h3>
            <ul className="prop-new">
              {tasks.map((t, i) => (
                <li key={i}>
                  <Glyph s="proposed" size={16} />
                  <span className="prop-rt"><b>{t.title}</b>
                    <small>{[t.parent ? 'under ' + titleOf(t.parent) : '', doneWhen(t.done)].filter(Boolean).join(' · ') || 'no “done when” line yet'}</small></span>
                  {t.size && <span className="prop-size">{t.size}</span>}
                </li>
              ))}
            </ul>
          </section>
        )}

        {pv.error && <p className="callout warn">{pv.error}</p>}
        {fail && fail.kind !== 'other' && <p className="callout warn" role="alert" data-testid="proposal-fail">{fail.kind === 'stale' ? 'Nothing was written. The plan moved on since this was drafted.' : fail.kind === 'gone' ? 'This proposal is gone.' : fail.message}</p>}

        {view.diff.trim() && (
          <details className="prop-diff" data-testid="proposal-diff">
            <summary>Show the text change</summary>
            <Diff diff={view.diff} open />
          </details>
        )}

      </div>
      {!done && (
        <div className="prop-acts" data-testid="proposal-actions">
          {step === 'idle' && <>
            {a.note && <p className={'prop-note' + (view.stale ? ' stale' : '')} data-testid="proposal-note">{a.note}</p>}
            <div className="prop-btns">
              {a.accept && <button className="btn prop-accept" disabled={!!busy} onClick={() => void doAccept(false)} data-testid="proposal-accept">{busy === 'accept' ? 'Accepting…' : 'Accept'}</button>}
              {!a.accept && <button className="btn prop-accept" disabled data-testid="proposal-accept">Accept</button>}
              {a.redraft && <button className="btn prop-accept" disabled={!!busy} onClick={() => void doRedraft()} data-testid="proposal-redraft">{busy === 'redraft' ? 'Asking the planner…' : 'Redraft'}</button>}
              {a.drop && <button className="btn ghost" disabled={!!busy} onClick={() => setStep('drop')} data-testid="proposal-drop">Drop</button>}
              {a.override && <button className="btn" disabled={!!busy} onClick={() => setStep('override')} data-testid="proposal-override">Accept anyway</button>}
            </div>
            {busy === 'redraft' && <p className="hint prop-note">The planner is working this out again; it can take a minute.</p>}
          </>}
          {step === 'override' && (
            <div className="prop-confirm risky" data-testid="proposal-override-confirm">
              <p><b>Not finished:</b> {view.problems.join('; ')}. Accepting writes the whole change to the plan now, with {view.problems.length === 1 ? 'that' : 'those'} still open. It is recorded as accepted with problems.</p>
              <div className="prop-btns">
                <button className="btn" onClick={() => setStep('idle')} data-testid="proposal-override-back">Go back</button>
                <button className="btn prop-risky" disabled={!!busy} onClick={() => void doAccept(true)} data-testid="proposal-override-go">{busy === 'accept' ? 'Accepting…' : 'Accept with problems'}</button>
              </div>
            </div>
          )}
          {step === 'drop' && (
            <div className="prop-confirm" data-testid="proposal-drop-form">
              <label className="prop-lbl" htmlFor="prop-drop-reason">Why drop it? <span className="dim">(kept with the record)</span></label>
              <textarea id="prop-drop-reason" className="notes" rows={3} autoFocus value={reason} onChange={(e) => setReason(e.target.value)} data-testid="proposal-drop-reason" data-no-esc
                placeholder="e.g. already covered by another task" />
              <div className="prop-btns">
                <button className="btn" disabled={!!busy || !reason.trim()} onClick={() => void doDrop()} data-testid="proposal-drop-go">{busy === 'drop' ? 'Dropping…' : 'Drop it'}</button>
                <button className="btn" onClick={() => setStep('idle')}>Go back</button>
              </div>
            </div>
          )}
        </div>
      )}

    </aside>
  )
}

function SheetHead({ onBack, onClose }: { onBack: () => void; onClose: () => void }) {
  return (
    <header className="sh-head">
      <button className="link prop-back" onClick={onBack} data-testid="proposal-back">‹ All proposals</button>
      <span className="grow" />
      <button className="tool" onClick={onClose} aria-label="Close" data-testid="proposal-close"><X size={15} /></button>
    </header>
  )
}
