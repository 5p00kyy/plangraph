import { useEffect, useState } from 'react'
import { Bot, Check, FileText, Loader2, Search } from 'lucide-react'
import { readNote } from '../api'
import type { Index } from '../graph'
import type { Op, PlanView, PNode } from '../types'
import { WHO_LABEL, findingOf, whoIsExplicit, whoOf, type Who } from '../who'
import { isCodePlan, markDoneOps, ownerMismatch, whoAsk, whoHint, whoWorking, whosFor } from '../vocab'
import { clearTaskRun, startTaskRun, useTaskRun } from '../task-run'
import { obsidianUrl } from '../util'
import Markdown from './Markdown'
import { Section } from './ui'

type EditFn = (label: string, ops: Op[], opts?: { instant?: boolean; inverse?: Op[] }) => void

/** Who does this task: four plain choices that write `who::`, and for your agent / a researcher the button that starts it.
 *  Nothing starts by itself. Shown for open leaf tasks and for any task that already has a finding. */
export default function WhoPanel({ plan, ix, n, edit, onChanged }: { plan: PlanView; ix: Index; n: PNode; edit: EditFn; onChanged: () => void }) {
  const code = isCodePlan(plan.meta)
  const who = whoOf(n, code)
  const explicit = whoIsExplicit(n)
  const run = useTaskRun(plan.path, n.id)
  const finding = findingOf(n) || (run?.state === 'ready' ? run.finding ?? '' : '')
  const open = n.eff !== 'done' && n.eff !== 'dropped'
  const ask = whoAsk(who, code)
  const mine = who === 'you' && open && n.kind !== 'decision' && n.kind !== 'gate'
  const mismatch = open && ownerMismatch(who, n)
  const waiting = !n.ready && open && n.eff === 'waiting'
  const pick = (w: Who) => {
    if (w === who && explicit) return
    const prev = explicit ? who : null   // the server keeps `who` out of `fields`; the flag says whether the task wrote its own
    edit(`${n.title}: ${WHO_LABEL[w]} does this`, [{ op: 'set', node: n.id, field: 'who', value: w }], { instant: true, inverse: [{ op: 'set', node: n.id, field: 'who', value: prev }] })
  }
  const done = () => { const { ops, inverse } = markDoneOps(n); edit(`Done: “${n.title}”`, ops, { instant: true, inverse }) }
  const choices = whosFor(code, who)
  return (
    <Section title="Who does this">
      <div className="who-sel" role="radiogroup" aria-label="Who does this" data-testid="who-select" style={{ '--who-n': choices.length, '--who-m': choices.length === 4 ? 2 : choices.length } as React.CSSProperties}>
        {choices.map((w) => (
          <button key={w} role="radio" aria-checked={who === w} className={'who-opt w-' + w + (who === w ? ' on' : '')} data-testid={'who-' + w} onClick={() => pick(w)}>
            {WHO_LABEL[w]}
          </button>
        ))}
      </div>
      <p className="hint who-hint" data-testid="who-hint">{whoHint(who, code)}{!explicit && ' (Worked out from the plan; pick one to set it.)'}</p>

      {mine && (
        <div className="who-mine">
          <button className="btn primary" data-testid="mark-done" onClick={done}><Check size={14} aria-hidden /> I did this, mark done</button>
        </div>
      )}
      {mismatch && (
        <p className="who-mismatch" role="note" data-testid="who-mismatch">The task text says you do this. <button className="link" data-testid="make-mine" onClick={() => pick('you')}>Make it mine</button></p>
      )}

      {ask && open && (
        <div className="who-ask">
          {run?.state === 'running'
            ? <p className="who-run" role="status" data-testid="who-running"><Loader2 size={14} className="spin" aria-hidden /> {whoWorking(who, code)}<RunClock since={run.startedAt} /><span className="dim"> It only reads and writes one note; nothing else changes. You can close this.</span></p>
            : <button className="btn primary" data-testid="who-ask" onClick={() => void startTaskRun(plan.path, n.id, onChanged)}>
                {who === 'agent' ? <Bot size={14} aria-hidden /> : <Search size={14} aria-hidden />} {finding ? whoAsk(who, code, true) : ask}
              </button>}
          {waiting && !run && <p className="hint">It still waits for {ix.title((n.waiting_on ?? [])[0] ?? '') || 'something else'}. You can ask now if you like.</p>}
          {run?.state === 'failed' && (
            <p className="who-err" role="alert" data-testid="who-failed">{run.error} <button className="link" onClick={() => clearTaskRun(plan.path, n.id)}>Dismiss</button></p>
          )}
        </div>
      )}
      {!ask && who === 'builder' && open && !code && <p className="hint warn">This plan has no repo, so nothing can build it. Add a repo to the plan, or give the task to someone else.</p>}

      {finding && <Finding path={finding} vault={plan.vault} done={run?.state === 'ready'} />}
      {finding && open && (who === 'agent' || who === 'researcher') && (
        <p className="hint who-next" data-testid="who-next">
          That was a read-only look: nothing was changed. Read the finding, then do what it says yourself (or ask your agent to),
          and press <b>Mark done</b> once the “done when” lines are true.{' '}
          <button className="link" data-testid="who-next-done" onClick={done}>Mark done</button>
        </p>
      )}
    </Section>
  )
}

function RunClock({ since }: { since: number }) {
  const [now, setNow] = useState(Date.now())
  useEffect(() => { const t = setInterval(() => setNow(Date.now()), 1000); return () => clearInterval(t) }, [])
  const s = Math.max(0, Math.round((now - since) / 1000))
  return <span className="dim"> · {s < 60 ? `${s} s` : `${Math.floor(s / 60)} min ${s % 60} s`}</span>
}

/** What came back: the note's text when the server hands notes out, and always a link that opens it in Obsidian. */
function Finding({ path, vault, done }: { path: string; vault?: string; done: boolean }) {
  const [text, setText] = useState<string | null | undefined>(undefined)
  useEffect(() => { let on = true; setText(undefined); readNote(path).then((t) => { if (on) setText(t) }); return () => { on = false } }, [path, done])
  return (
    <div className="who-finding" data-testid="who-finding">
      <p className="who-fh"><FileText size={13} aria-hidden /> {done ? 'Finished. It wrote this note; check it, then tick the task off.' : 'Finding'} <a className="link" href={obsidianUrl(path, vault)} data-testid="who-finding-link">{path.split('/').pop()}</a></p>
      {text ? <div className="who-ftext"><Markdown text={text.replace(/^---\n[\s\S]*?\n---\n?/, '')} /></div> : text === undefined ? null : <p className="hint mono who-fpath">{path}</p>}
    </div>
  )
}
