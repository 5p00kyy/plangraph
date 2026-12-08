import { useLayoutEffect, useEffect, useRef, useState } from 'react'
import { AnimatePresence, motion } from 'motion/react'
import { Brain, Check, Copy, ExternalLink, FileCode2, FlaskConical, MessageSquare, Search, SquareTerminal, X } from 'lucide-react'
import { api } from '../api'
import { copyText } from '../util'
import { checksWord, minutesWord, outcomeWord, restarted, roundTitle, steps, type LaneRound } from '../rounds'
import type { Index } from '../graph'
import type { Stage, WorkerActivity, WorkerStep } from '../types'

const icon = (s: WorkerStep) => {
  if (s.kind === 'think') return <Brain size={12} />
  if (s.kind === 'say') return <MessageSquare size={12} />
  if (s.result) return <FlaskConical size={12} />
  if (s.tool === 'terminal') return <SquareTerminal size={12} />
  if (s.tool === 'search_files') return <Search size={12} />
  return <FileCode2 size={12} />
}

function elapsed(from: number | null, now: number) {
  if (!from) return ''
  const s = Math.max(0, Math.round(now - from))
  return s < 60 ? `${s}s` : `${Math.floor(s / 60)}m ${String(s % 60).padStart(2, '0')}s`
}

/** One lane per worker: what it's thinking, the commands it runs, the files it writes, its test results. */
export default function Workroom({ acts, ix, onSelect, onClose, sendCount, onSend }: {
  acts: Record<string, WorkerActivity>; ix: Index; onSelect: (id: string) => void; onClose: () => void
  sendCount: number; onSend: () => void
}) {
  const [now, setNow] = useState(Date.now() / 1000)
  useEffect(() => { const t = setInterval(() => setNow(Date.now() / 1000), 1000); return () => clearInterval(t) }, [])
  const ids = Object.keys(acts).sort((a, b) => order(acts[a]) - order(acts[b]))
  return (
    <motion.section className="workroom" initial={{ y: 30, opacity: 0 }} animate={{ y: 0, opacity: 1 }} exit={{ y: 30, opacity: 0 }}
      transition={{ duration: 0.2 }} data-testid="workroom">
      <header className="wr-head">
        <b>Workroom</b><span className="dim">{ids.length ? `${ids.filter((i) => acts[i].status === 'running').length} at work · live from each worker` : 'no workers yet'}</span>
        <span className="grow" /><button className="tool" onClick={onClose} aria-label="Close"><X size={14} /></button>
      </header>
      <div className="wr-lanes">
        {!ids.length && (
          <div className="wr-empty" data-testid="workroom-empty">
            <p>Workers appear here when you send a task. You'll see each file they read and each test they run, live.</p>
            {sendCount > 0
              ? <button className="btn primary" onClick={onSend} data-testid="workroom-send">Send {sendCount} ready task{sendCount === 1 ? '' : 's'} to workers</button>
              : <span className="dim">Nothing is ready to send yet.</span>}
          </div>
        )}
        {ids.map((id) => <Lane key={id} id={id} a={acts[id]} ix={ix} now={now} onSelect={onSelect} />)}
      </div>
    </motion.section>
  )
}

const order = (a: WorkerActivity) => ({ running: 0, review: 1, done: 2, blocked: 3 } as Record<string, number>)[a.status] ?? 4

