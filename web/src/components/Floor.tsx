import { useEffect, useRef, useState } from 'react'
import { MotionConfig, motion } from 'motion/react'
import { shortSecs } from '../plan-text'

/** The floor: every live plan at once. One row per plan, its workers laid out by stage, a gentle
 *  pulse when a fresh heartbeat arrives, grey when the factory has been quiet for 90 minutes,
 *  amber when something waits on you. A read of `/api/floor` (which itself only reads what the
 *  factory already records), refreshed every few seconds. */

export const FLOOR_COLS = ['queued', 'building', 'checking', 'review', 'stopped'] as const
export type FloorCol = typeof FLOOR_COLS[number]
const COL_LABEL: Record<FloorCol, string> = { queued: 'Queued', building: 'Building', checking: 'Checking', review: 'Review', stopped: 'Stopped' }

export interface FloorWorker { card: string; node: string; title: string; status: string | null; assignee: string; board: string | null }
export interface FloorNeed { kind: string | null; title: string | null; reason: string | null; url: string | null }
export interface FloorLanded { node: string; title: string; commit: string | null; by: string; at: string | null; undone: boolean }
export interface FloorRow {
  path: string; title: string
  stages: Record<FloorCol, FloorWorker[]>
  workers: number
  heartbeat: { ts: number; age_s: number } | null
  landed: FloorLanded[]
  needs_you: FloorNeed[]
}
export interface FloorFeed { rows: FloorRow[]; live: number }

/** How long the row keeps pulsing after a fresh heartbeat is seen. */
export const PULSE_MS = 5000
/** Grey the row when the factory has not checked the plan for this long. */
export const STALL_S = 90 * 60

/** Row states: grey (stalled) when nothing has checked the plan for 90 minutes, amber when
 *  something waits on the owner. */
export function floorState(row: FloorRow): { stalled: boolean; needsYou: boolean } {
  const stalled = !row.heartbeat || row.heartbeat.age_s > STALL_S
  return { stalled, needsYou: row.needs_you.length > 0 }
}

/** "checked 5m ago" reads right; a fresh heartbeat reads "checked now", not "checked now ago". */
export const checkedAgo = (ageS: number): string => {
  const s = shortSecs(ageS)
  return s === 'now' ? 'checked now' : `checked ${s} ago`
}

/** Which rows should pulse on this poll: the ones whose heartbeat is newer than the previous
 *  poll's. Rows seen for the first time are recorded without pulsing (a fresh page load is not
 *  a heartbeat). Returns the paths to pulse and the updated per-plan last-heartbeat map. */
export function freshPulses(rows: FloorRow[], last: Map<string, number>): [string[], Map<string, number>] {
  const fresh: string[] = []
  const next = new Map(last)
  for (const r of rows) {
    const ts = r.heartbeat?.ts ?? 0
    if (!ts) continue
    const prev = last.get(r.path)
    if (prev === undefined) next.set(r.path, ts)        // first sight: remember, no pulse
    else if (ts > prev) { fresh.push(r.path); next.set(r.path, ts) }
  }
  return [fresh, next]
}

const POLL_MS = 5000

export default function Floor({ onOpenPlan, onOpenWorker }: {
  onOpenPlan: (path: string) => void; onOpenWorker: (path: string, node: string) => void
}) {
  const [feed, setFeed] = useState<FloorFeed | null>(null)
  const [down, setDown] = useState(false)
  const [pulsing, setPulsing] = useState<ReadonlySet<string>>(new Set())
  const lastHb = useRef<Map<string, number>>(new Map())

  useEffect(() => {
    let live = true
    let timer: ReturnType<typeof setTimeout> | undefined
    const ctl = new AbortController()
    // One request at a time: the next poll is scheduled only once this one has answered, so a slow
    // server never collects a pile of overlapping requests (each making the next one slower).
    const tick = async () => {
      await load()
      if (live) timer = setTimeout(tick, POLL_MS)
    }
    const load = async () => {
      try {
        const r = await fetch('/api/floor', { signal: ctl.signal })
        if (!r.ok) throw new Error(String(r.status))
        const f = (await r.json()) as FloorFeed
        if (!live) return
        const [fresh, next] = freshPulses(f.rows, lastHb.current)
        lastHb.current = next
        setFeed(f)
        setDown(false)
        if (fresh.length) {
          setPulsing((s) => { const n = new Set(s); fresh.forEach((p) => n.add(p)); return n })
          setTimeout(() => { if (live) setPulsing((s) => { const n = new Set(s); fresh.forEach((p) => n.delete(p)); return n }) }, PULSE_MS)
        }
      } catch {
        if (live) setDown(true)
      }
    }
    tick()
    return () => { live = false; ctl.abort(); clearTimeout(timer) }
  }, [])

  const rows = feed?.rows ?? []
  return (
    <section className="floor" data-testid="floor" aria-label="Floor: every live plan">
      <MotionConfig reducedMotion="user">
        {feed === null
          ? <p className="floor-line" data-testid={down ? 'floor-down' : 'floor-loading'}>{down
            ? 'Can’t reach the factory right now — trying again in a few seconds.'
            : 'Looking at the floor…'}</p>
          : rows.length === 0
          ? <p className="floor-line" data-testid="floor-empty">The floor is quiet: no plan has work in motion. Workers appear here, in the column for their stage, once a plan sends tasks to them.</p>
          : rows.map((row) => (
            <Row key={row.path} row={row} pulsing={pulsing.has(row.path)} onOpenPlan={onOpenPlan} onOpenWorker={onOpenWorker} />
          ))}
      </MotionConfig>
    </section>
  )
}

