import { useEffect, useState } from 'react'
import { Pause } from 'lucide-react'
import { api } from '../api'
import type { Liveness } from '../liveness'
import { ownerStatus } from '../owner-status'
import { PAUSE_WORDS } from '../pipeline'
import { shortName } from '../plan-name'
import type { Autopilot, PauseLevel, PlanView } from '../types'
import { isCodePlan } from '../vocab'

/** Home's one line about the plan: its name, one dot, and the `ownerStatus` sentence. The dot is green only while
 *  builders are working, grey paused, amber idle, red fault.
 *
 *  Before autopilot and liveness have loaded it renders nothing: silence is never a lie, so it must never say
 *  "working" on a guess. While working it carries the same Pause as `PauseControl` (stop sending new work); while
 *  paused it carries no Resume here. Tapping the line opens the plan. */
export default function StatusLine({ plan, auto, working, onOpenPlan, onPause }: {
  plan: PlanView
  auto: Autopilot | null
  working: number
  onOpenPlan: (path: string) => void
  onPause: (level: PauseLevel) => void
}) {
  const [live, setLive] = useState<Liveness | null>(null)
  const [liveLoaded, setLiveLoaded] = useState(false)
  useEffect(() => {
    let alive = true
    setLive(null); setLiveLoaded(false)   // a different plan: say nothing until its liveness lands
    api.liveness(plan.path)
      .then((v) => { if (alive) { setLive(v); setLiveLoaded(true) } })
      .catch(() => { if (alive) { setLive(null); setLiveLoaded(true) } })
    return () => { alive = false }
  }, [plan.path, plan.generated])

  // Render nothing until the autopilot has landed and this fetch has answered: silence is never a lie, and the line
  // must never say "working" on a half-loaded picture. Once both are in, `ownerStatus` owns the state and the sentence.
  const st = auto !== null && liveLoaded
    ? ownerStatus({ auto, live, working, code: isCodePlan(plan.meta) })
    : null
  if (!st) return null

  const name = shortName(plan.title, plan.meta.project) || plan.title
  return (
    <div className="ph-status" data-testid="status-line" data-state={st.state}>
      <button className="ph-status-go" onClick={() => onOpenPlan(plan.path)} title={`Open ${name}`} data-testid="status-line-open">
        <span className="ph-status-dot" aria-hidden="true" />
        <span className="ph-status-t"><b>{name}</b><span>{st.text}</span></span>
      </button>
      {st.state === 'working' && (
        <button className="btn ph-status-pause" onClick={() => onPause('sending')} data-testid="status-pause"
          aria-label={PAUSE_WORDS.sending.button} title={PAUSE_WORDS.sending.button}><Pause size={14} /> Pause</button>
      )}
    </div>
  )
}
