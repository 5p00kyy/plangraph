import { useCallback, useEffect, useRef, useState } from 'react'
import { Check, Circle, CircleCheck, Copy } from 'lucide-react'
import { gettingStarted, setGettingStartedDismissed, type GettingStarted as Doc, type GettingStep } from '../api'
import { copyText, newer, offerFor, recheckAfter, tickedWord } from '../getting-started'

/** The first-run checklist. Every tick comes from GET /api/getting-started (live checks on this machine); nothing here
 *  can be ticked by clicking. Shown over the app on first open (a modal) and as a tab in Settings (`embedded`).
 *  Skipping is saved in plangraph's own settings so it holds across browsers and devices. */

interface ViewProps {
  doc: Doc; embedded: boolean; busy: boolean; copied: string | null
  onCopy: (id: string, command: string) => void; onRecheck: () => void; onSkip: () => void
  onScreen: (screen: string) => void; onMakePlan: () => void; onShowAgain: () => void
  actions?: boolean
}

function GsActions({ doc, embedded, busy, onRecheck, onSkip, onMakePlan, pinned = false }: {
  doc: Doc | null; embedded: boolean; busy: boolean; onRecheck: () => void; onSkip: () => void; onMakePlan: () => void; pinned?: boolean
}) {
  return <div className={pinned ? 'gs-actions gs-footer' : 'gs-actions'}>
    {doc?.all_ok && <button className="btn primary" data-testid="gs-make-plan" onClick={onMakePlan}>Make your first plan</button>}
    <button className="btn" data-testid="gs-recheck" disabled={busy} onClick={onRecheck}>Check again</button>
    <span className="grow" />
    {!embedded && <button className="link" data-testid="gs-skip" onClick={onSkip}>Skip for now</button>}
  </div>
}

/** The markup alone, so it can be rendered and read without a browser. */
export function GettingStartedView({ doc, embedded, busy, copied, onCopy, onRecheck, onSkip, onScreen, onMakePlan, onShowAgain, actions = true }: ViewProps) {
  return <section className="gs" data-testid="getting-started">
    <p className="gs-lede">Plangraph hands each task to an agent that runs in Hermes. These six things need to be in place first, and each tick is checked on this machine, not marked by hand.{!embedded && ' Skip it and it stays under Settings > Getting started.'} <span className="gs-count" data-testid="gs-count">{tickedWord(doc.steps)} done</span>{doc.quick && <span className="dim" data-testid="gs-checking"> Checking the rest…</span>}</p>
    {embedded && doc.dismissed && <p className="hint" data-testid="gs-skipped">You skipped this on start, so it no longer opens by itself. <button className="link" onClick={onShowAgain} data-testid="gs-show-again">Show it on start again</button></p>}
    <ol className="gs-list">
      {doc.steps.map((s) => <Step key={s.id} s={s} copied={copied} onCopy={onCopy} onScreen={onScreen} />)}
    </ol>
    {actions && <GsActions doc={doc} embedded={embedded} busy={busy} onRecheck={onRecheck} onSkip={onSkip} onMakePlan={onMakePlan} />}
  </section>
}

function Step({ s, copied, onCopy, onScreen }: { s: GettingStep; copied: string | null; onCopy: ViewProps['onCopy']; onScreen: ViewProps['onScreen'] }) {
  const offer = offerFor(s)
  return <li className="gs-step" data-testid={'gs-step-' + s.id} data-ok={s.ok ? 'true' : 'false'}>
    <span className={'gs-mark ' + (s.ok ? 'ok' : 'todo')} role="img" aria-label={s.ok ? 'done' : 'not done'}>{s.ok ? <CircleCheck size={18} /> : <Circle size={18} />}</span>
    <div className="gs-body">
      <h4 className="gs-title">{s.title}</h4>
      <p className="gs-say">{s.say}</p>
      {offer.kind === 'command' && <div className="gs-cmd">
        <code>{offer.command}</code>
        <button className="icon-btn" data-testid={'gs-copy-' + s.id} aria-label={copied === s.id ? 'Copied' : 'Copy the command'} title={copied === s.id ? 'Copied' : 'Copy the command'} onClick={() => onCopy(s.id, offer.command)}>
          {copied === s.id ? <Check size={14} /> : <Copy size={14} />}
        </button>
      </div>}
      {offer.kind === 'screen' && <button className="btn sm" data-testid={'gs-open-' + s.id} onClick={() => onScreen(offer.screen)}>{offer.label}</button>}
    </div>
  </li>
}

