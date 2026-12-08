import { useState } from 'react'
import { Pause, Play, OctagonX } from 'lucide-react'
import { Modal } from './Modals'
import { PAUSE_WORDS, STOP_NOW_CONFIRM, canStopNow, pauseLevel } from '../pipeline'
import type { Autopilot, PauseLevel } from '../types'

/** The pause buttons, shared by the desktop header and the phone. Stop sending new work is one tap; Stop now asks first
 *  and is only offered on lane-flow plans (the server says so with `flow: 'lane'`). Resume is always one tap. */
/** `quiet`: the factory has not checked this plan for a long time (liveness `stale`/`never`), so the pill must not say running. */
export default function PauseControl({ auto, onPause, phone, compact, atWork = 0, quiet = false }: { auto: Autopilot; onPause: (level: PauseLevel) => void; phone?: boolean; compact?: boolean; atWork?: number; quiet?: boolean }) {
  const [confirm, setConfirm] = useState(false)
  const level = pauseLevel(auto)
  const stopNow = canStopNow(auto) && level !== 'now'
  const dlg = confirm && (
    <Modal title="Stop now?" onClose={() => setConfirm(false)} testid="stop-now-dialog"
      actions={undefined}>
      <p>{STOP_NOW_CONFIRM}.</p>
      <p className="hint">Resume puts them back in line.</p>
      <div className="pc-confirm">
        <button className="btn" onClick={() => setConfirm(false)} data-testid="stop-now-cancel">Keep going</button>
        <button className="btn primary" onClick={() => { setConfirm(false); onPause('now') }} data-testid="stop-now-confirm" autoFocus><OctagonX size={14} /> Stop now</button>
      </div>
    </Modal>
  )
  if (phone) {
    return (
      <>
        <div className={'pc-row' + (compact ? ' compact' : '')} data-testid="pause-controls" data-level={level ?? 'running'}>
          {level ? (
            <button className="btn primary" onClick={() => onPause(false)} data-testid="workers-running"><Play size={16} /> Resume</button>
          ) : (
            <button className="btn" onClick={() => onPause('sending')} data-testid="workers-paused" aria-label={PAUSE_WORDS.sending.button} title={PAUSE_WORDS.sending.button}><Pause size={16} /> {compact ? 'Pause' : PAUSE_WORDS.sending.button}</button>
          )}
          {stopNow && <button className="btn danger" onClick={() => setConfirm(true)} data-testid="workers-stop-now" aria-label={PAUSE_WORDS.now.button} title={PAUSE_WORDS.now.button}><OctagonX size={16} /> {compact ? 'Stop' : PAUSE_WORDS.now.button}</button>}
        </div>
        {dlg}
      </>
    )
  }
  return (
    <>
      <div className={'stopline' + (level ? ' paused' : '')} data-testid="stopline" data-level={level ?? 'running'} role="group" aria-label="Workers"
        title={level === 'now' ? PAUSE_WORDS.now.hint + ' Press Resume to carry on.' : level ? PAUSE_WORDS.sending.hint + ' Press Resume to carry on.' : 'Builders carry on by themselves. Stop sending new work keeps new tasks from starting.'}>
        <ButtonRunning on={!level} busy={atWork} quiet={quiet} onClick={() => level && onPause(false)} />
        {level === 'now'
          ? <span className="sl-b on" data-testid="workers-paused" aria-current="true"><OctagonX size={10} />{PAUSE_WORDS.now.on}</span>
          : <button className={'sl-b' + (level === 'sending' ? ' on' : '')} aria-pressed={level === 'sending'} onClick={() => !level && onPause('sending')} data-testid="workers-paused"><Pause size={10} />{level ? PAUSE_WORDS.sending.on : PAUSE_WORDS.sending.button}</button>}
        {stopNow && <button className="sl-b sl-now" onClick={() => setConfirm(true)} data-testid="workers-stop-now" title={STOP_NOW_CONFIRM}><OctagonX size={10} />{PAUSE_WORDS.now.button}</button>}
      </div>
      {dlg}
    </>
  )
}

function ButtonRunning({ on, busy, quiet, onClick }: { on: boolean; busy: number; quiet: boolean; onClick: () => void }) {
  const word = !on ? 'Resume' : busy ? `${busy} at work` : quiet ? 'quiet' : 'running'
  // paused: this is a real button (Resume, with its icon and a filled look); running: it is a status, not pressable
  if (!on) return <button className="sl-b sl-resume" onClick={onClick} data-testid="workers-running" title="Start sending work again"><Play size={11} />{word}</button>
  return <button className={'sl-b on' + (quiet && !busy ? ' quiet' : '')} aria-pressed onClick={onClick} data-testid="workers-running"
    title={quiet && !busy ? 'Not stopped, but nothing has looked at this plan for a long time: the factory runner is probably off.' : 'Sending work as it becomes ready'}><span className={'wk-dot' + (busy ? ' busy' : '')} />{word}</button>
}
