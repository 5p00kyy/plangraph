import { useEffect, useMemo, useRef, useState } from 'react'
import { ApiError, jsonHeaders } from '../api'
import GettingStarted from './GettingStarted'
import { RolesSettings } from './RolesSettings'
import { copyText } from '../getting-started'
import { defaultHosted, hostedBlocked, hostedChoices, pickable, recheckDelay, signInOnly, usable, type GatewayState, type Provider } from '../providers'

/** Settings: plangraph's own (from the server's schema, so every setting appears here with its help text)
 *  and the agent side (which profile does each job, what model it runs, which providers exist).
 *  Nothing is written until Save / Apply, and agent changes show the exact steps first. */

interface Setting {
  key: string; section: string; label: string; help: string; type: 'str' | 'int' | 'bool' | 'choice' | 'path'
  default: unknown; env: string; choices: string[]; min: number | null; max: number | null; restart: boolean
  value: unknown; source: 'env' | 'file' | 'default'
}
interface SettingsDoc { sections: { id: string; help: string }[]; path: string; settings: Setting[] }
interface Role {
  role: string; label: string; help: string; profile: string; exists: boolean; model: string; provider: string
  notes: string[]; ok: boolean; optional: boolean
}
interface AgentDoc {
  agent: string; installed: boolean; roles: Role[]; profiles?: string[]
  notes: { state: 'warn' | 'fix'; say: string; fix?: string }[]
  concurrency?: { per_profile?: number | null; total?: number | null }
}
type Step = { role: string; do: string; say: string }
type Test = { ok: boolean; secs?: number; said?: string; error?: string }

const TABS: { id: string; label: string }[] = [
  { id: 'start', label: 'Getting started' }, { id: 'agent', label: 'Agent and models' }, { id: 'general', label: 'General' }, { id: 'roles', label: 'Who does what' },
  { id: 'plans', label: 'New plans' }, { id: 'limits', label: 'Limits' }, { id: 'advanced', label: 'Advanced' },
]

async function req<T>(url: string, body?: unknown): Promise<T> {
  const r = await fetch(url, body === undefined ? undefined : { method: 'POST', headers: jsonHeaders(), body: JSON.stringify(body) })
  const j = /json/i.test(r.headers.get('content-type') ?? '') ? await r.json() : null
  if (!r.ok) throw new ApiError(r.status, typeof j?.detail === 'string' ? j.detail : r.statusText)
  return j as T
}

