import { test } from 'node:test'
import assert from 'node:assert/strict'
import { renderToStaticMarkup } from 'react-dom/server'
import { createElement } from 'react'
import { RolesSettings, canRemove, editRow, errorText, newDraft, rolesPayload, rowFields, savedDrafts, toDraft } from '../src/components/RolesSettings'
import type { RoleDraft, RoleFallback, RoleRow } from '../src/components/RolesSettings'

// ---- the roles table as rendered -----------------------------------------------------------------------------

/** A row as GET /api/roles hands it out: the builder of a plain settings file is a subscription profile that
 *  bills nothing, so it has no dollar field. */
const row = (over: Partial<RoleRow> = {}): RoleRow => ({
  name: 'builder', purpose: 'Writes the code for each task.', profile: 'builder',
  parallel: 1, max_size: 'L', vision: false, dollar_limit: null,
  billing: 'auto', billing_kind: 'subscription', may_bill: false, fallbacks: [], ...over,
})

const html = (rows: RoleRow[]) => renderToStaticMarkup(createElement(RolesSettings, { rows }))
const paid = (over: Partial<RoleRow> = {}): RoleRow =>
  row({ name: 'docs', purpose: 'Writes the docs.', profile: 'paid', billing: 'per_call', billing_kind: 'per_call', may_bill: true, ...over })
const FALLBACK: RoleFallback[] = [{ provider: 'anthropic', model: 'claude-opus-5.5', kind: 'per_call' }]

test('the dollar limit is a field only on a row that may bill; every other row shows time and tokens', () => {
  const h = html([row(), paid({ dollar_limit: 2.5 })])
  assert.match(h, /data-testid="roles-settings"/)
  assert.match(h, /data-testid="roles-table"/)
  assert.match(h, /data-testid="role-dollar-docs"/)
  assert.match(h, /value="2\.5"/)
  assert.ok(!/role-dollar-builder/.test(h), 'a subscription profile that bills nothing has no dollar field')
  assert.match(h, /data-testid="role-mode-builder"[^>]*>time and tokens/)
  assert.ok(!/role-mode-docs/.test(h), 'a row that may bill shows the field instead of the words')
})

test('a subscription row with a paid fallback shows both the fallback line and the dollar field', () => {
  const h = html([row(), row({ name: 'designer', purpose: 'Designs the screens.', profile: 'sub-pay', may_bill: true, fallbacks: FALLBACK })])
  assert.match(h, /data-testid="role-fallback-designer"[^>]*>Falls back to anthropic\/claude-opus-5\.5 \(billed per call\)/)
  assert.match(h, /data-testid="role-dollar-designer"/)
  assert.ok(!/role-fallback-builder/.test(h), 'a row with no fallbacks carries no fallback line')
})

test('the builder row has no remove button; a row the owner added has one', () => {
  const h = html([row(), paid()])
  assert.match(h, /data-testid="role-remove-docs"/)
  assert.ok(!/role-remove-builder/.test(h), 'the builder is always present and cannot be removed')
  assert.match(h, /data-testid="roles-add"/)
  assert.match(h, /data-testid="roles-save"/)
})

test('the builder stays unremovable when it is renamed in the editor', () => {
  assert.equal(canRemove(toDraft(row())), false)
  const renamed: RoleDraft = { ...toDraft(row()), name: 'buildy' }
  assert.equal(canRemove(renamed), false, 'the row the server sent as builder is the builder')
  assert.equal(canRemove(toDraft(paid())), true)
  assert.equal(canRemove(newDraft(['builder'])), true, 'a row the owner just added can be removed')
})

test('every row shows and edits its own name, purpose, profile, parallel, size and vision', () => {
  const h = html([row()])
  for (const what of ['name', 'purpose', 'profile', 'parallel', 'max size', 'vision'])
    assert.match(h, new RegExp(`aria-label="[^"]*${what}"`), `${what} is editable`)
  assert.match(h, /aria-label="builder parallel"/)
  assert.match(h, /type="number"/)
  assert.match(h, /min="1"/)
  assert.match(h, /max="32"/)
  assert.match(h, /aria-label="builder max size"/)
  for (const s of ['S', 'M', 'L']) assert.match(h, new RegExp(`<option[^>]*value="${s}"`))
})

// ---- which fields a row shows, and what a save sends ---------------------------------------------------------

test("rowFields: the money field is the server's may_bill, for the profile it was read for", () => {
  assert.deepEqual(rowFields(toDraft(row({ may_bill: true }))), { dollar: true, mode: 'dollars', fallback: null })
  assert.deepEqual(rowFields(toDraft(row())), { dollar: false, mode: 'time and tokens', fallback: null })
  // a subscription profile whose fallback is per call may bill too, so it keeps the field
  assert.equal(rowFields(toDraft(row({ may_bill: true, fallbacks: FALLBACK }))).dollar, true)
  // a row the owner just added has been read for no profile at all: nothing is known about its billing yet
  assert.equal(rowFields(newDraft(['builder'])).dollar, false)
  assert.equal(rowFields(newDraft(['builder'])).mode, 'time and tokens, checked when you save')
})

