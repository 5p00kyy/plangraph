import type { Box, P, Route } from './layout'

/** Make an arrow leave its source and enter its target through the middle of the side it meets (ELK spreads the ends along the side). */
export function centreEnds(r: Route, s: Box | undefined, t: Box | undefined) {
  r.points = tidy(r.points)
  const pts = r.points
  if (!s || !t || pts.length < 2) return
  const horiz = (a: P, b: P) => Math.abs(a.y - b.y) < 0.5 && Math.abs(a.x - b.x) > 0.5
  const vert = (a: P, b: P) => Math.abs(a.x - b.x) < 0.5 && Math.abs(a.y - b.y) > 0.5
  const down = vert(pts[0], pts[1]) || (pts.length === 2 && Math.abs(pts[0].y - pts[1].y) >= Math.abs(pts[0].x - pts[1].x))
  const cx = (b: Box) => b.x + b.w / 2, cy = (b: Box) => b.y + b.h / 2
  if (pts.length === 2) {
    const a = pts[0], z = pts[1]
    if (down) { const y = (a.y + z.y) / 2; r.points = [{ x: cx(s), y: a.y }, { x: cx(s), y }, { x: cx(t), y }, { x: cx(t), y: z.y }] }
    else { const x = (a.x + z.x) / 2; r.points = [{ x: a.x, y: cy(s) }, { x, y: cy(s) }, { x, y: cy(t) }, { x: z.x, y: cy(t) }] }
  } else {
    const n = pts.length
    if (vert(pts[0], pts[1])) { pts[0].x = cx(s); pts[1].x = cx(s) } else if (horiz(pts[0], pts[1])) { pts[0].y = cy(s); pts[1].y = cy(s) }
    if (vert(pts[n - 2], pts[n - 1])) { pts[n - 1].x = cx(t); pts[n - 2].x = cx(t) } else if (horiz(pts[n - 2], pts[n - 1])) { pts[n - 1].y = cy(t); pts[n - 2].y = cy(t) }
  }
  r.points = tidy(r.points)
}

/** Drop repeated points and points that no longer turn. */
function tidy(pts: P[]): P[] {
  const out: P[] = []
  for (const p of pts) {
    const a = out[out.length - 1], b = out[out.length - 2]
    if (a && Math.abs(a.x - p.x) < 0.5 && Math.abs(a.y - p.y) < 0.5) continue
    if (a && b && ((Math.abs(a.x - b.x) < 0.5 && Math.abs(a.x - p.x) < 0.5) || (Math.abs(a.y - b.y) < 0.5 && Math.abs(a.y - p.y) < 0.5))) out.pop()
    out.push({ x: p.x, y: p.y })
  }
  return out
}

/** Orthogonal polyline with softened corners. */
