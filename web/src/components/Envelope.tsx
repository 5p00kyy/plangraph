import { useCallback, useEffect, useState, type ReactNode } from 'react'
import { ShieldCheck } from 'lucide-react'
import { api } from '../api'
import { useIsPhone } from '../phone'
import type { Autopilot, PauseLevel } from '../types'

/**
 * The safety envelope: one screen, four corners — what runs unattended, what always stops,
 * trust per work type, and the Stop-the-line switch. Every rule shown comes back from
 * GET /api/envelope, which reads the policy the factory actually enforces and the trust
 * ledger's constants, so the screen re-states nothing and cannot drift from the factory.
 *
 * Mounted by the app shell with <Envelope path={planPath} />.
 */

interface EnvRow { id: string; tier: string | null; text: string }
interface EnvCell { clean: number; escaped: number; trust: number }
interface EnvProfile { profile: string; revoked: boolean; breach: { kind: string; file?: string } | null; cells: Record<string, EnvCell> }
interface EnvelopeData {
  path: string
  autopilot: Autopilot
  unattended: EnvRow[]
  stops: EnvRow[]
  trust: {
    rules: { clean_every: number; step: number; max: number; bands: string[] }
    recorded: boolean
    note: string
    profiles: EnvProfile[]
  }
}

type LineState = 'run' | 'sending' | 'now'

const varc = (v: string) => `var(${v})`

function lineState(a: Autopilot): LineState {
  if (a.pause === 'now') return 'now'
  return a.paused ? 'sending' : 'run'
}

function Section({ title, hint, children }: { title: string; hint?: string; children: ReactNode }) {
  return (
    <section style={{
      border: `1px solid ${varc('--line-2')}`,
      borderRadius: 6,
      background: varc('--surface'),
      padding: '9px 11px',
      minHeight: 0,
      overflow: 'hidden',
      display: 'flex',
      flexDirection: 'column',
      gap: 6,
    }}>
      <header style={{ display: 'flex', alignItems: 'baseline', gap: 8 }}>
        <h3 style={{ margin: 0, fontSize: 11, letterSpacing: '.08em', textTransform: 'uppercase', color: varc('--text-3'), fontWeight: 600 }}>{title}</h3>
        {hint && <span style={{ fontSize: 11, color: varc('--text-4') }}>{hint}</span>}
      </header>
      {children}
    </section>
  )
}

function TierChip({ tier }: { tier: string | null }) {
  if (!tier) return <span style={{ width: 26 }} />
  const c = tier === 'T0' ? ['--green-soft', '--green'] : ['--you-soft', '--you-ink']
  return (
    <span style={{
      fontFamily: varc('--mono'),
      fontSize: 10.5,
      padding: '1px 6px',
      borderRadius: 3,
      background: varc(c[0]),
      color: varc(c[1]),
      border: `1px solid ${varc('--line')}`,
      flex: '0 0 auto',
    }}>{tier}</span>
  )
}

/** One rule line: a tier chip (what runs unattended) or a stop dot (what always stops) plus the sentence. */
function RuleRow({ tier, text }: { tier?: string | null; text: string }) {
  return (
    <div style={{ display: 'flex', alignItems: 'baseline', gap: 8, fontSize: 12.5, lineHeight: 1.4, color: varc('--text-2') }}>
      {tier !== undefined ? <TierChip tier={tier} /> : (
        <span aria-hidden style={{ width: 7, height: 7, borderRadius: 2, background: varc('--red'), flex: '0 0 auto', transform: 'translateY(1px)' }} />
      )}
      <span>{text}</span>
    </div>
  )
}

/** The Stop-the-line switch: three states of the factory's own autopilot (running / stop sending / stop now). */
function LineSwitch({ autopilot, lane, busy, onSet }: { autopilot: Autopilot; lane: boolean; busy: boolean; onSet: (p: PauseLevel) => void }) {
  const cur = lineState(autopilot)
  const opts: { id: LineState; label: string; value: PauseLevel; disabled?: boolean; hint?: string }[] = [
    { id: 'run', label: 'Running', value: false },
    { id: 'sending', label: 'Stop sending', value: 'sending' },
    { id: 'now', label: 'Stop now', value: 'now', disabled: !lane, hint: 'lane plans only' },
  ]
  return (
    <div role="group" aria-label="Stop the line" style={{ display: 'flex', gap: 4, alignItems: 'center' }}>
      {opts.map(o => {
        const active = cur === o.id
        const dead = o.disabled || busy || active
        return (
          <button
            key={o.id}
            className={`btn sm ${active && o.id !== 'now' ? 'primary' : o.id === 'now' ? 'danger' : ''}`}
            disabled={dead}
            title={o.disabled ? o.hint : `Stop the line: ${o.label.toLowerCase()}`}
            onClick={() => onSet(o.value)}
            style={active
              ? (o.id === 'now'
                ? { background: varc('--red'), borderColor: varc('--red'), color: '#14101f' }
                : { background: o.id === 'run' ? varc('--green') : varc('--you'), borderColor: o.id === 'run' ? varc('--green') : varc('--you'), color: o.id === 'run' ? varc('--on-primary') : '#14101f' })
              : {}}
          >{o.label}</button>
        )
      })}
    </div>
  )
}