/** The live panel. `embedded` is the Settings tab; otherwise it is its own dialog with Skip for now. */
export default function GettingStarted({ embedded = false, initial = null, onClose, onScreen, onMakePlan }: {
  embedded?: boolean; initial?: Doc | null; onClose?: () => void; onScreen: (screen: string) => void; onMakePlan: () => void
}) {
  const [doc, setDoc] = useState<Doc | null>(initial)
  const [err, setErr] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const [copied, setCopied] = useState<string | null>(null)
  const timer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined)
  const load = useCallback(async (refresh: boolean) => {
    setBusy(true); setErr(null)
    try { const d = await gettingStarted(refresh); setDoc((cur) => newer(cur, d)) } catch (e) { setErr((e as Error).message) } finally { setBusy(false) }
  }, [])
  // show the list at once from the quick read (files only), then replace it with the full check, which can take many seconds
  useEffect(() => {
    if (!doc) void gettingStarted(false, true).then((d) => setDoc((cur) => cur ?? d)).catch(() => {})
    void load(true)
  }, [load])  // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => () => clearTimeout(timer.current), [])
  // a gateway that is only starting is looked at again by itself, so the tick appears without pressing anything
  const wait = recheckAfter(doc)
  useEffect(() => {
    if (wait === null) return
    const t = setTimeout(() => void load(true), wait)
    return () => clearTimeout(t)
  }, [wait, doc, load])
  // the checks are about this machine, so look again when the owner comes back to the tab after fixing something
  useEffect(() => {
    const back = () => { if (document.visibilityState === 'visible') void load(true) }
    document.addEventListener('visibilitychange', back)
    return () => document.removeEventListener('visibilitychange', back)
  }, [load])
  useEffect(() => {
    if (embedded || !onClose) return
    const k = (e: KeyboardEvent) => { if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); onClose() } }
    window.addEventListener('keydown', k, true); return () => window.removeEventListener('keydown', k, true)
  }, [embedded, onClose])

  const copy = async (id: string, command: string) => {
    if (await copyText(command)) { setCopied(id); clearTimeout(timer.current); timer.current = setTimeout(() => setCopied(null), 2000) }
  }
  const skip = async () => {
    try { await setGettingStartedDismissed(true) } catch (e) { setErr((e as Error).message); return }
    onClose?.()
  }
  const showAgain = async () => {
    try { await setGettingStartedDismissed(false); setDoc((d) => d && { ...d, dismissed: false }) } catch (e) { setErr((e as Error).message) }
  }

  const body = err && !doc ? <p className="hint warn" role="alert">Couldn't check this machine: {err}</p>
    : !doc ? <p className="dim">Checking this machine…</p>
    : <>
      {err && <p className="hint warn" role="alert">{err}</p>}
      <GettingStartedView doc={doc} embedded={embedded} busy={busy} copied={copied} onCopy={(id, c) => void copy(id, c)} onRecheck={() => void load(true)}
        onSkip={() => void skip()} onScreen={onScreen} onMakePlan={onMakePlan} onShowAgain={() => void showAgain()} actions={embedded} />
    </>
  if (embedded) return body
  return <div className="modal-back" onMouseDown={(e) => { if (e.target === e.currentTarget) onClose?.() }}>
    <div className="modal gs-modal" role="dialog" aria-label="Getting started" data-testid="getting-started-dialog">
      <div className="modal-head"><h3>Getting started</h3><span className="grow" /><button className="icon-btn" onClick={onClose} aria-label="Close">×</button></div>
      <div className="modal-body">{body}</div>
      <GsActions doc={doc} embedded={false} busy={busy} onRecheck={() => void load(true)} onSkip={() => void skip()} onMakePlan={onMakePlan} pinned />
    </div>
  </div>
}
