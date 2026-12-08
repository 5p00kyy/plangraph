import StartButton from './StartButton'
import type { ToastItem } from './Toasts'
import { plainStep } from '../plan-text'
import { useEffect, useMemo, useRef, useState } from 'react'
import { LayoutGroup, motion, MotionConfig } from 'motion/react'
import { Pause } from 'lucide-react'
import { LANES, byLane, pauseLevel, saidPlain, tierWord, type FItem, type Lane } from '../pipeline'
import type { Index } from '../graph'
import { EMPTY_LANE, OPEN_TO_REVIEW, isCodePlan, offBoardCount, offBoardText, plainColumns, plainLaneWord, plainReason } from '../vocab'
import { Avatar } from './Workroom'
import type { Autopilot } from '../types'

/** Most urgent leftmost: Stopped (only when there is something stopped), then the flow left to right. */
const DESK_ORDER: Lane[] = ['stopped', 'planned', 'building', 'checking', 'reviewing', 'landed']
const LANDED_SHOWN = 8
const PLANNED_SHOWN = 12
const elapsed = (from: number | null | undefined, now: number) => {
  if (!from) return ''
  const s = Math.max(0, Math.round(now - from))
  return s < 60 ? `${s}s` : `${Math.floor(s / 60)}m ${String(s % 60).padStart(2, '0')}s`
}

/** One column on the board: the code board's six lanes, or a plain plan's Not started / Waiting / Needs your look / Done. */
interface Col { key: string; lane: Lane; label: string; hint?: string; items: FItem[] }

/** The factory floor: one column per stage, one chip per task, chips glide between columns as the work moves.
 *  `ix` is the open plan: a plan with no repo gets plain to-do words (no workers, building or landing). Without it the board speaks as a code plan. */
