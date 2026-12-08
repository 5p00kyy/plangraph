import ELK from 'elkjs/lib/elk-api.js'
import ElkWorker from 'elkjs/lib/elk-worker.min.js?worker'
import type { Index } from './graph'
import { transitiveReduce } from './graph'
import { centreEnds } from './route-geometry'
import { LEAF_H, cardHeight } from './card-size'
export { LEAF_H, DONE_H, PHONE_EXTRA_H, PHONE_DONE_EXTRA_H, cardHeight } from './card-size'

/** The whole plan laid out as one compound graph: branches are regions that contain their tasks. */
export const LEAF_W = 264
export const PAD_TOP = 46
/** Collapsed phase cards on a desktop graph share one width (the widest title, capped), so a column of them has one centre line; a longer title takes a second line. */
export const GROUP_UNIFORM_MAX = 264
/** Items nothing links to sit in their own lane under the graph: this far below it, with a caption row, wrapped to the graph's width. */
export const LANE_GAP = 34, LANE_ROW_GAP = 14, LANE_NOTE_H = 30
export const PAD_X = 14
export const PAD_BOTTOM = 14

export interface Box { id: string; x: number; y: number; w: number; h: number; container: boolean; depth: number }
export interface P { x: number; y: number }
export interface Route { id: string; source: string; target: string; points: P[]; critical: boolean; count: number; label?: { x: number; y: number; short: boolean } }
export interface Note { id: string; x: number; y: number; w: number; text: string }
export interface Scene { boxes: Map<string, Box>; routes: Route[]; width: number; height: number; ms: number; dir: 'RIGHT' | 'DOWN'; notes: Note[] }

let elk: InstanceType<typeof ELK> | null = null
const getElk = () => (elk ??= new ELK({ workerFactory: () => new ElkWorker() }))
export function warmUp() {
  void getElk().layout({ id: 'w', children: [{ id: 'a', width: 9, height: 9 }] } as never).catch(() => {})
}

interface EN { id: string; width?: number; height?: number; x?: number; y?: number; children?: EN[]; edges?: EE[]; layoutOptions?: Record<string, string> }
interface EE { id: string; sections?: { startPoint: P; endPoint: P; bendPoints?: P[] }[] }

/** The box on screen that stands for `id`: itself, or its outermost collapsed ancestor. */
export function visibleOf(ix: Index, id: string, collapsed: Set<string>): string {
  let out = id
  for (const a of ix.ancestors(id)) if (collapsed.has(a)) out = a
  return out
}

/** Width a card needs for its title on one line (IBM Plex 14px/600 + chevron, meter and padding), so a phase card never cuts its name while there is room. */
let measureCtx: CanvasRenderingContext2D | null = null
const textW = (s: string, weight = 600) => {
  measureCtx ??= document.createElement('canvas').getContext('2d')
  if (!measureCtx) return s.length * 8
  measureCtx.font = `${weight} 18px "IBM Plex Sans", system-ui, sans-serif`
  return measureCtx.measureText(s).width
}
export const GROUP_MIN_W = 210
export const GROUP_MAX_W = 420
export const groupWidth = (title: string) => Math.round(Math.min(GROUP_MAX_W, Math.max(GROUP_MIN_W, textW(title) + 64)))

import type { Dir } from './card-size'
export type { Dir }