function Row({ row, pulsing, onOpenPlan, onOpenWorker }: {
  row: FloorRow; pulsing: boolean; onOpenPlan: (path: string) => void; onOpenWorker: (path: string, node: string) => void
}) {
  const state = floorState(row)
  const hb = row.heartbeat
  const lastLanded = row.landed.find((l) => !l.undone) ?? null
  return (
    <motion.div className={['frow', state.needsYou && 'mine', state.stalled && 'stalled', pulsing && 'pulse'].filter(Boolean).join(' ')}
      initial={{ opacity: 0, y: 8 }} animate={{ opacity: 1, y: 0 }} transition={{ duration: 0.18 }}
      data-testid={'floor-row:' + row.path}>
      <div className="fhead" onClick={() => onOpenPlan(row.path)} title={row.path}>
        <span className={'f-dot' + (state.stalled ? ' off' : '') + (pulsing ? ' fresh' : '')} aria-hidden data-testid="floor-heartbeat" />
        <button className="f-title" onClick={() => onOpenPlan(row.path)} data-testid="floor-plan-row">{row.title}</button>
        {state.needsYou && (
          <span className="f-needs">
            {row.needs_you.slice(0, 3).map((n, i) => (
              <span key={i} className="f-need" title={n.reason || n.title || ''}>
                <i aria-hidden />{n.title || n.kind || 'waiting on you'}
              </span>
            ))}
            {row.needs_you.length > 3 && <span className="f-need more">+{row.needs_you.length - 3} more</span>}
          </span>
        )}
        <span className="grow" />
        <span className="f-hb num">
          {row.workers} worker{row.workers === 1 ? '' : 's'} · {hb ? checkedAgo(hb.age_s) : 'not checked yet'}
        </span>
      </div>
      {lastLanded && (
        <div className="f-landed dim" title={'landed by ' + lastLanded.by + (lastLanded.commit ? `, commit ${lastLanded.commit}` : '')}>
          last landed: {lastLanded.title}{lastLanded.commit ? <span className="mono"> · {lastLanded.commit}</span> : ''}
        </div>
      )}
      <div className="fcols">
        {FLOOR_COLS.map((c) => {
          const list = row.stages[c] ?? []
          return (
            <div key={c} className={'fcol' + (list.length ? ' has' : '')} data-testid={'floor-col-' + c}>
              <header className="fcol-h"><span>{COL_LABEL[c]}</span><span className="fcount num">{list.length}</span></header>
              {list.length
                ? list.map((w) => (
                  <button key={w.node + (w.card ?? '')} className="fchip" onClick={() => onOpenWorker(row.path, w.node)}
                    data-testid={'floor-chip:' + row.path + ':' + w.node}
                    aria-label={`${row.title} — ${w.title}, ${COL_LABEL[c]}`} title={w.assignee ? 'worker: ' + w.assignee : ''}>
                    <span className="fc-t">{w.title}</span>
                    {w.assignee && <span className="fc-s dim">{w.assignee}</span>}
                  </button>
                ))
                : <p className="fc-none">—</p>}
            </div>
          )
        })}
      </div>
    </motion.div>
  )
}
