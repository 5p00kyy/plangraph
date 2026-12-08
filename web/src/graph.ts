import type { Conflict, PlanView, PNode } from './types'

/** Lookup tables derived once per plan fetch. */
export interface Index {
  plan: PlanView
  by: Map<string, PNode>
  leavesOf: Map<string, string[]>
  waveOf: Map<string, number>
  held: Map<string, { because: string | null; files: string[]; kind: 'hard' | 'soft' | null; wave: number }>
  ancestors: (id: string) => string[] // nearest first, excludes self
  title: (id: string) => string
  waveRange: (id: string) => [number, number] | null
  isLeaf: (id: string) => boolean
}

export function buildIndex(plan: PlanView): Index {
  const by = new Map(plan.nodes.map((n) => [n.id, n]))
  const leavesOf = new Map<string, string[]>()
  const collect = (id: string): string[] => {
    const n = by.get(id)
    if (!n) return []
    if (!n.children.length) { leavesOf.set(id, [id]); return [id] }
    const out = n.children.flatMap(collect)
    leavesOf.set(id, out)
    return out
  }
  collect(plan.root)
  const waveOf = new Map<string, number>()
  const held = new Map<string, { because: string | null; files: string[]; kind: 'hard' | 'soft' | null; wave: number }>()
  for (const w of plan.waves) {
    for (const id of w.nodes) waveOf.set(id, w.index)
    for (const d of w.deferred) {
      const c = plan.conflicts.find((c) => (c.a === d.node && c.b === d.because) || (c.b === d.node && c.a === d.because))
      held.set(d.node, { because: d.because, files: c?.files ?? [], kind: c?.kind ?? null, wave: w.index })
    }
  }
  const ancestors = (id: string) => {
    const out: string[] = []
    let n = by.get(id)
    while (n && n.parent) { out.push(n.parent); n = by.get(n.parent) }
    return out
  }
  return {
    plan, by, leavesOf, waveOf, held, ancestors,
    title: (id) => by.get(id)?.title ?? id,
    isLeaf: (id) => !(by.get(id)?.children.length),
    waveRange: (id) => {
      const ws = (leavesOf.get(id) ?? []).map((l) => waveOf.get(l)).filter((x): x is number => x !== undefined)
      return ws.length ? [Math.min(...ws), Math.max(...ws)] : null
    },
  }
}

export interface VNode { id: string; group: boolean; parentGroup?: string }
export interface VEdge { id: string; source: string; target: string; count: number; critical: boolean; implied: boolean; deps: [string, string][] }
export interface VClash { id: string; a: string; b: string; kind: 'hard' | 'soft'; files: string[] }
export interface Visible {
  zoom: string; expanded: boolean
  nodes: VNode[]; edges: VEdge[]; clashes: VClash[]
  external: Map<string, string[]> // visible node -> prerequisite leaves outside the current level
  signature: string
}

type Pair = [string, string] // [prerequisite, dependent]

/** Remove pairs that are implied by a longer path (transitive reduction); cycle members are kept. */
export function reduce<T extends { source: string; target: string }>(es: T[]): { keep: T[]; implied: Set<T> } {
  const adj = new Map<string, Set<string>>()
  for (const e of es) { if (!adj.has(e.source)) adj.set(e.source, new Set()); adj.get(e.source)!.add(e.target) }
  const reach = (from: string, to: string, skip: T): boolean => {
    const seen = new Set<string>([from])
    const stack = [...(adj.get(from) ?? [])].filter((n) => !(from === skip.source && n === skip.target))
    while (stack.length) {
      const n = stack.pop()!
      if (n === to) return true
      if (seen.has(n)) continue
      seen.add(n)
      for (const m of adj.get(n) ?? []) stack.push(m)
    }
    return false
  }
  const keep: T[] = []
  const implied = new Set<T>()
  for (const e of es) {
    if (reach(e.source, e.target, e) && !reach(e.target, e.source, e)) implied.add(e)
    else keep.push(e)
  }
  return { keep, implied }
}

