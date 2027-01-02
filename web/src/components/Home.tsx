import { useEffect, useState } from 'react'
import '../truth.css'
import { liveLine, type Liveness } from '../liveness'
import { X } from 'lucide-react'
import { AlertTriangle, Check, ChevronRight, ClipboardCheck, Copy, CornerUpLeft, Eye, HelpCircle, MessageSquare, Play, Smartphone, Undo2 } from 'lucide-react'
import { api, shotUrl } from '../api'
import type { Index } from '../graph'
import { isHeld } from '../types'
import type { Digest, DigestItem, PNode, PlanView } from '../types'
import { copyText } from '../util'
import { agentName, ask, chatReady, prompts } from '../hermes'
import qrcode from 'qrcode-generator'
import { Diff, type ToastItem } from './Toasts'
import { Modal } from './Modals'
import { Section } from './ui'
import { TogetherPanel } from './Together'
import { isCodePlan, unlocksWord } from '../vocab'
import { APPROVED_WAIT, APPROVED_WHY, approvedHold, bottleneck, friendlySummary, legacyManual, manualLines, manualText, plainReasons, needsYou, needWord, nothingNeedsYou, ownerCount, NEED_CLASS_WORD, NEED_CLASS_NOTE, isOwnerAct, progress, sendable, sentenceCase, unlocks, whoGroups, whoListShown, whoMoreHint, whoLine, ownerNeed, tryUrl, type Need } from '../plan-text'
export { legacyManual, manualLines, plainReasons, tryUrl }
import type { Who } from '../who'
import { busyWords, type FItem } from '../pipeline'
import { ProposalChip, ProposalRows, useLiveProposals } from './Proposals'
import { heldToast } from '../proposals'
import { builderNote, autosendOff } from '../send'
import { switchAutosend } from '../hold'

type Toast = (t: Omit<ToastItem, 'id'>) => void

/** localStorage flag: the first-run tip is gone once dismissed (one flag for the browser, not one per plan). */
export const TIP_KEY = 'pg.tip.v2'

/** First-run help: one dismissible card, in the flow of the right panel (desktop) or the top of Home (phone). Never floats over anything. */
export function FirstRunTip({ onClose, phone }: { onClose: () => void; phone?: boolean }) {
  return (
    <aside className={'tip' + (phone ? ' tip-ph' : '')} role="note" data-testid="first-run-tip">
      <p><b>New here?</b> {phone ? 'The Needs you list shows what is waiting on you. ' : 'The line under the plan name says what to do next. '}<span className="tip-more">{phone ? '“How this works” is in the More tab.' : '“How this works” is in the menu at top right.'}</span></p>
      <button className="tip-x" onClick={onClose} aria-label="Dismiss this tip" data-testid="first-run-tip-x"><X size={16} /></button>
    </aside>
  )
}

const secAgo = (t: number) => {
  const s = Math.max(0, Date.now() / 1000 - t)
  if (s < 60) return 'just now'
  if (s < 3600) return `${Math.round(s / 60)} min ago`
  if (s < 86400) return `${Math.round(s / 3600)} h ago`
  return `${Math.round(s / 86400)} d ago`
}
const iso = (s: string | null | undefined) => { const t = s ? Date.parse(s) : NaN; return Number.isNaN(t) ? 0 : t / 1000 }

const VERDICT: Record<string, string> = { approve: 'reviewer approved', changes: 'reviewer asked for changes', block: 'reviewer blocked it', reject: 'reviewer blocked it' }

/** digest items that landed after `seen` (epoch seconds), newest first, undone ones kept so the strip explains itself */
export function unseen(d: Digest | null, seen: number): DigestItem[] {
  return (d?.items ?? []).filter((i) => iso(i.at) > seen).sort((a, b) => iso(b.at) - iso(a.at))
}

