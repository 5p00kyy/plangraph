import type { Index } from '../graph'
import type { Effects } from '../types'
import type { Pending } from '../App'
import { Diff } from './Toasts'
import { fmtW } from '../util'
import { plainCheck } from '../plan-text'

/** A task the index has not seen yet (just added) is known only by its id: say it as words, not as a slug. */
const words = (id: string) => { const t = id.replace(/-+/g, ' ').trim(); return t.charAt(0).toUpperCase() + t.slice(1) }

export function Chip({ id, ix, onFocus, tone }: { id: string; ix: Index; onFocus?: (id: string) => void; tone?: string }) {
  const n = ix.by.get(id)
  return <button className={'nchip ' + (tone ?? '')} onClick={() => onFocus?.(id)} disabled={!onFocus || !n} title={id}>{n?.title ?? words(id)}</button>
}

export function EffectsSummary({ e, ix, compact, onFocus }: { e: Effects; ix: Index; compact?: boolean; onFocus?: (id: string) => void }) {
  const critSame = e.critical_before.join() === e.critical_after.join()
  const wDelta = e.critical_weight[1] - e.critical_weight[0]
  const none = !e.added.length && !e.removed.length && !e.status_changed.length && !e.newly_ready.length && !e.no_longer_ready.length
    && critSame && e.waves[0] === e.waves[1] && !e.new_checks.length && !e.cleared_checks.length && !wDelta
  const checkLabel = (c: string) => { const [code, id] = c.split(':'); return `${code}${id ? ' · ' + (ix.by.get(id)?.title ?? words(id)) : ''}` }
  return (
    <div className={'effects' + (compact ? ' compact' : '')} data-testid="effects">
      {none && <div className="fx-row dim">No change to status, what is ready, the longest chain or checks.</div>}
      {e.added.length > 0 && <div className="fx-row"><label>Added</label><div className="fx-v">{e.added.map((id) => <Chip key={id} id={id} ix={ix} onFocus={onFocus} tone="add" />)}</div></div>}
      {e.removed.length > 0 && <div className="fx-row"><label>Removed</label><div className="fx-v">{e.removed.map((id) => <span key={id} className="nchip del">{id}</span>)}</div></div>}
      {e.status_changed.length > 0 && (
        <div className="fx-row"><label>Status</label>
          <div className="fx-v col">{e.status_changed.map((s) => (
            <div key={s.id} className="fx-line"><Chip id={s.id} ix={ix} onFocus={onFocus} /><span className={'st-tag st-' + s.from}>{s.from}</span><span className="arrow">→</span><span className={'st-tag st-' + s.to}>{s.to}</span>{ix.by.get(s.id)?.children.length ? <span className="derived" title="Derived from its children, not written to the file">rolls up</span> : null}</div>
          ))}</div>
        </div>
      )}
      {e.newly_ready.length > 0 && <div className="fx-row"><label>Now ready</label><div className="fx-v">{e.newly_ready.map((id) => <Chip key={id} id={id} ix={ix} onFocus={onFocus} tone="good" />)}</div></div>}
      {e.no_longer_ready.length > 0 && <div className="fx-row"><label>No longer ready</label><div className="fx-v">{e.no_longer_ready.map((id) => <Chip key={id} id={id} ix={ix} onFocus={onFocus} tone="bad" />)}</div></div>}
      {(!critSame || wDelta !== 0) ? (
        <div className="fx-row"><label>Longest chain</label>
          <div className="fx-v col">
            <div className="fx-line mono">weight {fmtW(e.critical_weight[0])} <span className="arrow">→</span> <b className={wDelta > 0 ? 'bad' : wDelta < 0 ? 'good' : ''}>{fmtW(e.critical_weight[1])}</b>{wDelta !== 0 && <span className={wDelta > 0 ? 'bad' : 'good'}> ({wDelta > 0 ? '+' : ''}{fmtW(wDelta)})</span>}</div>
            {!critSame && <div className="fx-line path">{e.critical_after.map((id, i) => <span key={id}>{i > 0 && <span className="arrow">›</span>}<Chip id={id} ix={ix} onFocus={onFocus} tone={e.critical_before.includes(id) ? '' : 'add'} /></span>)}</div>}
          </div>
        </div>
      ) : !compact && <div className="fx-row dim"><label>Longest chain</label><div className="fx-v mono">unchanged · weight {fmtW(e.critical_weight[1])}</div></div>}
      {(e.waves[0] !== e.waves[1] || !compact) && <div className={'fx-row' + (e.waves[0] === e.waves[1] ? ' dim' : '')}><label>Rounds</label><div className="fx-v mono">{e.waves[0] === e.waves[1] ? <>unchanged · {e.waves[1]}</> : <>{e.waves[0]} <span className="arrow">→</span> <b>{e.waves[1]}</b></>}</div></div>}
      {e.new_checks.length > 0 && <div className="fx-row"><label>New warnings</label><div className="fx-v col">{(e.new_check_details && e.new_check_details.length ? e.new_check_details : null)?.map((c) => (
            <div key={c.code + (c.node ?? '')} className={`fx-check sev-${c.severity}`}>
              <b>{ix.by.get(c.node ?? '')?.title ?? words(c.node ?? '')}</b><span>{plainCheck(c.msg)}</span>
            </div>)) ?? e.new_checks.map((c) => <span key={c} className="nchip warn">{checkLabel(c)}</span>)}</div></div>}
      {e.cleared_checks.length > 0 && <div className="fx-row"><label>Cleared warnings</label><div className="fx-v col">{e.cleared_checks.map((c) => <span key={c} className="nchip good">{checkLabel(c)}</span>)}</div></div>}
    </div>
  )
}

export default function EffectsPreview({ pending, effects, ix, onApply, onCancel }: {
  pending: Pending; effects: Effects | null; ix: Index; onApply: () => void; onCancel: () => void
}) {
  return (
    <div className="modal-back lite" onMouseDown={(e) => { if (e.target === e.currentTarget) onCancel() }}>
      <div className="fxpop" role="dialog" aria-label="Edit preview" data-testid="effects-preview">
        <div className="fx-head">
          <span className="eyebrow">Preview</span>
          <h3>{pending.label}</h3>
        </div>
        {pending.busy && !effects && <div className="fx-load"><span className="spinner sm" /> Working out what this changes…</div>}
        {pending.error && <div className="fx-err" role="alert">{pending.error}</div>}
        {effects && <EffectsSummary e={effects} ix={ix} />}
        {pending.result && <Diff diff={pending.result.diff} open />}
        <div className="fx-foot">
          <span className="dim sm">Nothing is written until you apply.</span>
          <span className="grow" />
          <button className="btn" onClick={onCancel} data-testid="fx-cancel">Cancel <kbd>Esc</kbd></button>
          <button className="btn primary" onClick={onApply} disabled={!pending.result || pending.busy} data-testid="fx-apply">{pending.busy && pending.result ? 'Applying…' : 'Apply'} <kbd>↵</kbd></button>
        </div>
      </div>
    </div>
  )
}
