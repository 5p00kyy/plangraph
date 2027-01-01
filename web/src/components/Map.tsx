import { memo, useCallback, useEffect, useImperativeHandle, useMemo, useRef, useState, forwardRef, type CSSProperties } from 'react'
import { select } from 'd3-selection'
import { zoom as d3zoom, zoomIdentity, type ZoomBehavior, type ZoomTransform } from 'd3-zoom'
import 'd3-transition'
import { motion, AnimatePresence, MotionConfig } from 'motion/react'
import { ChevronDown, ChevronRight, GitBranch, HelpCircle, Link2, SquareKanban } from 'lucide-react'
import type { Index } from '../graph'
import { chainOf } from '../graph'
import type { WorkerActivity } from '../types'
import { Avatar } from './Workroom'
import { layoutPlan, pathOf, visibleOf, type Box, type Dir, type Route, type Scene } from '../layout'
import type { Effects, PNode } from '../types'
import { ticketWord, keepsBright } from '../task-state'
import { HUMAN_KINDS, OPEN, blockedByText, heldText, kindLabel, nodeStatusWord, readyWord, statusLabel, unlocks } from '../plan-text'
import { Glyph, base } from './ui'
import { farTitleBudget, fitTitle, showsKindBadge } from '../human'
import { graphPanHint, useIsPhone } from '../phone'
import { FIT_PAD, fitScale } from '../fit'

export interface MapHandle { fit: () => void; focusNow: () => void; flyTo: (id: string) => void }

/** A plan that fits whole at this zoom or larger is shown whole: titles are held at ~12.6px on screen by the card CSS down to here. */
const WHOLE_OK = 0.57
/** The smallest size the current round is allowed to be fitted at while it still reads (~11px text). */
const READABLE_FIT = 0.8
/** Never fit smaller than this automatically; below it the card text switches to the big-title view. */
const FLOOR = 0.3
/** Phone: the current work is fitted no smaller than this (card titles switch to the big-title view and stay ~12px on screen). */
const PHONE_MIN = 0.46
/** Phone: space kept clear around the fitted work. The bottom is taller because the view buttons sit there. */
const PH_PAD = { x: 14, top: 16, bottom: 76 }
interface Props {
  ix: Index; collapsed: Set<string>; onToggle: (id: string) => void
  selected: string | null; onSelect: (id: string | null) => void
  scrub: number | null; effects: Effects | null; linkFrom: string | null; onLinkTarget: (id: string) => void
  pulse: number; acts?: Record<string, WorkerActivity>; nudge?: string | null
  /** desktop: the round-by-round preview is a button here, not an always-on strip */
  rounds?: { on: boolean; n: number; toggle: () => void }
}

const KIND_WORD: Record<string, string> = { decision: 'Question', gate: 'Your check', milestone: 'Milestone', risk: 'Risk', research: 'Research' }
/** Short status words for the zoomed-out card, where the meta row is hidden: shape + word, never colour alone. */
const FAR_WORD: Record<string, string> = {
  done: 'done', dropped: 'dropped', active: 'building', review: 'in review', ready: 'ready',
  waiting: 'waiting', blocked: 'stopped', next: 'next', idea: 'idea', projected: 'preview',
}

function hardFiles(ix: Index, id: string): { files: string[]; with: string[] } {
  const files = new Set<string>(), other = new Set<string>()
  for (const c of ix.plan.conflicts) {
    if (c.kind !== 'hard' || (c.a !== id && c.b !== id)) continue
    const o = c.a === id ? c.b : c.a
    if (!OPEN(ix.by.get(o)!)) continue
    c.files.forEach((f) => files.add(f)); other.add(o)
  }
  return { files: [...files], with: [...other] }
}