export default function Factory({ items, selected, onSelect, autopilot, onSend, sendCount, ix, toast, onChanged }: {
  items: FItem[]; selected: string | null; onSelect: (id: string) => void; autopilot: Autopilot | null
  onSend: () => void; sendCount: number; ix?: Index; toast?: (t: Omit<ToastItem, 'id'>) => void; onChanged?: () => void
}) {
  const code = ix ? isCodePlan(ix.plan.meta) : true
  const [now, setNow] = useState(Date.now() / 1000)
  const building = items.some((f) => f.lane === 'building')
  useEffect(() => { if (!building) return; const t = setInterval(() => setNow(Date.now() / 1000), 1000); return () => clearInterval(t) }, [building])
  const lanes = byLane(items)
  const [expanded, setExpanded] = useState<Record<string, boolean>>({})
  const meta = (id: Lane) => LANES.find((l) => l.id === id)!
  // Building and Checking both empty: one thin strip says so, instead of two dead columns (code plans only; a plain plan has neither)
  const idle = code && lanes.building.length === 0 && lanes.checking.length === 0
  const cols: Col[] = useMemo(() => code
    ? DESK_ORDER.filter((id) => id !== 'stopped' || lanes.stopped.length).filter((id) => !(idle && id === 'checking')).map((id) => ({ key: id, lane: id, label: meta(id).label, hint: meta(id).hint, items: lanes[id] }))
    : plainColumns(items).map((c) => ({ key: c.id, lane: c.lane, label: c.label, hint: c.hint, items: c.items })),
  // eslint-disable-next-line react-hooks/exhaustive-deps
  [items, code, idle])
  const off = ix ? offBoardCount(ix, items) : 0
  const paused = !!autopilot?.paused
  // content below the fold fades out at the bottom edge, so a cut card reads as "more below"
  const scroller = useRef<HTMLDivElement>(null)
  const [more, setMore] = useState(false)
  useEffect(() => {
    const el = scroller.current; if (!el) return
    const measure = () => setMore(el.scrollHeight - el.scrollTop - el.clientHeight > 6)
    measure(); el.addEventListener('scroll', measure, { passive: true })
    const ro = new ResizeObserver(measure); ro.observe(el); for (const c of Array.from(el.children)) ro.observe(c)
    return () => { el.removeEventListener('scroll', measure); ro.disconnect() }
  }, [items.length, cols.length, expanded])
  const empty = !items.length
  const capOf = (c: Col) => (c.lane === 'landed' ? LANDED_SHOWN : c.key === 'planned' || c.key === 'notstarted' || c.key === 'waiting' ? PLANNED_SHOWN : 0)
  return (
    <section className={'factory' + (more ? ' more-below' : '')} data-testid="factory" aria-label={code ? 'Factory' : 'Board'}>
      {code && autopilot?.paused && (
        <div className="fa-paused" role="status" data-testid="factory-paused" data-level={pauseLevel(autopilot)}><Pause size={13} />{pauseLevel(autopilot) === 'now'
          ? ' Workers are stopped now. Running tasks are parked and their builders stopped; resume to carry on.'
          : ' Workers are paused. Work in progress finishes its step; nothing new starts until you switch them back to running.'}</div>
      )}
      {empty && (
        <div className="fa-empty">
          <p>{code ? "No tasks yet. Add a few to the plan and send them to workers; you'll watch them move across here." : 'No tasks yet. Add a few to the plan and you will watch them move across here.'}</p>
          {code && sendCount > 0 && <button className="btn primary" data-testid="factory-send" disabled={paused} title={paused ? 'Resume the workers to send tasks' : undefined} onClick={onSend}>{paused ? 'Workers are paused' : `Send ${sendCount} to workers`}</button>}
        </div>
      )}
      {off > 0 && !empty && <p className="fa-off" data-testid="fa-off">{offBoardText(off)}</p>}
      <MotionConfig reducedMotion="user">
      <LayoutGroup>
        {/* an idle Building and Checking share one narrow column (horizontal labels), so the busy stages (Planned first) get the room */}
        <div className="fa-lanes" ref={scroller} style={{ gridTemplateColumns: cols.map((c) => idle && c.key === 'building' ? '128px' : c.items.length ? (c.key === 'planned' || c.key === 'notstarted' ? 'minmax(240px, 1.4fr)' : c.key === 'stopped' ? 'minmax(220px, 280px)' : 'minmax(210px, 1fr)') : '92px').join(' ') }}>
          {cols.map((c, i) => {
            if (idle && c.key === 'building') return (
              <div key="idle" className="fa-lane fa-idle empty" data-testid="lane-col-idle" title="Nothing is building or being checked right now">
                <header className="fa-head fa-head-empty"><span className="fa-name" data-testid="lane-col-building">Building</span><span className="fa-count num">0</span>{i < cols.length - 1 && <i className="fa-arrow" aria-hidden />}</header>
                <div className="fa-idle-row"><span className="fa-name" data-testid="lane-col-checking">Checking</span><span className="fa-count num">0</span></div>
                <p className="fa-none">{EMPTY_LANE}</p>
              </div>
            )
            const list = c.items
            const capN = capOf(c)
            const open = !!expanded[c.key]
            const shown = capN && !open ? list.slice(0, capN) : list
            const more = capN > 0 && list.length > capN
            const toggle = () => setExpanded((v) => ({ ...v, [c.key]: !v[c.key] }))
            return (
              <div key={c.key} className={'fa-lane ln-' + c.lane + (list.length ? ' has' : ' empty')} data-testid={'lane-col-' + c.key}>
                {list.length ? (
                  <>
                    <header className="fa-head">
                      <span className="fa-name" title={c.hint}>{c.label}</span>
                      <span className="fa-count num">{list.length}</span>
                      {c.key !== 'stopped' && c.lane !== 'landed' && i < cols.length - 1 && <i className="fa-arrow" aria-hidden />}
                    </header>
                    <div className="fa-col">
                      {shown.map((f) => <Chip key={f.id} f={f} now={now} sel={selected === f.id} onSelect={onSelect} code={code} toast={toast} onChanged={onChanged} />)}
                      {more && (
                        <button className="btn sm fa-more" onClick={toggle} data-testid={c.key + '-more'}>{open ? 'Show fewer' : `Show all ${list.length}`}</button>
                      )}
                    </div>
                  </>
                ) : (
                  <>
                    <header className="fa-head fa-head-empty" title={`${c.hint ? c.hint + ' ' : ''}${EMPTY_LANE}`}>
                      <span className="fa-name">{c.label}</span>
                      <span className="fa-count num">0</span>
                    </header>
                    <p className="fa-none">{EMPTY_LANE}</p>
                  </>
                )}
              </div>
            )
          })}
        </div>
      </LayoutGroup>
      </MotionConfig>
    </section>
  )
}

