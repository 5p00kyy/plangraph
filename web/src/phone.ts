import { useEffect, useRef, useSyncExternalStore } from 'react'

/** The phone layout applies at this CSS width and below (mirrored by the @media block in styles.css). */
export const PHONE_MQ = '(max-width: 700px)'

const subscribe = (cb: () => void) => {
  const m = window.matchMedia(PHONE_MQ)
  m.addEventListener('change', cb)
  return () => m.removeEventListener('change', cb)
}

/** True while the viewport is phone-sized; follows rotation and window resizes. */
export const useIsPhone = () => useSyncExternalStore(subscribe, () => window.matchMedia(PHONE_MQ).matches, () => false)

/** Whether a phone fold heading's right edge (count and fold arrow) would
 *  sit under the floating New plan + at its current scroll position.
 *  Only then may the heading reserve room on the right; at every other
 *  scroll the count and arrow stay where they always were. */
export interface RectLike { top: number; bottom: number; left: number; right: number }
export function inFabZone(heading: RectLike, fab: RectLike | null): boolean {
  if (!fab) return false
  return heading.bottom > fab.top && heading.top < fab.bottom && heading.right > fab.left
}

/** Whether a phone graph has content past a horizontal edge of the view, so a
 *  sideways drag would reveal more. Desktop never shows the hint: its graph
 *  has the minimap and the tools for that. A view that has not been measured
 *  yet, or that already shows everything, needs no hint. */
export function graphPanHint(phone: boolean, view: { x: number; k: number; w: number }, extent: { x0: number; x1: number } | null): boolean {
  if (!phone || !extent || view.w <= 0) return false
  return view.x + extent.x0 * view.k < -2 || view.x + extent.x1 * view.k > view.w + 2
}

export type PhoneTab = 'plans' | 'plan' | 'factory' | 'graph' | 'more'

/** The round phone + for a new plan from a goal. On an empty plan it would be a
 *  second add control beside the labelled "Add a task" on This plan, so it is
 *  hidden only there; on Home, Factory, Graph and More it stays, and on a
 *  plan with tasks it shows on every tab. */
export const showNewPlanFab = ({ phone, emptyPlan, ptab, sheetOpen }: { phone: boolean; emptyPlan: boolean; ptab: PhoneTab; sheetOpen: boolean }): boolean =>
  phone && !sheetOpen && !(emptyPlan && ptab === 'plan')

/** Make the phone's Back button close an open drawer instead of leaving the app. The entry under the drawer is stamped, so a
 *  popstate is only "Back" when it lands on that entry; opening another #/plan/... link while the drawer is open is a new
 *  navigation (popstate fires for it too) and must leave the drawer to the link, not close it. */
/** Set while the app itself closes a drawer and pops the entry it pushed: the entry underneath still has the task in its URL,
 *  so the hashchange that pop causes must not open that task again. App's hash handler reads and clears it. */
export const drawerNav = { closing: false }

export function useBackClose(open: boolean, onClose: () => void) {
  const pushed = useRef<string | null>(null)
  const close = useRef(onClose)
  close.current = onClose
  useEffect(() => {
    if (open && !pushed.current) {
      const id = String(Date.now())
      history.replaceState({ ...(history.state ?? {}), pgBase: id }, '')
      history.pushState({ pgDrawer: id }, '')
      pushed.current = id
    } else if (!open && pushed.current) {
      const id = pushed.current; pushed.current = null
      if (history.state?.pgDrawer === id) { drawerNav.closing = true; setTimeout(() => { drawerNav.closing = false }, 300); history.back() }
    }
  }, [open])
  useEffect(() => {
    const f = (e: PopStateEvent) => {
      if (!pushed.current) return
      const back = e.state?.pgBase === pushed.current
      pushed.current = null
      if (back) close.current()
    }
    window.addEventListener('popstate', f)
    return () => window.removeEventListener('popstate', f)
  }, [])
}
