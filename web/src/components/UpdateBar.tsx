import { useEffect, useRef, useState } from 'react'
import { BUILD_ID, isStale, reloadFresh, servedBuild } from '../version'
import { parseHash } from '../util'

// The page follows what the server has, without touching it: a new *build* is checked every 60 s and
// loaded by itself when the page is idle (no dialog open, no input for 30 s) — mid-edit the bar stays
// so you choose when to refresh; and a *map* rebuild shows live from the events stream while it runs.
const CHECK_MS = 60_000
const IDLE_MS = 30_000
const IDLE_POLL_MS = 5_000

/** A dialog the app has open (modals, drawers, the chat sheet) keeps the page from reloading by itself. */
const dialogOpen = () => !!document.querySelector('[role="dialog"]')

export default function UpdateBar() {
  const [stale, setStale] = useState(false)
  const [rebuilding, setRebuilding] = useState(false)
  const lastActive = useRef(Date.now())

  // activity: typing, a pointer, or focus moving means the page is mid-edit
  useEffect(() => {
    const bump = () => { lastActive.current = Date.now() }
    window.addEventListener('keydown', bump, true)
    window.addEventListener('pointerdown', bump, true)
    window.addEventListener('focusin', bump, true)
    return () => {
      window.removeEventListener('keydown', bump, true)
      window.removeEventListener('pointerdown', bump, true)
      window.removeEventListener('focusin', bump, true)
    }
  }, [])

  // a new build: check on load and on return to the front, then every 60 s; load it by itself once
  // the page has been idle, keep the bar while you're still editing
  useEffect(() => {
    let live = true
    let staleNow = false
    const idle = () => !dialogOpen() && Date.now() - lastActive.current >= IDLE_MS
    const visible = () => document.visibilityState === 'visible'
    const check = () => void servedBuild().then((b) => {
      if (!live) return
      staleNow = isStale(BUILD_ID, b)
      setStale(staleNow)
      if (staleNow && idle() && visible()) void reloadFresh()
    })
    const onVis = () => { if (document.visibilityState === 'visible') check() }
    check()
    document.addEventListener('visibilitychange', onVis)
    window.addEventListener('focus', onVis)
    const checkIv = setInterval(check, CHECK_MS)
    const idleIv = setInterval(() => { if (staleNow && idle() && visible()) void reloadFresh() }, IDLE_POLL_MS)
    return () => {
      live = false
      document.removeEventListener('visibilitychange', onVis)
      window.removeEventListener('focus', onVis)
      clearInterval(checkIv)
      clearInterval(idleIv)
    }
  }, [])

  // the open plan's map rebuilds, live from the events stream: a 'changed' fires when a rebuild
  // starts and when a new one lands, and its data.map carries the rebuilding flag
  const [planPath, setPlanPath] = useState<string | null>(() => parseHash(location.hash).path)
  useEffect(() => {
    const onHash = () => setPlanPath(parseHash(location.hash).path)
    window.addEventListener('hashchange', onHash)
    return () => window.removeEventListener('hashchange', onHash)
  }, [])
  useEffect(() => {
    setRebuilding(false)
    if (!planPath) return
    const es = new EventSource('/api/events?' + new URLSearchParams({ path: planPath }))
    const onMap = (e: MessageEvent) => {
      try {
        const d = JSON.parse(e.data) as { map?: { refreshing?: boolean } | null }
        setRebuilding(!!(d.map && d.map.refreshing))
      } catch { /* not our shape: keep what we had */ }
    }
    es.addEventListener('hello', onMap)
    es.addEventListener('changed', onMap)
    return () => es.close()
  }, [planPath])

  if (rebuilding) {
    return (
      <div aria-live="polite" data-testid="map-rebuild-bar"
        style={{ position: 'fixed', top: 0, left: 0, right: 0, zIndex: 100, padding: 'calc(8px + env(safe-area-inset-top)) 14px 8px', fontSize: 14, fontWeight: 600, textAlign: 'center', background: '#e9e4ff', color: '#0b0b0c' }}>
        Rebuilding the code map…
      </div>
    )
  }
  if (!stale) return null
  return (
    <button type="button" data-testid="update-bar" onClick={() => void reloadFresh()}
      style={{ position: 'fixed', top: 0, left: 0, right: 0, zIndex: 100, padding: 'calc(8px + env(safe-area-inset-top)) 14px 8px', border: 0, font: 'inherit', fontSize: 14, fontWeight: 600, textAlign: 'center', cursor: 'pointer', background: '#8b7cf6', color: '#0b0b0c' }}>
      A new version is here — tap to refresh
    </button>
  )
}
