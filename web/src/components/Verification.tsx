import { Check, Eye, X } from 'lucide-react'
import type { Pipeline, VerifyResult } from '../types'
import { tierWord } from '../pipeline'
import { approvedHold, friendlySummary } from '../plan-text'
import { plainReasons } from '../plan-text'

const lastLine = (s?: string) => (s ?? '').trim().split('\n').filter(Boolean).pop() ?? ''
const tests = (r?: { passed: number | null; failed: number | null } | null) => (r && r.passed != null ? `${r.passed} pass${r.failed ? `, ${r.failed} fail` : ''}` : null)

/** What the machine checked and what a reviewer said, in words: green and red per check, then the review. */
export default function Verification({ p, hideReasons = false }: { p: Pipeline; hideReasons?: boolean }) {
  const v: VerifyResult | null = p.verify
  const r = p.review
  const word = approvedHold(p) && p.stage !== 'landed' ? 'approved, your accept' : p.stage === 'landed' ? (p.tier === 'T1' ? 'landed, spot check' : p.tier === 'T2' || p.tier === 'T3' || !p.tier ? 'landed, you accepted' : 'landed by itself') : tierWord(p.tier)
  const crit = v?.criteria ?? []
  const strip = (t: string) => t.replace(/^(?:manual|you):\s*/i, '')
  const manualInCrit = new Set(crit.filter((c) => c.kind !== 'note' && (c.kind === 'manual' || c.kind === 'you' || c.ok == null)).map((c) => strip(c.source_line)))
  const manualOnly = (v?.manual ?? []).filter((m) => !manualInCrit.has(m))
  const reg = v?.regression
  const nowT = tests(reg?.now), wasT = tests(reg?.baseline)
  // when the checks, the scope note and the regression note are listed below, a pill and a one-line summary would only say them again
  // (and the sheet's header already says whose turn it is), so they are kept for a task with nothing listed
  const listed = crit.length > 0 || manualOnly.length > 0 || !!v?.scope || !!(reg && reg.ok != null && (nowT || wasT))
  const sumWord = listed && p.stage !== 'landed' ? '' : word
  const sumText = listed ? '' : p.summary
  return (
    <div className="verif" data-testid="verification">
      {(sumText || sumWord) && (
        <div className="vf-sum">
          {sumWord && <span className={'tier t-' + p.tier}><i />{sumWord}</span>}
          {sumText && <span className="vf-text num">{friendlySummary(sumText)}</span>}
        </div>
      )}
      {!hideReasons && p.reasons.length > 0 && <ul className="vf-why">{plainReasons(p.reasons).map((x, i) => <li key={i}>{x}</li>)}</ul>}
      {(crit.length > 0 || manualOnly.length > 0) && (
        <ul className="vf-list" data-testid="verify-criteria">
          {crit.map((c, i) => {
            const note = c.kind === 'note'
            const manual = !note && (c.kind === 'manual' || c.kind === 'you' || c.ok == null)
            return (
              <li key={i} className={manual || note ? 'mn' : c.ok ? 'ok' : 'no'}>
                <span className="vf-i">{manual || note ? <Eye size={12} /> : c.ok ? <Check size={12} /> : <X size={12} />}</span>
                <span className="vf-t">{strip(c.source_line)}{manual && <b> · yours to check</b>}{note && <b> · a note: no machine runs this</b>}
                  {!manual && !note && !c.ok && c.out_tail && <span className="vf-tail mono">{lastLine(c.out_tail)}</span>}</span>
                {c.dur_s != null && !manual && !note && <span className="vf-d num">{c.dur_s.toFixed(1)}s</span>}
              </li>
            )
          })}
          {manualOnly.map((m, i) => <li key={'m' + i} className="mn"><span className="vf-i"><Eye size={12} /></span><span className="vf-t">{m}<b> · yours to check</b></span></li>)}
        </ul>
      )}
      {v?.scope && (v.scope.ok
        ? <p className="vf-note">Stayed inside its own files{v.scope.owned_changed?.length ? ` (${v.scope.owned_changed.length} changed)` : ''}.</p>
        : <p className="vf-note bad">Touched files that are not its own: <span className="mono">{(v.scope.outside ?? []).join(', ') || 'unknown'}</span></p>)}
      {v?.tamper && !v.tamper.ok && (
        <p className="vf-note bad">Edited the checks themselves: <span className="mono">{(v.tamper.files ?? []).join(', ')}</span>{v.tamper.why?.length ? `. ${v.tamper.why.join('; ')}` : ''}</p>
      )}
      {reg && reg.ok != null && (nowT || wasT) && (
        <p className={'vf-note' + (reg.ok ? '' : ' bad')}>{reg.ok ? 'No regressions.' : 'Something that passed before fails now.'} Tests {nowT ?? 'unknown'}{wasT ? ` (was ${wasT})` : ''}.</p>
      )}
      {r && (
        <div className={'vf-review rv-' + r.verdict} data-testid="review-verdict">
          <b>{r.verdict === 'approve' ? 'Reviewer approved' : r.verdict === 'changes' ? 'Reviewer wants changes' : 'Reviewer blocked it'}</b>
          {(r.lines ?? []).slice(0, 3).map((l, i) => <p key={i}>{l}</p>)}
        </div>
      )}
    </div>
  )
}