export async function layoutPlan(ix: Index, collapsed: Set<string>, dir: Dir = 'RIGHT', phone = false): Promise<Scene> {
  const t0 = performance.now()
  const { plan, by } = ix
  const root = by.get(plan.root)!
  const pad = `[top=${PAD_TOP},left=${PAD_X},bottom=${PAD_BOTTOM},right=${PAD_X}]`
  const groupsShown: string[] = []
  const collectGroups = (id: string) => { const g = by.get(id)!; if (!g.children.length) return; if (collapsed.has(id)) groupsShown.push(id); else g.children.forEach(collectGroups) }
  root.children.forEach(collectGroups)
  const uniformW = Math.min(GROUP_UNIFORM_MAX, Math.max(GROUP_MIN_W, ...groupsShown.map((g) => groupWidth(by.get(g)!.title))))
  const cardWidth = (n: { children: string[]; title: string }) => (!n.children.length ? LEAF_W : phone ? groupWidth(n.title) : uniformW)
  const build = (id: string): EN => {
    const n = by.get(id)!
    if (n.children.length && !collapsed.has(id)) {
      const kids = n.children.map(build)
      if (packed.has(id)) {
        // a list of independent items: pack it into a grid instead of one tall column
        return { id, children: kids, layoutOptions: {
          'elk.hierarchyHandling': 'SEPARATE_CHILDREN', 'elk.algorithm': 'rectpacking',
          'elk.aspectRatio': String(Math.min(3.2, 1.2 + kids.length / 6)), 'elk.padding': pad, 'elk.spacing.nodeNode': '12',
        } }
      }
      if (inPacked.has(id)) {
        return { id, children: kids, layoutOptions: {
          'elk.algorithm': 'layered', 'elk.direction': 'RIGHT', 'elk.edgeRouting': 'ORTHOGONAL', 'elk.padding': pad,
          'elk.spacing.nodeNode': '12', 'elk.layered.spacing.nodeNodeBetweenLayers': '36',
        } }
      }
      return { id, children: kids, layoutOptions: { 'elk.padding': pad, 'elk.spacing.nodeNode': '12', 'elk.layered.spacing.nodeNodeBetweenLayers': '36' } }
    }
    return { id, width: cardWidth(n), height: cardHeight(n, dir, phone) }
  }

  // Draw what the author declared (needs:: between nodes), lifted to what is visible.
  const crit = plan.critical
  const pairs = new Map<string, Route>()
  for (const e of plan.edges) {
    const s = visibleOf(ix, e.source, collapsed), t = visibleOf(ix, e.target, collapsed)
    if (s === t || ix.ancestors(s).includes(t) || ix.ancestors(t).includes(s)) continue
    const key = s + '>' + t
    const sl = new Set(ix.leavesOf.get(s) ?? [s]), tl = new Set(ix.leavesOf.get(t) ?? [t])
    let critical = false
    for (let i = 0; i + 1 < crit.length; i++) if (sl.has(crit[i]) && tl.has(crit[i + 1])) critical = true
    const cur = pairs.get(key)
    if (cur) { cur.count++; cur.critical ||= critical } else pairs.set(key, { id: 'e:' + key, source: s, target: t, points: [], critical, count: 1 })
  }
  const routes = transitiveReduce([...pairs.values()])

  // Which open branches can be packed: no edge reaches inside them from outside.
  const visible = (id: string) => by.get(id)!.children.length > 0 && !collapsed.has(id) && !ix.ancestors(id).some((a) => collapsed.has(a))
  const inside = (c: string, x: string) => x !== c && ix.ancestors(x).includes(c)
  const packed = new Set<string>(), inPacked = new Set<string>()
  const consider = (id: string, under: boolean) => {
    const n = by.get(id)!
    if (!n.children.length || collapsed.has(id)) return
    let pack = false
    if (!under && n.children.length >= 4) {
      pack = !routes.some((r) => inside(id, r.source) !== inside(id, r.target) && (inside(id, r.source) || inside(id, r.target)))
      // only worth it when most direct children are unconnected leaves
      const linked = new Set(routes.flatMap((r) => [r.source, r.target]))
      const loose = n.children.filter((c) => !by.get(c)!.children.length && !linked.has(c)).length
      if (loose < n.children.length * 0.6) pack = false
    }
    if (pack) packed.add(id)
    else if (under) inPacked.add(id)
    for (const c of n.children) consider(c, under || pack)
  }
  for (const c of root.children) if (visible(c) || by.get(c)!.children.length) consider(c, false)
  // edges whose ends are both inside a packed branch must be declared in their lowest shared container
  const homeOf = (r: Route): string | null => {
    const a = new Set([r.source, ...ix.ancestors(r.source)])
    for (const c of ix.ancestors(r.target)) if (a.has(c) && (packed.has(c) || inPacked.has(c))) return c
    return null
  }

  /** Top-to-bottom only: items nothing links to would all sit in the first row and widen it past a phone; chain them under the last sink so they stack at the bottom.
   *  These edges steer the layout only; they are never drawn (no route carries them). */
  // desktop: top-level cards nothing links to leave the layered graph and sit in their own lane under it, with a caption
  const linkedIds = new Set(routes.flatMap((r) => [r.source, r.target]))
  const laneIds = new Set<string>()
  if (!phone && routes.length) {
    const loose = root.children.filter((c) => (!by.get(c)!.children.length || collapsed.has(c)) && !linkedIds.has(c))
    if (loose.length && loose.length < root.children.length) loose.forEach((c) => laneIds.add(c))
  }
  const ghosts = () => {
    if (dir !== 'DOWN' || laneIds.size) return []
    const top = root.children.filter((c) => !homeOf2(c))
    const linked = new Set(routes.flatMap((r) => [r.source, r.target]))
    const sources = new Set(routes.map((r) => r.source))
    const isolated = top.filter((c) => !linked.has(c) && !ix.leavesOf.get(c)?.some((l) => linked.has(l)))
    const sinks = top.filter((c) => linked.has(c) && !sources.has(c))
    if (!isolated.length || !sinks.length) return []
    const out: { id: string; sources: string[]; targets: string[] }[] = []
    let prev = sinks[sinks.length - 1]
    for (const c of isolated) { out.push({ id: 'ghost:' + prev + '>' + c, sources: [prev], targets: [c] }); prev = c }
    return out
  }
  const homeOf2 = (_c: string) => false

  const graph = {
    id: 'scene',
    layoutOptions: {
      'elk.algorithm': 'layered', 'elk.direction': dir,
      'elk.hierarchyHandling': 'INCLUDE_CHILDREN', 'elk.edgeRouting': 'ORTHOGONAL',
      'elk.json.edgeCoords': 'ROOT', 'elk.json.shapeCoords': 'ROOT',
      'elk.layered.considerModelOrder.strategy': 'NODES_AND_EDGES',
      'elk.layered.nodePlacement.strategy': 'BRANDES_KOEPF', 'elk.layered.nodePlacement.bk.fixedAlignment': 'BALANCED',
      'elk.spacing.nodeNode': dir === 'DOWN' ? '22' : '26', 'elk.layered.spacing.nodeNodeBetweenLayers': dir === 'DOWN' ? (phone ? '56' : '64') : '56',
      'elk.spacing.edgeNode': '14', 'elk.spacing.edgeEdge': '8',
      'elk.layered.spacing.edgeNodeBetweenLayers': '14', 'elk.spacing.componentComponent': '36', 
      'elk.padding': '[top=20,left=20,bottom=20,right=20]',
    },
    children: root.children.filter((c) => !laneIds.has(c)).map(build),
    edges: [...routes.filter((r) => !homeOf(r)).map((r) => ({ id: r.id, sources: [r.source], targets: [r.target] })), ...ghosts()],
  }
  const nested = new Map<string, Route[]>()
  for (const r of routes) { const h = homeOf(r); if (h) nested.set(h, [...(nested.get(h) ?? []), r]) }
  const attach = (n: EN & { edges?: unknown[] }) => {
    const rs = nested.get(n.id)
    if (rs) n.edges = rs.map((r) => ({ id: r.id, sources: [r.source], targets: [r.target] }))
    n.children?.forEach(attach)
  }
  graph.children.forEach(attach)
  const res = (await getElk().layout(graph as never)) as unknown as EN & { edges?: EE[] }
  const boxes = new Map<string, Box>()
  let width = 0, height = 0
  const walk = (n: EN, depth: number) => {
    for (const c of n.children ?? []) {
      const b: Box = { id: c.id, x: c.x ?? 0, y: c.y ?? 0, w: c.width ?? LEAF_W, h: c.height ?? LEAF_H, container: !!c.children?.length, depth }
      boxes.set(c.id, b)
      width = Math.max(width, b.x + b.w); height = Math.max(height, b.y + b.h)
      walk(c, depth + 1)
    }
  }
  walk(res, 1)
  const byId = new Map(routes.map((r) => [r.id, r]))
  const takeEdges = (n: EN & { edges?: EE[] }) => {
    for (const e of n.edges ?? []) {
      const r = byId.get(e.id), s = e.sections?.[0]
      if (r && s) r.points = [s.startPoint, ...(s.bendPoints ?? []), s.endPoint]
    }
    n.children?.forEach(takeEdges)
  }
  takeEdges(res)
  const kept = routes.filter((r) => r.points.length > 1)
  for (const r of kept) centreEnds(r, boxes.get(r.source), boxes.get(r.target))

  // the unlinked lane
  const notes: Note[] = []
  if (laneIds.size) {
    const itemsAll = [...laneIds].map((id) => ({ id, w: cardWidth(by.get(id)!), h: build(id).height ?? LEAF_H }))
    // the lane's cards sit on the graph's own columns
    const colX = [...new Set([...boxes.values()].filter((b) => !b.container).map((b) => Math.round(b.x)))].sort((a, b) => a - b)
    const xs = colX.length ? colX : [20]
    const x0 = xs[0], rowW = Math.max(width - x0, xs.length * 0 + itemsAll[0].w)
    const top = height + LANE_GAP
    notes.push({ id: 'lane', x: x0, y: top, w: rowW, text: 'Not linked to other work' })
    let y = top + LANE_NOTE_H, rowH = 0, rowRight = -Infinity
    // a row with fewer items than the graph has columns sits centred on those columns (still on the grid), not hugging the left edge
    itemsAll.forEach((it, i) => {
      const col = i % xs.length
      if (i > 0 && col === 0) { y += rowH + LANE_ROW_GAP; rowH = 0; rowRight = -Infinity }
      const inRow = Math.min(xs.length, itemsAll.length - i + col)
      const slot = col + Math.floor((xs.length - inRow) / 2)
      // graph columns can be closer together than a card is wide (narrow parents): never let two cards in a row touch
      const x = Math.max(xs[slot], rowRight + LANE_ROW_GAP)
      boxes.set(it.id, { id: it.id, x, y, w: it.w, h: it.h, container: false, depth: 1 })
      rowRight = x + it.w
      rowH = Math.max(rowH, it.h)
      width = Math.max(width, x + it.w); height = Math.max(height, y + it.h)
    })
  }
  placeCounts(kept, [...boxes.values()].filter((b) => !b.container))
  return { boxes, routes: kept, width: width + 20, height: height + 20, ms: performance.now() - t0, dir, notes }
}

