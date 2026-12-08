// ---------------------------------------------------------------------------------------------- intake findings
/** What the intake gate stored on a checked draft (plangraph/intake.py review_draft): the warn/error
 *  checks counted by code, and the node ids the critic's findings pointed at. Absent on older drafts. */
export interface CheckCounts { warnings: number; errors: number }
export interface DraftFindings { check_counts?: Record<string, CheckCounts>; critic_findings?: string[]; critic_unapplied?: number; critic_error?: string }

/** The gate's one line from a proposal's stored `check_counts`:
 *  "Checked: 2 warnings left: too-big ×1, prose-accept ×1", "Checked: 1 error left: unknown-value ×1",
 *  "Checked: 1 error and 2 warnings left: …" or "Checked: clean". '' when the proposal carries no
 *  `check_counts` at all (an older draft that never went through the gate) — not "Checked: clean". */
export function checkedLine(p: unknown): string {
  const d = p as DraftFindings | null | undefined
  const counts = d?.check_counts
  if (!counts || typeof counts !== 'object') return ''
  let warnings = 0, errors = 0
  const left: string[] = []
  for (const [code, c] of Object.entries(counts)) {
    const w = (c && typeof c.warnings === 'number' ? c.warnings : 0) | 0
    const e = (c && typeof c.errors === 'number' ? c.errors : 0) | 0
    if (!w && !e) continue
    warnings += w; errors += e
    left.push(`${code} ×${w + e}`)
  }
  if (!warnings && !errors) return criticUnapplied(d) ? 'Checked: no problems found. The reviewer had notes I could not apply' : 'Checked: clean'
  const n = (x: number, word: string) => `${x} ${word}${x === 1 ? '' : 's'}`
  const total = [...(errors ? [n(errors, 'error')] : []), ...(warnings ? [n(warnings, 'warning')] : [])].join(' and ')
  return `Checked: ${total} left: ${left.join(', ')}` + (criticUnapplied(d) ? '. The reviewer had notes I could not apply' : '')
}

/** How many of the reviewer's edits could not be applied to the draft (0 on an older draft). A critic that errored
 *  without saying how many still counts as one. */
export function criticUnapplied(p: DraftFindings | null | undefined): number {
  const n = Number(p?.critic_unapplied ?? 0) | 0
  return n > 0 ? n : (p?.critic_error ? 1 : 0)
}

/** The critic's findings as short-list rows: the ids the gate recorded, said by node title where known. */
export function criticRows(ids: string[] | undefined | null, titleOf: (id: string) => string | null): { id: string; title: string }[] {
  return (ids ?? []).map((id) => ({ id: String(id), title: titleOf(String(id)) ?? String(id) }))
}