/** The one place you act on landed work: a confirm, then POST /api/undo. */
export function UndoConfirm({ item, plan, onClose, onDone, toast }: { item: DigestItem; plan: PlanView; onClose: () => void; onDone: () => void; toast: Toast }) {
  const [busy, setBusy] = useState(false)
  return (
    <Modal title={`Undo “${item.title}”?`} onClose={onClose} testid="undo-confirm"
      actions={<><button className="btn ghost" onClick={onClose}>Keep it</button>
        <button className="btn primary" disabled={busy} data-testid="undo-go" onClick={async () => {
          setBusy(true)
          try {
            const r = await api.undo(plan.path, item.node)
            toast({ kind: 'info', title: `Undid “${item.title}”`, body: r.commit ? `Reverted with ${r.commit}. The task is open again.` : 'The task is open again.' })
            onDone()
          } catch (e) { toast({ kind: 'error', title: 'Could not undo', body: (e as Error).message }); setBusy(false) }
        }}>Undo it</button></>}>
      <p>This reverts {item.commit ? <>the change <b className="mono">{item.commit}</b></> : 'the change'} that landed “{item.title}”{item.summary ? ` (${item.summary})` : ''} and puts the task back on the list.</p>
      <p className="hint">Other work already built on top of it is not touched.</p>
    </Modal>
  )
}

/** "Landed since you last looked": one line each, with the checks, the verdict and an Undo. */
export function DigestStrip({ items, onSelect, onUndo, onSeen }: { items: DigestItem[]; onSelect: (id: string) => void; onUndo: (i: DigestItem) => void; onSeen: () => void }) {
  if (!items.length) return null
  return (
    <Section title="Landed since you last looked" count={items.length} action={<button className="btn sm" onClick={onSeen} data-testid="digest-seen">Mark as seen</button>}>
      {items.some((i) => /^you accepted it$/i.test(i.summary ?? '')) && <p className="dg-note">{items.every((i) => /^you accepted it$/i.test(i.summary ?? '')) ? 'You accepted all of these.' : 'Some of these you accepted.'} Undo reopens the task.</p>}
      <ul className="digest" data-testid="digest">
        {items.map((i) => (
          <li key={i.node} className={'dg' + (i.undone ? ' undone' : '')}>
            <button className="dg-main" onClick={() => onSelect(i.node)}>
              <span className="dg-t">{i.title}</span>
              {(() => { const s = [friendlySummary(i.summary), i.verdict ? VERDICT[i.verdict] ?? i.verdict : null].filter((x) => x && !/^you accepted it$/i.test(x)).join(' · '); return s ? <span className="dg-s">{s}</span> : null })()}
              {i.tier === 'T1' && !i.undone && <span className="dg-spot" title="Most low-risk work lands quietly; about one in five is picked for you to glance at. Optional: open it, and Undo if it looks wrong.">spot check: worth a glance</span>}
            </button>
            {i.undone ? <span className="dg-undone">undone</span>
              : <button className="btn sm" onClick={() => onUndo(i)} data-testid={'undo-' + i.node} title="Revert this change and reopen the task"><Undo2 size={12} /> Undo</button>}
          </li>
        ))}
      </ul>
    </Section>
  )
}

/** The top of Home for one plan: the shared plan's board (when the plan is shared) and then the factory's last
 *  look. Both the desktop Home column and the phone's plan screen render this one export, so the board reaches
 *  both; the panel is its own element so it still shows when the liveness line has nothing to say. */
export function FactoryChecked({ path, stamp, name }: { path: string; stamp?: number; name?: string }) {
  return (
    <>
      <TogetherPanel path={path} stamp={stamp} />
      <FactoryCheckedLine path={path} stamp={stamp} name={name} />
    </>
  )
}

/** "Factory checked 2 min ago": the factory's last look at this plan, from GET /api/liveness. Calm when it is recent;
 *  a different wording and colour when it has gone quiet, never run, or its last check failed. Silence is never calm. */
