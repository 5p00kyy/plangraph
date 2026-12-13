import { useEffect, useState } from 'react'
import { Pause } from 'lucide-react'
import { api } from '../api'
import type { Liveness } from '../liveness'
import { ownerStatus } from '../owner-status'
import { PAUSE_WORDS } from '../pipeline'
import { shortName } from '../plan-name'
import type { Autopilot, PauseLevel, PlanView } from '../types'
import { isCodePlan } from '../vocab'

/** What GET /api/version answers: the running release, the served UI's build id, and — only when
 *  Settings > updates.check is on and a newer stable release is out — `latest` (plangraph/api.py).
 *  Absent means the check is off, GitHub is unreachable, or this install is already current. */
export interface ServerVersion {
  version?: string
  build?: string | null
  latest?: { version?: string; tag?: string } | null
}

/** The version whose notice this browser dismissed, per version: a newer release asks again. */
const DISMISS_KEY = 'plangr...ssed'

export function dismissedUpdate(): string | null {
  try { return localStorage.getItem(DISMISS_KEY) } catch { return null }
}

export function dismissUpdate(version: string): void {
  try { localStorage.setItem(DISMISS_KEY, version) } catch { /* storage off: the notice stays */ }
}

/** The one quiet line about a newer release, or null. No notice when the server said nothing (check
 *  off, offline or already current), and none for a version this browser already dismissed. */
export function updateNotice(v: ServerVersion | null, dismissed: string | null): string | null {
  const version = String(v?.latest?.version ?? '').trim()
  if (!version || dismissed === version) return null
  return `plangraph ${version} is out: run plangraph update`
}

/** The quiet second line under the status line, with its dismiss button. */
export function UpdateNotice({ text, onDismiss }: { text: string; onDismiss: () => void }) {
  return (
    <div data-testid="update-notice"
      style={{ display: 'flex', alignItems: 'center', gap: 8, margin: '2px 0 10px', padding: '2px 6px 2px 10px', fontSize: 13, color: 'var(--text-2)' }}>
      <span style={{ flex: 1, minWidth: 0, overflowWrap: 'anywhere' }}>{text}</span>
      <button type="button" onClick={onDismiss} data-testid="update-dismiss" aria-label="Dismiss" title="Dismiss"
        style={{ flex: 'none', border: 0, background: 'transparent', color: 'var(--text-3)', font: 'inherit', fontSize: 15, lineHeight: 1, cursor: 'pointer', padding: '2px 6px' }}>×</button>
    </div>
  )
}

/** Home's line about the plan: its name, one dot, and the `ownerStatus` sentence. The dot is green only while
 *  builders are working, grey paused, amber idle, red fault. Below it, when a newer plangraph is out and
 *  this browser has not dismissed that version, one quiet line about the update.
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
  const [ver, setVer] = useState<ServerVersion | null>(null)
  const [dismissed, setDismissed] = useState<string | null>(null)
  useEffect(() => {
    let alive = true
    setLive(null); setLiveLoaded(false)   // a different plan: say nothing until its liveness lands
    api.liveness(plan.path)
      .then((v) => { if (alive) { setLive(v); setLiveLoaded(true) } })
      .catch(() => { if (alive) { setLive(null); setLiveLoaded(true) } })
    return () => { alive = false }
  }, [plan.path, plan.generated])

  // The update check is about the server, not the plan: ask once per mount. No `latest` in the answer
  // (check off, offline, already current) means no notice, and dismissing remembers the version.
  useEffect(() => {
    let alive = true
    setDismissed(dismissedUpdate())
    fetch('/api/version', { cache: 'no-store' })
      .then(async (r) => (r.ok ? await r.json() : null))
      .then((j) => { if (alive) setVer(j && typeof j === 'object' ? (j as ServerVersion) : null) })
      .catch(() => { if (alive) setVer(null) })
    return () => { alive = false }
  }, [])

  // Render nothing until the autopilot has landed and this fetch has answered: silence is never a lie, and the line
  // must never say "working" on a half-loaded picture. Once both are in, `ownerStatus` owns the state and the sentence.
  const st = auto !== null && liveLoaded
    ? ownerStatus({ auto, live, working, code: isCodePlan(plan.meta) })
    : null
  const notice = updateNotice(ver, dismissed)
  if (!st && !notice) return null

  const name = shortName(plan.title, plan.meta.project) || plan.title
  return (
    <>
      {st && (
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
      )}
      {notice && (
        <UpdateNotice text={notice} onDismiss={() => {
          const v = String(ver?.latest?.version ?? '')
          dismissUpdate(v)
          setDismissed(v)
        }} />
      )}
    </>
  )
}
