import { useEffect, useMemo, useState } from 'react'
import { ChevronDown, ChevronRight, Factory as FactoryIcon } from 'lucide-react'
import type { Index } from '../graph'
import type { Autopilot, PauseLevel, WorkerActivity } from '../types'
import { plainStep, sentenceCase, shortSecs } from '../plan-text'
import { ageSecs, factoryItems, laneWord, pauseLevel, phoneLanes, type FItem } from '../pipeline'
import { EMPTY_LANE, OPEN_TO_REVIEW, isCodePlan, offBoardCount, offBoardText, plainLaneWord, plainPhoneColumns } from '../vocab'
import { Avatar } from './Workroom'
import PauseControl from './PauseControl'
import StartButton from './StartButton'
import type { ToastItem } from './Toasts'

/** How many cards a long lane shows before "Show all": Landed is newest first (5), Planned is kept short (3) so the lanes with work in them stay near the top. */
const CAPS: Record<string, number> = { landed: 5, planned: 3 }
const FOLD_KEY = 'pg.pf.fold'
/** Lanes the owner folded, kept across visits: a fold that springs open again is not a fold. */
const readFolds = (): Record<string, boolean> => { try { return JSON.parse(localStorage.getItem(FOLD_KEY) || '{}') } catch { return {} } }

/** The phone's factory: the desktop board's lanes, same names and order (Stopped first, and only when something is stopped), stacked.
 *  Each lane folds and counts its cards; an empty lane is one quiet line. A card is a row: title, the lane's word, its age. */
export default function PhoneFactory({ ix, acts, auto, atWork, onPause, onOpen, onPickPlan, canPick, toast, onChanged }: {
  ix: Index; acts: Record<string, WorkerActivity>; auto: Autopilot | null; atWork: number; onPause: (level: PauseLevel) => void
  onOpen: (id: string) => void; onPickPlan: () => void; canPick: boolean; toast?: (t: Omit<ToastItem, 'id'>) => void; onChanged?: () => void
}) {
  const items = useMemo(() => factoryItems(ix, acts), [ix, acts])
  const code = isCodePlan(ix.plan.meta)
  const lanes = useMemo(() => code ? phoneLanes(items) : plainPhoneColumns(items).map((c) => ({ id: c.id as string, label: c.label, items: c.items })), [items, code])
  const off = useMemo(() => offBoardCount(ix, items), [ix, items])
  const [now, setNow] = useState(Date.now() / 1000)
  const live = items.some((f) => f.lane === 'building' || f.lane === 'checking' || f.lane === 'reviewing')
  useEffect(() => { if (!live) return; const t = setInterval(() => setNow(Date.now() / 1000), 15000); return () => clearInterval(t) }, [live])
  const [folds, setFolds] = useState(readFolds)
  const [all, setAll] = useState<Record<string, boolean>>({})
  const setFold = (id: string, open: boolean) => setFolds((f) => {
    if (!!f[id] === !open) return f
    const n = { ...f, [id]: !open }
    try { localStorage.setItem(FOLD_KEY, JSON.stringify(n)) } catch { /* private mode */ }
    return n
  })
  const level = pauseLevel(auto)
  const state = !code ? '' : level === 'now' ? 'Stopped now' : level ? 'Not sending new work' : atWork ? `${atWork} ${atWork === 1 ? 'worker' : 'workers'} building` : 'Running'
  const title = ix.plan.title.split(':')[0]
  return (
    <div className="ph-pad ph-fac" data-testid="ph-factory">
      <div className={'ph-fhead' + (level ? ' paused' : '')} data-testid="stopline" data-level={level ?? 'running'}>
        {canPick
          ? <button className="ph-fplan" onClick={onPickPlan} data-testid="plan-switch" aria-label={`Plan: ${ix.plan.title}. Switch plan`}>
              <span className="ph-fname"><b>{title}</b><ChevronDown size={16} aria-hidden /></span>
              {state && <small data-testid="workers-why"><i className={'wk-dot' + (atWork && !level ? ' busy' : '')} aria-hidden />{state}</small>}
            </button>
          : <div className="ph-fplan static">
              <span className="ph-fname"><b>{title}</b></span>
              {state && <small data-testid="workers-why"><i className={'wk-dot' + (atWork && !level ? ' busy' : '')} aria-hidden />{state}</small>}
            </div>}
        {code && auto && <PauseControl auto={auto} onPause={onPause} phone compact />}
      </div>
      {!items.length && <div className="ph-idle" data-testid="ph-fac-none"><FactoryIcon size={26} aria-hidden /><b>{code ? 'Nothing at the factory yet' : 'Nothing on the board yet'}</b><p>{code ? 'Send tasks to workers from This plan. You will watch them move from planned to landed here.' : 'Add tasks to the plan and you will watch them move from not started to done here.'}</p></div>}
      {items.length > 0 && off > 0 && <p className="ph-off" data-testid="ph-off">{offBoardText(off)}</p>}
      {items.length > 0 && lanes.map((l) => {
        const n = l.items.length
        if (!n) return (
          <div key={l.id} className={'ph-lane ph-lane-none ln-' + l.id} data-testid={'pf-lane-' + l.id} data-empty="1" role="group" aria-label={`${l.label}: empty`}>
            <span className="ph-lane-name">{l.label}</span><span className="ph-lane-nil">{EMPTY_LANE}</span><span className="ph-pill num">0</span>
          </div>
        )
        const cap = CAPS[l.id] ?? 0
        const shown = cap && n > cap && !all[l.id] ? l.items.slice(0, cap) : l.items
        return (
          <details key={l.id} className={'ph-lane ph-lane-has ln-' + l.id} open={!folds[l.id]} data-testid={'pf-lane-' + l.id}
            onToggle={(e) => setFold(l.id, e.currentTarget.open)}>
            <summary><span className="ph-lane-name">{l.label}</span><span className="ph-pill num">{n}</span><ChevronRight size={18} className="ph-gchev" aria-hidden /></summary>
            <ul className="ph-list">{shown.map((f) => <FCard key={f.id} f={f} now={now} onOpen={onOpen} code={code} toast={toast} onChanged={onChanged} />)}</ul>
            {cap > 0 && n > cap && (
              <button className="ph-more" onClick={() => setAll((a) => ({ ...a, [l.id]: !a[l.id] }))} data-testid={'pf-more-' + l.id}>{all[l.id] ? 'Show fewer' : `Show all ${n}`}</button>
            )}
          </details>
        )
      })}
    </div>
  )
}

