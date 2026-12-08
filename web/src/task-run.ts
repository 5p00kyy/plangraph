// Runs of "Ask your agent / a researcher": module scope, like newplan-store, so closing the task sheet loses nothing
// and the poll keeps going. One run per task (plan path + node id).
import { useSyncExternalStore } from 'react'
import { ApiError, runTask, taskRunJob } from './api'

export interface TaskRun { job: string; state: 'running' | 'ready' | 'failed'; startedAt: number; error: string | null; finding: string | null }

const runs = new Map<string, TaskRun>()
const subs = new Set<() => void>()
const timers = new Map<string, ReturnType<typeof setInterval>>()
let snap: Record<string, TaskRun> = {}
const emit = () => { snap = Object.fromEntries(runs); subs.forEach((f) => f()) }
export const taskKey = (path: string, node: string) => path + '\u0000' + node

/** The current run for this task, and re-render when it changes. */
export function useTaskRun(path: string, node: string): TaskRun | undefined {
  return useSyncExternalStore((f) => { subs.add(f); return () => { subs.delete(f) } }, () => snap)[taskKey(path, node)]
}

const plain = (e: unknown) => (e instanceof ApiError ? e.message : 'Could not reach the plangraph server. Nothing was started.')

/** Press the button: start the run and poll it. `onDone` runs once when the run ends (the sheet reloads the plan). */
export async function startTaskRun(path: string, node: string, onDone: () => void): Promise<void> {
  const k = taskKey(path, node)
  if (runs.get(k)?.state === 'running') return
  runs.set(k, { job: '', state: 'running', startedAt: Date.now(), error: null, finding: null }); emit()
  try {
    const { job } = await runTask(path, node)
    runs.set(k, { ...runs.get(k)!, job }); emit()
    const poll = async () => {
      const cur = runs.get(k)
      if (!cur || cur.state !== 'running') return
      try {
        const r = await taskRunJob(job)
        if (r.state === 'ready') { stop(k); runs.set(k, { ...cur, state: 'ready', finding: r.finding_path ?? null }); emit(); onDone() }
        else if (r.state === 'failed') { stop(k); runs.set(k, { ...cur, state: 'failed', error: r.error || 'It did not finish.' }); emit(); onDone() }
      } catch { /* a dropped poll: the next one comes in 3 s */ }
    }
    timers.set(k, setInterval(poll, 3000)); void poll()
  } catch (e) { runs.set(k, { job: '', state: 'failed', startedAt: Date.now(), error: plain(e), finding: null }); emit() }
}
function stop(k: string) { const t = timers.get(k); if (t) { clearInterval(t); timers.delete(k) } }
/** Clear a finished or failed run from view (the "Try again" path). */
export function clearTaskRun(path: string, node: string) { const k = taskKey(path, node); stop(k); runs.delete(k); emit() }
