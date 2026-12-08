// Is the build the server is serving newer than the one this page is running? (the app asks /version on load and on return to it)
declare const __BUILD_ID__: string
export const BUILD_ID: string = typeof __BUILD_ID__ === 'string' ? __BUILD_ID__ : 'dev'

/** Stale only when both sides know their build and they differ; a dev server or an unbuilt API never nags. */
export function isStale(baked: string, served: unknown): boolean {
  return typeof served === 'string' && served !== '' && baked !== '' && baked !== 'dev' && served !== baked
}

/** The served build id, or null if it can't be read (offline, old server). Never throws. */
export async function servedBuild(get: typeof fetch = fetch): Promise<string | null> {
  try {
    const r = await get('/version', { cache: 'no-store' })
    if (!r.ok) return null
    const b = (await r.json()) as { build?: unknown }
    return typeof b.build === 'string' && b.build ? b.build : null
  } catch { return null }
}

/** Drop any service worker and cache an older build left behind, then load the new build. */
export async function reloadFresh(): Promise<void> {
  try {
    await Promise.all((await navigator.serviceWorker?.getRegistrations?.() ?? []).map((r) => r.unregister()))
    if (typeof caches !== 'undefined') await Promise.all((await caches.keys()).map((k) => caches.delete(k)))
  } catch { /* reload anyway */ }
  location.reload()
}