/** One task: title, then the lane's word and how long it has been there. A running builder adds what it is doing. */
function FCard({ f, now, onOpen, code, toast, onChanged }: { f: FItem; now: number; onOpen: (id: string) => void; code: boolean; toast?: (t: Omit<ToastItem, 'id'>) => void; onChanged?: () => void }) {
  const age = ageSecs(f, now)
  const quiet = f.working && f.act?.last ? now - f.act.last : 0
  const doing = f.working ? (quiet > 25 ? 'thinking' : (plainStep(f.step) ?? 'starting…').replace(/(?:\S*\/)+(\S+)/g, '$1')) : null  // a path is just its file name here
  // a task that waits says what for, not just "Waiting"
  const word = f.lane === 'planned' && f.ready === 'waiting' && f.reason ? sentenceCase(f.reason) : code ? laneWord(f) : plainLaneWord(f)
  return (
    <li>
      <button className={'ph-row ph-fc ln-' + f.lane + (f.working ? ' working' : '') + (f.needsYou ? ' mine' : '')} onClick={() => onOpen(f.id)} data-testid={'pf-card-' + f.id}
        aria-label={`${f.title}: ${word}${age !== null ? ', ' + shortSecs(age) : ''}`}>
        {f.act && f.lane === 'building' ? <Avatar status={f.act.status} seed={f.act.card} busy={f.working && quiet < 20} size={26} /> : <span className={'ph-dot d-' + f.lane + (f.needsYou ? ' mine' : '')} aria-hidden />}
        <span className="ph-rt">
          <b>{sentenceCase(f.title)}</b>
          <small className="ph-sub"><span className={'ph-stage' + (f.needsYou || f.lane === 'stopped' ? ' ph-need' : '')}>{word}</span>{f.lane === 'reviewing' && f.needsYou && <span className="ph-verb" data-testid="ph-verb">{OPEN_TO_REVIEW}</span>}{age !== null && <span className="ph-age num">{shortSecs(age)}</span>}</small>
          {doing && <small className="ph-doing">{sentenceCase(doing)}</small>}
        </span>
        <ChevronRight size={18} className="ph-chev" aria-hidden />
      </button>
      {f.hold && toast && f.lane === 'planned' && <StartButton card={f.hold} toast={toast} onChanged={onChanged ?? (() => {})} phone />}
    </li>
  )
}
