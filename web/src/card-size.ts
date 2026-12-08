/** How tall a card is laid out. Pure (no DOM, no ELK), so the rule is unit-tested. */
export const LEAF_H = 78
/** A finished card: title row + status row + padding (measured: up to 58px of content; the old 42 clipped both rows). */
export const DONE_H = 60
/** Phone: open cards are this much taller, so a two-line title and its status word both fit at the far zoom instead of being sliced
 *  (measured at 390px wide, deepest zoom: 47px of text + 6px padding in a card that was 37px). Finished cards need less: no status word. */
export const PHONE_EXTRA_H = 80
export const PHONE_DONE_EXTRA_H = 30

export type Dir = 'RIGHT' | 'DOWN'

/** A finished task or decision is one height, whatever its kind: a done decision's "Question" chip is not drawn
 *  (see showsKindBadge), so it needs no more room than any other finished card. */
export function cardHeight(n: { children: unknown[]; eff: string; held?: unknown; card?: string }, dir: Dir, phone: boolean): number {
  if (n.children.length) return dir === 'DOWN' && phone ? LEAF_H + 52 : LEAF_H
  if (n.eff === 'done' || n.eff === 'dropped') return DONE_H + (phone ? PHONE_DONE_EXTRA_H : 0)
  // open leaves held back from a wave carry an extra line saying why
  return LEAF_H + (phone ? PHONE_EXTRA_H : 0) + (n.held ? 18 : 0) + (n.card ? 18 : 0)
}