export function computeVisible(ix: Index, zoom: string, expanded: boolean, showImplied: boolean): Visible {
  const { plan, by } = ix
  const focus = by.get(zoom) ?? by.get(plan.root)!
  const nodes: VNode[] = []
  const vis = new Map<string, VNode>()
  const add = (v: VNode) => { nodes.push(v); vis.set(v.id, v) }
  for (const cid of focus.children) {
    const c = by.get(cid)!
    if (expanded && c.children.length) {
      add({ id: cid, group: true })
      for (const gid of c.children) add({ id: gid, group: false, parentGroup: cid })
    } else add({ id: cid, group: false })
  }
  const inFocus = (leaf: string) => (ix.leavesOf.get(focus.id) ?? []).includes(leaf)
  const focusLeaves = new Set(ix.leavesOf.get(focus.id) ?? [])
  const visOf = (id: string): string | undefined => {
    let cur: string | null | undefined = id
    while (cur) {
      const v = vis.get(cur)
      if (v && !v.group) return cur
      cur = by.get(cur)?.parent
    }
    return undefined
  }
  void inFocus

  // leaf-level pairs, with or without the implied ones
  let pairs: Pair[] = []
  for (const [l, deps] of Object.entries(plan.leaf_deps)) for (const d of deps) pairs.push([d, l])
  if (!showImplied) {
    const r = reduce(pairs.map(([s, t]) => ({ source: s, target: t })))
    pairs = r.keep.map((e) => [e.source, e.target] as Pair)
  }
  const crit = new Map<string, number>(plan.critical.map((id, i) => [id, i]))
  const isCritPair = ([d, l]: Pair) => crit.has(d) && crit.has(l) && crit.get(l)! - crit.get(d)! === 1

  const lifted = new Map<string, VEdge>()
  const external = new Map<string, Set<string>>()
  for (const p of pairs) {
    const [d, l] = p
    const t = visOf(l)
    if (!t) continue
    const s = visOf(d)
    if (!s) {
      if (!focusLeaves.has(d)) { (external.get(t) ?? external.set(t, new Set()).get(t)!).add(d) }
      continue
    }
    if (s === t) continue
    const key = s + '\u0000' + t
    const e = lifted.get(key) ?? { id: `e:${s}>${t}`, source: s, target: t, count: 0, critical: false, implied: false, deps: [] }
    e.count++
    e.deps.push(p)
    if (isCritPair(p)) e.critical = true
    lifted.set(key, e)
  }
  let edges = [...lifted.values()]
  if (!showImplied) edges = reduce(edges).keep
  else {
    const r = reduce(edges)
    r.implied.forEach((e) => { e.implied = true })
  }

  // conflicts, lifted the same way
  const cl = new Map<string, VClash>()
  for (const c of plan.conflicts as Conflict[]) {
    const a = visOf(c.a), b = visOf(c.b)
    if (!a || !b || a === b) continue
    const [x, y] = a < b ? [a, b] : [b, a]
    const key = x + '\u0000' + y
    const cur = cl.get(key)
    if (cur) {
      if (c.kind === 'hard') cur.kind = 'hard'
      for (const f of c.files) if (!cur.files.includes(f)) cur.files.push(f)
    } else cl.set(key, { id: `c:${x}~${y}`, a: x, b: y, kind: c.kind, files: [...c.files] })
  }
  const ext = new Map<string, string[]>()
  external.forEach((v, k) => ext.set(k, [...v]))
  const signature = [zoom, expanded ? 'x' : 'c', nodes.map((n) => n.id).join(','), edges.map((e) => e.source + '>' + e.target).join(',')].join('|')
  return { zoom: focus.id, expanded, nodes, edges, clashes: [...cl.values()], external: ext, signature }
}

export function breadcrumb(ix: Index, zoom: string): { id: string; title: string }[] {
  const chain = [...ix.ancestors(zoom).reverse(), zoom]
  return chain.map((id) => ({ id, title: ix.title(id) }))
}


export function transitiveReduce<T extends { source: string; target: string }>(es: T[]): T[] { return reduce(es).keep }

/** Leaves upstream and downstream of a node (all of its leaves), plus the node's own leaves. */
export function chainOf(ix: Index, id: string): { own: Set<string>; up: Set<string>; down: Set<string> } {
  const own = new Set(ix.leavesOf.get(id) ?? [id])
  const deps = ix.plan.leaf_deps
  const rev = new Map<string, string[]>()
  for (const [l, ds] of Object.entries(deps)) for (const d of ds) (rev.get(d) ?? rev.set(d, []).get(d)!).push(l)
  const walk = (seed: Set<string>, next: (x: string) => string[]) => {
    const out = new Set<string>(); const st = [...seed]
    while (st.length) { const x = st.pop()!; for (const y of next(x)) if (!out.has(y) && !seed.has(y)) { out.add(y); st.push(y) } }
    return out
  }
  return { own, up: walk(own, (x) => deps[x] ?? []), down: walk(own, (x) => rev.get(x) ?? []) }
}