function Lane({ id, a, ix, now, onSelect }: { id: string; a: WorkerActivity; ix: Index; now: number; onSelect: (id: string) => void }) {
  const log = useRef<HTMLDivElement>(null)
  const steps = a.steps ?? []
  const last = steps[steps.length - 1]
  // stay on the newest line unless you've scrolled up to read
  const pinned = useRef(true)
  useEffect(() => {
    const el = log.current
    if (!el) return
    const onScroll = () => { pinned.current = el.scrollHeight - el.scrollTop - el.clientHeight < 40 }
    el.addEventListener('scroll', onScroll, { passive: true })
    return () => el.removeEventListener('scroll', onScroll)
  }, [])
  useLayoutEffect(() => {
    const el = log.current
    if (el && pinned.current) el.scrollTop = el.scrollHeight
  }, [steps.length, last?.t, last?.text])
  const repo = (ix.plan.meta.repo ?? '').replace(/\/$/, '') + '/'
  const short = (t: string) => (repo.length > 1 ? t.split(repo).join('') : t).replace(/\/root\/\.hermes\/profiles\/[^/]+\/cache\/scratch\//g, 'scratch/')
  const files = [...new Set(steps.filter((s) => /^(writing|editing) /.test(s.text)).map((s) => short(s.text.replace(/^(writing|editing) /, ''))))]
  const tests = steps.filter((s) => s.result)
  const lastTest = tests[tests.length - 1]
  const running = a.status === 'running'
  const quiet = running && a.last ? now - a.last : 0
  return (
    <div className={'lane l-' + a.status} data-testid={'lane-' + id}>
      <div className="ln-head" onClick={() => onSelect(id)} role="button">
        <Avatar status={a.status} seed={a.card} busy={running && quiet < 20} />
        <div className="ln-title">
          <b>{ix.by.get(id)?.title ?? id}</b>
          <span className="dim mono">{a.card} · {(a.model ?? '').replace('my-model-', '')} · {a.tools} tools</span>
        </div>
        <span className="ln-time num">{elapsed(a.started, a.status === 'running' ? now : (a.last ?? now))}</span>
      </div>
      <div className="ln-now">
        {running ? (quiet > 25 ? <span className="dim">thinking… ({Math.round(quiet)}s since last step)</span>
          : last ? <motion.span key={steps.length} initial={{ opacity: 0, x: -6 }} animate={{ opacity: 1, x: 0 }}>{last.kind === 'think' ? 'thinking: ' : ''}{short(last.text)}</motion.span> : 'starting…')
          : finishedText(ix.by.get(id)?.pipeline?.stage, a.status)}
      </div>
      <div className="ln-chips">
        {files.map((f) => <span key={f} className="pill mono">{f}</span>)}
        {lastTest && <span className={'pill ' + (lastTest.ok ? 'pass' : 'fail')}>{lastTest.result}</span>}
      </div>
      <div className="ln-log" ref={log}>
        <AnimatePresence initial={false}>
          {steps.slice(-30).map((s, i) => (
            <motion.div key={s.t + ':' + i + ':' + s.text.slice(0, 20)} className={'st st-' + s.kind + (s.result ? (s.ok ? ' ok' : ' bad') : '')}
              initial={{ opacity: 0 }} animate={{ opacity: 1 }} transition={{ duration: 0.18 }}>
              <span className="st-i">{icon(s)}</span>
              <span className="st-t">{short(s.text)}{s.result && <b> → {s.result}</b>}</span>
            </motion.div>
          ))}
        </AnimatePresence>
      </div>
    </div>
  )
}

/** A small generated mark per worker, so you can tell them apart; it pulses while the worker is busy. */
export function Avatar({ status, seed, busy, size = 30 }: { status: string; seed: string; busy?: boolean; size?: number }) {
  let h = 0
  for (const c of seed) h = (h * 31 + c.charCodeAt(0)) >>> 0
  const cells = Array.from({ length: 9 }, (_, i) => (h >> i) & 1)
  return (
    <span className={'avatar a-' + status + (busy ? ' busy' : '')} style={{ width: size, height: size }}>
      <svg viewBox="0 0 3 3" width={size * 0.56} height={size * 0.56}>
        {cells.map((on, i) => on || i === 4 ? <rect key={i} x={i % 3} y={Math.floor(i / 3)} width="1" height="1" rx=".2" /> : null)}
      </svg>
    </span>
  )
}

/** What a worker's lane says once the worker has stopped: follow the factory, not a fixed "your look". */
function finishedText(stage: string | undefined, status: string): string {
  switch (stage) {
    case 'verifying': return 'finished · checks running'
    case 'reviewing': return 'finished · a reviewer is reading it'
    case 'rework': case 'queued': return 'finished · sent back for a second try'
    case 'landed': return 'finished · landed'
    case 'stopped': return 'finished · stopped, needs you'
  }
  return status === 'blocked' ? 'stopped, waiting for you' : 'finished'
}


/** One worker's live trace, for the task sheet: what it is doing now, the files it touched, its last test, the step log. */
export function LiveLog({ id, a, ix }: { id: string; a: WorkerActivity; ix: Index }) {
  const [now, setNow] = useState(Date.now() / 1000)
  useEffect(() => { if (a.status !== 'running') return; const t = setInterval(() => setNow(Date.now() / 1000), 1000); return () => clearInterval(t) }, [a.status])
  return <div className="livelog"><Lane id={id} a={a} ix={ix} now={now} onSelect={() => {}} /></div>
}


const ACTIONS: Record<string, string> = { accept: 'accepted it', changes: 'sent it back', reject: 'rejected it', stop: 'stopped it' }
const stamp = (t: number) => new Date(t * 1000).toLocaleString([], { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' })

/** The task's timeline: every round the Kanban card went through (built, reviewed, changes asked, approved), then a way to the raw card. */
export function Rounds({ path, id, card, stamp: gen, stage, needsYou = false, waiting = false }: { path: string; id: string; card: string; stamp: number; stage?: Stage; needsYou?: boolean; waiting?: boolean }) {
  const [rounds, setRounds] = useState<LaneRound[] | null>(null)
  useEffect(() => {
    let live = true
    api.timeline(path, id).then((r) => { if (live) setRounds(Array.isArray(r) ? (r as LaneRound[]) : null) })
    return () => { live = false }
  }, [path, id, gen])
  if (!rounds) return null
  const link = rounds.find((r) => r.kanban)?.kanban
  return (
    <section className="rounds" data-testid="rounds" aria-label="Rounds">
      <h3 className="rd-h">Rounds <span className="dim">{rounds.length ? `· ${rounds.length}` : ''}</span></h3>
      {!rounds.length && <p className="hint rd-none">Nothing has run on this card yet.</p>}
      <ol className="rd-list">{rounds.map((r, i) => <RoundItem key={r.card + ':' + i} r={r} n={i + 1} later={i < rounds.length - 1} stage={i === rounds.length - 1 ? stage : undefined} needsYou={needsYou} waiting={waiting} />)}</ol>
      <CardLink card={card} link={link} />
    </section>
  )
}

function RoundItem({ r, n, later, stage, needsYou, waiting }: { r: LaneRound; n: number; later: boolean; stage?: Stage; needsYou: boolean; waiting: boolean }) {
  const ck = checksWord(r)
  const notes = r.comments.length + r.attachments.length
  return (
    <li className={'rd-round o-' + (restarted(r, later) ? 'restarted' : r.outcome.replace(' ', '-'))} data-testid={'rd-round-' + n}>
      <i className="hx-dot" aria-hidden />
      <div className="rd-top"><b>{roundTitle(r, n)}</b><span className="rd-out">{outcomeWord(r, later, stage, needsYou)}</span></div>
      {r.by === 'owner' && r.note && <p className="rd-asked"><span className="dim">You asked: </span>{r.note.replace(/\s+/g, ' ').slice(0, 300)}</p>}
      <ul className="rd-steps">
        {steps(r, later, stage, waiting).map((s) => (
          <li key={s.key} className={'rd-step t-' + s.tone + ' w-' + s.who}>
            <span className="rd-label">{s.label}{s.minutes != null && <span className="dim"> · {minutesWord(s.minutes)}</span>}</span>
            {s.text && <span className="rd-text">{s.text}</span>}
          </li>
        ))}
      </ul>
      {r.built.rate_limited_minutes >= 1 && <p className="rd-meta dim">waited {minutesWord(r.built.rate_limited_minutes)} on rate limits</p>}
      {(r.looked.line || r.looked.shots.length > 0) && <p className="rd-meta"><span className="dim">Looked: </span>{r.looked.shots.length ? r.looked.shots.map((x) => x.split('/').pop()).join(', ') : r.looked.line.slice(0, 160)}</p>}
      {ck && <p className={'rd-meta ' + (ck.ok ? 'good' : 'bad')}>{ck.text}{!ck.ok && r.checked && r.checked.lines.length > 0 && <span className="dim"> · {r.checked.lines[0].slice(0, 160)}</span>}</p>}
      {r.you && <p className="rd-meta"><span className="dim">You: </span>{ACTIONS[r.you.action] ?? r.you.action}{r.you.note && <span className="dim"> · {r.you.note.slice(0, 160)}</span>}</p>}
      {notes > 0 && (
        <details className="hx-notes"><summary>Card notes ({notes})</summary>
          {r.comments.map((c, i) => <div key={i} className="hx-note"><span className="dim">{c.author} · {stamp(c.at)}</span><p>{c.body}</p></div>)}
          {r.attachments.length > 0 && <div className="hx-note"><span className="dim">Attached</span><p className="mono">{r.attachments.map((a) => a.name).join(', ')}</p></div>}
        </details>
      )}
    </li>
  )
}

/** The raw Kanban card: a link when the server knows the dashboard's address, and always the command that prints it. */
function CardLink({ card, link }: { card: string; link?: { url: string; cmd: string } }) {
  const [done, setDone] = useState(false)
  const cmd = link?.cmd ?? `hermes kanban show ${card}`
  return (
    <div className="rd-card" data-testid="rounds-card">
      {link?.url && <a className="btn sm" href={link.url} target="_blank" rel="noreferrer" data-testid="rounds-kanban"><ExternalLink size={13} /> Open card {card} on Kanban</a>}
      <button className="btn sm ghost" data-testid="rounds-copy" onClick={() => { void copyText(cmd); setDone(true); setTimeout(() => setDone(false), 1300) }}>
        {done ? <><Check size={13} /> Copied</> : <><Copy size={13} /> Copy command</>}
      </button>
      <code className="mono rd-cmd">{cmd}</code>
    </div>
  )
}