const PlanMap = forwardRef<MapHandle, Props>(function PlanMap(p, ref) {
  const { ix, collapsed } = p
  const phone = useIsPhone()
  const [key, setKey] = useState(false)
  const wrap = useRef<HTMLDivElement>(null)
  const stage = useRef<HTMLDivElement>(null)
  const zb = useRef<ZoomBehavior<HTMLDivElement, unknown> | null>(null)
  const tf = useRef<ZoomTransform>(zoomIdentity)
  const [scenes, setScenes] = useState<Record<Dir, Scene> | null>(null)
  const dirRef = useRef<Dir>('RIGHT')
  /** Zoom band: '' normal cards; 'far' big-title cards; 'mid' still fits a status word under a two-line title; 'veryfar' one title line. */
  const [band, setBand] = useState<'' | 'far' | 'far mid' | 'far veryfar'>('')
  /** which fit the segmented control last performed ('' once you pan or zoom yourself) */
  const [vmode, setVmode] = useState<'now' | 'whole' | null>(null)
  const far = band !== ''
  const [view, setView] = useState({ x: 0, y: 0, k: 1, w: 0, h: 0 })
  /** The plan is laid out left-to-right and top-to-bottom; the one that fills this canvas best wins (a tall phone or a narrow column wants top-to-bottom). Left-to-right keeps the tie. */
  const scene = useMemo(() => {
    if (!scenes) return null
    const W = view.w, H = view.h
    if (W > 40 && H > 40) {
      const fits = (s: Scene) => Math.min(1.1, (W - 40) / s.width, (H - 96) / s.height)
      const r = fits(scenes.RIGHT), d = fits(scenes.DOWN)
      dirRef.current = dirRef.current === 'RIGHT' ? (d > r * 1.2 ? 'DOWN' : 'RIGHT') : (r > d * 1.2 ? 'RIGHT' : 'DOWN')
    }
    return scenes[dirRef.current]
  }, [scenes, view.w, view.h])
  const fitted = useRef<string>('')
  const onResize = useRef<() => void>(() => {})
  /** true once you pan or zoom yourself: after that a resize leaves the view alone */
  const userMoved = useRef(false)

  // ---------------------------------------------------------------- layout
  const ckey = [...collapsed].sort().join(',')
  useEffect(() => {
    let live = true
    void Promise.all([layoutPlan(ix, collapsed, 'RIGHT', phone), layoutPlan(ix, collapsed, 'DOWN', phone)]).then(([RIGHT, DOWN]) => { if (live) setScenes({ RIGHT, DOWN }) })
    return () => { live = false }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [ix, ckey, phone])

  // ---------------------------------------------------------------- pan / zoom
  useEffect(() => {
    const el = wrap.current!
    const z = d3zoom<HTMLDivElement, unknown>()
      .scaleExtent([0.15, 2.2])
      .filter((e: Event) => {
        const t = e.target as HTMLElement
        if (e.type === 'dblclick') return false
        if (e.type === 'mousedown' && t.closest('button, input, textarea, select, a')) return false
        return !(e as MouseEvent).button
      })
      .on('zoom', (e: { transform: ZoomTransform }) => {
        tf.current = e.transform
        if ((e as unknown as { sourceEvent?: unknown }).sourceEvent) { userMoved.current = true; setVmode(null) }
        if (stage.current) stage.current.style.transform = `translate(${e.transform.x}px,${e.transform.y}px) scale(${e.transform.k})`
        setBand(e.transform.k < 0.46 ? 'far veryfar' : e.transform.k < 0.58 ? 'far mid' : '')
        setView((v) => ({ ...v, x: e.transform.x, y: e.transform.y, k: e.transform.k }))
      })
    zb.current = z
    select(el).call(z)
    const ro = new ResizeObserver(() => { setView((v) => ({ ...v, w: el.clientWidth, h: el.clientHeight })); onResize.current() })
    ro.observe(el)
    return () => { ro.disconnect(); select(el).on('.zoom', null) }
  }, [])

  const go = useCallback((t: ZoomTransform, animate: boolean) => {
    const el = wrap.current
    if (!el || !zb.current) return
    if (animate) select(el).transition().duration(380).call(zb.current.transform, t)
    else select(el).call(zb.current.transform, t)
  }, [])

  /** The whole plan, however small it gets. */
  const fit = useCallback((animate = true) => {
    const el = wrap.current, s = scene
    if (!el || !s) return
    userMoved.current = false
    setVmode('whole')
    const W = el.clientWidth, H = el.clientHeight
    // a small plan may grow past 1:1 so the canvas is not mostly empty; the scale is whichever of width and height runs out first
    const place = (B: number) => {
      const k = fitScale(W, H, s.width, s.height, phone ? 56 : 2 * FIT_PAD, (phone ? 20 : FIT_PAD) + B)
      return { k, tx: (W - s.width * k) / 2, ty: Math.max(12, (FIT_PAD + (H - B - FIT_PAD) - s.height * k) / 2) }
    }
    let t = place(phone ? 76 : FIT_PAD)
    if (!phone) {
      // the view buttons (bottom-left) and the minimap (bottom-right) sit over the canvas: leave a strip for them only when a card would end up under one
      const r0 = el.getBoundingClientRect(), pad = 6
      const rect = (sel: string, fb: { l: number; r: number; t: number }) => { const r = (el.querySelector(sel) as HTMLElement | null)?.getBoundingClientRect(); return r && r.width ? { l: r.left - r0.left - pad, r: r.right - r0.left + pad, t: r.top - r0.top - pad } : fb }
      const regions = [rect('.map-tools', { l: 0, r: 360, t: H - 12 - 44 - pad }), rect('.minimap', { l: W - 12 - 176 - pad, r: W, t: H - 12 - 132 - pad })]
      const under = (q: { k: number; tx: number; ty: number }) => [...s.boxes.values()].some((b) => {
        if (b.container) return false
        const x0 = b.x * q.k + q.tx, x1 = x0 + b.w * q.k, y1 = b.y * q.k + q.ty + b.h * q.k
        return regions.some((g) => x1 > g.l && x0 < g.r && y1 > g.t)
      })
      if (under(t)) t = place(60)
      if (under(t)) t = place(12 + 132 + 10)
    }
    go(zoomIdentity.translate(t.tx, t.ty).scale(t.k), animate)
  }, [scene, go, phone])

  /** Phone: fit the cards that need attention now (ready, running, waiting) centred in the free area, as large as that allows.
   *  Falls back to the first wave (plus anything a worker holds), then to whatever is ready or running.
   *  Never zooms below PHONE_MIN: a wide plan squeezed to the screen width is unreadable, so when no set
   *  fits at a readable size it centres on the live work at PHONE_MIN and leaves the rest a pan away. 'Fit' still shows it all. */
  const focusPhone = (el: HTMLDivElement, s: Scene, animate: boolean) => {
    const W = el.clientWidth, H = el.clientHeight
    const AW = W - 2 * PH_PAD.x, AH = H - PH_PAD.top - PH_PAD.bottom
    const leaves = ix.plan.nodes.filter((n) => !n.children.length)
    const running = (id: string) => p.acts?.[id]?.status === 'running'
    const hot = (n: PNode) => n.eff === 'ready' || n.eff === 'active' || n.eff === 'review' || running(n.id)
    const current = new Set(leaves.filter((n) => hot(n) || n.eff === 'waiting').map((n) => n.id))
    const wave = new Set<string>(ix.plan.waves[0]?.nodes ?? [])
    for (const n of leaves) if (hot(n)) wave.add(n.id)
    const live = new Set(leaves.filter(hot).map((n) => n.id))
    const boxesOf = (st: Set<string>) => {
      const seen = new Set<string>()
      for (const id of st) seen.add(visibleOf(ix, id, collapsed))
      return [...seen].map((id) => s.boxes.get(id)).filter((b): b is Box => !!b && !b.container)
    }
    const ext = (bs: Box[]) => ({ x0: Math.min(...bs.map((b) => b.x)), y0: Math.min(...bs.map((b) => b.y)), x1: Math.max(...bs.map((b) => b.x + b.w)), y1: Math.max(...bs.map((b) => b.y + b.h)) })
    const kFor = (e: { x0: number; y0: number; x1: number; y1: number }) => Math.min(1, AW / (e.x1 - e.x0), AH / (e.y1 - e.y0))
    const tries = [boxesOf(current), boxesOf(wave), boxesOf(live)].filter((bs) => bs.length)
    if (!tries.length) return fit(animate)
    // a plan that fits the screen whole at a size that still reads is shown whole, centred, not as a band in one corner
    const all = [...s.boxes.values()].filter((b) => !b.container)
    if (all.length && kFor(ext(all)) >= 0.44) {
      const e = ext(all), k = kFor(e)
      userMoved.current = false
      return go(zoomIdentity.translate(PH_PAD.x + (AW - (e.x1 - e.x0) * k) / 2 - e.x0 * k, PH_PAD.top + (AH - (e.y1 - e.y0) * k) / 2 - e.y0 * k).scale(k), animate)
    }
    // widest set that still reads at PHONE_MIN; otherwise the whole current set, fitted and centred
    // if nothing fits at a readable size, stay readable and centre on the live work (smallest set); pan for the rest
    const fits = tries.find((bs) => kFor(ext(bs)) >= PHONE_MIN)
    const pick = fits ?? tries[tries.length - 1]
    const e = ext(pick)
    const k = fits ? kFor(e) : Math.max(PHONE_MIN, kFor(e))
    let tx = PH_PAD.x + (AW - (e.x1 - e.x0) * k) / 2 - e.x0 * k
    let ty = PH_PAD.top + (AH - (e.y1 - e.y0) * k) / 2 - e.y0 * k
    // if even the floor can't hold it, centre on the work and clip both edges evenly rather than pinning one side
    if ((e.x1 - e.x0) * k > AW) tx = W / 2 - ((e.x0 + e.x1) / 2) * k
    if ((e.y1 - e.y0) * k > AH) ty = H / 2 - ((e.y0 + e.y1) / 2) * k
    // when the whole plan happens to be on screen at this size, centre all of it (not just the live part)
    if (all.length) {
      const a = ext(all)
      if ((a.x1 - a.x0) * k <= W - 8 && (a.y1 - a.y0) * k <= AH) {
        tx = (W - (a.x1 - a.x0) * k) / 2 - a.x0 * k
        ty = PH_PAD.top + (AH - (a.y1 - a.y0) * k) / 2 - a.y0 * k
      }
    }
    go(zoomIdentity.translate(tx, ty).scale(k), animate)
  }

  /** Where the work is. Fits the whole current round plus what holds it up (and, when it still reads well, what it opens next),
   *  never smaller than a size you can read. A plan that fits whole at a readable size is simply shown whole. */
  const focusNow = useCallback((animate = true) => {
    const el = wrap.current, s = scene
    if (!el || !s) return
    userMoved.current = false
    setVmode('now')
    const W = el.clientWidth, H = el.clientHeight
    if (W < 40 || H < 40) return
    if (phone) return focusPhone(el, s, animate)
    const M = 28
    const whole = Math.min((W - 32) / s.width, (H - 2 * M - 40) / s.height)
    if (whole >= WHOLE_OK) return fit(animate)
    const leafOpen = (id: string) => { const n = ix.by.get(id); return !!n && !n.children.length && OPEN(n) }
    // the round now: everything in the first wave plus whatever a worker already holds
    const round = new Set<string>()
    for (const id of ix.plan.waves[0]?.nodes ?? []) round.add(id)
    for (const n of ix.plan.nodes) if (!n.children.length && (n.eff === 'active' || n.eff === 'review') && OPEN(n)) round.add(n.id)
    if (!round.size) return fit(animate)
    const upstream = new Set<string>()
    for (const id of round) for (const d of ix.plan.leaf_deps[id] ?? []) if (leafOpen(d) && !round.has(d)) upstream.add(d)
    const next = new Set<string>()
    for (const id of ix.plan.waves[1]?.nodes ?? []) next.add(id)
    const boxesOf = (...sets: Set<string>[]) => {
      const seen = new Set<string>()
      for (const st of sets) for (const id of st) seen.add(visibleOf(ix, id, collapsed))
      return [...seen].map((id) => s.boxes.get(id)).filter((b): b is Box => !!b)
    }
    const ext = (bs: Box[]) => ({ x0: Math.min(...bs.map((b) => b.x)), y0: Math.min(...bs.map((b) => b.y)), x1: Math.max(...bs.map((b) => b.x + b.w)), y1: Math.max(...bs.map((b) => b.y + b.h)) })
    // the bottom keeps clear of the view buttons; a small set may grow a little past 1:1 so the canvas is not mostly empty
    const B = 64
    const kFor = (e: { x0: number; y0: number; x1: number; y1: number }) => Math.min(1.25, (W - 2 * M) / (e.x1 - e.x0), (H - M - B) / (e.y1 - e.y0))
    // widest set that still reads well, else the round and its blockers at whatever size they need (down to the floor)
    // what the round hangs off (done work too): showing it keeps an arrow from starting at a card that is cut by the edge
    const before = new Set<string>()
    for (const id of [...round, ...upstream]) for (const d of ix.plan.leaf_deps[id] ?? []) before.add(d)
    const tries: [Box[], number][] = ([[boxesOf(round, upstream, next, before), 0.72], [boxesOf(round, upstream, next), READABLE_FIT], [boxesOf(round, upstream, before), 0.72], [boxesOf(round, upstream), READABLE_FIT], [boxesOf(round), 0]] as [Box[], number][]).filter(([bs]) => bs.length)
    // widest set that still reads well, else the round and its blockers at whatever size they need (down to the floor)
    let pick = tries[tries.length - 1][0]
    for (const [bs, min] of tries) if (kFor(ext(bs)) >= min) { pick = bs; break }
    if (!pick) return fit(animate)
    // a lone task near the end: show its whole group, so neighbours aren't cut off at the edge
    if (pick.length < 3) {
      const groups = new Set<string>()
      for (const id of round) { const a = ix.ancestors(id).find((x) => x !== ix.plan.root); if (a) groups.add(a) }
      const gb = boxesOf(groups)
      if (gb.length && kFor(ext([...pick, ...gb])) >= FLOOR) pick = [...pick, ...gb]
    }
    // an arrow must never start at a card the view cuts off: pull in the cards that feed the ones shown, if that still reads
    const inPick = new Set(pick.map((b) => b.id))
    const feeders = [...new Set(s.routes.filter((r) => inPick.has(r.target) && !inPick.has(r.source)).map((r) => r.source))]
      .map((id) => s.boxes.get(id)).filter((b): b is Box => !!b)
    if (feeders.length && kFor(ext([...pick, ...feeders])) >= 0.72) pick = [...pick, ...feeders]
    // and the same the other way: an arrow leaving the view should lead to a card you can see, if that still reads
    const inPick2 = new Set(pick.map((b) => b.id))
    const eaters = [...new Set(s.routes.filter((r) => inPick2.has(r.source) && !inPick2.has(r.target)).map((r) => r.target))]
      .map((id) => s.boxes.get(id)).filter((b): b is Box => !!b)
    if (eaters.length && kFor(ext([...pick, ...eaters])) >= 0.7) pick = [...pick, ...eaters]
    const e = ext(pick)
    const k = Math.max(FLOOR, kFor(e))
    const cx = (e.x0 + e.x1) / 2, cy = (e.y0 + e.y1) / 2
    let tx = W / 2 - cx * k, ty = (M + H - B) / 2 - cy * k
    // if even the floor can't hold it all, keep the top-left (where the work starts) on screen
    if ((e.x1 - e.x0) * k > W - 2 * M) tx = M - e.x0 * k
    if ((e.y1 - e.y0) * k > H - M - B) ty = M - e.y0 * k
    go(zoomIdentity.translate(tx, ty).scale(k), animate)
  }, [scene, ix, collapsed, fit, go, phone, p.acts])

  const flyTo = useCallback((id: string) => {
    const el = wrap.current, s = scene
    if (!el || !s || !zb.current) return
    const b = s.boxes.get(visibleOf(ix, id, collapsed))
    if (!b) return
    const W = el.clientWidth, H = el.clientHeight
    const k = Math.max(tf.current.k, 0.85)
    const cur = tf.current
    const sx = b.x * cur.k + cur.x, sy = b.y * cur.k + cur.y
    const inView = sx > 40 && sy > 40 && sx + b.w * cur.k < W - 40 && sy + b.h * cur.k < H - 40 && cur.k >= 0.6
    if (inView) return
    userMoved.current = true
    setVmode(null)
    const t = zoomIdentity.translate(W / 2 - (b.x + b.w / 2) * k, H / 2 - (b.y + b.h / 2) * k).scale(k)
    select(el).transition().duration(420).call(zb.current.transform, t)
  }, [scene, ix, collapsed])

  useImperativeHandle(ref, () => ({ fit: () => fit(true), focusNow: () => focusNow(true), flyTo }), [fit, focusNow, flyTo])

  // a resize (window, or the right column changing width) refits, unless you have taken the view into your own hands
  useEffect(() => {
    let t: ReturnType<typeof setTimeout> | undefined
    onResize.current = () => { clearTimeout(t); t = setTimeout(() => { if (!userMoved.current && fitted.current === ix.plan.path) focusNow(false) }, 120) }
    return () => clearTimeout(t)
  }, [focusNow, ix.plan.path])

  // the layout flipped direction (the canvas changed shape): fit again, unless you have taken the view into your own hands
  const sceneDir = scene?.dir
  useEffect(() => {
    if (sceneDir && fitted.current === ix.plan.path && !userMoved.current) focusNow(false)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [sceneDir])

  useEffect(() => {
    if (!scene) return
    const key = ix.plan.path
    if (fitted.current !== key) { fitted.current = key; focusNow(false) }
  }, [scene, ix.plan.path, focusNow])

  // ---------------------------------------------------------------- derived highlight state
  const chain = useMemo(() => (p.selected && ix.by.has(p.selected) ? chainOf(ix, p.selected) : null), [ix, p.selected])
  const related = useCallback((id: string) => {
    if (!chain) return true
    const ls = ix.leavesOf.get(id) ?? [id]
    return ls.some((l) => chain.own.has(l) || chain.up.has(l) || chain.down.has(l))
  }, [chain, ix])
  // done work keeps full contrast on the whole plan; it is only quieted in 'Current work' focus mode
  const dimmable = (n: PNode) => n.eff !== 'done' || vmode === 'now'
  const fx = p.effects
  const fxChanged = useMemo(() => new Set(fx?.status_changed.map((s) => s.id) ?? []), [fx])
  const fxTo = useMemo(() => new Map(fx?.status_changed.map((s) => [s.id, s.to]) ?? []), [fx])
  const fxReady = useMemo(() => new Set(fx?.newly_ready ?? []), [fx])
  const fxHeld = useMemo(() => new Set(fx?.newly_ready_held ?? []), [fx])

  // same element tree as the loaded map (MotionConfig > div.map), so React keeps the one div d3-zoom is bound to;
  // a different top-level type here remounted the div and left pan/zoom on a detached node
  if (!scene) return <MotionConfig reducedMotion="user"><div className="map" ref={wrap}><div className="map-loading">Laying out the plan…</div></div></MotionConfig>

  // the layout is async: for one render the scene can still hold boxes for nodes an edit just removed
  const boxes = [...scene.boxes.values()].filter((b) => ix.by.has(b.id))
  const regions = boxes.filter((b) => b.container).sort((a, b) => a.depth - b.depth)
  const leaves = boxes.filter((b) => !b.container)

  const scrubState = (id: string): 'past' | 'now' | 'later' | null => {
    if (p.scrub === null) return null
    const n = ix.by.get(id)!
    if (!OPEN(n)) return 'past'
    const ws = (ix.leavesOf.get(id) ?? [id]).map((l) => ix.waveOf.get(l)).filter((w): w is number => w !== undefined)
    if (!ws.length) return 'later'
    if (Math.max(...ws) < p.scrub) return 'past'
    if (ws.includes(p.scrub)) return 'now'
    return 'later'
  }

  // content the view cuts off fades out over the last 28px of that edge, so a clipped arrow reads as "more this way", not as a bug
  const FADE = 28
  const cut = (() => {
    if (view.w <= 0) return undefined
    let x0 = Infinity, y0 = Infinity, x1 = 0, y1 = 0
    for (const b of leaves) { x0 = Math.min(x0, b.x); y0 = Math.min(y0, b.y); x1 = Math.max(x1, b.x + b.w); y1 = Math.max(y1, b.y + b.h) }
    const px = (v: number) => v + 'px'
    return {
      '--fl': px(view.x + x0 * view.k < -2 ? FADE : 0), '--fr': px(view.x + x1 * view.k > view.w + 2 ? FADE : 0),
      '--ft': px(view.y + y0 * view.k < -2 ? FADE : 0), '--fb': px(view.y + y1 * view.k > view.h + 2 ? FADE : 0),
    } as CSSProperties
  })()
  // the fade alone says "more this way" only once you have found it: on a phone,
  // where the graph is wider than the screen, say it in words beside the graph
  const panHint = graphPanHint(phone, { x: view.x, k: view.k, w: view.w },
    leaves.length ? { x0: Math.min(...leaves.map((b) => b.x)), x1: Math.max(...leaves.map((b) => b.x + b.w)) } : null)

  return (
    <MotionConfig reducedMotion="user">
    {/* --k rides on the element through React state (an imperative setProperty was wiped on re-render) */}
    <div className={'map' + (band ? ' ' + band : '') + (p.linkFrom ? ' linking' : '') + (chain ? ' focusing' : '')} ref={wrap}
      style={{ '--k': view.k } as CSSProperties}
      onClick={(e) => { if (e.target === wrap.current || e.target === stage.current) p.onSelect(null) }}>
      <div className="stage-mask" style={cut}>
      <div className="stage" ref={stage} style={{ width: scene.width, height: scene.height }}>
        {regions.map((b) => (
          <Region key={b.id} b={b} n={ix.by.get(b.id)!} dim={!related(b.id) && dimmable(ix.by.get(b.id)!)} sel={p.selected === b.id}
            scrub={scrubState(b.id)} onToggle={p.onToggle} onSelect={p.onSelect} />
        ))}
        {scene.notes.map((nt) => <div key={nt.id} className="lane-note" style={{ left: nt.x, top: nt.y, width: nt.w }}><span>{nt.text}</span></div>)}
        <svg className="edges" width={scene.width} height={scene.height}>
          <defs>
            <marker id="arr" viewBox="0 0 8 8" refX="7" refY="4" markerWidth="9" markerHeight="9" orient="auto-start-reverse"><path d="M0,0.5 L7,4 L0,7.5 z" className="arr" /></marker>
            <marker id="arr-c" viewBox="0 0 8 8" refX="7" refY="4" markerWidth="9" markerHeight="9" orient="auto-start-reverse"><path d="M0,0.5 L7,4 L0,7.5 z" className="arr crit" /></marker>
            <marker id="arr-h" viewBox="0 0 8 8" refX="7" refY="4" markerWidth="9" markerHeight="9" orient="auto-start-reverse"><path d="M0,0.5 L7,4 L0,7.5 z" className="arr hot" /></marker>
          </defs>
          {scene.routes.filter((r) => ix.by.has(r.source) && ix.by.has(r.target)).map((r) => ({ r, hot: !!chain && related(r.source) && related(r.target) })).sort((a, b) => Number(a.hot) - Number(b.hot)).map(({ r, hot }) => {
            // an arrow from a card the view has scrolled away would start at nothing: show it only once its source is on screen
            const sb = scene.boxes.get(r.source), tb = scene.boxes.get(r.target)
            if (sb && tb && view.w > 0) {
              const vx = -view.x / view.k, vy = -view.y / view.k, vw = view.w / view.k, vh = view.h / view.k
              const outside = (b: Box) => b.x + b.w < vx || b.x > vx + vw || b.y + b.h < vy || b.y > vy + vh
              if (outside(sb) && !outside(tb)) return null
            }
            const cls = 'edge' + (r.critical ? ' crit' : '') + (p.acts?.[r.source]?.status === 'running' ? ' feeds' : '') + (chain ? (hot ? ' hot' : ' dim') : '')
            return (
              <g key={r.id} className={cls}>
                {r.count > 1 && <title>{r.count} links between these two</title>}
                <path d={pathOf(r.points)} markerEnd={`url(#${hot ? 'arr-h' : r.critical ? 'arr-c' : 'arr'})`} />
                {r.count > 1 && !far && <EdgeCount r={r} k={view.k} />}
              </g>
            )
          })}
        </svg>
        {leaves.map((b) => {
          const n = ix.by.get(b.id)!
          return (
            <Card key={b.id} b={b} n={n} ix={ix} collapsedGroup={n.children.length > 0}
              sel={p.selected === b.id} dim={!related(b.id) && dimmable(ix.by.get(b.id)!) && !keepsBright(ix.by.get(b.id)!, p.acts?.[b.id]?.status === 'running')} scrub={scrubState(b.id)} farK={far && phone ? Math.round(view.k * 20) / 20 : 0}
              fx={fxChanged.has(b.id) ? (fxTo.get(b.id) ?? 'change') : null} fxReady={fxReady.has(b.id)} fxHeld={fxHeld.has(b.id)}
              linkFrom={p.linkFrom} onSelect={p.onSelect} onToggle={p.onToggle} onLinkTarget={p.onLinkTarget} pulse={p.pulse} act={p.acts?.[b.id]} nudge={p.nudge === b.id} />
          )
        })}
      </div>
      </div>
      {panHint && <div className="graph-pan-hint" data-testid="graph-pan-hint" role="status">Drag sideways to see the rest</div>}
      <MiniMap scene={scene} ix={ix} view={view} onPan={(x, y) => {
        const el = wrap.current; if (!el || !zb.current) return
        const k = tf.current.k
        select(el).transition().duration(260).call(zb.current.transform, zoomIdentity.translate(el.clientWidth / 2 - x * k, el.clientHeight / 2 - y * k).scale(k))
      }} />
      <div className="map-tools">
        <div className="map-seg" role="group" aria-label="Graph view">
          <button className={'tool seg' + (vmode === 'now' ? ' on' : '')} aria-pressed={vmode === 'now'} onClick={() => focusNow(true)} title="Zoom to the work happening now (N)">Current work</button>
          <button className={'tool seg' + (vmode === 'whole' ? ' on' : '')} aria-pressed={vmode === 'whole'} onClick={() => fit(true)} title="Fit the whole plan (F)">Whole plan</button>
        </div>
        <button className="tool" onClick={() => { setVmode(null); const el = wrap.current; userMoved.current = true; if (el && zb.current) select(el).transition().duration(200).call(zb.current.scaleBy, 1.25) }} aria-label="Zoom in">+</button>
        <button className="tool" onClick={() => { setVmode(null); const el = wrap.current; userMoved.current = true; if (el && zb.current) select(el).transition().duration(200).call(zb.current.scaleBy, 0.8) }} aria-label="Zoom out">−</button>
        {p.rounds && p.rounds.n > 0 && <button className={'tool txt-t' + (p.rounds.on ? ' on' : '')} aria-pressed={p.rounds.on} onClick={p.rounds.toggle} data-testid="rounds-btn" title="Preview the plan round by round (changes nothing)">Rounds</button>}
        <button className={'tool' + (key ? ' on' : '')} aria-label="What the shapes mean" aria-expanded={key} onClick={() => setKey((x) => !x)} data-testid="map-key-btn"><HelpCircle size={16} /></button>
      </div>
      {key && (
        <div className="map-key" role="dialog" aria-label="What the shapes mean" data-testid="map-key">
          <span><Glyph s="done" size={14} /> done</span>
          <span><Glyph s="active" size={14} /> building</span>
          <span><Glyph s="ready" size={14} /> ready: your turn, your agent's, or builders'</span>
          <span><Glyph s="waiting" size={14} /> waiting: needs another task first</span>
          <span><i className="lg-dash" /> waits its turn: shares a file</span>
          <span><i className="lg-crit" /> holds up the finish</span>
        </div>
      )}
      <AnimatePresence>
        {p.linkFrom && (
          <motion.div className="link-hint" initial={{ opacity: 0, y: -6 }} animate={{ opacity: 1, y: 0 }} exit={{ opacity: 0, y: -6 }}>
            <Link2 size={14} /> Click the task <b>{ix.title(p.linkFrom)}</b> should wait for. <span className="dim">Esc to cancel</span>
          </motion.div>
        )}
      </AnimatePresence>
    </div>
    </MotionConfig>
  )
})
export default PlanMap

/** The "3 links" pill: a canvas-coloured chip so the line never strikes through the words. layout.ts picked where it sits. */
function EdgeCount({ r, k }: { r: Route; k: number }) {
  const l = r.label
  if (!l) return null
  const fs = Math.max(12, 12 / (k || 1)), pad = fs * 0.45, h = fs * 1.5
  const txt = l.short ? `×${r.count}` : `${r.count} links`
  const w = txt.length * fs * 0.56 + pad * 2
  return (
    <g className="edge-pill" style={{ fontSize: fs }}>
      <rect x={l.x - w / 2} y={l.y - h / 2} width={w} height={h} rx={h / 2} />
      <text x={l.x} y={l.y} textAnchor="middle" dominantBaseline="central" className="edge-n">{txt}</text>
    </g>
  )
}

const Region = memo(function Region({ b, n, dim, sel, scrub, onToggle, onSelect }: {
  b: Box; n: PNode; dim: boolean; sel: boolean; scrub: string | null
  onToggle: (id: string) => void; onSelect: (id: string) => void
}) {
  const pr = n.progress
  const pct = pr && pr.total ? (pr.done / pr.total) * 100 : 0
  return (
    <motion.div className={`region d${Math.min(b.depth, 3)} s-${n.eff}${dim ? ' dim' : ''}${sel ? ' sel' : ''}${scrub ? ' scrub-' + scrub : ''}`}
      initial={false} animate={{ left: b.x, top: b.y, width: b.w, height: b.h }} transition={{ duration: 0.24, ease: [0.2, 0.7, 0.2, 1] }}
      data-node={n.id}>
      <div className="region-h" onClick={(e) => { e.stopPropagation(); onSelect(n.id) }}>
        <button className="chev" aria-label={'Collapse ' + n.title} onClick={(e) => { e.stopPropagation(); onToggle(n.id) }}><ChevronDown size={14} /></button>
        <span className="region-t">{n.title}</span>
        <span className="grow" />
        {pr && pr.total > 0 && <span className="region-p"><span className="bar"><i style={{ width: pct + '%' }} /></span><span className="num">{pr.done}/{pr.total}</span></span>}
      </div>
    </motion.div>
  )
})

const Card = memo(function Card({ b, n, ix, collapsedGroup, sel, dim, scrub, farK, fx, fxReady, fxHeld, linkFrom, onSelect, onToggle, onLinkTarget, pulse, act, nudge }: {
  b: Box; n: PNode; ix: Index; collapsedGroup: boolean; sel: boolean; dim: boolean; scrub: string | null
  /** phone, zoomed out: the zoom (rounded) the title is fitted for; 0 = show the whole title */
  farK: number
  fx: string | null; fxReady: boolean; fxHeld: boolean; linkFrom: string | null
  onSelect: (id: string) => void; onToggle: (id: string) => void; onLinkTarget: (id: string) => void; pulse: number
  act?: WorkerActivity; nudge?: boolean
}) {
  const working = act?.status === 'running'
  const lastStep = act?.steps?.[act.steps.length - 1]
  const human = HUMAN_KINDS.has(n.kind)
  const shown = scrub === 'past' && OPEN(n) ? 'projected' : n.eff
  const clash = OPEN(n) && !collapsedGroup ? hardFiles(ix, n.id) : { files: [], with: [] }
  const blocks = OPEN(n) && !collapsedGroup ? unlocks(ix, n.id) : 0
  const pr = n.progress
  const cls = ['card', 's-' + shown, working ? 'working' : '', human ? 'human' : '', sel ? 'sel' : '', dim ? 'dim' : '', scrub ? 'scrub-' + scrub : '',
    fx ? 'fx' : '', fxReady ? (fxHeld ? 'fx-held' : 'fx-ready') : '', collapsedGroup ? 'group' : '', nudge ? 'nudge' : '', n.critical && OPEN(n) ? 'crit' : '',
    linkFrom && linkFrom !== n.id ? 'link-target' : ''].filter(Boolean).join(' ')
  return (
    <motion.div className={cls} data-node={n.id} role="button" tabIndex={0} title={n.critical && OPEN(n) ? 'Holds up the finish: the longest run of tasks that each wait on the one before' : undefined} aria-label={`${n.title}, ${HUMAN_KINDS.has(n.kind) ? kindLabel(n.kind) + ', ' : ''}${statusLabel(n.eff)}`}
      onKeyDown={(e) => { if (e.target !== e.currentTarget) return; if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); e.stopPropagation(); if (linkFrom) onLinkTarget(n.id); else onSelect(n.id) } }}
      initial={false} animate={{ left: b.x, top: b.y, width: b.w, height: b.h }} transition={{ duration: 0.24, ease: [0.2, 0.7, 0.2, 1] }}
      onClick={(e) => { e.stopPropagation(); if (linkFrom) onLinkTarget(n.id); else onSelect(n.id) }}
      onDoubleClick={(e) => { e.stopPropagation(); if (collapsedGroup) onToggle(n.id) }}>
      {pulse > 0 && <span key={pulse} className="pulse" />}
      {working && <span className="scan" aria-hidden />}
      {act && <span className="card-avatar"><Avatar status={act.status} seed={act.card} busy={working} size={22} /></span>}
      <div className="c-top">
        {collapsedGroup
          ? <button className="chev" aria-label={'Expand ' + n.title} onClick={(e) => { e.stopPropagation(); onToggle(n.id) }}><ChevronRight size={14} /></button>
          : <span title={statusLabel(shown)}><Glyph s={shown} /></span>}
        <span className="c-title" title={n.title}>{farK ? fitTitle(n.title, farTitleBudget(b.w, farK)) : n.title}</span>
        {human && showsKindBadge(n.kind, shown, human) && <span className="you" title={`${KIND_WORD[n.kind]}: ${n.kind === 'decision' ? 'a question only you can answer' : 'needs a person'}`}>{KIND_WORD[n.kind]}</span>}
      </div>
      {/* zoomed out, the meta row is hidden; the status keeps its shape and a short word so colour alone never carries it */}
      <span className={'c-farword s-' + shown}><Glyph s={shown} />{shown === 'ready' ? readyWord(ix, n) : FAR_WORD[shown] ?? statusLabel(shown)}</span>
      <div className="c-meta">
        {collapsedGroup && pr ? (
          <><span className="bar"><i style={{ width: (pr.total ? (pr.done / pr.total) * 100 : 0) + '%' }} /></span><span className="num">{pr.done}/{pr.total} done</span></>
        ) : (
          <>
            {blocks >= 3 && <span className="unlock" title={`${blocks} tasks wait on this`}>{blocks} wait on this</span>}
            <span className={'word s-' + shown}>{fx ? <>{statusLabel(n.eff)} → <b>{statusLabel(fx)}</b></> : shown === 'waiting' ? blockedByText(ix, n) : shown === 'projected' && ix.waveOf.get(n.id) ? `Finished by round ${ix.waveOf.get(n.id)} (preview)` : shown === n.eff ? (shown === 'ready' && !n.card ? readyWord(ix, n) : nodeStatusWord(n, ix.plan.meta.autonomy)) : statusLabel(shown)}</span>
            {n.size && <span className="pill" title="Size">{n.size}</span>}
            {n.kind === 'risk' && <span className="pill risk">Risk</span>}
            {n.card && <span className={'pill mono' + (n.live?.kanban?.status === 'running' ? ' run' : '')} title={`Ticket ${n.card} on the work board: ${n.live?.kanban?.status ?? ''}`}><SquareKanban size={11} />{ticketWord(n, ix.plan.meta.autonomy)}</span>}
            {n.branch && <span className="pill mono" title={n.branch}><GitBranch size={11} />{n.live?.git?.merged ? 'merged' : base(n.branch)}</span>}
            {clash.files.length > 0 && <span className="pill clash" title={`Shares ${clash.files.join(', ')} with ${clash.with.map((x) => ix.title(x)).join(', ')}, so they take turns`}>shares {base(clash.files[0])}{clash.files.length > 1 ? ` +${clash.files.length - 1}` : ''}</span>}
          </>
        )}
      </div>
      {working && lastStep && <motion.div key={act!.steps.length} className="act-line" initial={{ opacity: 0, y: 3 }} animate={{ opacity: 1, y: 0 }}>{lastStep.kind === 'think' ? 'thinking…' : lastStep.result ? `tests: ${lastStep.result}` : lastStep.text.replace(/^.*?\/star-hop\//, '').replace(/\/root\/projects\/[^/]+\//g, '')}</motion.div>}
      {fxHeld && <div className="fx-note">ready, but waiting its turn</div>}
      {n.held && !fx && <div className="held" title={heldText(ix, n)}>{heldText(ix, n)}</div>}
    </motion.div>
  )
})

function MiniMap({ scene, ix, view, onPan }: { scene: Scene; ix: Index; view: { x: number; y: number; k: number; w: number; h: number }; onPan: (x: number, y: number) => void }) {
  const vx = -view.x / view.k, vy = -view.y / view.k, vw = view.w / view.k, vh = view.h / view.k
  // the map covers the plan and wherever you are looking, so the viewport rectangle is always on it
  const x0 = Math.min(0, vx), y0 = Math.min(0, vy), x1 = Math.max(scene.width, vx + vw), y1 = Math.max(scene.height, vy + vh)
  const ww = x1 - x0, hh = y1 - y0
  // the plan is inset from the frame, so the viewport outline never merges with the border
  const W = 176, PAD = 6
  const s = (W - 2 * PAD) / ww
  const H = Math.max(48, Math.min(132, hh * s + 2 * PAD))
  const sx = Math.min(s, (H - 2 * PAD) / hh), sy = sx
  const ox = PAD + (W - 2 * PAD - ww * sx) / 2, oy = PAD + (H - 2 * PAD - hh * sy) / 2
  return (
    <svg className="minimap" width={W} height={H} onClick={(e) => {
      const r = (e.currentTarget as SVGElement).getBoundingClientRect()
      onPan(x0 + (e.clientX - r.left - ox) / sx, y0 + (e.clientY - r.top - oy) / sy)
    }} aria-label="Overview map">
      {[...scene.boxes.values()].filter((b) => !b.container).map((b) => (
        <rect key={b.id} x={ox + (b.x - x0) * sx} y={oy + (b.y - y0) * sy} width={Math.max(3, b.w * sx)} height={Math.max(3, b.h * sy)} rx={1} className={'mm s-' + ix.by.get(b.id)?.eff} />
      ))}
      {view.w > 0 && (() => {
        // drawn just inside the frame, so a view that covers the whole plan still shows as an outline
        const rx = Math.max(1.5, ox + (vx - x0) * sx - 2), ry = Math.max(1.5, oy + (vy - y0) * sy - 2)
        const rr = Math.min(W - 1.5, ox + (vx + vw - x0) * sx + 2), rb = Math.min(H - 1.5, oy + (vy + vh - y0) * sy + 2)
        return <rect x={rx} y={ry} width={Math.max(4, rr - rx)} height={Math.max(4, rb - ry)} rx={1} className="mm-view" />
      })()}
    </svg>
  )
}