function Chip({ f, now, sel, onSelect, code, toast, onChanged }: { f: FItem; now: number; sel: boolean; onSelect: (id: string) => void; code: boolean; toast?: (t: Omit<ToastItem, 'id'>) => void; onChanged?: () => void }) {
  const quiet = f.working && f.act?.last ? now - f.act.last : 0
  const step = f.working ? (quiet > 25 ? `thinking` : plainStep(f.step) ?? 'starting…') : null
  const cls = ['chip3', 'ln-' + f.lane, f.tier ? 'tier-' + f.tier : '', f.ready ? 'rd-' + f.ready : '', f.working ? 'working' : '', f.needsYou ? 'mine' : '', sel ? 'sel' : ''].filter(Boolean).join(' ')
  const word = !code ? '' : f.lane === 'landed' ? (f.commit ? `landed · ${f.commit}` : 'landed') : tierWord(f.tier)
  const readyWord = f.ready === 'ready' ? 'ready to send' : f.ready === 'queued' ? 'queued' : 'waits'
  const reason = plainReason(f.lane === 'stopped' || f.lane === 'reviewing' ? saidPlain(f.reason) : f.reason, code)
  const start = f.hold && toast && f.lane === 'planned' ? f.hold : null     // a task sent held: Start sits on its row
  const body = (
    <motion.button layout="position" layoutId={start ? undefined : 'chip:' + f.id} className={cls} onClick={() => onSelect(f.id)} data-node={f.id} data-testid={'chip-' + f.id}
      transition={{ type: 'spring', stiffness: 420, damping: 38, mass: 0.7 }} aria-label={`${f.title}: ${code ? f.lane : plainLaneWord(f)}${word ? ', ' + word : ''}`}>
      <span className="ch-top">
        {f.act && f.lane === 'building' && <Avatar status={f.act.status} seed={f.act.card} busy={f.working && quiet < 20} size={20} />}
        <span className="ch-title">{f.title}</span>
      </span>
      <span className="ch-meta">
        {f.lane === 'landed' && !code && <span className="ch-landed">done</span>}
        {f.lane === 'landed' && code && <span className="ch-landed" title={f.tier ? '' : 'Landed after you accepted it'}>landed{f.commit && <span className="mono ch-hash" title={'commit ' + f.commit}>{f.commit}</span>}</span>}
        {f.lane !== 'landed' && word && <span className={'tier t-' + f.tier} title={f.tier ?? ''}><i />{word}</span>}
        {!word && f.ready && f.ready !== 'ready' && <span className={'tier rd-' + f.ready}>{readyWord}</span>}
        {code && f.rework && <span className="tier t-rework" title="Sent back to the worker once, automatically">second try</span>}
        {f.lane === 'building' && <span className="ch-time num">{elapsed(f.act?.started ?? f.sinceAt, now)}</span>}
      </span>
      {reason && !(f.working && step) && reason !== readyWord && f.lane !== 'landed' && !(f.lane === 'planned' && f.ready === 'ready' && /^ready to send$/i.test(reason)) && <span className="ch-reason">{reason}</span>}
      {f.lane === 'reviewing' && f.needsYou && <span className="ch-verb" data-testid="ch-verb">{OPEN_TO_REVIEW}</span>}
      {step && <motion.span key={f.act?.steps?.length ?? 0} className="ch-step" initial={{ opacity: 0, y: 3 }} animate={{ opacity: 1, y: 0 }}>{step}</motion.span>}
      {f.working && <span className="ch-scan" aria-hidden />}
    </motion.button>
  )
  return start ? <motion.div layout="position" layoutId={'chip:' + f.id} className="chip-held" transition={{ type: 'spring', stiffness: 420, damping: 38, mass: 0.7 }}>{body}<StartButton card={start} toast={toast!} onChanged={onChanged ?? (() => {})} /></motion.div> : body
}

export type { Lane }
