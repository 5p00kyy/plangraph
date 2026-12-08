/** Whole-plan fit: the margin kept clear around the plan on every side (desktop). */
export const FIT_PAD = 16

/** The zoom that shows a plan of this size whole: whichever of width and height runs out first, so a small plan fills the
 *  canvas in both directions. Within the zoom limits: never below 0.15, and a small plan grows to 1.3 at most. */
export const fitScale = (W: number, H: number, sw: number, sh: number, padX: number, padY: number): number =>
  Math.max(0.15, Math.min(1.3, (W - padX) / sw, (H - padY) / sh))
