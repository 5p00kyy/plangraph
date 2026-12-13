import { Fragment, useEffect, useState } from 'react'
import { ApiError, jsonHeaders } from '../api'

/** Settings > Who does what: the roles a task can be built by.
 *
 *  Only build roles are rows here (the plan's decision): the builder, which is always present and cannot be
 *  removed, plus the roles the owner adds. The planner, reviewer, quick reviewer, spec writer and researcher
 *  are fixed settings and stay on the Agent and models screen. A plan sends a task to one of these rows with
 *  `role::` on the task.
 *
 *  Each row edits its own fields, and a dollar limit only when its profile may bill -- a per-call profile, or a
 *  subscription profile whose fallback is per call (plangraph/billing.py). Those billing facts belong to the
 *  profile they were read for: edit a row's profile and its billing is unknown until the save answers, so the
 *  money field goes -- the value the owner typed is kept on screen but not sent -- and comes back only when the
 *  server says the profile the row now names may bill.
 *
 *  Save PUTs the whole list. The server validates every row before it writes anything, so a refusal answers
 *  400 with its own sentence about the first bad row: that sentence is shown and the edits stay on screen.
 */

/** One fallback of a row's profile, as plangraph/billing.py hands it out. */
export interface RoleFallback { provider: string; model: string; kind: string }

/** One row as GET /api/roles hands it out (plangraph/api.py role_row). */
export interface RoleRow {
  name: string; purpose: string; profile: string
  parallel: number; max_size: string; vision: boolean
  dollar_limit: number | null
  billing: string; billing_kind: string; may_bill: boolean; fallbacks: RoleFallback[]
}

/** The billing facts beside a row, and the profile they were read for.
 *
 *  They are the server's (plangraph/billing.py), read with the row, so they describe `billed_profile` and
 *  nothing else. A draft whose profile has been edited since then knows nothing about its new profile: the
 *  money field goes, and no value is sent for it, until a save answers with facts for the profile it now names.
 */
export interface BillingFacts {
  /** The profile these facts were read for; null for a row the owner just added, read for no profile yet. */
  billed_profile: string | null
  profile: string
  may_bill: boolean
  fallbacks: RoleFallback[]
}

/** The editable copy of a row. The numbers are text so the owner can type freely, and a refusal can name what
 *  they typed instead of what a conversion made of it. */
export interface RoleDraft extends BillingFacts {
  name: string; purpose: string
  parallel: string; max_size: string; vision: boolean
  dollar: string
  /** The name the server sent this row with, or '' for a row the owner just added. It is what makes the builder
   *  row the builder row: renaming it in the editor does not turn it into a row that can be removed. */
  from: string
  billing: string; billing_kind: string
}

export const MAX_SIZES = ['S', 'M', 'L'] as const
const BUILDER = 'builder'

/** The plain words for a fallback's kind (the kinds plangraph/billing.py classifies). */
const FALLBACK_WORDS: Record<string, string> = {
  per_call: 'billed per call', subscription: 'inside a subscription', local: 'on your own machine', unknown: 'billing unknown',
}

/** What one row shows, decided from the billing facts the server sent with it.
 *
 *  `dollar` is the one thing that decides the money field: true only when the facts are for the profile the row
 *  names now AND that profile may bill -- a per-call profile, or a subscription profile whose fallback is per
 *  call. A row that cannot bill is bounded by `mode` (time and tokens) instead and shows no dollar field at all.
 *  A row whose profile has been edited since the facts were read shows neither: nothing is known about the
 *  profile it now names until a save answers, so it says so and no value is sent for it. `fallback` is the one
 *  plain line under a row whose profile has fallbacks -- the first of them, the one the profile tries first --
 *  and it goes with the rest of the facts while the profile is edited.
 */
export function rowFields(row: BillingFacts): {
  dollar: boolean; mode: 'dollars' | 'time and tokens' | 'time and tokens, checked when you save'; fallback: string | null
} {
  const known = typeof row.billed_profile === 'string' && row.profile.trim() === row.billed_profile.trim()
  const f = (row.fallbacks ?? [])[0]
  return {
    dollar: known && !!row.may_bill,
    mode: known ? (row.may_bill ? 'dollars' : 'time and tokens') : 'time and tokens, checked when you save',
    fallback: known && f ? `Falls back to ${f.provider}${f.model ? '/' + f.model : ''} (${FALLBACK_WORDS[f.kind] ?? f.kind})` : null,
  }
}

/** A whole number as a number; anything else goes as the text the owner typed, so a refusal names it. */
function wholeNumber(text: string): number | string {
  const t = text.trim()
  return /^\d+$/.test(t) ? Number(t) : t
}

/** An amount of money as a number, nothing as null, and anything else as the text the owner typed. */
function amount(text: string): number | string | null {
  const t = text.trim()
  if (!t) return null
  return /^\d+(?:\.\d+)?$/.test(t) ? Number(t) : t
}

/** The PUT body: the rows as PUT /api/roles takes them back.
 *
 *  A row that may not bill -- or whose profile has been edited, so its billing is unknown -- sends no dollar
 *  limit, whatever is typed in its (hidden) field: the value stays on screen, so the field coming back brings it
 *  back, but it is never sent for a profile that has not been read as able to spend.
 */
