/** What the toast says when an edit is refused because the plan changed first (a 409 from /api/apply).
 *  On a shared plan the server names the task and what changed; on a plain plan its text is the old
 *  "Changed on disk since you read it" sentence, so the toast keeps the words it always had. */

export interface ClashToast { title: string; body: string }

/** Shown when the server said what clashed (the other person edited the same task or field). */
export const CLASH_TITLE = 'Not saved: someone changed this first'
/** Today's toast, kept when the server's text is empty or is the old sentence a non-shared plan still sends. */
export const OLD_CLASH_TITLE = 'Changed on disk, reloaded'
export const OLD_CLASH_BODY = 'Someone else edited the plan. Your change was not written; try again.'
/** The start of the old conflict sentence (plangraph/ops.py Conflict). */
export const OLD_CLASH_SENTENCE = 'Changed on disk since you read it'

/** The server's sentence on one line (whitespace folded, trimmed), whole: the toast scrolls, and the
 *  end of the sentence says nothing was saved and how to retry. */
export function clashBody(text: string): string {
  return text.replace(/\s+/g, ' ').trim()
}

/** Title and body for an edit's 409, from the error's message (`ApiError.message`). The body is plain
 *  text: the toast renders it as a text node, so markup a plan contains is shown, not run. */
export function clashToast(serverText: string | null | undefined): ClashToast {
  const raw = (serverText ?? '').trim()
  if (!raw || raw.startsWith(OLD_CLASH_SENTENCE)) return { title: OLD_CLASH_TITLE, body: OLD_CLASH_BODY }
  return { title: CLASH_TITLE, body: clashBody(raw) }
}
