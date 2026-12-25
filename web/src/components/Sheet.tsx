import { useEffect, useState } from 'react'
import { motion } from 'motion/react'
import { ArrowUpRight, Copy, Square, SquareCheck, SquareX, FileCode2, GitBranch, Link2, MessageSquare, Scissors, SquareKanban, X } from 'lucide-react'
import { api, stopReasons } from '../api'
import type { Index } from '../graph'
import type { NodeDetail, Op, PlanView, PNode } from '../types'

import { STATUSES } from '../types'
import { HUMAN_KINDS, NOT_PREPARED, OPEN, blockedByText, checkStatusWord, checkText, heldText, isCheckNode, kindLabel, richParts, statusLabel, unlocks, waitRows, type NeedRow } from '../plan-text'
import '../check-card.css'
import '../who.css'
import { agentName, ask, chatReady, prompts } from '../hermes'
import { copyText, obsidianUrl, resolveNeed } from '../util'
import Markdown from './Markdown'
import { Glyph, Section, StatusTag, base } from './ui'
import Handoff from './Handoff'
import Verification from './Verification'
import { APPROVED_WAIT, APPROVED_WHY, approvedHold, nodeStatusWord, ownerNeed, plainCheck, sameStopReason, stopIsCurrent, stopQuestion, stopQuestionShort, stopWhy } from '../plan-text'
import Decision from './Decision'
import WhoPanel from './WhoPanel'
import { findingOf, whoOf } from '../who'
import { codeOnlyCheck, doneWhenPlaceholder, isCodePlan, litStatus, notesPlaceholder, plainAccept, sheetTabs, statusHint, waitsOnThis } from '../vocab'
import { LiveLog, Rounds } from './Workroom'
import { acceptResults, reviewerReading } from '../task-state'
import { OwnerActions, Shots, TryIt, legacyManual, manualLines, setCheckDone, tryUrl, wantsPhone } from './Home'
import type { WorkerActivity } from '../types'
import { Diff, type ToastItem } from './Toasts'
import { Modal } from './Modals'
import { commandChanges, commandsSeen, fetchBoard, forgetCommands, handBackTask, rememberedCommands, rememberCommands, sheetCommands, sheetShare, startPolling, takeTask, type TogetherBoard } from '../together'

type EditFn = (label: string, ops: Op[], opts?: { instant?: boolean; inverse?: Op[] }) => void

interface Props {
  plan: PlanView; ix: Index; id: string; edit: EditFn; act?: WorkerActivity; onChanged: () => void
  onSelect: (id: string) => void; onClose: () => void; onSplit: () => void
  onPickDep: () => void; toast: (t: Omit<ToastItem, 'id'>) => void
}

const SIZES = ['S', 'M', 'L', 'XL']

/** A task marked blocked: why it is, and what to do about it. A parked section says its own reason (what its owner wrote
 *  when parking it); anything else says plainly that someone marked it blocked and how to move it. */
function UnblockWhy({ n, ix, onSelect }: { n: PNode; ix: Index; onSelect: (id: string) => void }) {
  const pk = n.need?.class === 'parked' ? n.need.parked_by : undefined
  if (pk) return (
    <div className="why-box parked" data-testid="unblock-why">
      <p><b>Parked on purpose.</b> It sits under <button className="inline-node" onClick={() => onSelect(pk.id)}>{pk.title}</button>, which was parked{pk.reason ? ':' : '.'}</p>
      {pk.reason && <p className="stop-full">{pk.reason}</p>}
      <p><b>What to do:</b> nothing today, the factory is not waiting on you. To bring it back, do what the note says, then set this task (or its section) to <b>next</b> under “More: status”. To abandon it, set it to <b>dropped</b>.</p>
    </div>
  )
  const waits = (n.waiting_on ?? []).filter((d) => ix.by.has(d) && OPEN(ix.by.get(d)!))
  return (
    <div className="why-box" data-testid="unblock-why">
      <p><b>Marked blocked in the plan</b>, and nothing says why{waits.length ? <>; it also waits on <button className="inline-node" onClick={() => onSelect(waits[0])}>{ix.title(waits[0])}</button>{waits.length > 1 ? ` and ${waits.length - 1} more` : ''}</> : ''}.</p>
      <p><b>What to do:</b> add a line in Notes saying what it is blocked on, then either finish that and set this task to <b>next</b> (“More: status”), or set it to <b>dropped</b> if it no longer matters.</p>
    </div>
  )
}