function FactoryCheckedLine({ path, stamp, name }: { path: string; stamp?: number; name?: string }) {
  const [l, setL] = useState<{ at: number; v: Liveness | null } | null>(null)
  const [, tick] = useState(0)
  const [busy, setBusy] = useState(false)
  const [note, setNote] = useState('')
  const load = () => api.liveness(path).then((v) => setL({ at: Date.now(), v })).catch(() => setL({ at: Date.now(), v: null }))
  useEffect(() => { setL(null); void load() }, [path, stamp])  // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => { const t = setInterval(() => { tick((x) => x + 1); if (document.visibilityState === 'visible') void load() }, 30000); return () => clearInterval(t) }, [path])  // eslint-disable-line react-hooks/exhaustive-deps
  const age = l?.v?.age_s != null ? l.v.age_s + (Date.now() - l.at) / 1000 : null
  const line = liveLine(l?.v, age)
  if (!line) return null
  const checkNow = async () => {
    setBusy(true); setNote('')
    try { const r = await api.tick(path); setNote(r.skipped ? 'Another check is already running.' : ''); await load() } catch (e) { setNote((e as Error).message) }
    setBusy(false)
  }
  return (
    <div className={'live ' + line.tone} data-testid="factory-checked" data-state={l?.v?.state} role={line.tone === 'calm' ? undefined : 'status'}>
      <span className="live-t">{name && <b className="live-n">{name}: </b>}{line.text}</span>
      {line.checkNow && <button className={'btn sm' + (line.tone === 'calm' ? ' ghost' : '')} disabled={busy} onClick={() => void checkNow()} data-testid="check-now" title="Run one pass over this plan now">{busy ? 'Checking…' : 'Check now'}</button>}
      {(line.detail || note) && <p className="live-d">{[line.detail, note].filter(Boolean).join(' ')}</p>}
    </div>
  )
}

/** The right column's home: only what is waiting on you. When nothing is, it says what the factory is doing instead. */
/** One Needs item as a row: glyph, title, "Your check · 2 d ago". The choices (Try it, Accept, Send back, Overrule) are on its task page. */
export function NeedLine({ x, ix, onSelect }: { x: Need; ix: Index; onSelect: (id: string) => void }) {
  const n = ix.by.get(x.id)!
  const I = x.kind === 'stop' ? AlertTriangle : x.kind === 'answer' ? HelpCircle : ClipboardCheck
  const word = needWord(x, n)
  const since = n.pipeline?.since ? secAgo(Date.parse(n.pipeline.since) / 1000) : ''
  const sub = x.kind === 'answer' && x.unlocks ? `unblocks ${x.unlocks}` : x.kind === 'stop' && x.unlocks ? `${x.unlocks} waiting on this` : ''
  return (
    <li>
      <button className="nrow" onClick={() => onSelect(x.id)} data-testid={'need-' + x.id}>
        <I size={16} className="nr-i" aria-hidden />
        <span className="nr-t">{sentenceCase(n.title)}</span>
        <span className="nr-s"><span className="t-you">{word}</span>{[sub, since].filter(Boolean).map((t) => ' · ' + t).join('')}</span>
        <ChevronRight size={15} className="nr-c" aria-hidden />
      </button>
    </li>
  )
}

/** A parked section's tasks together under the one reason it was parked, so the reason is said once, not once per row. */
function ParkedBlocks({ needs, ix, onSelect }: { needs: Need[]; ix: Index; onSelect: (id: string) => void }) {
  const groups = new Map<string, { title: string; reason: string; rows: Need[] }>()
  for (const x of needs) {
    const k = x.parkedBy?.id ?? ''
    const g = groups.get(k) ?? { title: x.parkedBy?.title ?? 'Blocked on purpose', reason: x.parkedBy?.reason ?? '', rows: [] }
    g.rows.push(x); groups.set(k, g)
  }
  return <>{[...groups.entries()].map(([k, g]) => (
    <div key={k} className="parked-blk" data-testid={'parked-' + k}>
      <p className="parked-why"><b>{sentenceCase(g.title)}</b>{g.reason && <> · {g.reason}</>}</p>
      <ul className="list needlist">{g.rows.map((x) => <NeedLine key={x.id} x={x} ix={ix} onSelect={onSelect} />)}</ul>
    </div>
  ))}</>
}

/** Ready work grouped by who does it: yours, your agent's, the researchers', and the builders' (the only ones Send is for).
 *  Null on a server that does not say who, so the caller keeps the old list. Each group opens its first task; nothing starts from here. */