export function rolesPayload(rows: RoleDraft[]): { roles: Record<string, unknown>[] } {
  return {
    roles: rows.map((r) => ({
      name: r.name.trim(),
      purpose: r.purpose,
      carrier: { kind: 'hermes', profile: r.profile.trim() },
      parallel: wholeNumber(r.parallel),
      max_size: r.max_size,
      vision: !!r.vision,
      dollar_limit: rowFields(r).dollar ? amount(r.dollar) : null,
      billing: r.billing || 'auto',
    })),
  }
}

/** The editable copy of a row the server sent: its billing facts were read for the profile it names. */
export function toDraft(r: RoleRow): RoleDraft {
  return {
    name: r.name, purpose: r.purpose, profile: r.profile,
    parallel: String(r.parallel ?? 1), max_size: r.max_size ?? 'L', vision: !!r.vision,
    dollar: r.dollar_limit === null || r.dollar_limit === undefined ? '' : String(r.dollar_limit),
    billing: r.billing || 'auto', billing_kind: r.billing_kind || 'unknown',
    may_bill: !!r.may_bill, fallbacks: r.fallbacks ?? [],
    billed_profile: r.profile ?? '', from: r.name,
  }
}

/** The rows a save leaves on screen: what the server now holds, with one exception. A value the owner typed into
 *  a row whose profile they had edited was not sent, because nothing was known about that profile; when the
 *  answer says the profile the row now names may bill, that value goes back on screen, so saving it costs one
 *  more press instead of retyping. A profile that cannot spend does not bring a value back.
 */
export function savedDrafts(saved: RoleRow[], sent: RoleDraft[]): RoleDraft[] {
  return saved.map((r, i) => {
    const d = toDraft(r)
    const was = sent[i]
    if (was && was.dollar.trim() && d.may_bill && !d.dollar) d.dollar = was.dollar
    return d
  })
}

/** The one edit path the table uses: one row, one patch. Exported so a test can make the edit an input makes
 *  (a profile change, say) through the same code the input runs. */
export function editRow(rows: RoleDraft[], i: number, patch: Partial<RoleDraft>): RoleDraft[] {
  return rows.map((r, j) => (j === i ? { ...r, ...patch } : r))
}

/** Whether a row can be removed. The builder cannot, however it is named now: it is the row the server sent as
 *  `builder`, and the server refuses a list without one. A row the owner just added can always be removed. */
export function canRemove(row: { from: string }): boolean {
  return row.from !== BUILDER
}

/** A row the owner just added: a name nothing else in the list uses, no profile yet, and so no money field
 *  until the profile it names has been saved and read back with its billing facts. */
export function newDraft(taken: string[]): RoleDraft {
  let name = 'new-role'
  for (let n = 2; taken.includes(name); n++) name = `new-role-${n}`
  return {
    name, purpose: '', profile: '', parallel: '1', max_size: 'L', vision: false,
    dollar: '', billing: 'auto', billing_kind: 'unknown', may_bill: false, fallbacks: [],
    billed_profile: null,   // read for no profile yet: this row's billing is unknown until it is saved
    from: '',
  }
}

/** The server's own sentence for a refusal: PUT /api/roles answers {error}, the rest of the API {detail}. */
export function errorText(body: unknown, fallback: string): string {
  const b = body as { error?: unknown; detail?: unknown } | null
  if (typeof b?.error === 'string' && b.error) return b.error
  if (typeof b?.detail === 'string' && b.detail) return b.detail
  return fallback
}

async function call<T>(url: string, init?: RequestInit): Promise<T> {
  const r = await fetch(url, init)
  const body = /json/i.test(r.headers.get('content-type') ?? '') ? await r.json().catch(() => null) : null
  if (!r.ok) throw new ApiError(r.status, errorText(body, r.statusText))
  return body as T
}

const getRoles = () => call<{ roles: RoleRow[] }>('/api/roles')
const putRoles = (rows: RoleDraft[]) =>
  call<{ roles: RoleRow[] }>('/api/roles', { method: 'PUT', headers: jsonHeaders(), body: JSON.stringify(rolesPayload(rows)) })

type Toast = (t: { kind: 'info' | 'error' | 'warn'; title: string; body?: string }) => void

/** The roles table. `rows` is for tests and fixtures: without it the list is read from the server on the way
 *  in, and every save answers with the rows the server now holds. */