export default function Sheet({ plan, ix, id, edit, act, onChanged, onSelect, onClose, onSplit, onPickDep, toast }: Props) {
  const n = ix.by.get(id)!
  const [detail, setDetail] = useState<NodeDetail | null>(null)
  const code = isCodePlan(plan.meta)
  const [tabSet, setTab] = useState<'plan' | 'code' | 'handoff'>('plan')
  const tabs = sheetTabs(code)
  const tab = tabs.includes(tabSet) ? tabSet : 'plan'   // a plan with no repo has no Code or Send to workers tab
  const [title, setTitle] = useState(n.title)
  const [newAccept, setNewAccept] = useState('')
  const [desc, setDesc] = useState(n.desc)
  useEffect(() => { setTitle(n.title); setDesc(n.desc) }, [n.title, n.desc])
  useEffect(() => {
    let live = true
    setDetail(null)
    api.node(plan.path, id).then((d) => { if (live) setDetail(d) }).catch(() => {})
    return () => { live = false }
  }, [plan.path, id, plan.generated])

  const leaf = n.children.length === 0
  const human = HUMAN_KINDS.has(n.kind)
  const isQ = n.kind === 'decision' && leaf
  const owned = !!n.card && !!n.pipeline  // the factory has it (building, checking, reviewing or landed)
  const blocks = OPEN(n) ? unlocks(ix, id) : 0
  const ownNeeds = n.needs.map((t) => ({ t, id: resolveNeed(ix, t) }))
  const inherited = leaf ? (plan.leaf_deps[id] ?? []).filter((d) => !ownNeeds.some((x) => x.id && (ix.leavesOf.get(x.id) ?? [x.id]).includes(d))) : []
  const isCheck = isCheckNode(n)
  const checkRows = isCheck ? waitRows(ix, n, resolveNeed) : []
  const clashes = plan.conflicts.filter((c) => c.kind === 'hard' && (c.a === id || c.b === id))
  // a task of yours has one obvious button ("I did this, mark done") in the who panel; the status chips sit behind More
  const yoursToTick = leaf && OPEN(n) && !n.card && whoOf(n, code) === 'you' && !isQ
  const ticks = acceptResults(n.accept, n.pipeline?.verify?.criteria)
  const statusWord = isCheck ? checkStatusWord(n, checkRows) : nodeStatusWord(n, plan.meta.autonomy)
  const setField = (field: string, value: unknown, label: string, prev: unknown) =>
    edit(label, [{ op: 'set', node: id, field, value }], { instant: true, inverse: [{ op: 'set', node: id, field, value: prev ?? null }] })
  // an accept edit made here is our own, as the server counts it: move the commands this screen has seen so
  // it is not shown back as "the other person changed the commands" (leave the old list alone while a
  // change from someone else is still waiting to be looked at)
  const setAccept = (value: string[], label: string) => {
    setField('accept', value, label, n.accept)
    const kept = rememberedCommands(plan.path, id)
    if (kept !== null && commandChanges(kept, sheetCommands(n.accept, plan.meta)).length === 0) {
      rememberCommands(plan.path, id, sheetCommands(value, plan.meta))
    }
  }

  return (
    <motion.aside className="sheet" initial={{ x: 24, opacity: 0 }} animate={{ x: 0, opacity: 1 }} transition={{ duration: 0.18 }} data-testid="sheet">
      <header className="sh-head">
        <div className="sh-crumbs">
          {ix.ancestors(id).reverse().filter((a) => a !== plan.root).map((a) => (
            <button key={a} className="crumb" onClick={() => onSelect(a)}>{ix.title(a)}</button>
          ))}
        </div>
        <button className="tool" onClick={onClose} aria-label="Close"><X size={15} /></button>
      </header>
      <div className="sh-title">
        <Glyph s={n.eff} size={14} />
        <textarea className="title-input" rows={1} value={title} onChange={(e) => setTitle(e.target.value)} aria-label="Title"
          onBlur={() => { const v = title.trim(); if (v && v !== n.title) edit(`Renamed to “${v}”`, [{ op: 'rename', node: id, title: v }], { instant: true, inverse: [{ op: 'rename', node: id, title: n.title }] }); else setTitle(n.title) }}
          onKeyDown={(e) => { if (e.key === 'Enter') { e.preventDefault(); (e.target as HTMLTextAreaElement).blur() } }} />
      </div>
      <div className="sh-facts">
        <StatusTag s={n.eff} label={statusWord} />
        <p className="sh-reason" data-testid="sh-reason">{[
          approvedHold(n.pipeline) && OPEN(n) ? APPROVED_WHY : n.pipeline?.stage === 'stopped' ? (stopWhy(n.pipeline.reasons ?? []) && !n.card ? 'Why: ' + stopWhy(n.pipeline.reasons ?? []) : '') : '',
          n.need?.class === 'parked' ? 'Parked on purpose' : n.need?.class === 'agent' ? 'Your agent prepares it first' : n.need?.class === 'waiting' ? 'Waiting, nothing needed now' : '',
          human ? kindLabel(n.kind).replace(/^./, (c) => c.toUpperCase()) : '',
          n.eff === 'waiting' && !isCheck ? blockedByText(ix, n) : '',
          n.held ? heldText(ix, n) : '',
          blocks > 0 ? waitsOnThis(blocks) : '',
          n.critical && OPEN(n) ? 'holds up the finish' : '',
        ].filter(Boolean).join(' · ')}</p>
      </div>

      {leaf && <SheetShare plan={plan} id={id} accept={n.accept} onChanged={onChanged} />}
      {leaf && n.need && n.eff === 'blocked' && !n.card && <UnblockWhy n={n} ix={ix} onSelect={onSelect} />}
      {isCheck && <YourCheck plan={plan} ix={ix} n={n} rows={checkRows} onSelect={onSelect} toast={toast} onChanged={onChanged} />}
      {n.card && <WorkerBar plan={plan} id={id} toast={toast} onChanged={onChanged} />}
      {n.card && act && n.eff !== 'done' && (act.status === 'running' || n.pipeline?.stage === 'building' || n.pipeline?.stage === 'rework') && <LiveLog id={id} a={act} ix={ix} />}

      {!isCheck && tabs.length > 1 && <div className="tabs" role="tablist">
        {tabs.map((t) => (
          <button key={t} role="tab" aria-selected={tab === t} className={'tab' + (tab === t ? ' on' : '')} onClick={() => setTab(t)} data-testid={'tab-' + t}>
            {t === 'plan' ? (isQ ? 'Question' : 'Plan') : t === 'code' ? 'Code' : 'Send to workers'}
          </button>
        ))}
      </div>}

      <div className="sh-body">
        {(tab === 'plan' || isCheck) && <>
          {isQ && <Decision n={n} edit={edit} code={code} />}
          {!isCheck && <Section title="Done when" count={n.accept.length || undefined}>
            {!n.accept.length && leaf && !human && (code ? <p className="hint warn">No “done when” line yet. A worker can't tell when this is finished, so it can't be sent.</p> : <p className="hint">No “done when” line yet. Say what has to be true when this is done.</p>)}
            <ul className="accept">
              {n.accept.map((a, i) => (
                <li key={i} className={ticks[i] === true ? 'passed' : ticks[i] === false ? 'failed' : ''}>{ticks[i] === true ? <SquareCheck size={12} className="ck ok" aria-label="Checked: passed" /> : ticks[i] === false ? <SquareX size={12} className="ck bad" aria-label="Checked: failed" /> : <Square size={12} className="ck" />}<span>{code ? a : plainAccept(a)}</span>
                  <button className="x" aria-label="Remove" onClick={() => setAccept(n.accept.filter((_, j) => j !== i), 'Removed an acceptance line')}><X size={12} /></button></li>
              ))}
            </ul>
            <input className="add-line" placeholder={doneWhenPlaceholder(code)} value={newAccept} onChange={(e) => setNewAccept(e.target.value)} data-testid="add-accept"
              onKeyDown={(e) => { if (e.key === 'Enter' && newAccept.trim()) { setAccept([...n.accept, newAccept.trim()], 'Added an acceptance line'); setNewAccept('') } }} />
          </Section>}

          {!isCheck && (leaf && OPEN(n) && !n.card ? <WhoPanel plan={plan} ix={ix} n={n} edit={edit} onChanged={onChanged} /> : leaf && findingOf(n) ? <WhoPanel plan={plan} ix={ix} n={n} edit={edit} onChanged={onChanged} /> : null)}

          {leaf && !human && n.card && <Rounds path={plan.path} id={id} card={n.card} stamp={plan.generated} stage={n.pipeline?.stage} needsYou={!!ownerNeed(n, plan.meta.autonomy)} waiting={!!n.pipeline && !reviewerReading(n.pipeline)} />}
          <details className="more more-all" data-testid={isCheck ? 'plan-details' : isQ ? 'decision-details' : 'more-details'} open={!isQ && !owned && !isCheck && !yoursToTick}><summary>{isCheck ? 'Plan details' : 'More: status, owner, waits-for, notes'}</summary>
          {isCheck && <Section title="Done when" count={n.accept.length || undefined}>
            <ul className="accept">{n.accept.map((a, i) => <li key={i}><Square size={12} className="ck" /><span>{code ? a : plainAccept(a)}</span>
              <button className="x" aria-label="Remove" onClick={() => setAccept(n.accept.filter((_, j) => j !== i), 'Removed an acceptance line')}><X size={12} /></button></li>)}</ul>
          </Section>}
          <FoldIf on={false} label="Edit by hand: status, size, owner">
          {leaf && (
            <Section title="Status">
              {n.eff !== n.status && n.eff !== 'active' && !n.card && <p className="hint sh-status-note" data-testid="status-note">{statusHint(n, statusWord)}</p>}
              {owned && <p className="hint">{n.status === 'done' ? 'The factory marked this done when it landed.' : 'A worker has this. The factory marks it done when it lands; you don\u2019t need to set it.'} Changing it by hand overrides the factory.</p>}
              <div className="seg" role="radiogroup">
                {STATUSES.map((s) => (
                  <button key={s} role="radio" aria-checked={litStatus(n) === s} className={'seg-b' + (litStatus(n) === s ? ' on' : '')} title={statusLabel(s === 'active' ? 'active' : s)}
                    onClick={() => { if (n.status !== s) edit(`${n.title} → ${statusLabel(s)}`, [{ op: 'status', node: id, value: s }], { inverse: [n.status === 'idea' && !n.fields.status ? { op: 'set', node: id, field: 'status', value: null } : { op: 'status', node: id, value: n.status }] }) }}>
                    <Glyph s={s} size={10} />{s === 'active' ? 'running' : s}
                  </button>
                ))}
              </div>
              <div className="row gap">
                <label className="mini">Size
                  <select value={n.size} onChange={(e) => setField('size', e.target.value || null, `${n.title}: size ${e.target.value || 'cleared'}`, n.size)}>
                    <option value="">–</option>{SIZES.map((s) => <option key={s}>{s}</option>)}
                  </select>
                </label>
                <label className="mini">Kind
                  <select value={n.kind} onChange={(e) => setField('kind', e.target.value === 'task' ? null : e.target.value, `${n.title}: ${e.target.value}`, n.kind === 'task' ? null : n.kind)}>
                    {['task', 'decision', 'gate', 'milestone', 'risk', 'research'].map((k) => <option key={k} value={k}>{k === 'task' ? 'task' : kindLabel(k)}</option>)}
                  </select>
                </label>
                <label className="mini grow">Owner
                  <input defaultValue={n.owner} placeholder="anyone" onBlur={(e) => { const v = e.target.value.trim(); if (v !== n.owner) setField('owner', v || null, `${n.title}: owner ${v || 'cleared'}`, n.owner) }} />
                </label>
              </div>
            </Section>
          )}
          </FoldIf>

          <Section title="Waits for" action={<button className="link" onClick={onPickDep} data-testid="pick-dep"><Link2 size={13} /> Pick on map</button>}>
            {!ownNeeds.length && !inherited.length && <p className="hint">Nothing. It can start whenever it's picked up.</p>}
            <div className="chips">
              {ownNeeds.map(({ t, id: dep }) => (
                <span key={t} className={'chip dep' + (dep && !OPEN(ix.by.get(dep)!) ? ' met' : '')}>
                  {dep ? <><Glyph s={ix.by.get(dep)!.eff} size={10} /><button className="chip-t" onClick={() => onSelect(dep)}>{ix.title(dep)}</button></> : <span className="bad">{t} (not found)</span>}
                  <button className="x" aria-label="Remove dependency" onClick={() => dep && edit(`${n.title} no longer waits for ${ix.title(dep)}`, [{ op: 'unlink', from: id, to: dep }], { inverse: [{ op: 'link', from: id, to: dep }] })}><X size={11} /></button>
                </span>
              ))}
              {inherited.length > 3 && <span className="chip dep inherited met" title={inherited.map((d) => ix.title(d)).join('\n')}>
                {inherited.filter((d) => !OPEN(ix.by.get(d)!)).length} of {inherited.length} done<span className="via">via parent</span></span>}
              {inherited.length <= 3 && inherited.map((d) => (
                <span key={d} className={'chip dep inherited' + (!OPEN(ix.by.get(d)!) ? ' met' : '')} title="Inherited from a parent's waits-for">
                  <Glyph s={ix.by.get(d)!.eff} size={10} /><button className="chip-t" onClick={() => onSelect(d)}>{ix.title(d)}</button><span className="via">via parent</span>
                </span>
              ))}
            </div>
          </Section>

          <Section title={isQ ? 'Question text' : 'Notes'}>
            <textarea className="notes" rows={Math.min(8, Math.max(3, desc.split('\n').length + 1))} value={desc} placeholder={isQ ? 'The question you are asking, and the options' : notesPlaceholder(code)}
              onChange={(e) => setDesc(e.target.value)}
              onBlur={() => { if (desc.trim() !== n.desc.trim()) edit(`${n.title}: notes`, [{ op: 'desc', node: id, text: desc }], { instant: true, inverse: [{ op: 'desc', node: id, text: n.desc }] }) }} />
          </Section>

          {n.checks.filter((c) => code || !codeOnlyCheck(c.msg)).length > 0 && (
            <Section title="Worth fixing" count={n.checks.filter((c) => code || !codeOnlyCheck(c.msg)).length}>
              <ul className="checks">{n.checks.filter((c) => code || !codeOnlyCheck(c.msg)).map((c, i) => <li key={i} className={'sev-' + c.severity}>{plainCheck(c.msg)}{/^Size \w+ leaf|Large node/i.test(c.msg) && OPEN(n) && <button className="btn sm" onClick={onSplit} data-testid="split-it"><Scissors size={12} /> Split it</button>}</li>)}</ul>
            </Section>
          )}

          </details>
          <div className="sh-actions">
            {OPEN(n) && <button className="btn" onClick={onSplit} data-testid="split"><Scissors size={14} /> Break down</button>}
            {chatReady() && <button className="btn" data-testid="ask-agent" onClick={() => ask(prompts.node(n.title), id)}>
              <MessageSquare size={14} /> Ask {agentName()}
            </button>}
            <a className="btn ghost" href={obsidianUrl(n.file, plan.vault)} title={`${n.file}:${n.line}`}><ArrowUpRight size={14} /> Open in Obsidian</a>
          </div>
        </>}

        {!isCheck && tab === 'code' && <>
          <Section title="Owns" count={n.code.length || undefined}>
            {!n.code.length && <p className="hint">No files listed. Add them so clashes with parallel work can be worked out.</p>}
            <div className="files">
              {n.code.map((f) => (
                <div key={f} className={'file' + (n.live?.missing_anchors?.includes(f) ? ' missing' : '')}>
                  <FileCode2 size={13} /><span className="mono">{f}</span>
                  {n.live?.missing_anchors?.includes(f) && <span className="tag">not in repo yet</span>}
                  <button className="x" aria-label="Remove" onClick={() => setField('code', n.code.filter((x) => x !== f), `${n.title}: removed ${base(f)}`, n.code)}><X size={11} /></button>
                </div>
              ))}
            </div>
            <input className="add-line mono" placeholder="src/path/file.py, then Enter" onKeyDown={(e) => {
              const v = (e.target as HTMLInputElement).value.trim()
              if (e.key === 'Enter' && v) { setField('code', [...n.code, v], `${n.title}: owns ${base(v)}`, n.code); (e.target as HTMLInputElement).value = '' }
            }} />
          </Section>
          {clashes.length > 0 && (
            <Section title="Shares files with" count={clashes.length}>
              <ul className="clashes">
                {clashes.map((c) => { const o = c.a === id ? c.b : c.a; return (
                  <li key={o}><button className="chip-t" onClick={() => onSelect(o)}>{ix.title(o)}</button> <span className="dim">{statusLabel(ix.by.get(o)!.eff)}</span>
                    <div className="mono dim">{c.files.join(', ')}</div></li>) })}
              </ul>
              <p className="hint">These never go out in the same wave.</p>
            </Section>
          )}
          <Section title="Code that depends on it">
            {!detail ? <p className="hint">Reading the code graph…</p> : !detail.impact ? <p className="hint">No code graph for this repo yet, or no files listed.</p> : (
              <div className="impact">
                <div className="impact-row"><b className="num">{detail.impact.files.length}</b> files owned</div>
                {detail.impact.dependents.map((layer, i) => (
                  <details key={i} open={i === 0}><summary><b className="num">{layer.length}</b> {i === 0 ? 'call or import them directly' : `more, ${i + 1} steps away`}</summary>
                    <div className="mono flist">{layer.slice(0, 40).map((f) => <div key={f}>{f}</div>)}</div></details>
                ))}
                {Object.entries(detail.impact.symbols).map(([f, syms]) => syms.length ? (
                  <details key={f}><summary className="mono">{base(f)} <span className="dim">{syms.length} symbols</span></summary>
                    <div className="mono flist">{syms.map((s) => <div key={s.label + s.loc}>{s.label} <span className="dim">{s.loc}</span></div>)}</div></details>
                ) : null)}
              </div>
            )}
          </Section>
          {(n.card || n.branch || n.live?.code_moved) && (
            <Section title="Live">
              {n.live?.kanban && !n.live.kanban.missing && (
                <div className="live"><SquareKanban size={14} /><div><b>{n.card}</b> {n.live.kanban.status} · {n.live.kanban.assignee}<div className="dim">{n.live.kanban.last_run?.summary || n.live.kanban.board}</div></div></div>
              )}
              {n.live?.git && <div className="live"><GitBranch size={14} /><div><b className="mono">{n.branch}</b> {n.live.git.exists ? (n.live.git.merged ? 'merged' : `${n.live.git.ahead} ahead, ${n.live.git.behind} behind`) : 'not created yet'}<div className="dim mono">{n.live.git.last}</div></div></div>}
              {n.live?.drift && !n.pipeline && <p className="hint warn">{n.live.drift}</p>}
              {n.live?.code_moved?.map((c) => <div key={c} className="mono dim sm">{c}</div>)}
            </Section>
          )}
        </>}

        {!isCheck && tab === 'handoff' && <Handoff plan={plan} ix={ix} id={id} toast={toast} />}
      </div>
    </motion.aside>
  )
}

/** The shared plan's Take or Hand back on one task's sheet: one line saying who has it and since when, the
 *  commands Take will run (shown before you confirm), and before and after with "Looks fine" when the
 *  commands changed since this screen last saw them. Nothing for a plan that isn't shared or for a task the
 *  board does not list. The board is asked again on the plan's stamp and on a timer while the page is
 *  visible, so when the other person takes the task the line and the button follow without a reload; a
 *  click sent a moment before gets the server's plain sentence and asks for the board again. */
function SheetShare({ plan, id, accept, onChanged }: { plan: PlanView; id: string; accept: string[]; onChanged: () => void }) {
  const [board, setBoard] = useState<TogetherBoard | null>(null)
  const [seen, setSeen] = useState<string[] | null>(null)
  const [confirming, setConfirming] = useState(false)
  const [busy, setBusy] = useState<'' | 'take' | 'hand-back' | 'looks'>('')
  const [error, setError] = useState('')

  const refresh = () => fetchBoard(plan.path).then((b) => setBoard(b)).catch(() => { /* stay as we were */ })

  // another task or plan: forget the notice and the pending confirm (the plan's own stamp moving must not
  // clear the sentence a refused click just showed)
  useEffect(() => { setError(''); setConfirming(false); setSeen(null) }, [plan.path, id])

  useEffect(() => {
    let live = true
    const load = () => {
      fetchBoard(plan.path).then((b) => { if (live) setBoard(b) }).catch(() => { /* stay as we were */ })
    }
    load()
    const stop = startPolling(load, () => document.visibilityState === 'visible')
    return () => { live = false; stop() }
  }, [plan.path, plan.generated, id])

  const current = sheetCommands(accept, plan.meta)
  const currentKey = current.join('\n')
  const share = sheetShare(board, id)
  const mine = share?.state === 'mine'
  useEffect(() => {
    if (!mine) { setSeen(null); return }
    const kept = rememberedCommands(plan.path, id)
    if (kept !== null) { setSeen(kept); return }
    // taken on this machine before the sheet kept the list (from the command line, say): start from what
    // the plan says now, so a later change is still shown before and after
    rememberCommands(plan.path, id, current)
    setSeen(current)
    // `currentKey` stands for `current`: a new array each render must not re-run this
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [mine, plan.path, id, currentKey])

  if (!share) return null
  const changes = mine && seen !== null ? commandChanges(seen, current) : []
  const act = async (kind: 'take' | 'hand-back') => {
    setBusy(kind); setError('')
    try {
      if (kind === 'take') {
        const r = await takeTask(plan.path, id)
        setSeen(r.commands)
      } else {
        await handBackTask(plan.path, id)
        forgetCommands(plan.path, id)
        setSeen(null)
      }
      setConfirming(false)
      await refresh()
      onChanged()
    } catch (e) {
      // the other person may have taken it a moment before, or GitHub is away: show the server's plain
      // sentence and ask for the board again so the line and the button follow what is true now
      setError((e as Error).message || 'The server did not answer.')
      setConfirming(false)
      await refresh()
      onChanged()
    }
    setBusy('')
  }
  const looksFine = async () => {
    setBusy('looks'); setError('')
    try {
      const cmds = await commandsSeen(plan.path, id)
      const after = cmds.length ? cmds : current
      rememberCommands(plan.path, id, after)
      setSeen(after)
    } catch (e) {
      setError((e as Error).message || 'The server did not answer.')
    }
    setBusy('')
  }
  return (
    <div data-testid="sheet-share" style={{ display: 'flex', flexDirection: 'column', gap: 6, margin: '4px 0 8px' }}>
      <div style={{ display: 'flex', alignItems: 'center', gap: 8, minWidth: 0 }}>
        <p data-testid="sheet-share-line" style={{ flex: '1 1 auto', minWidth: 0, margin: 0, overflowWrap: 'anywhere' }}>{share.line}</p>
        {share.button && !confirming && (
          <button type="button" className={'btn sm' + (share.action === 'take' ? ' primary' : '')}
            style={{ flex: 'none' }} disabled={share.disabled || busy !== ''} data-testid={'sheet-' + share.action}
            onClick={() => { if (share.action === 'take') setConfirming(true); else void act('hand-back') }}>
            {busy === 'take' ? 'Taking…' : busy === 'hand-back' ? 'Handing back…' : share.button}
          </button>
        )}
      </div>
      {share.suggested && <p className="hint" data-testid="sheet-share-suggested">{share.suggested}</p>}
      {share.offline && <p className="hint warn" role="status" data-testid="sheet-share-offline">{share.offlineLine}</p>}
      {error && <p className="hint warn" role="status" data-testid="sheet-share-error">{error}</p>}
      {confirming && share.action === 'take' && (
        <div className="sendback" data-testid="sheet-confirm">
          <p className="si-lead">This task will run these commands:</p>
          {current.length > 0
            ? <ul className="list" data-testid="sheet-confirm-commands" style={{ margin: 0 }}>
                {current.map((c, i) => <li key={i} className="mono" style={{ overflowWrap: 'anywhere' }}>{c}</li>)}
              </ul>
            : <p className="hint" data-testid="sheet-confirm-commands">This task runs no commands.</p>}
          <div className="row gap">
            <button type="button" className="btn sm primary" data-testid="sheet-confirm-go" disabled={busy !== ''}
              onClick={() => void act('take')}>{busy === 'take' ? 'Taking…' : 'Confirm and take'}</button>
            <button type="button" className="btn sm ghost" data-testid="sheet-confirm-cancel" disabled={busy !== ''}
              onClick={() => setConfirming(false)}>Cancel</button>
          </div>
        </div>
      )}
      {changes.length > 0 && (
        <div className="sendback" data-testid="sheet-commands-changed">
          <p className="si-lead">The other person changed the commands this task runs. Look at them before sending it.</p>
          <ul className="list" data-testid="sheet-command-changes" style={{ margin: 0 }}>
            {changes.map((c, i) => (
              <li key={i} style={{ overflowWrap: 'anywhere' }}>
                {c.before && <div className="mono dim" data-testid="sheet-change-before">Before: {c.before}</div>}
                {c.after && <div className="mono" data-testid="sheet-change-after">After: {c.after}</div>}
              </li>
            ))}
          </ul>
          <div className="row gap">
            <button type="button" className="btn sm primary" data-testid="sheet-looks-fine" disabled={busy !== ''}
              onClick={() => void looksFine()}>{busy === 'looks' ? 'Saving…' : 'Looks fine'}</button>
          </div>
        </div>
      )}
    </div>
  )
}

/** Wraps its children in a collapsed “Details” fold when `on`, else renders them as they are. */
function FoldIf({ on, label, children }: { on: boolean; label: string; children: React.ReactNode }) {
  if (!on) return <>{children}</>
  return <details className="more" data-testid={label.startsWith('Details') ? 'decision-details' : 'manual-details'}><summary>{label}</summary>{children}</details>
}

export function CopyBrief({ text }: { text: string }) {
  const [ok, setOk] = useState(false)
  return <button className="btn" onClick={() => { void copyText(text); setOk(true); setTimeout(() => setOk(false), 1300) }}><Copy size={14} /> {ok ? 'Copied' : 'Copy brief'}</button>
}

export { Markdown }

/** What the Kanban worker is doing with this task, and the one action that moves it on. */
function WorkerBar({ plan, id, toast, onChanged }: { plan: PlanView; id: string; toast: Props['toast']; onChanged: () => void }) {
  const n = plan.nodes.find((x) => x.id === id)!
  const k = n.live?.kanban
  const p = n.pipeline
  const [busy, setBusy] = useState(false)
  const [diff, setDiff] = useState<Awaited<ReturnType<typeof api.changes>> | null>(null)
  // The last two stops the factory raised for this card (the journal has one `factory.raised` per stop). The newest
  // one is the question in full (the pipeline clips it at 140, the journal at 300) — but only when it belongs to
  // the stop the card is in now: stops the factory never journals (a round cap, checks failed, a failed landing,
  // a policy stop) leave the last `factory.raised` stale, and an old, already-answered question must not be asked
  // again. When the last two shared stops match, a bare Start warns it will likely stop again.
  const [stopRs, setStopRs] = useState<string[]>([])
  useEffect(() => {
    let live = true
    if (p?.stage !== 'stopped') { setStopRs([]); return }
    stopReasons(plan.path, n.id, n.card ?? '').then((rs) => { if (live) setStopRs(rs) }).catch(() => { if (live) setStopRs([]) })
    return () => { live = false }
  }, [plan.path, n.id, n.card, p?.stage])
  const newestStop = stopRs[stopRs.length - 1] ?? ''
  const stopIsNow = newestStop !== '' && stopIsCurrent(n.pipeline?.reasons, newestStop)
  const repeat = stopIsNow && stopRs.length === 2 && sameStopReason(stopRs[0], stopRs[1])
  const stopQ = stopQuestion(stopIsNow ? [newestStop] : n.pipeline?.reasons) || stopQuestion(n.pipeline?.reasons)
  if (!k && p && p.stage !== 'planned') return <div className="worker" data-testid="worker"><Verification p={p} /></div>
  if (!k || k.missing) return <div className="worker"><span className="dim">Ticket {n.card} isn't on any work board any more.</span></div>
  const summary = k.last_run?.summary || k.result
  const doneByWorker = !!n.live?.worker_done || k.status === 'review' || (!!p && ['verifying', 'reviewing', 'stopped'].includes(p.stage))
  const need = ownerNeed(n, plan.meta.autonomy)
  const failed = k.status === 'blocked' && !!k.last_run && /crash|fail|timed|gave|error/i.test(`${k.last_run.outcome ?? ''} ${k.last_run.status ?? ''}`)
  const run = async (f: () => Promise<unknown>) => { setBusy(true); try { await f() } catch (e) { toast({ kind: 'error', title: 'Failed', body: (e as Error).message }) } setBusy(false) }
  return (
    <div className={'worker w-' + (failed ? 'failed' : k.status)} data-testid="worker">
      <div className="w-line">
        <span className="w-dot" />
        <span className="w-state">{need?.kind === 'stop' && n.status !== 'done' ? 'Stopped: needs you' : need && p ? (need.kind === 'stop' ? 'Stopped' : approvedHold(p) ? APPROVED_WAIT : 'Over to you') : failed ? 'Worker failed' : p?.stage === 'verifying' ? 'Checking the work' : p?.stage === 'landed' ? 'Landed' : p?.stage === 'queued' ? 'Waiting for a free worker' : p?.stage === 'reviewing' && !need ? (reviewerReading(p) ? 'A reviewer is reading it' : 'Waiting for a reviewer') : p?.stage === 'rework' ? 'Second try: worker running' : k.status === 'blocked' && !doneByWorker ? 'Queued on ' + k.board + ' (paused)' : k.status === 'running' ? 'Worker running' : doneByWorker && n.status !== 'done' ? 'Ready for your look' : k.status === 'done' ? 'Ticket done' : 'Ticket ' + k.status}</span>
        <span className="grow" />
        {k.status === 'blocked' && <button className="btn sm primary" disabled={busy} data-testid="start-card" title={failed && !repeat ? 'Run it again' : 'Let a worker pick it up'}
          onClick={() => run(async () => { const r = await api.start([n.card]); toast({ kind: r.started.length ? 'info' : 'error', title: r.started.length ? 'Started' : 'Not started', body: r.started.length ? (repeat ? 'It stopped for this same reason before — it will likely stop again. Answer the question, or change what it is asked to do.' : 'A worker picks it up on the next dispatcher tick.') : r.skipped.map((s) => s.why).concat(r.errors.map((e) => e.error)).join('\n') }) })}>{repeat ? 'Start anyway' : failed ? 'Retry' : 'Start'}</button>}
        {!(need && p) && (doneByWorker || k.status === 'running') && n.status !== 'done' && <button className="btn sm" onClick={() => run(async () => setDiff(await api.changes(plan.path, id)))} data-testid="show-changes">Changes</button>}
        {!(need && p) && doneByWorker && n.status !== 'done' && p?.stage !== 'verifying' && (!p || plan.meta.autonomy !== 'auto') && <button className="btn sm primary" disabled={busy} data-testid="accept"
          onClick={() => run(async () => { const r = await api.accept(plan.path, id); const c = r.commit; toast({ kind: 'effects', title: `Accepted “${n.title}”`, body: typeof c === 'string' ? `Committed ${c}.` : c ? 'Marked done, commit failed: ' + c.error : 'Marked done.', effects: r.effects }) })}>Accept</button>}
      </div>
      {need && p && need.kind === 'stop' && <StopQuestion plan={plan} n={n} q={stopQ} toast={toast} onChanged={onChanged} />}
      {need && p && need.kind !== 'stop' && manualLines(n, legacyManual(plan)).length > 0 && (
        <div className="w-yours">
          <p className="si-lead">Built, checked and reviewed. One thing only you can check:</p>
          <ul className="si-todo">{manualLines(n, legacyManual(plan)).map((m, i) => <li key={i}>{m}</li>)}</ul>
          <Shots plan={plan} shots={p.shots} />
          <TryIt plan={plan} phone={wantsPhone(manualLines(n, legacyManual(plan)))} />
        </div>
      )}
      {need && p && <OwnerActions plan={plan} n={n} stop={need.kind === 'stop'} toast={toast} onChanged={onChanged} tryFirst={need.kind !== 'stop' && manualLines(n, legacyManual(plan)).length > 0 && !!tryUrl(plan)} />}
      {p && p.stage !== 'planned' && p.stage !== 'queued' ? <details className="more" open><summary>What the checks and the reviewer found</summary><Verification p={p} hideReasons={need?.kind === 'stop' && !!stopQ} /></details> : summary && <div className="w-sum">{summary}</div>}
      {diff && (
        <Modal title={`Changes for “${n.title}”`} onClose={() => setDiff(null)} wide testid="changes-modal">
          {!diff.files.length ? <p className="hint">{diff.note || 'No uncommitted changes in the files this task owns.'}</p> : (
            <><p className="hint">{diff.files.map((f) => `${f.file} (${f.state})`).join(' · ')}</p><Diff diff={diff.diff} open /></>
          )}
        </Modal>
      )}
    </div>
  )
}

/** A line of evidence or steps: plain text, with `code`, [label](url) and bare links made clickable. */
function Rich({ text }: { text: string }) {
  return <>{richParts(text).map((p, i) => p.href
    ? <a key={i} href={p.href} target="_blank" rel="noreferrer">{p.t}</a>
    : p.code ? <code key={i}>{p.t}</code> : <span key={i}>{p.t}</span>)}</>
}

/** A check card: why it matters, what is already done, what you do, then the two answers. The plan-editing fields
 *  (status, kind, owner) live in the sheet's collapsed “Plan details”, never above this. "Not yet" keeps the check
 *  open and writes the owner's note into the task, so a failed check has somewhere to go. */
export function YourCheck({ plan, n, rows, onSelect, toast, onChanged }: { plan: PlanView; ix: Index; n: PNode; rows: NeedRow[]; onSelect: (id: string) => void; toast: (t: Omit<ToastItem, 'id'>) => void; onChanged: () => void }) {
  const [note, setNote] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const t = checkText(n, legacyManual(plan))
  const url = tryUrl(plan)
  const notReady = n.eff === 'waiting' || rows.some((r) => !r.done)
  // `turn:: agent` / `turn:: waiting`: the card's own steps say “nothing yet”, so the buttons step back
  const notTurn = n.need?.class === 'agent' ? 'Your agent’s turn first: it prepares the steps above, then this comes to you.' : n.need?.class === 'waiting' ? 'Not yet: this waits on a date or a choice you have not made. Nothing is needed from you now.' : ''
  const notYet = async () => {
    const text = (note ?? '').trim()
    if (!text) return
    setBusy(true)
    try {
      const stamp = new Date().toISOString().slice(0, 10)
      const desc = (n.desc.trim() ? n.desc.trim() + '\n\n' : '') + `${stamp} Not yet (your check): ${text}`
      await api.apply(plan.path, [{ op: 'desc', node: n.id, text: desc }, { op: 'status', node: n.id, value: 'next' }], plan.base, false)
      toast({ kind: 'info', title: `Noted on “${n.title}”`, body: 'It stays open with your note on it.' })
      setNote(null); onChanged()
    } catch (e) { toast({ kind: 'error', title: 'Could not save', body: (e as Error).message }) }
    setBusy(false)
  }
  if (n.eff === 'done') return (
    <div className="worker yours cc" data-testid="your-check">
      <div className="w-line"><span className="w-state">You checked this</span><span className="grow" /><button className="btn sm ghost" onClick={() => void setCheckDone(plan, n, false, toast, onChanged)}>Reopen</button></div>
      {t.why && <p className="cc-why" data-testid="cc-why"><Rich text={t.why} /></p>}
    </div>
  )
  return (
    <div className="worker yours cc" data-testid="your-check">
      <section className="cc-block" data-testid="cc-why">
        <h3>Why this matters</h3>
        {t.why ? <p><Rich text={t.why} /></p> : <p className="dim">Nobody wrote down why yet.</p>}
      </section>
      <section className="cc-block" data-testid="cc-done">
        <h3>Already done</h3>
        {t.hasPrep
          ? <ul>{t.prepared.map((l, i) => <li key={i}><Rich text={l} /></li>)}</ul>
          : <p className="cc-none" data-testid="cc-unprepared">{NOT_PREPARED}</p>}
        {rows.length > 0 && <h4 className="cc-sub">Earlier work this waits on</h4>}
        {rows.length > 0 && (
          <ul className="cc-waits" data-testid="cc-waits" aria-label="Earlier work this check waits on">
            {rows.map((r) => (
              <li key={r.token} className={r.done ? 'done' : 'open'} data-testid={'cc-wait-' + (r.id ?? r.token)}>
                <span className="cc-tick" aria-hidden>{r.done ? '\u2713' : '\u25CB'}</span>
                {r.id ? <button className="inline-node" onClick={() => onSelect(r.id!)}>{r.title}</button> : <span>{r.title}</span>}
                <span className="cc-state">{r.done ? 'done' : 'not done yet'}</span>
              </li>
            ))}
          </ul>
        )}
      </section>
      <section className="cc-block" data-testid="cc-do">
        <h3>What you do</h3>
        {t.youDo.length === 0
          ? <p className="dim">{NOT_PREPARED}</p>
          : t.youDo.length === 1 ? <p><Rich text={t.youDo[0]} /></p> : <ol>{t.youDo.map((l, i) => <li key={i}><Rich text={l.replace(/^\d+[.)]\s+/, '')} /></li>)}</ol>}
        {t.youDoFromAccept && !t.hasPrep && t.youDo.length > 0 && <p className="hint">This is the plan’s own wording for the check.</p>}
      </section>
      {notReady
        ? <p className="hint" data-testid="your-check-how">Not yours yet: the earlier work above has to finish first.</p>
        : notTurn ? <>
          <p className="hint" data-testid="your-check-how">{notTurn}</p>
          <div className="si-act"><button className="btn sm ghost" data-testid="check-done" onClick={() => void setCheckDone(plan, n, true, toast, onChanged)}>Mark it done anyway</button></div>
        </> : <>
          <p className="hint" data-testid="your-check-how">{url ? 'Try it, then say whether it works.' : 'Check it, then say what you found.'}</p>
          <div className="si-act"><TryIt plan={plan} phone={wantsPhone([n.title, n.desc, ...n.accept])} />
            <button className="btn sm primary" data-testid="check-done" onClick={() => void setCheckDone(plan, n, true, toast, onChanged)}>Done, it works</button>
            <button className="btn sm" data-testid="check-not-yet" onClick={() => setNote((x) => (x === null ? '' : null))}>Not yet</button>
          </div>
        </>}
      {note !== null && (
        <div className="sendback">
          <textarea className="notes" rows={3} autoFocus value={note} onChange={(e) => setNote(e.target.value)} data-testid="check-note"
            placeholder="What's not right yet? e.g. the levels are too easy" />
          <div className="row gap">
            <button className="btn sm primary" disabled={busy || !note.trim()} data-testid="check-note-go" onClick={() => void notYet()}>Save note</button>
            <button className="btn sm ghost" onClick={() => setNote(null)}>Cancel</button>
          </div>
        </div>
      )}
    </div>
  )
}

/** A stopped card's question and your answer: the stop reason in plain words, whole (the first 1500 chars, the rest behind
 *  'More'), your answer in a textarea, and the button that sends it back with your words (a stopped card starts
 *  again; a triage card takes the answer and waits to be promoted in Kanban). `q` is the question in full — the
 *  newest journal reason when one is on file (300 chars), else the pipeline's (140). Rendered as text, never as
 *  HTML — a reason with markdown fences stays plain. No stop reason — no box: a card that didn't ask anything has
 *  nothing to answer. */
function StopQuestion({ plan, n, q, toast, onChanged }: { plan: PlanView; n: PNode; q: string; toast: Props['toast']; onChanged: () => void }) {
  const [answer, setAnswer] = useState('')
  const [more, setMore] = useState(false)
  const [busy, setBusy] = useState(false)
  const full = q
  const short = stopQuestionShort(full)
  const run = async (f: () => Promise<unknown>) => {
    setBusy(true)
    try { await f() } finally { setBusy(false) }
  }
  if (!full) return null
  return (
    <div className="w-yours" data-testid="stop-question">
      <p className="si-lead stop-full" data-testid="stop-question-text">{more ? full : short}</p>
      {full.length > 1500 && <button className="link" data-testid="stop-question-more" onClick={() => setMore((m) => !m)}>{more ? 'Less' : 'More'}</button>}
      <div className="sendback">
        <textarea className="notes" rows={3} value={answer} onChange={(e) => setAnswer(e.target.value)} data-testid="stop-answer"
          placeholder="Your answer, in plain words" />
        <div className="row gap">
          <button className="btn sm primary" disabled={busy || !answer.trim()} data-testid="stop-answer-go"
            onClick={() => run(async () => {
              const r = await api.sendBack(plan.path, n.id, answer.trim())
              if (!r) { toast({ kind: 'error', title: `Couldn't answer “${n.title}”`, body: 'This server can’t take answers.' }); return }
              if (r.ok) {
                if (r.needs_promote) toast({ kind: 'warn', title: `Answered “${n.title}”`, body: 'The answer is on the card; promote it in Kanban and it starts again with your answer.' })
                else toast({ kind: 'info', title: `Answered “${n.title}”`, body: 'Sent back with your answer; the card starts again.' })
                setAnswer('')
                setMore(false)
                onChanged()
              } else toast({ kind: 'error', title: `Couldn't answer “${n.title}”`, body: (r.errors ?? []).join('\n') || 'The server said no.' })
            })}>Answer</button>
        </div>
      </div>
    </div>
  )
}