test('rowFields: the fallback line names the provider, the model and what it costs', () => {
  assert.equal(rowFields(toDraft(row({ may_bill: true, fallbacks: FALLBACK }))).fallback,
    'Falls back to anthropic/claude-opus-5.5 (billed per call)')
  assert.equal(rowFields(toDraft(row({ fallbacks: [{ provider: 'llama-local', model: '', kind: 'local' }] }))).fallback,
    'Falls back to llama-local (on your own machine)')
  assert.equal(rowFields(toDraft(row({ fallbacks: [{ provider: 'mystery', model: 'm', kind: 'weird' }] }))).fallback,
    'Falls back to mystery/m (weird)')
  assert.equal(rowFields(toDraft(row())).fallback, null, 'no fallbacks, no line')
  // the line belongs to the profile the facts were read for: editing the profile takes it away with them
  const read = toDraft(row({ name: 'designer', profile: 'sub-pay', may_bill: true, fallbacks: FALLBACK }))
  assert.equal(rowFields({ ...read, profile: 'other' }).fallback, null)
})

test('a dollar limit typed into a per-call row is kept, and a profile edit hides the field and never sends it', () => {
  const typed = toDraft(paid())
  typed.dollar = '2.5'
  assert.equal((rolesPayload([typed]).roles[0] as { dollar_limit: unknown }).dollar_limit, 2.5)

  // the owner edits the profile, exactly as the input does: editRow is the one edit path the table uses
  const [sub] = editRow([typed], 0, { profile: 'sub-pay' })
  assert.equal(sub.dollar, '2.5', 'the typed limit is kept, not wiped')
  assert.equal(rowFields(sub).dollar, false, "the facts belong to the profile they were read for, and that profile is gone")
  assert.equal(rowFields(sub).mode, 'time and tokens, checked when you save')
  assert.equal((rolesPayload([sub]).roles[0] as { dollar_limit: unknown }).dollar_limit, null, 'the value is not silently sent')

  // a profile typed back to the one the facts were read for (spacing and all) keeps them
  const [same] = editRow([typed], 0, { profile: ' paid ' })
  assert.equal(rowFields(same).dollar, true)
  assert.equal((rolesPayload([same]).roles[0] as { dollar_limit: unknown }).dollar_limit, 2.5)
})

test('a save puts a kept limit back when the new profile may bill, and drops it when it cannot', () => {
  const typed = toDraft(paid())
  typed.dollar = '2.5'
  const [edited] = editRow([typed], 0, { profile: 'sub-pay' })

  // the server answers with the new profile's facts: it may bill (a paid fallback), and holds no limit yet
  const [back] = savedDrafts([paid({ profile: 'sub-pay', dollar_limit: null, fallbacks: FALLBACK })], [edited])
  assert.equal(back.dollar, '2.5', 'the typed limit is back on screen, so saving it is one more press')
  assert.equal(rowFields(back).dollar, true)

  // a profile that cannot spend does not bring it back, and neither does a limit the server already holds
  const [quiet] = savedDrafts([row({ name: 'docs', profile: 'sub-pay' })], [edited])
  assert.equal(quiet.dollar, '', 'a profile that cannot spend keeps no value on screen')
  const [stored] = savedDrafts([paid({ profile: 'sub-pay', dollar_limit: 4 })], [edited])
  assert.equal(stored.dollar, '4', "the server's own value wins")
})

test('the payload is the rows the API takes back: a whole number as a number, a name trimmed', () => {
  const d = newDraft(['builder'])
  d.name = ' docs '; d.purpose = 'Writes the docs.'; d.profile = ' paid '; d.parallel = '4'; d.max_size = 'S'; d.vision = true
  assert.deepEqual(rolesPayload([d]).roles[0], {
    name: 'docs', purpose: 'Writes the docs.', carrier: { kind: 'hermes', profile: 'paid' },
    parallel: 4, max_size: 'S', vision: true, dollar_limit: null, billing: 'auto',
  })
  const d2 = newDraft(['builder']); d2.parallel = 'x'
  assert.equal((rolesPayload([d2]).roles[0] as { parallel: unknown }).parallel, 'x', 'what is not a number goes as typed, so the server names it')
})

test('a new row never repeats a name the list already has', () => {
  assert.equal(newDraft(['builder']).name, 'new-role')
  assert.equal(newDraft(['builder', 'new-role']).name, 'new-role-2')
  assert.equal(newDraft(['builder', 'new-role', 'new-role-2']).name, 'new-role-3')
})

test('editRow patches one row and leaves the rest alone', () => {
  const rows: RoleDraft[] = [toDraft(row()), toDraft(paid())]
  const after = editRow(rows, 1, { name: 'writer', purpose: 'Writes it down.' })
  assert.equal(after[0], rows[0], 'the other rows are untouched')
  assert.equal(after[1].name, 'writer')
  assert.equal(after[1].purpose, 'Writes it down.')
  assert.equal(after[1].profile, 'paid', 'an edit keeps the fields it does not name')
  assert.equal(rows[1].name, 'docs', 'the original list is not changed in place')
})

test("a refusal shows the server's own sentence: PUT /api/roles answers error, the rest of the API detail", () => {
  const sentence = "row 2 'docs': parallel must be from 1 to 32, got 99"
  assert.equal(errorText({ error: sentence }, 'Bad Request'), sentence)
  assert.equal(errorText({ detail: 'Not Found' }, 'Bad Request'), 'Not Found')
  assert.equal(errorText(null, 'Bad Request'), 'Bad Request')
  assert.equal(errorText({ error: '' }, 'Bad Request'), 'Bad Request')
})
