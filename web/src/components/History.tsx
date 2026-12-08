import { useEffect, useState } from 'react'
import { api } from '../api'
import type { TimelineRound } from '../types'

const ACTIONS: Record<string, string> = { accept: 'accepted it', changes: 'sent it back', reject: 'rejected it', stop: 'stopped it' }
const min = (m: number | null | undefined) => (m == null ? null : m < 1 ? 'under a minute' : `${Math.round(m)} min`)
const plural = (n: number, w: string) => `${n} ${w}${n === 1 ? '' : 's'}`
const clip = (s: string, n = 220) => { const t = s.replace(/`/g, '').replace(/\s+/g, ' ').trim(); return t.length > n ? t.slice(0, n - 1).trimEnd() + '…' : t }
const WHY: Record<string, string> = { first: 'first build', checks: 'sent back by the checks', lead: 'sent back by the lead', owner: 'sent back by you' }
const time = (t: number) => new Date(t * 1000).toLocaleString([], { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' })
const unlook = (s: string) => s.split('\n').filter((l) => !/^\s*(?:[-*]\s*)?\**Looked\**\s*:/i.test(l)).join('\n')
const png = /[\w@%+=:,./~\\-]+\.png\b/gi
const noFix = (s: string) => s.replace(/^\s*\d+[.)]\s*/, '')

/** Every round a task went through: what the worker built and looked at, the checks, what the lead said, what you did. */
export default function History({ path, id, stamp }: { path: string; id: string; stamp: number }) {
  const [rounds, setRounds] = useState<TimelineRound[] | null>(null)
  useEffect(() => {
    let live = true
    api.timeline(path, id).then((r) => { if (live) setRounds(r) })
    return () => { live = false }
  }, [path, id, stamp])
  if (!rounds?.length) return null
  const calm = rounds.length === 1 && rounds[0].outcome === 'landed'
  return (
    <details className="more history" open={!calm} data-testid="history" key={id + ':' + (calm ? 'c' : 'o')}>
      <summary>History · {plural(rounds.length, 'round')}</summary>
      <ol className="hx">{rounds.map((r, i) => <Round key={r.card} r={r} n={i + 1} />)}</ol>
    </details>
  )
}

function Round({ r, n }: { r: TimelineRound; n: number }) {
  const took = min(r.built.minutes)
  const notes = r.comments.length + r.attachments.length
  const ck = r.checked
  const lead = r.lead
  const fixes = lead?.fixes?.length ? lead.fixes : []
  return (
    <li className={'hx-round o-' + r.outcome.replace(' ', '-')} data-testid={'round-' + n}>
      <div className="hx-head">
        <i className="hx-dot" aria-hidden />
        <b>Round {n}</b><span className="dim">· {WHY[r.by]}{took ? ` · ${took}` : ''}</span>
        <span className="hx-out">{r.outcome === 'landed' ? 'landed' : r.outcome === 'stopped' ? 'stopped' : r.outcome === 'in progress' ? 'in progress' : ''}</span>
      </div>
      <dl className="hx-rows">
        {r.by === 'owner' && r.note && <Row k="Asked">{clip(r.note, 300)}</Row>}
        <Row k="Built">
          {unlook(r.built.summary).trim() ? clip(unlook(r.built.summary)) : <span className="dim">{r.outcome === 'in progress' ? 'still at work' : 'no report on the card'}</span>}
          {r.built.rate_limited_minutes >= 1 && <span className="dim"> · waited {min(r.built.rate_limited_minutes)} on rate limits</span>}
        </Row>
        {(r.looked.line || r.looked.shots.length > 0) && (
          <Row k="Looked">
            {lookedText(r.looked) && clip(lookedText(r.looked), 260)}
            {r.looked.shots.length > 0 && <span className="hx-files mono">{r.looked.shots.map((s) => s.split('/').pop()).join(', ')}</span>}
          </Row>
        )}
        {ck && (
          <Row k="Checks">
            <span className={ck.ok ? 'good' : 'bad'}>{ck.ok ? 'all passed' : ck.failed ? `${ck.failed} failed` : 'failed'}</span>
            {ck.ok && ck.passed > 0 && <span className="dim"> · {plural(ck.passed, 'check')}</span>}
            {!ck.ok && ck.passed > 0 && <span className="dim"> · {ck.passed} passed</span>}
            {ck.lines.length > 0 && <ul className="hx-fails">{ck.lines.map((l, i) => <li key={i}>{clip(l, 200)}</li>)}</ul>}
          </Row>
        )}
        {lead && (
          <Row k="Lead">
            {lead.verdict === 'approve' ? 'approved it' : lead.verdict === 'block' ? 'blocked it' : lead.verdict === 'changes'
              ? (fixes.length ? `asked for ${plural(fixes.length, 'fix')}` : 'asked for changes') : 'gave no clear verdict'}
            {fixes.length > 0 ? <FixList items={fixes} /> : lead.verdict !== 'approve' && lead.lines.length > 0 &&
              <ul className="hx-fails">{lead.lines.slice(0, 3).map((l, i) => <li key={i}>{clip(l, 200)}</li>)}</ul>}
            {lead.add_checks.length > 0 && <span className="dim"> · added {plural(lead.add_checks.length, 'check')}</span>}
          </Row>
        )}
        {r.you && (
          <Row k="You">{ACTIONS[r.you.action] ?? r.you.action}{r.you.note && <span className="dim"> · {clip(r.you.note, 200)}</span>}</Row>
        )}
      </dl>
      {notes > 0 && (
        <details className="hx-notes">
          <summary>Card notes ({notes})</summary>
          {r.comments.map((c, i) => (
            <div key={i} className="hx-note"><span className="dim">{c.author} · {time(c.at)}</span><p>{c.body}</p></div>
          ))}
          {r.attachments.length > 0 && <div className="hx-note"><span className="dim">Attached</span><p className="mono">{r.attachments.map((a) => a.name).join(', ')}</p></div>}
        </details>
      )}
    </li>
  )
}

function lookedText(l: TimelineRound['looked']) {
  return l.line.replace(png, '').replace(/[\s,;]*(and)?[\s,;]*$/i, '').replace(/\s*(,\s*)+(?=[.;]|$)/g, '').replace(/[\s,;:]+$/, '').trim()
}

function Row({ k, children }: { k: string; children: React.ReactNode }) {
  return <div className="hx-row"><dt>{k}</dt><dd>{children}</dd></div>
}

function FixList({ items }: { items: string[] }) {
  return <ol className="hx-fixes">{items.map((f, i) => <li key={i}>{clip(noFix(f), 240)}</li>)}</ol>
}