export function Settings({ onClose, toast, start, onMakePlan }: {
  onClose: () => void; toast: (t: { kind: 'info' | 'error' | 'warn'; title: string; body?: string }) => void; start?: string; onMakePlan?: () => void
}) {
  // `start` is a tab id, optionally with ':add' (Settings > Agent and models with the Add a model provider form open)
  const [tab, setTabRaw] = useState((start ?? 'agent').split(':')[0])
  const [openAdd, setOpenAdd] = useState((start ?? '').endsWith(':add'))
  const setTab = (t: string) => { setTabRaw(t.split(':')[0]); setOpenAdd(t.endsWith(':add')) }
  const [doc, setDoc] = useState<SettingsDoc | null>(null)
  const [err, setErr] = useState<string | null>(null)
  const load = () => req<SettingsDoc>('/api/settings').then(setDoc, (e) => setErr((e as Error).message))
  useEffect(() => { void load() }, [])
  useEffect(() => {
    const k = (e: KeyboardEvent) => { if (e.key === 'Escape' && !(e.target as HTMLElement)?.closest?.('[data-no-esc]')) { e.preventDefault(); e.stopPropagation(); onClose() } }
    window.addEventListener('keydown', k, true); return () => window.removeEventListener('keydown', k, true)
  }, [onClose])

  return (
    <div className="modal-back" onMouseDown={(e) => { if (e.target === e.currentTarget) onClose() }}>
      <div className="modal settings" role="dialog" aria-label="Settings" data-testid="settings">
        <nav className="st-nav">
          <h3>Settings</h3>
          {TABS.map((t) => <button key={t.id} className={'st-tab' + (tab === t.id ? ' on' : '')} onClick={() => setTab(t.id)} data-testid={'st-tab-' + t.id}>{t.label}</button>)}
          <span className="grow" />
          {doc && <p className="st-path" title={`${doc.path}\nEdit this file by hand if you prefer; the app reads it on every change.`}>{doc.path.split(/(?<=\/)/).map((seg, i) => <span key={i}>{seg}<wbr /></span>)}</p>}
        </nav>
        <div className="st-main" style={{ minHeight: 0 }}>
          <div className="st-head"><span className="grow" /><button className="icon-btn" onClick={onClose} aria-label="Close">×</button></div>
          <div className="st-body">
            {err && <p className="hint warn">Couldn't load settings: {err}</p>}
            {tab === 'start' && <section className="st-sec"><GettingStarted embedded onScreen={(t) => setTab(t)} onMakePlan={() => { onClose(); onMakePlan?.() }} /></section>}
            {tab === 'agent' && <AgentPage toast={toast} openAdd={openAdd} onAdded={openAdd ? () => setTab('start') : undefined} />}
            {tab !== 'agent' && tab !== 'start' && doc && <>
              <SectionForm key={tab} doc={doc} section={tab === 'roles' ? 'roles' : tab} toast={toast} onSaved={load} />
              {tab === 'roles' && <RolesSettings toast={toast} />}
            </>}
          </div>
        </div>
      </div>
    </div>
  )
}

// ---------------------------------------------------------------- plangraph's own settings --
function SectionForm({ doc, section, toast, onSaved }: { doc: SettingsDoc; section: string; toast: Parameters<typeof Settings>[0]['toast']; onSaved: () => void }) {
  const items = doc.settings.filter((s) => s.section === section)
  const help = doc.sections.find((s) => s.id === section)?.help
  const [draft, setDraft] = useState<Record<string, unknown>>({})
  const [busy, setBusy] = useState(false)
  const [errs, setErrs] = useState<string | null>(null)
  const dirty = Object.keys(draft).filter((k) => String(draft[k] ?? '') !== String(items.find((s) => s.key === k)?.value ?? ''))
  const save = async () => {
    setBusy(true); setErrs(null)
    try {
      const r = await req<{ changed: { key: string }[]; restart: boolean; shadowed: string[] }>('/api/settings', { changes: Object.fromEntries(dirty.map((k) => [k, draft[k]])) })
      setDraft({}); onSaved()
      const bits = [r.changed.length ? `${r.changed.length} changed` : 'nothing changed']
      if (r.restart) bits.push('restart plangraph for it to take effect')
      if (r.shadowed.length) bits.push(`an environment variable still overrides ${r.shadowed.join(', ')}`)
      toast({ kind: r.shadowed.length ? 'warn' : 'info', title: 'Settings saved', body: bits.join('; ') })
    } catch (e) { setErrs((e as Error).message) } finally { setBusy(false) }
  }
  return <section className="st-sec" data-testid={'st-sec-' + section}>
    {help && <p className="st-lede">{help}</p>}
    {section === 'roles' && <p className="hint">Names of agent profiles. To change which <b>model</b> a profile runs, use Agent and models. A plan can still name its own profiles at the top of its file.</p>}
    {items.map((s) => <Field key={s.key} s={s} value={s.key in draft ? draft[s.key] : s.value} onChange={(v) => setDraft((d) => ({ ...d, [s.key]: v }))} />)}
    {errs && <p className="hint warn" role="alert">{errs}</p>}
    <div className="st-actions">
      <button className="btn primary" disabled={!dirty.length || busy} onClick={() => void save()} data-testid="st-save">{busy ? 'Saving…' : dirty.length ? `Save ${dirty.length} change${dirty.length === 1 ? '' : 's'}` : 'Saved'}</button>
      {dirty.length > 0 && <button className="btn ghost" onClick={() => { setDraft({}); setErrs(null) }}>Discard</button>}
    </div>
  </section>
}

/** Setting help is written with `code` in backticks: show it as code instead of as stray backticks. */
export function helpWithCode(text: string) {
  return text.split(/`([^`]+)`/).map((part, i) => (i % 2 ? <code key={i}>{part}</code> : part))
}

function Field({ s, value, onChange }: { s: Setting; value: unknown; onChange: (v: unknown) => void }) {
  const locked = s.source === 'env'
  const id = 'st-' + s.key.replace(/\W/g, '-')
  const isDefault = String(value ?? '') === String(s.default ?? '')
  return <div className={'st-field' + (locked ? ' locked' : '')} data-testid={id}>
    <div className="st-label">
      <label htmlFor={id}>{s.label}</label>
      {locked && <span className="tag" title={`The environment variable ${s.env} is set, so it wins over this file.`}>set by {s.env}</span>}
      {s.restart && <span className="tag" title="Takes effect after plangraph restarts">restart</span>}
      {!locked && !isDefault && <button className="link st-reset" onClick={() => onChange(null)} title={`Back to ${String(s.default) || 'empty'}`}>default</button>}
    </div>
    <div className="st-control">
      {s.type === 'choice'
        ? <div className="seg" role="radiogroup" aria-label={s.label}>{s.choices.map((c) => <button key={c} id={c === s.choices[0] ? id : undefined} role="radio" aria-checked={value === c} disabled={locked} className={'seg-b' + (value === c ? ' on' : '')} onClick={() => onChange(c)}>{c}</button>)}</div>
        : s.type === 'bool'
          ? <label className="st-switch"><input id={id} type="checkbox" checked={!!value} disabled={locked} onChange={(e) => onChange(e.target.checked)} /> {value ? 'On' : 'Off'}</label>
          : <input id={id} className={'input' + (s.type === 'int' ? ' num' : '')} type={s.type === 'int' ? 'number' : 'text'} min={s.min ?? undefined} max={s.max ?? undefined}
              value={value === null || value === undefined ? '' : String(value)} placeholder={String(s.default ?? '')} disabled={locked}
              onChange={(e) => onChange(e.target.value)} spellCheck={false} />}
    </div>
    <p className="st-help">{helpWithCode(s.help)}{s.env && !locked ? <span className="dim"> Environment variable: {s.env}.</span> : null}</p>
  </div>
}

// ---------------------------------------------------------------- the agent side --
function AgentPage({ toast, openAdd = false, onAdded }: { toast: Parameters<typeof Settings>[0]['toast']; openAdd?: boolean; onAdded?: () => void }) {
  const [agent, setAgent] = useState<AgentDoc | null>(null)
  const [provs, setProvs] = useState<Provider[] | null>(null)
  const [gw, setGw] = useState<GatewayState | null>(null)
  const [err, setErr] = useState<string | null>(null)
  const [want, setWant] = useState<Record<string, { profile?: string; model?: string; provider?: string }>>({})
  const [steps, setSteps] = useState<Step[] | null>(null)
  const [busy, setBusy] = useState(false)
  const [tests, setTests] = useState<Record<string, Test | 'running'>>({})
  const [adding, setAdding] = useState(openAdd)
  useEffect(() => { if (openAdd) setAdding(true) }, [openAdd])
  const load = async (refresh = false) => {
    setErr(null)
    try {
      const [a, p] = await Promise.all([req<AgentDoc>('/api/settings/agent'), req<{ providers: Provider[]; gateway?: GatewayState }>('/api/settings/providers' + (refresh ? '?refresh=true' : ''))])
      setAgent(a); setProvs(p.providers); setGw(p.gateway ?? null)
    } catch (e) { setErr((e as Error).message) }
  }
  useEffect(() => { void load() }, [])
  // a gateway that is only starting is asked again by itself; the server stops calling it "starting" after about two minutes
  const wait = recheckDelay(gw)
  useEffect(() => {
    if (wait === null) return
    const t = setTimeout(() => void load(true), wait)
    return () => clearTimeout(t)
  }, [wait, gw])  // eslint-disable-line react-hooks/exhaustive-deps
  // the catalogue lists every provider Hermes knows; these screens only offer the ones that can run
  const ready = useMemo(() => pickable(provs ?? []).filter((p) => p.ready), [provs])
  const have = useMemo(() => usable(provs ?? []), [provs])
  const changes = Object.fromEntries(Object.entries(want).filter(([, v]) => v.model || v.profile !== undefined))

  const review = async () => {
    setBusy(true)
    try { setSteps((await req<{ steps: Step[] }>('/api/settings/roles', { changes, dry_run: true })).steps) }
    catch (e) { toast({ kind: 'error', title: "Can't make that change", body: (e as Error).message }) } finally { setBusy(false) }
  }
  const apply = async () => {
    setBusy(true)
    try {
      const r = await req<{ done: string[]; state: AgentDoc }>('/api/settings/roles', { changes })
      setAgent(r.state); setWant({}); setSteps(null)
      toast({ kind: 'info', title: 'Agent updated', body: r.done.join('; ') || 'nothing needed changing' })
    } catch (e) { toast({ kind: 'error', title: 'Stopped part way', body: (e as Error).message }); void load() } finally { setBusy(false) }
  }
  const test = async (role: string) => {
    setTests((t) => ({ ...t, [role]: 'running' }))
    try { const r = await req<Test>('/api/settings/test', { role }); setTests((t) => ({ ...t, [role]: r })) }
    catch (e) { setTests((t) => ({ ...t, [role]: { ok: false, error: (e as Error).message } })) }
  }
  const fix = async (f: string) => {
    try {
      if (f === 'gate') await req('/api/settings/gate', {})
      else { const [k, v] = f.replace(/^kanban\./, '').split('='); await req('/api/settings/kanban', { key: k, value: v === 'true' }) }
      toast({ kind: 'info', title: 'Fixed' }); void load()
    } catch (e) { toast({ kind: 'error', title: "Couldn't fix it", body: (e as Error).message }) }
  }

  if (err) return <p className="hint warn">Couldn't read the agent: {err}</p>
  if (!agent || !provs) return <p className="dim">Reading your agent…</p>
  // a first run has no provider: the provider form comes first, above a jobs table that cannot be filled in yet
  const noProvider = !have.length
  const notesBlock = <>{agent.notes.map((n, i) => <div key={i} className={'st-note ' + n.state}><span>{n.say}</span>{n.fix && <button className="btn sm" onClick={() => void fix(n.fix!)}>Fix</button>}</div>)}</>
  const providersBlock = (first: boolean) => <div data-testid="st-providers-block">
    <h4 className={'st-h' + (first ? ' first' : '')}>Model providers</h4>
    <p className="hint">Where models come from: a server you run (llama.cpp, vLLM, Ollama, LM Studio), or a hosted provider with an API key.</p>
    <ul className="st-provs" data-testid="st-provs">
      {have.map((p) => <li key={p.id}><b>{p.name}</b><span className="dim">{p.local ? p.url : p.source}</span><span className="grow" /><span className={p.ready ? 'ok' : 'warn'}>{p.ready ? `${p.models.length} model${p.models.length === 1 ? '' : 's'}` : 'needs a key'}</span></li>)}
      {noProvider && <li className="st-none"><span className="dim">No provider yet. Add one to give your jobs a model.</span></li>}
    </ul>
    {!adding && <div className="st-actions">
      <button className="btn primary" onClick={() => setAdding(true)} data-testid="st-add-provider">Add a model provider</button>
      <button className="btn ghost" onClick={() => void load(true)}>Refresh</button>
    </div>}
    {adding && <AddProvider provs={hostedChoices(provs)} signIn={signInOnly(provs)} gateway={gw} onRecheck={() => void load(true)} onDone={(r) => { setAdding(false); if (r) { toast({ kind: 'info', title: r.title, body: r.body }); void load(true); onAdded?.() } }} />}
  </div>
  if (!agent.installed) return <section className="st-sec"><p className="st-lede">{agent.notes[0]?.say}</p>{agent.notes[0]?.fix && <pre className="st-cmd">{agent.notes[0].fix}</pre>}</section>

  return <section className="st-sec" data-testid="st-agent">
    <p className="st-lede">Plangraph hands work to <b>Hermes</b>. Each job below runs as a Hermes profile with its own model. Change them here and plangraph makes Hermes match; you'll see each step before anything changes.</p>
    {!noProvider && notesBlock}
    {noProvider && providersBlock(true)}
    {noProvider && notesBlock}
    <h4 className={'st-h' + (noProvider ? '' : ' first')}>Jobs</h4>
    {noProvider && <p className="hint" data-testid="st-jobs-later">The jobs get their models once a provider is added; the checklist then shows the one command that creates them.</p>}
    <table className={'st-roles' + (noProvider ? ' waiting' : '')} data-testid="st-roles">
      <thead><tr><th>Job</th><th>Profile</th><th>Model</th><th>Check</th></tr></thead>
      <tbody>{agent.roles.map((r) => {
        const w = want[r.role] ?? {}
        const t = tests[r.role]
        const curKey = r.provider && r.model ? `${r.provider}\u0000${r.model}` : ''
        const selKey = w.model ? `${w.provider ?? ''}\u0000${w.model}` : curKey
        // a profile that does not exist yet is the normal state before the first Apply, not a fault: only a profile that exists and is wrong is red
        const fresh = !r.exists && !!r.profile
        return <tr key={r.role} className={r.ok || noProvider || fresh ? '' : 'bad'} data-testid={'st-role-' + r.role}>
          <td><b>{r.label}</b><small>{r.help}</small></td>
          <td><input className="input" value={w.profile ?? r.profile} placeholder={r.optional ? 'not used' : ''} spellCheck={false}
            onChange={(e) => setWant((x) => ({ ...x, [r.role]: { ...x[r.role], profile: e.target.value } }))} aria-label={`${r.label} profile`} />
            {!noProvider && fresh && <small className="dim" data-testid={'st-new-' + r.role}>new: created when you apply</small>}
            {!noProvider && r.notes.filter((n) => n !== 'not used' && !(fresh && /doesn't exist yet/.test(n))).map((n) => <small key={n} className="warn">{n}</small>)}</td>
          <td><select className="input" value={selKey} aria-label={`${r.label} model`} disabled={!(w.profile ?? r.profile)}
            onChange={(e) => { const [provider, model] = e.target.value.split('\u0000'); setWant((x) => ({ ...x, [r.role]: { ...x[r.role], provider, model } })) }}>
            {!curKey && <option value="">{r.exists ? 'no model' : 'pick a model'}</option>}
            {curKey && !ready.some((p) => p.id === r.provider && p.models.includes(r.model)) && <option value={curKey}>{r.model}</option>}
            {ready.map((p) => <optgroup key={p.id} label={p.name + (p.local ? ' (local)' : '')}>{p.models.map((m) => <option key={m} value={`${p.id}\u0000${m}`}>{m}</option>)}</optgroup>)}
          </select>{(w.provider || r.provider) && <small>on {provs.find((p) => p.id === (w.provider || r.provider))?.name ?? (w.provider || r.provider)}</small>}</td>
          <td className="st-test">{!(r.exists && r.model) && <small className="dim">{r.optional && !r.profile ? 'off' : 'after Review changes'}</small>}{r.exists && r.model && <button className="btn sm" disabled={t === 'running'} onClick={() => void test(r.role)} title="Ask this profile to answer one line">{t === 'running' ? 'Asking…' : 'Test'}</button>}
            {t && t !== 'running' && <small className={t.ok ? 'ok' : 'warn'} title={t.error ?? t.said}>{t.ok ? `answered in ${t.secs}s` : t.error}</small>}</td>
        </tr>
      })}</tbody>
    </table>
    {!steps && <div className="st-actions">
      <button className="btn primary" disabled={!Object.keys(changes).length || busy} onClick={() => void review()} data-testid="st-review">Review changes</button>
      {Object.keys(changes).length > 0 && <button className="btn ghost" onClick={() => { setWant({}); setSteps(null) }}>Discard</button>}
    </div>}
    {steps && <div className="st-steps" data-testid="st-steps" ref={(el) => el?.scrollIntoView({ block: 'nearest', behavior: 'smooth' })}>
      <h4>This will:</h4>
      {steps.length ? <ol>{steps.map((s, i) => <li key={i}>{s.say}</li>)}</ol> : <p className="dim">Nothing: Hermes already matches.</p>}
      <div className="st-actions"><button className="btn primary" disabled={busy || !steps.length} onClick={() => void apply()} data-testid="st-apply">{busy ? 'Working…' : 'Apply'}</button><button className="btn ghost" onClick={() => setSteps(null)}>Back</button></div>
    </div>}

    {!noProvider && providersBlock(false)}
    {agent.concurrency && (agent.concurrency.per_profile || agent.concurrency.total) ? <p className="hint">Hermes runs at most {agent.concurrency.per_profile ?? '∞'} card{agent.concurrency.per_profile === 1 ? '' : 's'} per profile, {agent.concurrency.total ?? '∞'} in total.</p> : null}
  </section>
}

type Probe = { ok: boolean; state: 'reachable' | 'unauthorized' | 'unreachable' | 'error'; say: string; models: string[]; url: string }

/** Add a model provider: a server with an address (local or any OpenAI-compatible API) or a hosted provider's key.
 *  Test asks the server's /models; Review shows what Hermes will be told; nothing changes until Add. */
function AddProvider({ provs, signIn, gateway, onRecheck, onDone }: { provs: Provider[]; signIn?: Provider[]; gateway?: GatewayState | null; onRecheck: () => void; onDone: (r: { title: string; body?: string } | null) => void }) {
  const [kind, setKind] = useState<'server' | 'hosted'>('server')
  // empty fields with examples as placeholders: pre-filled values made typing append to them (found in a first-run test)
  const [name, setName] = useState('')
  const [url, setUrl] = useState('')
  const [model, setModel] = useState('')
  const [key, setKey] = useState('')
  const [provider, setProvider] = useState(defaultHosted(provs))
  const [probe, setProbe] = useState<Probe | 'running' | null>(null)
  const [steps, setSteps] = useState<{ say: string }[] | null>(null)
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState<string | null>(null)
  const body = () => kind === 'server' ? { name: name.trim() || 'local', url: url.trim(), model, key } : { provider, key }
  const blocked = kind === 'hosted' ? hostedBlocked(gateway) : null
  const ready = kind === 'server' ? !!url.trim() : !blocked && !!provider && key.length >= 8
  const edit = <T,>(set: (v: T) => void) => (v: T) => { set(v); setSteps(null); setErr(null); if (probe !== 'running') setProbe(null) }
  const test = async () => {
    setProbe('running'); setErr(null)
    try { setProbe(await req<Probe>('/api/settings/provider/test', { url, key })) } catch (e) { setProbe(null); setErr((e as Error).message) }
  }
  const review = async () => {
    setBusy(true); setErr(null)
    try { setSteps((await req<{ steps: { say: string }[] }>('/api/settings/provider', { ...body(), dry_run: true })).steps) } catch (e) { setErr((e as Error).message) } finally { setBusy(false) }
  }
  const add = async () => {
    setBusy(true); setErr(null)
    try {
      const r = await req<{ provider: string; models?: string[] }>('/api/settings/provider', body())
      setKey('')
      onDone(kind === 'server' ? { title: `Added ${r.provider}`, body: `${r.models?.length ?? 0} model${r.models?.length === 1 ? '' : 's'} found` } : { title: 'Key saved in Hermes' })
    } catch (e) { setErr((e as Error).message) } finally { setBusy(false) }
  }
  const stepsRef = useRef<HTMLDivElement>(null)
  const formRef = useRef<HTMLDivElement>(null)
  useEffect(() => { if (steps) stepsRef.current?.scrollIntoView({ block: 'nearest' }) }, [steps])
  // the form opens below the provider list; bring it into view so its fields are not hidden under the modal's edge
  useEffect(() => { formRef.current?.scrollIntoView({ block: 'nearest' }) }, [])
  const found = probe && probe !== 'running' ? probe.models : []
  return <div className="st-add" data-testid="st-add-provider-form" data-no-esc ref={formRef}>
    <div className="seg st-kind" role="radiogroup" aria-label="Kind of provider">
      <button role="radio" aria-checked={kind === 'server'} className={'seg-b' + (kind === 'server' ? ' on' : '')} onClick={() => { setKind('server'); setSteps(null); setErr(null) }} data-testid="st-kind-server">A server (local or OpenAI-compatible)</button>
      <button role="radio" aria-checked={kind === 'hosted'} className={'seg-b' + (kind === 'hosted' ? ' on' : '')} onClick={() => { setKind('hosted'); setSteps(null); setErr(null) }} data-testid="st-kind-hosted">A hosted provider</button>
    </div>
    {kind === 'server' ? <>
      <label className="field">Name<input className="input" value={name} onChange={(e) => edit(setName)(e.target.value)} spellCheck={false} placeholder="local" aria-label="Provider name" /></label>
      <label className="field grow">Base URL<input className="input" value={url} onChange={(e) => edit(setUrl)(e.target.value)} spellCheck={false} placeholder="http://127.0.0.1:8080/v1" aria-label="Base URL" autoFocus /></label>
      <label className="field">Model id<input className="input" list="st-model-ids" value={model} onChange={(e) => edit(setModel)(e.target.value)} spellCheck={false} placeholder="first one the server lists" aria-label="Model id" />
        <datalist id="st-model-ids">{found.map((m) => <option key={m} value={m} />)}</datalist></label>
      <label className="field grow"><span>API key <span className="dim">(optional)</span></span><input className="input" type="password" autoComplete="new-password" value={key} onChange={(e) => edit(setKey)(e.target.value)} spellCheck={false} aria-label="API key" /></label>
      <p className="hint">llama.cpp, vLLM, Ollama and LM Studio need no key. For a hosted OpenAI-compatible API, paste its key: it goes straight to Hermes, and plangraph never keeps or shows it.</p>
    </> : blocked ? <GatewayDown gw={blocked} onRecheck={onRecheck} /> : <>
      <label className="field">Provider<select className="input" value={provider} onChange={(e) => edit(setProvider)(e.target.value)} aria-label="Provider">{provs.map((p) => <option key={p.id} value={p.id}>{p.name}{p.ready ? ' (has a key)' : ''}</option>)}</select></label>
      <label className="field grow">API key<input className="input" type="password" autoComplete="new-password" value={key} onChange={(e) => edit(setKey)(e.target.value)} spellCheck={false} aria-label="API key" /></label>
      <p className="hint">OpenRouter, Anthropic, OpenAI, DeepSeek and the other hosted providers Hermes knows. The key goes to Hermes, which stores it in its own .env; plangraph never keeps or shows it.</p>
      {!!signIn?.length && <p className="hint" data-testid="st-signin-note">{signIn.map((p) => p.name).join(', ')} sign in instead of taking a key: run <code>hermes model</code> in a terminal.</p>}
    </>}
    {probe && probe !== 'running' && <p className={'hint ' + (probe.ok ? 'ok' : 'warn')} role="status" data-testid="st-probe">{probe.say}</p>}
    {err && <p className="hint warn" role="alert">{err}</p>}
    {steps && <div className="st-steps" data-testid="st-prov-steps" ref={stepsRef}>
      <h4>This will:</h4>
      <ol>{steps.map((x, i) => <li key={i}>{x.say}</li>)}</ol>
    </div>}
    <div className="st-actions">
      {!steps
        ? <button className="btn primary" disabled={busy || !ready} onClick={() => void review()} data-testid="st-prov-review">{busy ? 'Working…' : 'Review'}</button>
        : <button className="btn primary" disabled={busy} onClick={() => void add()} data-testid="st-prov-add">{busy ? 'Adding…' : 'Add provider'}</button>}
      {kind === 'server' && <button className="btn" disabled={!url || probe === 'running'} onClick={() => void test()} data-testid="st-prov-test" title="Ask the server for its model list, with the key if you gave one">{probe === 'running' ? 'Testing…' : 'Test'}</button>}
      <button className="btn ghost" onClick={() => { setKey(''); onDone(null) }}>Cancel</button>
      {busy && steps && <span className="hint st-adding" role="status" data-testid="st-prov-adding">Telling Hermes about the provider. This takes 10 to 20 seconds.</span>}
    </div>
  </div>
}

/** The hosted form cannot work without the gateway: say so, with the command that starts it, or (while it is only
 *  starting) that it is starting and will be checked again by itself. */
export function GatewayDown({ gw, onRecheck }: { gw: GatewayState; onRecheck: () => void }) {
  const [copied, setCopied] = useState(false)
  if (gw.starting) return <div className="st-note" data-testid="st-gateway-starting" role="status">
    <p>{gw.say}</p>
    <p className="hint"><button className="btn sm" onClick={onRecheck} data-testid="st-gateway-recheck">Check now</button> A server you run yourself (the other choice above) doesn't need the gateway.</p>
  </div>
  return <div className="st-note fix" data-testid="st-gateway-down" role="status">
    <p>{gw.say}</p>
    {gw.fix && <div className="gs-cmd"><code>{gw.fix}</code>
      <button className="icon-btn" aria-label={copied ? 'Copied' : 'Copy the command'} onClick={() => void copyText(gw.fix).then((ok) => setCopied(ok))}>{copied ? '✓' : 'Copy'}</button></div>}
    <p className="hint"><button className="btn sm" onClick={onRecheck} data-testid="st-gateway-recheck">Check again</button> A server you run yourself (the other choice above) doesn't need the gateway.</p>
  </div>
}