export function WhoReady({ ix, onSelect, onSend, previewing = false, paused = false, toast, onChanged, phone = false }: { ix: Index; onSelect: (id: string) => void; onSend: (ids: string[]) => void; previewing?: boolean; paused?: boolean; toast?: Toast; onChanged?: () => void; phone?: boolean }) {
  const g = whoGroups(ix)
  if (!g) return null
  const code = isCodePlan(ix.plan.meta)
  const row = (n: PNode) => <li key={n.id}><button className="item plain" onClick={() => onSelect(n.id)}><span className="it-t">{n.title}</span>
    <span className="it-sub">{[n.size, unlocks(ix, n.id) ? unlocksWord(unlocks(ix, n.id), code) : null].filter(Boolean).join(' · ') || 'ready'}</span></button></li>
  const group = (id: Who, title: string, list: PNode[], note: string, action?: React.ReactNode) => list.length > 0 && (
    <Section title={title} count={list.length} action={action}>
      <p className="hint who-note">{note}</p>
      <ul className="list" data-testid={'who-list-' + id}>{whoListShown(list, phone).map(row)}</ul>
      {whoMoreHint(list.length, phone) && <p className="hint">{whoMoreHint(list.length, phone)}</p>}
    </Section>
  )
  const auto = (ix.plan.meta.autonomy ?? '').trim().toLowerCase() === 'auto'
  return (
    <div data-testid="who-ready">
      {group('you', 'Yours to do', g.you, 'Only you can do these. Tick them off in the task.')}
      {group('agent', 'Your agent can look into', g.agent, 'Open one and press “Ask your agent to look into this”. It reads and reports back; you do the change.')}
      {group('researcher', 'Researchers can do', g.researcher, 'Open one and press “Ask a researcher”. They only know what is in the task.')}
      {code && group('builder', 'Ready for builders', g.builder, builderNote({ paused, meta: ix.plan.meta }),
        paused ? undefined : <button className="btn sm" disabled={previewing} onClick={() => onSend(g.builder.map((n) => n.id))} data-testid="send-ready">Send {g.builder.length} to builders</button>)}
      {code && auto && toast && g.builder.length > 0 && (
        <label className="check" data-testid="autosend-toggle"><input type="checkbox" checked={!autosendOff(ix.plan.meta)} onChange={(e) => void switchAutosend(ix.plan.path, e.target.checked, toast, onChanged ?? (() => {}))} /> Let the factory send these <span className="dim">(it sends each task as it becomes ready)</span></label>)}
    </div>
  )
}

// `plan` and `onChanged` stay in the props so desktop Home keeps its call unchanged; the shared board is
// mounted higher up, from FactoryChecked, so it shows on the phone too.
export function NeedsHome({ ix, items, digest, onSelect, onUndo, props: propsIn }: {
  plan?: PlanView; ix: Index; items: FItem[]; digest: Digest | null
  onSelect: (id: string) => void; onUndo: (i: DigestItem) => void; toast?: Toast; onChanged?: () => void; props?: number
}) {
  const all = needsYou(ix)
  const agent = all.filter((x) => x.cls === 'agent')
  const problems = all.filter((x) => x.cls === 'problem')
  const checks = all.filter((x) => x.cls === 'your_check')
  const parked = all.filter((x) => x.cls === 'parked')
  const live = useLiveProposals().length
  const props = propsIn ?? live
  const count = ownerCount(ix, props)   // the one count: same function as Home, the phone and the banner
  const busy = busyWords(items)
  const last = (digest?.items ?? []).filter((i) => !i.undone).sort((a, b) => iso(b.at) - iso(a.at))[0]
  const lanesLanded = items.filter((f) => f.lane === 'landed')
  const derived = !last ? lanesLanded.find((f) => f.derived) : null
  const head = (cls: 'problem' | 'your_check', n: number) => <h3 className="need-grp" data-testid={'need-grp-' + cls}>{NEED_CLASS_WORD[cls]}<span className="count num">{n}</span></h3>
  const quiet = (cls: 'agent' | 'parked', n: number, rows: React.ReactNode, testid: string) => (
    <details className={'fold-d need-quiet need-' + cls} data-testid={testid}>
      <summary><span className="nq-h">{NEED_CLASS_WORD[cls]}</span><span className="count num">{n}</span></summary>
      <p className="nq-note hint">{NEED_CLASS_NOTE[cls]}</p>
      {rows}
    </details>
  )
  return (
    <Section title="Needs you" count={count}>
      {checks.length > 1 && checks.some((x) => x.kind === 'answer') && <p className="hint">Questions only you can answer. {isCodePlan(ix.plan.meta) ? 'Answering one frees the tasks waiting behind it.' : 'The tasks waiting behind them start once you answer.'}</p>}
      {!count && (
        <div className="calm" data-testid="needs-empty">
          <p><b>{nothingNeedsYou(ix)}</b>{' '}
            {busy ? busy + '.' : 'Nothing is running.'}
            {last && <> Last landed: <button className="inline-node" onClick={() => onSelect(last.node)}>{last.title}</button>, {secAgo(iso(last.at))}{' '}
              <button className="btn sm" onClick={() => onUndo(last)} data-testid="undo-last"><Undo2 size={12} /> Undo</button></>}
            {derived && <> Last finished: <button className="inline-node" onClick={() => onSelect(derived.id)}>{derived.title}</button>.</>}
          </p>
        </div>
      )}
      {problems.length > 0 && <>{head('problem', problems.length)}<ul className="list needlist" data-testid="needs-problems">{problems.map((x) => <NeedLine key={x.id} x={x} ix={ix} onSelect={onSelect} />)}</ul></>}
      {(checks.length > 0 || props > 0) && <>{head('your_check', checks.length + props)}<ul className="list needlist" data-testid="needs-checks">
        {checks.map((x) => <NeedLine key={x.id} x={x} ix={ix} onSelect={onSelect} />)}
        <ProposalRows ix={ix} />
      </ul></>}
      {agent.length > 0 && quiet('agent', agent.length, <ul className="list needlist">{agent.map((x) => <NeedLine key={x.id} x={x} ix={ix} onSelect={onSelect} />)}</ul>, 'needs-agent')}
      {parked.length > 0 && quiet('parked', parked.length, <ParkedBlocks needs={parked} ix={ix} onSelect={onSelect} />, 'needs-parked')}
    </Section>
  )
}

