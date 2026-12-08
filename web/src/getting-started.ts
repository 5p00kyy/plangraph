import type { GettingStarted, GettingStep } from './api'

/** The first-run checklist's rules, kept out of the component so they can be tested without a browser. */

/** How many steps are ticked, as "3 of 6". */
export const tickedWord = (steps: GettingStep[]): string => `${steps.filter((s) => s.ok).length} of ${steps.length}`

/** Show the panel on its own when the owner has not skipped it and there is still something to do: a step that is not
 *  ticked, or nothing made yet. A set-up host with plans already open has nothing to be told. Never on top of
 *  Settings (`settingsOpen`): `#/settings/start` already shows the checklist, and two dialogs would stack. */
export const shouldAutoOpen = (doc: GettingStarted | null, planCount: number, settingsOpen = false): boolean =>
  !!doc && !settingsOpen && !doc.dismissed && (!doc.all_ok || planCount === 0)

/** A newer answer replaces the one on screen unless it is older (a slow full check must not undo a later one). */
export const newer = (cur: GettingStarted | null, next: GettingStarted): GettingStarted => (cur && !cur.quick && next.quick ? cur : next)

/** When to ask again by itself, in ms: a step that says it is only starting (`retry` seconds) is looked at again until the
 *  server stops saying so. Null when nothing is waiting. */
export const recheckAfter = (doc: GettingStarted | null): number | null => {
  const r = doc && !doc.quick ? doc.steps.find((s) => !s.ok && s.retry)?.retry : undefined
  return r ? r * 1000 : null
}

/** What an unticked step offers: a button that opens a screen, a command to copy, or only its sentence. */
export type StepOffer = { kind: 'screen'; screen: string; label: string } | { kind: 'command'; command: string } | { kind: 'none' }
export function offerFor(s: GettingStep): StepOffer {
  if (s.ok) return { kind: 'none' }
  if (s.action.startsWith('settings:')) return { kind: 'screen', screen: s.action.slice('settings:'.length), label: s.id === 'provider' ? 'Add a model provider' : 'Add a model first' }
  if (s.fix) return { kind: 'command', command: s.fix }
  return { kind: 'none' }
}

/** Put text on the clipboard. `navigator.clipboard` only exists on https and localhost, and the app is also served
 *  over a plain address on a home network, so fall back to a hidden textarea and the old copy command. */
export async function copyText(text: string): Promise<boolean> {
  try {
    if (typeof navigator !== 'undefined' && navigator.clipboard && window.isSecureContext) { await navigator.clipboard.writeText(text); return true }
  } catch { /* fall through to the old way */ }
  try {
    const t = document.createElement('textarea')
    t.value = text; t.setAttribute('readonly', ''); t.style.cssText = 'position:fixed;top:0;left:0;opacity:0'
    document.body.appendChild(t); t.select()
    const ok = document.execCommand('copy')
    t.remove()
    return ok
  } catch { return false }
}
