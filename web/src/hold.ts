// Actions on a card that was sent held (queued, not started) and on the plan's autosend switch.
import { api } from './api'
import { isHeld } from './types'
import type { ToastItem } from './components/Toasts'
import type { PNode } from './types'

type Toast = (t: Omit<ToastItem, 'id'>) => void

/** Press Start on queued cards: the dispatcher picks them up on its next tick. */
export async function startCards(cards: string[], toast: Toast, onChanged: () => void): Promise<void> {
  try {
    const r = await api.start(cards)
    toast({ kind: r.started.length ? 'info' : 'error', title: r.started.length ? 'Started' : 'Not started',
      body: r.started.length ? 'A worker picks it up within about a minute.' : r.skipped.map((s) => s.why).concat(r.errors.map((e) => e.error)).join('\n') })
    onChanged()
  } catch (e) { toast({ kind: 'error', title: 'Could not start', body: (e as Error).message }) }
}

/** Write `autosend: true|false` into the plan with a `meta` op. The switch is one of the plan's gated keys, so the server
 *  holds the edit as a proposal; the owner's own click is the say-so, so it is accepted straight away. The base is read
 *  fresh: a send has just written ticket ids into the plan. */
export async function setAutosend(path: string, on: boolean): Promise<void> {
  const fresh = await api.plan(path)
  const r = await api.apply(path, [{ op: 'meta', field: 'autosend', value: on ? 'true' : 'false' }], fresh.base, false)
  if (isHeld(r)) await api.proposalAccept(path, r.proposal_id)
}

/** The toast-and-reload wrapper the Home toggle uses. */
export async function switchAutosend(path: string, on: boolean, toast: Toast, onChanged: () => void): Promise<void> {
  try {
    await setAutosend(path, on)
    toast({ kind: 'info', title: on ? 'The factory will now carry on' : 'The factory stops sending by itself',
      body: on ? 'It sends the rest of this plan as tasks become ready.' : 'Nothing more is sent until you send it.' })
    onChanged()
  } catch (e) { toast({ kind: 'error', title: 'Could not change it', body: (e as Error).message }) }
}

/** The ticket to press Start on, when this task was sent held and never ran; null otherwise. */
export function heldCardOf(n: PNode): string | null {
  const k = n.live?.kanban
  if (!n.card || !k || k.missing || k.status !== 'blocked' || n.status === 'done' || n.status === 'dropped') return null
  const st = n.pipeline?.stage
  if (st ? st !== 'queued' : !!k.last_run && /crash|fail|timed|gave|error/i.test(`${k.last_run.outcome ?? ''} ${k.last_run.status ?? ''}`)) return null
  return n.card
}