/** The summary sentence as short tappable facts: done, what holds up work, needs you, ready, problems.
 *  Each jumps straight to its thing; `compact` (phone) leaves the done count to the meter above. */
/** The summary sentence as short facts. The three counts are buttons: by default they open the first task of that kind;
 *  a layout with real lists (the phone) passes `go` to jump to the list instead. */
export function StatusFacts({ ix, onJump, compact = false, go }: { ix: Index; onJump: (id: string | null) => void; compact?: boolean; go?: { needs?: () => void; ready?: () => void; problems?: () => void } }) {
  const pr = progress(ix)
  const needs = needsYou(ix).filter(isOwnerAct)
  const ready = sendable(ix)
  const wg = whoGroups(ix)
  const issues = ix.plan.checks.filter((c) => c.severity !== 'info')
  const issueNode = issues.find((c) => c.node)?.node ?? null
  const b = bottleneck(ix)
  const problems = `${issues.length} ${issues.length === 1 ? 'problem' : 'problems'}`
  const arrow = <ChevronRight size={15} className="fc-go" aria-hidden />
  return (
    <div className="facts" data-testid="status-facts">
      {!compact && <span className="fact-chip num">{pr.done}/{pr.total} done</span>}
      {b && <span className="fact-chip hold" data-testid="fact-holding"><span><button className="inline-node" onClick={() => onJump(b.id)}>{ix.title(b.id)}</button> is holding up {b.n} tasks</span></span>}
      {needs.length > 0 && <button className="fact-chip you" onClick={() => (go?.needs ?? (() => onJump(needs[0].id)))()} data-testid="fact-needs">{needs.length} {needs.length === 1 ? 'needs' : 'need'} you{arrow}</button>}
      <ProposalChip />
      {wg
        ? <>
            {(wg.agent.length > 0 || wg.researcher.length > 0) && <button className="fact-chip" onClick={() => onJump((wg.agent[0] ?? wg.researcher[0]).id)} data-testid="fact-who">{whoLine(wg)}{arrow}</button>}
            {ready.length > 0 && <button className="fact-chip" onClick={() => (go?.ready ?? (() => onJump(ready[0].id)))()} data-testid="fact-ready">{ready.length} {ready.length === 1 ? 'builder task' : 'builder tasks'} ready{arrow}</button>}
          </>
        : ready.length > 0 && <button className="fact-chip" onClick={() => (go?.ready ?? (() => onJump(ready[0].id)))()} data-testid="fact-ready">{ready.length} ready to send{arrow}</button>}
      {issues.length > 0 && (go?.problems || issueNode
        ? <button className="fact-chip bad" onClick={() => (go?.problems ?? (() => onJump(issueNode)))()} data-testid="fact-problems">{problems}{arrow}</button>
        : <span className="fact-chip bad">{problems}</span>)}
    </div>
  )
}