export function RolesSettings({ rows: given, toast }: { rows?: RoleRow[]; toast?: Toast }) {
  const [rows, setRows] = useState<RoleDraft[] | null>(given ? given.map(toDraft) : null)
  const [err, setErr] = useState<string | null>(null)
  const [note, setNote] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const load = async () => {
    try { setRows((await getRoles()).roles.map(toDraft)); setErr(null) }
    catch (e) { setErr((e as Error).message) }
  }
  useEffect(() => { if (!given) void load() }, [])  // eslint-disable-line react-hooks/exhaustive-deps
  const edit = (i: number, patch: Partial<RoleDraft>) => setRows((rs) => editRow(rs ?? [], i, patch))
  const add = () => setRows((rs) => [...(rs ?? []), newDraft((rs ?? []).map((r) => r.name))])
  const remove = (i: number) => setRows((rs) => (rs ?? []).filter((_, j) => j !== i))
  const save = async () => {
    setBusy(true); setErr(null); setNote(null)
    const sent = rows ?? []
    try {
      const saved = (await putRoles(sent)).roles ?? []
      setRows(savedDrafts(saved, sent))   // what the server holds is what the screen shows, billing facts included
      setNote(`Saved. Tasks can be built by ${saved.length === 1 ? 'one role' : saved.length + ' roles'}.`)
      toast?.({ kind: 'info', title: 'Roles saved' })
    } catch (e) {
      setErr((e as Error).message)   // a refusal: the server's own sentence, and the edits stay as they are
    } finally { setBusy(false) }
  }

  return <section className="st-sec" data-testid="roles-settings">
    <h4 className="st-h">Roles</h4>
    <p className="st-lede">The roles a task can be built by. The <b>builder</b> is always here; add a role when a
      kind of work should run on a different profile, at a different size or speed, or inside its own budget. A
      plan sends a task to one of these rows with <code>role::</code>.</p>
    {rows === null && !err && <p className="dim">Reading your roles…</p>}
    {rows === null && err && <p className="hint warn" role="alert" data-testid="roles-error">{err}</p>}
    {rows && <>
      <table className="st-roles" data-testid="roles-table">
        <tbody>{rows.map((r, i) => {
          const f = rowFields(r)
          return <Fragment key={i}>
            <tr data-testid={'role-row-' + r.name}>
              <td style={{ width: '24%' }}>
                <span className="dim" style={{ display: 'block', fontSize: 12, marginTop: 3 }}>Role</span>
                <div style={{ display: 'flex', flexDirection: 'column', gap: 4 }}>
                  <input className="input" value={r.name} spellCheck={false} placeholder="role name" aria-label={`Role ${i + 1} name`}
                    onChange={(e) => edit(i, { name: e.target.value })} />
                  <input className="input" value={r.purpose} spellCheck={false} placeholder="what kind of work is this role for?"
                    aria-label={`${r.name} purpose`} onChange={(e) => edit(i, { purpose: e.target.value })} />
                </div>
              </td>
              <td style={{ width: '16%' }}>
                <small>Profile</small>
                <input className="input" value={r.profile} spellCheck={false} placeholder="hermes profile"
                  aria-label={`${r.name} profile`} onChange={(e) => edit(i, { profile: e.target.value })} />
              </td>
              <td style={{ width: '9%' }}>
                <small>Parallel</small>
                <input className="input" type="number" min={1} max={32} value={r.parallel} aria-label={`${r.name} parallel`}
                  onChange={(e) => edit(i, { parallel: e.target.value })} />
              </td>
              <td style={{ width: '9%' }}>
                <small>Max size</small>
                <select className="input" value={r.max_size} aria-label={`${r.name} max size`} title="How big a task this role takes"
                  onChange={(e) => edit(i, { max_size: e.target.value })}>
                  {MAX_SIZES.map((s) => <option key={s} value={s}>{s}</option>)}
                </select>
              </td>
              <td style={{ width: '9%' }}>
                <small>Vision</small>
                <label className="st-switch"><input type="checkbox" checked={r.vision} aria-label={`${r.name} vision`}
                  onChange={(e) => edit(i, { vision: e.target.checked })} /> {r.vision ? 'Yes' : 'No'}</label>
              </td>
              <td style={{ width: '21%' }}>
                <small>Budget</small>
                {f.dollar
                  ? <input className="input" inputMode="decimal" value={r.dollar} placeholder="no limit" data-testid={'role-dollar-' + r.name}
                      aria-label={`${r.name} dollar limit`} title="Dollars per task for this role; empty means no limit"
                      onChange={(e) => edit(i, { dollar: e.target.value })} />
                  : <span className="dim" style={{ display: 'inline-block', lineHeight: '30px' }} data-testid={'role-mode-' + r.name}>{f.mode}</span>}
              </td>
              <td style={{ width: '12%' }}>
                {canRemove(r) && <button className="btn sm" data-testid={'role-remove-' + r.name}
                  aria-label={`Remove ${r.name}`} onClick={() => remove(i)}>Remove</button>}
              </td>
            </tr>
            {f.fallback && <tr><td colSpan={7} style={{ paddingTop: 0 }}>
              <p className="hint" data-testid={'role-fallback-' + r.name}>{f.fallback}</p>
            </td></tr>}
          </Fragment>
        })}</tbody>
      </table>
      <div className="st-actions">
        <button className="btn primary" data-testid="roles-save" disabled={busy || !rows.length} onClick={() => void save()}>{busy ? 'Saving…' : 'Save roles'}</button>
        <button className="btn" data-testid="roles-add" disabled={busy} onClick={add}>Add a role</button>
      </div>
      {note && <p className="hint" role="status" data-testid="roles-note">{note}</p>}
      {err && <p className="hint warn" role="alert" data-testid="roles-error">{err}</p>}
    </>}
  </section>
}