export default function Envelope({ path }: { path: string }) {
  const [data, setData] = useState<EnvelopeData | null>(null)
  const [err, setErr] = useState('')
  const [busy, setBusy] = useState(false)
  // Same breakpoint as the app shell (web/src/phone.ts): on a phone the two rule columns stack and
  // the screen scrolls instead of clipping, and the switch drops to its own row so the title keeps its width.
  const phone = useIsPhone()

  const load = useCallback(async () => {
    try {
      const r = await fetch('/api/envelope?' + new URLSearchParams({ path }), { credentials: 'same-origin' })
      const j = await r.json().catch(() => null)
      if (!r.ok) {
        setErr(typeof j?.detail === 'string' ? j.detail : `The envelope could not be loaded (${r.status}).`)
        return
      }
      setData(j as EnvelopeData)
      setErr('')
    } catch {
      setErr('Cannot reach the plangraph API.')
    }
  }, [path])

  useEffect(() => { void load() }, [load])

  const setLine = async (p: PauseLevel) => {
    setBusy(true)
    try {
      const res = await api.setPaused(path, p)
      if (res && 'error' in res) { setErr(res.error); return }
      void load() // the server is the source of truth: re-fetch the whole envelope (the stop list depends on the line's state)
    } finally {
      setBusy(false)
    }
  }

  if (err) {
    return (
      <div style={{ display: 'flex', height: '100%', alignItems: 'center', justifyContent: 'center', color: varc('--red'), fontSize: 13, padding: 20, textAlign: 'center' }}>
        <span>{err} <button className="btn sm ghost" style={{ marginLeft: 8 }} onClick={() => void load()}>Try again</button></span>
      </div>
    )
  }
  if (!data) {
    return <div style={{ display: 'flex', height: '100%', alignItems: 'center', justifyContent: 'center', color: varc('--text-3'), fontSize: 13 }}>Loading the envelope…</div>
  }

  const { autopilot: ap, trust, unattended, stops } = data
  const lane = ap.flow === 'lane'
  const base = data.path.split('/').pop()?.replace(/\.md$/, '') || data.path
  const r = trust.rules

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 8, minHeight: '100%', padding: 10 }}>
      {/* header: name + the switch; on the phone the switch takes its own row so the title and status stay readable */}
      <header style={{ display: 'flex', flexWrap: phone ? 'wrap' : undefined, alignItems: 'center', gap: 10, rowGap: 8, minHeight: 40 }}>
        <ShieldCheck size={17} style={{ color: varc('--green'), flex: '0 0 auto' }} />
        <div style={{ minWidth: 0, flex: phone ? '1 1 140px' : undefined }}>
          <div style={{ fontSize: 14.5, fontWeight: 600, color: varc('--text'), whiteSpace: phone ? 'normal' : 'nowrap', overflow: phone ? undefined : 'hidden', textOverflow: phone ? undefined : 'ellipsis' }}>
            Safety envelope — <span style={{ color: varc('--text-2'), fontWeight: 400 }}>{base}</span>
          </div>
          <div style={{ fontSize: 11, color: varc('--text-3') }}>
            autonomy: <b style={{ color: ap.mode === 'auto' ? varc('--green') : varc('--you-ink'), fontWeight: 600 }}>{ap.mode}</b>
            {ap.paused && <> · <span style={{ color: varc('--red') }}>{ap.pause === 'now' ? 'stopped now' : 'stop sending'}</span></>}
            {lane && <> · lane</>}
          </div>
        </div>
        {!phone && <div style={{ flex: 1 }} />}
        <div style={phone ? { width: '100%' } : undefined}>
          <LineSwitch autopilot={ap} lane={lane} busy={busy} onSet={p => void setLine(p)} />
        </div>
      </header>

      {/* the two rule columns; stacked on the phone so every row is reachable in the scroll */}
      <div style={{ display: 'grid', gridTemplateColumns: phone ? '1fr' : '1fr 1fr', gap: 8, flex: phone ? 'none' : '1 1 0', minHeight: phone ? undefined : 0 }}>
        <Section title="Runs without you" hint={ap.mode === 'auto' ? 'when autonomy is auto' : 'autonomy is not auto'}>
          {unattended.map(x => <RuleRow key={x.id} tier={x.tier} text={x.text} />)}
        </Section>
        <Section title="Always comes to you" hint="the factory stops, not guesses">
          {stops.map(x => <RuleRow key={x.id} text={x.text} />)}
        </Section>
      </div>

      {/* trust per work type */}
      <Section title="Trust, earned per work type" hint={`${r.clean_every} clean → +${r.step.toFixed(2)}, cap ${r.max.toFixed(2)} · an escape sets that cell to zero · a breach revokes everywhere`}>
        {trust.note
          ? <div style={{ fontSize: 12, color: varc('--red') }}>{trust.note}</div>
          : trust.profiles.length === 0
            ? <div style={{ fontSize: 12.5, color: varc('--text-3') }}>No trust recorded yet — every profile starts at zero and earns it, work by work.</div>
            : trust.profiles.map(p => (
              <div key={p.profile} style={{ display: 'flex', alignItems: 'baseline', gap: 10, fontSize: 12.5, flexWrap: 'wrap' }}>
                <span style={{ fontFamily: varc('--mono'), color: varc('--text'), minWidth: 90 }}>{p.profile}</span>
                {p.revoked
                  ? <span style={{ color: varc('--red') }}>revoked{p.breach ? ` (${p.breach.kind}${p.breach.file ? `: ${p.breach.file}` : ''})` : ''} — reinstatement starts it from zero</span>
                  : Object.keys(p.cells).length === 0
                    ? <span style={{ color: varc('--text-4') }}>no work of record yet</span>
                    : Object.entries(p.cells).map(([k, c]) => (
                      <span key={k} style={{ color: c.trust >= r.max ? varc('--green') : c.trust === 0 ? varc('--text-4') : varc('--text-2') }}>
                        {k} <b style={{ fontFamily: varc('--mono') }}>{c.trust.toFixed(2)}</b>
                        <span style={{ color: varc('--text-4') }}> · {c.clean} clean{c.escaped ? `, ${c.escaped} escaped` : ''}</span>
                      </span>
                    ))}
              </div>
            ))}
      </Section>
    </div>
  )
}