/** True when what the owner is asked to check is about a phone or tablet. */
export const wantsPhone = (lines: string[]): boolean => lines.some((l) => /\b(phone|mobile|tablet|touch|android|iphone)\b/i.test(l))

export function TryIt({ plan, phone = false }: { plan: PlanView; phone?: boolean }) {
  const url = tryUrl(plan)
  const [copied, setCopied] = useState(false)
  const [qr, setQr] = useState(false)
  if (!url) return null
  const full = location.origin + url
  const qrImg = () => { const q = qrcode(0, 'M'); q.addData(full); q.make(); return q.createDataURL(6, 2) }
  return (
    <span className="try">
      <a className="btn sm try-b" href={url} target="_blank" rel="noreferrer" data-testid="try-it"><Play size={12} /> Try it</a>
      {phone && <button className="btn sm ghost" data-testid="try-phone" title={full} onClick={() => setQr(true)}>
        <Smartphone size={12} /> Open on your phone</button>}
      {qr && (
        <Modal title="Open it on your phone" onClose={() => setQr(false)} testid="phone-qr">
          <div className="qr">
            <img src={qrImg()} alt={'QR code for ' + full} width={228} height={228} />
            <div>
              <p>Point the phone camera at the code and tap the link it shows.</p>
              <p className="hint">The phone needs to be on the same network as this server: home Wi-Fi for now.</p>
              {/^(localhost|127\.)/.test(location.hostname) && <p className="hint warn">You opened plangraph as {location.hostname}, which a phone can't reach. Open it by the server's network address and the code will work.</p>}
              <p className="mono qr-url">{full}</p>
              <button className="btn sm ghost" onClick={() => { void copyText(full); setCopied(true); setTimeout(() => setCopied(false), 1500) }}><Copy size={12} /> {copied ? 'Copied' : 'Copy link'}</button>
            </div>
          </div>
        </Modal>
      )}
    </span>
  )
}

/** "What the lead saw": thumbnails of the screenshots the build, the screen check or the lead reported. */
export function Shots({ plan, shots }: { plan: PlanView; shots?: string[] }) {
  const [big, setBig] = useState<string | null>(null)
  if (!shots?.length) return null
  return (
    <div className="si-shots" data-testid="lead-saw">
      <span className="si-shots-h">What the lead saw</span>
      <div className="si-shots-row">
        {shots.map((f) => (
          <button key={f} className="si-shot" tabIndex={-1} onClick={() => setBig(f)} title={f.split('/').pop()}>
            <img src={shotUrl(plan.path, f)} alt={'screenshot ' + (f.split('/').pop() ?? '')} loading="lazy" />
          </button>
        ))}
      </div>
      {big && <Modal title="What the lead saw" onClose={() => setBig(null)} wide testid="shot-big"><img className="si-shot-big" src={shotUrl(plan.path, big)} alt="screenshot" /></Modal>}
    </div>
  )
}

