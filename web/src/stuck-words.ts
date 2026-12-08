/**
 * Plain words for why a task is stuck.
 *
 * A raw stop reason comes off the factory in the engine's own vocabulary ("scope violation: changed web/src/a.ts
 * outside the owned files", "a check failed: tests/test_x.py (1 of 4 tests)", "the worker stopped: <note>", a CI
 * failure, or something new). The owner screens must not show any of that: no paths, no test counts, no hashes, and
 * none of the words in the never-show list (see "4. Words" in
 * `Projects/Demo Plan/research/ux/layout.md`).
 *
 * `stuckWords` returns ONE sentence the owner can read and, where the reason is a builder's own note, that note
 * unedited for under the "Show the detail" fold. The sentence is always one of a fixed set of strings, never built
 * out of the reason, so a raw reason cannot leak into it whatever the input. When nothing matches, the sentence says
 * so plainly (`known: false`) and the raw text is kept in `note` for the fold.
 */

export type StuckWords = { sentence: string; note: string | null; known: boolean }

/** The needs row prefixes a reason with "Stopped: "; it is not part of the reason. */
const ECHO = /^stopped:\s*/i

const SCOPE = /^scope violation\b/i
const CHECK = /^(?:a check failed|tests? failed|verification is red)\b/i
const STOPPED = /^the worker stopped\b/i
const CI = /^(?:ci\b|landing failed:\s*ci\b)/i

/** The files the engine listed after "scope violation: changed … outside the owned files", counted. */
const SCOPE_FILES = /changed (.+?) outside the owned files/i

const SENTENCE = {
  check: "The automatic check didn't pass.",
  stopped: 'The builder stopped and left a note.',
  ci: "The project's own checks failed after this was added.",
  unknown: "This stopped for a reason the app doesn't know yet.",
}

/** The order the table is read in: the gravest stop present wins, no matter which reason came first. */
const RANK = { scope: 0, check: 1, stopped: 2, ci: 3 } as const

type Hit = StuckWords & { rank: number }

function fileCount(reason: string): number | null {
  const m = reason.match(SCOPE_FILES)
  if (!m) return null
  const files = m[1].split(',').map((f) => f.trim()).filter(Boolean)
  return files.length || null
}

function scopeSentence(reason: string): string {
  const n = fileCount(reason)
  if (n === null) return "The builder changed files it wasn't given."
  return `The builder changed ${n === 1 ? '1 file' : `${n} files`} it wasn't given.`
}

/** The builder's own words, exactly as written after "the worker stopped:" (null when it left none). */
function stoppedNote(reason: string): string | null {
  const rest = reason.replace(STOPPED, '').replace(/^[\s:—–-]+/, '').trim()
  return rest || null
}

function classify(reason: string): Hit | null {
  if (SCOPE.test(reason)) return { sentence: scopeSentence(reason), note: null, known: true, rank: RANK.scope }
  if (CHECK.test(reason)) return { sentence: SENTENCE.check, note: null, known: true, rank: RANK.check }
  if (STOPPED.test(reason)) return { sentence: SENTENCE.stopped, note: stoppedNote(reason), known: true, rank: RANK.stopped }
  if (CI.test(reason)) return { sentence: SENTENCE.ci, note: null, known: true, rank: RANK.ci }
  return null
}

export function stuckWords(reasons: string[]): StuckWords {
  const given = (reasons || []).map((r) => String(r ?? ''))
  let best: Hit | null = null
  for (const raw of given) {
    const reason = raw.replace(ECHO, '').trim()
    if (!reason) continue
    const hit = classify(reason)
    if (hit && (!best || hit.rank < best.rank)) best = hit
  }
  if (best) return { sentence: best.sentence, note: best.note, known: best.known }
  const rawText = given.find((r) => r.trim() !== '')
  return { sentence: SENTENCE.unknown, note: rawText === undefined ? null : rawText, known: false }
}
