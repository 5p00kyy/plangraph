import type { Stage, TimelineRound } from './types'
import { buildOver, roundWord } from './task-state'

/** What GET /api/timeline adds for a lane-flow task: the card's own runs, and how to reach the raw Kanban card. */
export interface RoundRun { role: 'build' | 'review'; profile: string; outcome: string; started: number | null; ended: number | null; summary: string }
export type LaneRound = TimelineRound & { board?: string; runs?: RoundRun[]; kanban?: { card: string; board: string; url: string; cmd: string } }

export interface Step { key: string; who: 'build' | 'review'; label: string; tone: 'good' | 'bad' | 'warn' | 'live' | 'plain' | 'muted'; minutes: number | null; text: string }

const clean = (s: string) => s.replace(/`/g, '').replace(/\s+/g, ' ').trim()
const noLooked = (s: string) => s.split('\n').filter((l) => !/^\s*(?:[-*]\s*)?\**Looked\**\s*:/i.test(l)).join('\n')
const noNum = (s: string) => s.replace(/^\s*\d+[.)]\s*/, '')
export const clip = (s: string, n = 220) => { const t = clean(s); return t.length > n ? t.slice(0, n - 1).trimEnd() + '…' : t }

/** Words for one run of the card: who ran, how it ended. */
export function runWords(role: 'build' | 'review', outcome: string): Pick<Step, 'label' | 'tone'> {
  if (role === 'review') {
    if (outcome === 'changes_requested') return { label: 'Reviewer asked for changes', tone: 'warn' }
    if (outcome === 'completed') return { label: 'Reviewer approved it', tone: 'good' }
    if (outcome === 'running') return { label: 'Reviewer is reading it', tone: 'live' }
    if (outcome === 'blocked') return { label: 'Reviewer stopped', tone: 'bad' }
  } else {
    if (outcome === 'review_requested') return { label: 'Built it, sent to review', tone: 'plain' }
    if (outcome === 'completed') return { label: 'Built it', tone: 'plain' }
    if (outcome === 'running') return { label: 'Building now', tone: 'live' }
    if (outcome === 'rate_limited') return { label: 'Waited on a rate limit', tone: 'warn' }
    if (outcome === 'crashed' || outcome === 'timed_out' || outcome === 'gave_up') return { label: 'The worker stopped', tone: 'bad' }
    if (outcome === 'blocked') return { label: 'The worker is blocked', tone: 'bad' }
  }
  return { label: (role === 'review' ? 'Reviewer: ' : '') + outcome.replace(/_/g, ' '), tone: 'plain' }
}

const CRASHED = new Set(['crashed', 'timed_out', 'gave_up'])
/** A builder run that died (a dropped connection, a timeout) and that something else ran after: the factory just started it again. */
export const retriedRun = (u: RoundRun, later: boolean): boolean => u.role === 'build' && CRASHED.has(u.outcome) && later
const RETRY_LABEL: Record<string, string> = { crashed: 'Worker restarted after a dropped connection', timed_out: 'Worker ran out of time and was restarted', gave_up: 'Worker gave up and was restarted' }

/** The lines under one round: the card's runs when the server sent them, else the same story rebuilt from built / lead.
 *  `laterRound`: a later round exists, so a crash in this one was followed by another attempt even if it is the round's last run. */
export function steps(r: LaneRound, laterRound = false, stage?: Stage | null, waitingForReviewer = false): Step[] {
  // the newest round's build is over once the pipeline has moved past building: a run the board still lists as running is not "Building now"
  const over = !laterRound && r.outcome === 'in progress' && buildOver(stage)
  const waitStep: Step = waitingForReviewer ? { key: 'rv', who: 'review', label: 'Waiting for a reviewer', tone: 'muted', minutes: null, text: '' } : { key: 'rv', who: 'review', ...runWords('review', 'running'), minutes: null, text: '' }
  const reading = !laterRound && r.outcome === 'in progress' && stage === 'reviewing'
  if (r.runs?.length) {
    const out = r.runs.map((u, i) => {
      const retried = retriedRun(u, laterRound || (r.runs ?? []).slice(i + 1).length > 0)
      const w = retried ? { label: RETRY_LABEL[u.outcome] ?? RETRY_LABEL.crashed, tone: 'muted' as const } : runWords(u.role, over && u.role === 'build' && u.outcome === 'running' ? 'review_requested' : u.outcome)
      const mins = u.started != null && u.ended != null && u.ended >= u.started ? (u.ended - u.started) / 60 : null
      const text = u.role === 'review' && u.outcome === 'changes_requested'
        ? (r.lead?.fixes?.length ? r.lead.fixes.map(noNum).join(' · ') : u.summary)
        : u.outcome === 'rate_limited' || retried ? '' : noLooked(u.summary)
      return { key: `${i}:${u.role}:${u.outcome}`, who: u.role, ...w, minutes: mins, text: clip(text) }
    })
    if (reading && !out.some((x) => x.who === 'review')) out.push(waitStep)
    return out
  }
  const out: Step[] = []
  if (r.built.summary.trim() || r.outcome !== 'in progress' || over) {
    out.push({ key: 'b', who: 'build', label: 'Built it', tone: 'plain', minutes: r.built.minutes, text: clip(noLooked(r.built.summary)) })
  } else out.push({ key: 'b', who: 'build', label: 'Building now', tone: 'live', minutes: null, text: '' })
  if (r.lead) {
    const w = runWords('review', r.lead.verdict === 'changes' ? 'changes_requested' : r.lead.verdict === 'approve' ? 'completed' : 'blocked')
    out.push({ key: 'r', who: 'review', ...w, minutes: null, text: clip(r.lead.verdict === 'changes' && r.lead.fixes.length ? r.lead.fixes.map(noNum).join(' · ') : r.lead.lines.join(' ')) })
  } else if (reading) out.push(waitStep)
  return out
}

export const minutesWord = (m: number | null) => (m == null ? '' : m < 1 ? 'under a minute' : `${Math.round(m)} min`)

const OUT: Record<string, string> = { landed: 'landed', reworked: 'changes asked', stopped: 'stopped', 'in progress': 'in progress' }
/** A round that ended only because its worker crashed and a later round ran again did not fail the task: it is shown as a restart, not red. */
export const restarted = (r: LaneRound, laterRound: boolean): boolean =>
  laterRound && r.outcome === 'stopped' && (r.runs ?? []).length > 0 && !(r.runs ?? []).some((u) => u.outcome === 'blocked' || (u.role === 'review' && u.outcome !== 'completed')) && (r.runs ?? []).some((u) => retriedRun(u, true))
export const outcomeWord = (r: LaneRound, laterRound = false, stage?: Stage | null, needsYou = false) =>
  restarted(r, laterRound) ? 'restarted' : (!laterRound && roundWord(r.outcome, stage, needsYou)) || (OUT[r.outcome] ?? r.outcome)
export const roundTitle = (r: LaneRound, n: number) => {
  const why = { first: 'first build', checks: 'sent back by the checks', lead: 'sent back by the lead', owner: 'sent back by you' }[r.by]
  return `Round ${n} · ${why}`
}
/** The checks' verdict as one short phrase, or null when the checks did not run. */
export const checksWord = (r: LaneRound): { ok: boolean; text: string } | null => {
  const c = r.checked
  if (!c) return null
  return c.ok ? { ok: true, text: c.passed ? `checks passed (${c.passed})` : 'checks passed' } : { ok: false, text: c.failed ? `${c.failed} check${c.failed === 1 ? '' : 's'} failed` : 'checks failed' }
}