/** Accept / Send back (with what is wrong) / Look at changes: the same three everywhere a finished task waits for you. */
/** `tryFirst`: the owner can try the thing before accepting it, so Accept is not the primary button. */
export function OwnerActions({ plan, n, stop, toast, onChanged, tryFirst = false }: { plan: PlanView; n: PNode; stop: boolean; toast: Toast; onChanged: () => void; tryFirst?: boolean }) {
  const [busy, setBusy] = useState(false)
  const [back, setBack] = useState<string | null>(null)
  const [diff, setDiff] = useState<Awaited<ReturnType<typeof api.changes>> | null>(null)
  const run = async (f: () => Promise<void>) => { setBusy(true); try { await f() } catch (e) { toast({ kind: 'error', title: 'Failed', body: (e as Error).message }) } setBusy(false) }
  return (
    <>
      <div className="si-act">
      {stop ? <>
        <button className={'btn sm' + (stop ? ' primary' : '')} disabled={busy} data-testid={'sendback-' + n.id} title="Say what is wrong; a lead turns it into checks and the worker fixes it" onClick={() => setBack((x) => (x === null ? '' : null))}><CornerUpLeft size={12} /> Send back</button>
        <button className={'btn sm' + (stop || tryFirst ? '' : ' primary')} disabled={busy} data-testid={'accept-' + n.id} title={stop ? 'The checks stopped this. Land it regardless, without a review. Your call.' : 'It works: land it and mark it done'}
          onClick={() => run(async () => { const r = await api.accept(plan.path, n.id); const c = r.commit; toast({ kind: 'effects', title: `Accepted “${n.title}”`, body: typeof c === 'string' ? `Landed as ${c}.` : c ? 'Marked done, commit failed: ' + c.error : 'Marked done.', effects: r.effects }); onChanged() })}><Check size={12} /> {stop ? 'Overrule and land it' : 'Accept'}</button>
      </> : <>
        <button className={'btn sm' + (stop || tryFirst ? '' : ' primary')} disabled={busy} data-testid={'accept-' + n.id} title={stop ? 'The checks stopped this. Land it regardless, without a review. Your call.' : 'It works: land it and mark it done'}
          onClick={() => run(async () => { const r = await api.accept(plan.path, n.id); const c = r.commit; toast({ kind: 'effects', title: `Accepted “${n.title}”`, body: typeof c === 'string' ? `Landed as ${c}.` : c ? 'Marked done, commit failed: ' + c.error : 'Marked done.', effects: r.effects }); onChanged() })}><Check size={12} /> {stop ? 'Overrule and land it' : 'Accept'}</button>
        <button className={'btn sm' + (stop ? ' primary' : '')} disabled={busy} data-testid={'sendback-' + n.id} title="Say what is wrong; a lead turns it into checks and the worker fixes it" onClick={() => setBack((x) => (x === null ? '' : null))}><CornerUpLeft size={12} /> Send back</button>
      </>}
        <button className="btn sm ghost" disabled={busy} data-testid={'changes-' + n.id} onClick={() => run(async () => setDiff(await api.changes(plan.path, n.id)))}><Eye size={12} /> Changes</button>
      </div>
      {chatReady() && <div className="ask-row">
        <button className="btn sm ask" data-testid={'ask-' + n.id} title={`${agentName()} looks at the checks, the review and the code and explains it here`}
          onClick={() => ask(prompts.explain(n.title, plainReasons(n.pipeline?.reasons ?? [])[0] ?? ''), n.id, true)}>
          <MessageSquare size={12} /> Not sure? Ask {agentName()}</button>
      </div>}
      {back !== null && (
        <div className="sendback">
          <textarea className="notes" rows={3} autoFocus value={back} onChange={(e) => setBack(e.target.value)} data-testid="sendback-reason"
            placeholder="What is wrong? e.g. restart doesn't work after a game over" />
          <div className="row gap">
            <button className="btn sm primary" disabled={busy || !back.trim()} data-testid="sendback-go" onClick={() => run(async () => {
              const r = await api.sendBack(plan.path, n.id, back.trim())
              if (r?.ok) { toast({ kind: 'info', title: `Sent “${n.title}” back`, body: 'A lead turns your note into checks, then a worker fixes it. It comes back only when those checks pass.' }); setBack(null); onChanged() }
              else toast({ kind: 'warn', title: `Couldn’t send “${n.title}” back`, body: (r as { errors?: string[] } | null)?.errors?.[0] ?? 'The server didn’t answer.' })
            })}>Send it back</button>
            <button className="btn sm ghost" onClick={() => setBack(null)}>Cancel</button>
          </div>
        </div>
      )}
      {diff && (
        <Modal title={`Changes for “${n.title}”`} onClose={() => setDiff(null)} wide testid="changes-modal">
          {!diff.files.length ? <p className="hint">{diff.note || 'No uncommitted changes in the files this task owns.'}</p> : (
            <><p className="hint">{diff.files.map((f) => `${f.file} (${f.state})`).join(' · ')}</p><Diff diff={diff.diff} open /></>
          )}
        </Modal>
      )}
    </>
  )
}

/** Mark one of your own checks done (or reopen it). The toast offers an Undo either way. */
export async function setCheckDone(plan: PlanView, n: PNode, done: boolean, toast: Toast, onChanged: () => void) {
  try {
    const r = await api.apply(plan.path, [{ op: 'status', node: n.id, value: done ? 'done' : 'next' }], plan.base, false)
    if (isHeld(r)) { heldToast(r, toast); onChanged(); return }
    toast({ kind: 'effects', title: done ? `Done: “${n.title}”` : `Reopened “${n.title}”`, effects: r.effects,
      undo: { ops: [{ op: 'status', node: n.id, value: done ? 'next' : 'done' }], label: done ? 'Reopen it' : 'Mark it done' } })
    onChanged()
  } catch (e) { toast({ kind: 'error', title: 'Could not save', body: (e as Error).message }) }
}