export function pathOf(pts: P[], r = 7): string {
  if (!pts.length) return ''
  let d = `M${pts[0].x},${pts[0].y}`
  for (let i = 1; i < pts.length - 1; i++) {
    const a = pts[i - 1], b = pts[i], c = pts[i + 1]
    const l1 = Math.hypot(b.x - a.x, b.y - a.y) || 1, l2 = Math.hypot(c.x - b.x, c.y - b.y) || 1
    const k = Math.min(r, l1 / 2, l2 / 2)
    d += ` L${b.x + ((a.x - b.x) / l1) * k},${b.y + ((a.y - b.y) / l1) * k} Q${b.x},${b.y} ${b.x + ((c.x - b.x) / l2) * k},${b.y + ((c.y - b.y) / l2) * k}`
  }
  const z = pts[pts.length - 1]
  return d + ` L${z.x},${z.y}`
}

/** Where each "N links" pill goes: on the spot of its own edge that is clearest of every other line, card and arrowhead,
 *  as the words where they fit cleanly and as "×N" where they do not. Sizes assume a 19px label (it grows when zoomed out). */
const CLEAR = 3
export function placeCounts(routes: Route[], boxes: Box[]) {
  const fs = 19, h = fs * 1.5, wOf = (t: string) => t.length * fs * 0.56 + fs * 0.9
  const segs = routes.flatMap((o) => o.points.slice(0, -1).map((a, i) => ({ id: o.id, a, b: o.points[i + 1] })))
  for (const r of routes) {
    if (r.count < 2 || r.points.length < 2) continue
    const others = segs.filter((s) => s.id !== r.id)
    const e = r.points[r.points.length - 1]
    const clear = (x: number, y: number, w: number) => {
      let m = 1e9
      const near = (px: number, py: number) => Math.hypot(Math.max(Math.abs(px - x) - w / 2, 0), Math.max(Math.abs(py - y) - h / 2, 0))
      for (const s of others) {
        const n = Math.max(2, Math.ceil(Math.hypot(s.b.x - s.a.x, s.b.y - s.a.y) / 4))
        for (let i = 0; i <= n; i++) m = Math.min(m, near(s.a.x + ((s.b.x - s.a.x) * i) / n, s.a.y + ((s.b.y - s.a.y) * i) / n))
      }
      for (const bx of boxes) m = Math.min(m, Math.hypot(Math.max(bx.x - (x + w / 2), x - w / 2 - (bx.x + bx.w), 0), Math.max(bx.y - (y + h / 2), y - h / 2 - (bx.y + bx.h), 0)))
      return Math.min(m, near(e.x, e.y) - 7)  // the arrowhead
    }
    // the words where they fit clear, else "×N"; where not even that is clear of other lines and cards the edge carries no pill (its tooltip still says it)
    let best = null as { x: number; y: number; short: boolean; score: number } | null
    for (const short of [false, true]) {
      const w = wOf(short ? `×${r.count}` : `${r.count} links`)
      for (let i = 0; i + 1 < r.points.length; i++) {
        const a = r.points[i], b = r.points[i + 1]
        if (Math.hypot(b.x - a.x, b.y - a.y) < 10) continue
        for (const t of [0.5, 0.4, 0.6, 0.3, 0.7, 0.2, 0.8, 0.1, 0.9]) {
          const x = a.x + (b.x - a.x) * t, y = a.y + (b.y - a.y) * t, sc = clear(x, y, w)
          if (sc >= CLEAR && (!best || (short === best.short ? sc > best.score : false))) best = { x, y, short, score: sc }
        }
      }
      if (best) break
    }
    if (best) r.label = { x: best.x, y: best.y, short: best.short }
  }
}
