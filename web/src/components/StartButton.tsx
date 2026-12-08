import { useState } from 'react'
import { startCards } from '../hold'
import type { ToastItem } from './Toasts'

/** Start for a task that was sent held: the same call as the Start in the task sheet. Small, and it never opens the task. */
export default function StartButton({ card, toast, onChanged, phone = false }: { card: string; toast: (t: Omit<ToastItem, 'id'>) => void; onChanged: () => void; phone?: boolean }) {
  const [busy, setBusy] = useState(false)
  return <button className={'btn sm primary start-held' + (phone ? ' phone' : '')} disabled={busy} data-testid="start-held" title="Let a worker pick it up"
    onClick={async (e) => { e.stopPropagation(); setBusy(true); await startCards([card], toast, onChanged); setBusy(false) }}>Start</button>
}