export function NeedRow({ x, plan, ix, onSelect, toast, onChanged }: { x: Need; plan: PlanView; ix: Index; onSelect: (id: string) => void; toast: Toast; onChanged: () => void }) {
  const n = ix.by.get(x.id)!
  const on = ownerNeed(n, plan.meta.autonomy)
  const p = n.pipeline
  if (x.kind === 'check') {
    return (
      <li className="stopitem check" data-testid={'need-' + x.id}>
        <button className="si-head" onClick={() => onSelect(x.id)}><span className="si-tag">Your check</span><span className="it-t">{sentenceCase(n.title)}</span></button>
        {(n.desc.trim() || n.accept.length > 0) && <ul className="si-todo">{(n.accept.length ? n.accept.filter((a) => !/^(run|test|file|screen):/i.test(a.trim())).map(manualText) : [n.desc.trim().split('\n')[0]]).map((a, i) => <li key={i}>{a}</li>)}</ul>}
        <div className="si-act"><TryIt plan={plan} phone={wantsPhone([n.title, n.desc, ...n.accept])} />
          <button className="btn sm primary" data-testid={'check-done-' + x.id} onClick={() => void setCheckDone(plan, n, true, toast, onChanged)}><Check size={12} /> Done, it works</button></div>
      </li>
    )
  }
  if (!on || !p) {
    return (
      <li><button className="item you" onClick={() => onSelect(x.id)}>
        <span className="it-why">{x.why}</span><span className="it-t">{sentenceCase(n.title)}</span>
        <span className="it-sub">{x.kind === 'answer' && x.unlocks ? `unblocks ${x.unlocks}` : x.kind === 'split' ? `too big for one builder${x.unlocks ? `, ${x.unlocks} wait on it` : ''}` : ''}</span></button></li>
    )
  }
  const stop = on.kind === 'stop'
  const manual = stop ? [] : manualLines(n, legacyManual(plan))
  return (
    <li className={'stopitem' + (stop ? ' stop' : '')} data-testid={'need-' + x.id}>
      <button className="si-head" onClick={() => onSelect(x.id)}>
        <span className="si-tag">{stop ? 'Stopped' : approvedHold(p) ? 'Approved, your accept' : manual.length ? (tryUrl(plan) ? 'Try it' : 'Your check') : 'Look'}</span>
        <span className="it-t">{sentenceCase(n.title)}</span>
      </button>
      {manual.length > 0 ? <>
        <p className="si-lead">Built, checked and reviewed. One thing only you can check:</p>
        <ul className="si-todo">{manual.map((m, i) => <li key={i}>{m}</li>)}</ul>
        <Shots plan={plan} shots={p.shots} />
        <div className="si-try"><TryIt plan={plan} phone={wantsPhone(manual)} /></div>
      </> : <>
        {!stop && approvedHold(p) && <p className="si-lead" data-testid="approved-wait"><b>{APPROVED_WAIT}.</b> {APPROVED_WHY} Accept it, or send it back with what is wrong.</p>}
        {stop && <p className="si-lead">{p.reasons.some((x) => /reviewer/i.test(x) && /changes|block/i.test(x))
          ? 'The reviewer found problems twice, so it stopped instead of trying a third time. Send it back to try again with the reviewer\u2019s notes, or ask what was found.'
          : p.review?.verdict === 'approve'
            ? 'The reviewer approved it, but a check failed, so it stopped. Look at which check, then overrule it and land it, or send it back with a note.'
            : 'The checks stopped this before the reviewer saw it. Look at why, then overrule them and land it, or send it back with a note.'}</p>}
        {p.reasons.length > 0 && <ul className="si-why">{plainReasons(p.reasons).slice(0, 3).map((r, i) => <li key={i}>{r}</li>)}</ul>}
      </>}
      {p.summary && <div className="si-sum num">{friendlySummary(p.summary)}</div>}
      <OwnerActions plan={plan} n={n} stop={stop} toast={toast} onChanged={onChanged} tryFirst={manual.length > 0 && !!tryUrl(plan)} />
    </li>
  )
}
