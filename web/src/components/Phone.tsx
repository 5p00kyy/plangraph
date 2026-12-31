import { useEffect, useMemo, useRef, useState, type ReactNode, type Ref } from 'react'
import { AlertTriangle, BookOpen, CalendarDays, ChevronRight, ClipboardCheck, Network, ListChecks, MessageSquare, MoreHorizontal, Factory as FactoryIcon, Plus, RefreshCw, Search, Share2, HelpCircle, GitBranch, Settings2 } from 'lucide-react'
import { api } from '../api'
import type { Index } from '../graph'
import type { Autopilot, PauseLevel, Digest, DigestItem, JournalEntry, NeedItem, PNode, PlanListItem, PlanView, WorkerActivity } from '../types'
import { buildIndex } from '../graph'
import { agentLane, ago, agoShort, bottleneck, comingUp, blockedByText, plainCheck, lead, needsYou, needWord, needCountsText, nothingNeedsYou, homeNeeds, ownerCount, NEED_CLASS_WORD, NEED_CLASS_NOTE, isOwnerAct, notSendable, heldBack, sendable, whoGroups, plural, progress, sentenceCase, statusLabel, unlocks, type HomeNeed, type NextAction } from '../plan-text'
import { busyWords, byLane, factoryItems, workersLine } from '../pipeline'
import { ProposalRows, useLiveProposals } from './Proposals'
import PhoneFactory from './PhoneFactory'
import StartButton from './StartButton'
import { heldCardOf } from '../hold'
import PauseControl from './PauseControl'
import { codeOnlyCheck, isCodePlan, unlocksWord } from '../vocab'
import { shortName, shortNames } from '../plan-name'
import { ExampleBanner, Glyph, ReplacedBanner, ReplacedToggle, liveOnly } from './ui'
import PlanMap, { type MapHandle } from './Map'
import PlanHistory from './PlanHistory'
import { FactoryChecked, FirstRunTip, TryIt, WhoReady, legacyManual, manualLines, tryUrl, wantsPhone } from './Home'
import StatusLine from './StatusLine'
import { ACCENTS, applyTheme, storedAccent } from './ThemeMenu'
import type { ToastItem } from './Toasts'
import { inFabZone, useBackClose, type PhoneTab } from '../phone'
import { splitByAge } from '../owner-needs'

type Toast = (t: Omit<ToastItem, 'id'>) => void

export interface PhoneBase {
  tab: PhoneTab; setTab: (t: PhoneTab) => void
  plans: PlanListItem[]; plan: PlanView | null; down: string | null
  onOpenPlan: (path: string) => void; onOpenNeed: (plan: string, node: string) => void; onSearch: () => void; onPickPlan: () => void; badPlan?: string | null
  tip?: boolean; onTip?: () => void
  loaded: PhoneLoaded | null
}
/** Everything that needs a loaded plan. */
export interface PhoneLoaded {
  plan: PlanView; ix: Index; plans: PlanListItem[]; onOpenPlan: (path: string) => void
  acts: Record<string, WorkerActivity>; atWork: number; digest: Digest | null; landed: DigestItem[]; journal: JournalEntry[]; auto: Autopilot | null
  /** nothing has checked this plan for a long time (liveness stale or never): "within a minute" is not true then */
  quiet?: boolean
  selected: string | null; onSelect: (id: string) => void; onCloseNode: () => void
  onPause: (level: PauseLevel) => void; onUndo: (i: DigestItem) => void; onSeen: () => void
  onNext: (a: NextAction) => void; onSend: (ids: string[]) => void; onAdd: (title: string) => void
  toast: Toast; onChanged: () => void
  /** opens New plan: the example plan's banner offers it */
  onMakePlan?: () => void
  map: { ref: Ref<MapHandle>; collapsed: Set<string>; onToggle: (id: string) => void; linkFrom: string | null; pulse: number; onLinkTarget: (id: string) => void }
  menu: { agent: string | null; repo: string | null; onChat: () => void; onNewPlan: (() => void) | null; onGuide: () => void; onHelp: () => void; onSettings?: () => void
    onCanvas: () => void; onGraph: (() => void) | null; graphLabel: string }
  /** the node drawer's content (the existing Sheet), the chat, and the pending-edit bar: built by App so they share its state */
  nodeSheet: ReactNode; chatSheet: ReactNode; pendingBar: ReactNode
}
const TABS: { id: PhoneTab; label: string; icon: typeof ListChecks }[] = [
  { id: 'plans', label: 'Home', icon: CalendarDays },
  { id: 'plan', label: 'This plan', icon: ListChecks },
  { id: 'factory', label: 'Factory', icon: FactoryIcon },
  { id: 'graph', label: 'Graph', icon: Network },
  { id: 'more', label: 'More', icon: MoreHorizontal },
]

export default function PhoneShell(p: PhoneBase) {
  const { plan, tab, loaded: L } = p
  const drawer = !!L && !!L.selected && !!L.nodeSheet
  useBackClose(drawer, () => L?.onCloseNode())
  const [needs, setNeeds] = useState<NeedItem[] | null>(null)
  // true once the needs call has come back, with rows or with nothing (see `plansLoaded`)
  const [needsSettled, setNeedsSettled] = useState(false)
  useEffect(() => { let live = true; api.needs().then((n) => { if (live) { setNeeds(n); setNeedsSettled(true) } }).catch(() => { if (live) setNeedsSettled(true) }); return () => { live = false } }, [p.plans, plan?.generated])
  // the same counting function the desktop panel and banner use, applied to every plan (see usePlanNeeds)
  const homeRows = usePlanNeeds(needs, p.plans, L?.ix ?? null)
  // a row stuck over a week folds into one line (see splitByAge); the heading count and the badge read this week's rows only
  const split = useMemo(() => splitByAge(homeRows ?? [], Date.now() / 1000), [homeRows])
  // null needs is "we don't know yet", never a count: a failed or missing needs call must not read as "0"
  const needCount = split.current.length
  // Has the plan list answered? A cold start asks for the plan list and the needs list together, and the plan list is
  // the cheap one, so once needs has settled (or a plan is open, which needs the list) the list has answered too.
  // An empty list before then is "not loaded yet", not "no plans": the vault may simply be big.
  const plansLoaded = p.plans.length > 0 || needsSettled || !!L || !!p.down
  const mainRef = useRef<HTMLElement>(null)
  useEffect(() => { mainRef.current?.scrollTo({ top: 0 }) }, [tab])  // each tab opens at its top, not where the last one was scrolled
  // Fold headings reserve room for the floating + only while they are in
  // its zone: elsewhere the count and arrow keep their usual 12px padding.
  useEffect(() => {
    const root = mainRef.current
    if (!root) return
    let raf = 0
    const update = () => {
      raf = 0
      const fabEl = document.querySelector('[data-testid="new-plan-fab"]')
      const fab = fabEl?.getBoundingClientRect() ?? null
      root.querySelectorAll('.ph-group > summary, .ph-lane > summary, .ph-lane-none').forEach((el) => {
        el.classList.toggle('fab-clear', inFabZone(el.getBoundingClientRect(), fab))
      })
    }
    const schedule = () => { if (!raf) raf = requestAnimationFrame(update) }
    root.addEventListener('scroll', schedule, { passive: true, capture: true })
    window.addEventListener('resize', schedule)
    const mo = new MutationObserver(schedule)
    mo.observe(root, { childList: true, subtree: true })
    schedule()
    return () => { cancelAnimationFrame(raf); root.removeEventListener('scroll', schedule, { capture: true }); window.removeEventListener('resize', schedule); mo.disconnect() }
  }, [])
  const title = tab === 'plans' ? 'Home' : tab === 'more' ? 'More' : tab === 'factory' ? 'Factory' : plan ? shortName(plan.title, plan.meta.project) : 'Plan'
  return (
    <>
      <header className="ph-top">
        <svg className="mark" width="22" height="22" viewBox="0 0 16 16" aria-hidden>
          <path className="mk-a" fillRule="evenodd" d="M1 1H15V15H1ZM3.793 9.207L7.108 12.522L12.3 5.6L10.7 4.4L6.892 9.478L5.207 7.793Z" />
        </svg>
        <h1 className="ph-h" title={plan?.title}>{title}</h1>
        <span className={'live' + (p.down ? ' off' : '')} title={p.down ? 'Disconnected from the plangraph server' : 'Connected, updating live'} role="status" aria-label={p.down ? 'Offline' : 'Connected, updating live'} data-testid="live"><i />{p.down ? 'offline' : ''}</span>
        <button className="ph-icon" onClick={p.onSearch} aria-label="Search" data-testid="open-palette"><Search size={20} /></button>
      </header>

      {p.down && <div className="ph-offline" role="status" data-testid="offline-banner"><span><b>Offline.</b> Showing what was last loaded. Trying again every few seconds.</span></div>}
      <main ref={mainRef} className={'ph-main tab-' + tab}>
        {tab === 'plans' && <PlansTab {...p} needs={needs} rows={split.current} older={split.older} plansLoaded={plansLoaded} />}
        {tab === 'plan' && (L ? <PlanTab L={L} /> : <Opening p={p} />)}
        {tab === 'factory' && (L ? <PhoneFactory toast={L.toast} onChanged={L.onChanged} ix={L.ix} acts={L.acts} auto={L.auto} atWork={L.atWork} onPause={L.onPause} onOpen={L.onSelect} onPickPlan={p.onPickPlan} canPick={liveOnly(p.plans, false, plan?.path).length > 1} /> : <Opening p={p} />)}
        {tab === 'graph' && (L
          ? <div className="ph-graph" data-testid="ph-graph">
              <PlanMap ref={L.map.ref} ix={L.ix} collapsed={L.map.collapsed} acts={L.acts} onToggle={L.map.onToggle} selected={L.selected} onSelect={(id) => id && L.onSelect(id)}
                scrub={null} effects={null} linkFrom={L.map.linkFrom} pulse={L.map.pulse} nudge={null} onLinkTarget={L.map.onLinkTarget} />
              {L.map.linkFrom && <div className="ph-hint" role="status">Tap the task <b>{L.ix.title(L.map.linkFrom)}</b> should wait for.</div>}
            </div>
          : <Opening p={p} />)}
        {tab === 'more' && <MoreTab base={p} L={L} />}
      </main>

      <nav className="ph-tabs" role="tablist" aria-label="Sections" data-testid="ph-tabs">
        {TABS.map((t) => {
          const I = t.icon
          return (
            <button key={t.id} role="tab" aria-selected={tab === t.id} className={'ph-tab' + (tab === t.id ? ' on' : '')} onClick={() => p.setTab(t.id)} data-testid={'tab-' + t.id}>
              <span className="ph-tab-i"><I size={22} /></span>
              <span className="ph-tab-l">{t.label}{t.id === 'plans' && tab !== 'plans' && needCount > 0 && <b className="ph-badge num" data-testid="needs-badge" aria-label={`${needCount} need you across your plans`} title={`${needCount} need you across your plans`}>{needCount}</b>}</span>
            </button>
          )
        })}
      </nav>

      {drawer && L && (
        <>
          <div className="ph-scrim" onClick={L.onCloseNode} />
          <div className="ph-drawer" role="dialog" aria-label="Task" data-testid="ph-drawer">
            <span className="ph-grab" aria-hidden />
            {L.nodeSheet}
          </div>
        </>
      )}
      {L?.chatSheet && <div className="ph-drawer full" role="dialog" aria-label="Chat">{L.chatSheet}</div>}
      {L?.pendingBar && <div className="ph-pending">{L.pendingBar}</div>}
    </>
  )
}

function Opening({ p }: { p: PhoneBase }) {
  return (
    <div className="ph-empty">
      {p.down ? <p><b>Can't reach plangraph.</b><br />{p.down}. Retrying every few seconds.</p>
        : p.badPlan ? <p><b>That plan isn't here.</b><br />“{p.badPlan.split('/').pop()?.replace(/\.md$/, '')}” was moved, renamed or replaced.</p>
        : p.plan === null && p.plans.length ? <p>Opening the plan…</p> : <p>No plan open.</p>}
      <button className="btn primary" onClick={() => p.setTab('plans')}>Pick a plan</button>
    </div>
  )
}

// ---------------------------------------------------------------------------------------------- plans

/** Decisions vs checks are told apart by a word and an icon, never colour alone. */
const KIND_ICON: Record<string, typeof ListChecks> = { Stopped: AlertTriangle, Blocked: AlertTriangle, Answer: HelpCircle }
/** plan-checker findings: reachable, but not emergencies */
const SMALL = new Set(['split', 'unready'])
/** most consequential first: stopped, then a question, then your checks (oldest first) */
const RANK: Record<string, number> = { Stopped: 0, Blocked: 0, Look: 1, Review: 1, Answer: 2, 'Your check': 3 }
const byConsequence = (a: HomeNeed, b: HomeNeed) => ((RANK[a.word] ?? 4) - (RANK[b.word] ?? 4)) || (a.since - b.since)

/** Every plan's owner items through the ONE counting function (`homeNeeds` over the plan's own index), so Home, the plan rows,
 *  the tab badge, the banner and the desktop panel agree. The loaded plan reads its live index; another plan is read once and
 *  cached until its file changes. A factory warning or a plan-checker finding is never an item. Until a plan has been read, its
 *  server row stands in (minus those two kinds). */
const planNeedCache = new Map<string, { mtime: number; rows: HomeNeed[] }>()
function usePlanNeeds(needs: NeedItem[] | null, plans: PlanListItem[], cur: Index | null): HomeNeed[] | null {
  const [, bump] = useState(0)
  const curPath = cur?.plan.path
  useEffect(() => {
    if (!needs) return
    let live = true
    const paths = [...new Set(needs.filter((n) => n.kind !== 'factory' && !SMALL.has(n.kind)).map((n) => n.plan))].filter((x) => x !== curPath)
    for (const path of paths) {
      const mt = plans.find((x) => x.path === path)?.mtime ?? 0
      if (planNeedCache.get(path)?.mtime === mt && mt) continue
      api.plan(path).then((v) => { if (live) { planNeedCache.set(path, { mtime: mt, rows: homeNeeds(buildIndex(v)) }); bump((x) => x + 1) } }).catch(() => {})
    }
    return () => { live = false }
  }, [needs, plans, curPath])
  return useMemo(() => {
    if (!needs) return null
    const out: HomeNeed[] = cur ? homeNeeds(cur) : []
    const seen = new Set(needs.filter((n) => n.kind !== 'factory' && !SMALL.has(n.kind)).map((n) => n.plan))
    for (const path of seen) {
      if (path === curPath) continue
      const hit = planNeedCache.get(path)
      if (hit) { out.push(...hit.rows); continue }
      // not read yet: the server's rows (decision, check, stop) stand in; its 'stalled' row repeats a check it already lists
      for (const n of needs) if (n.plan === path && n.kind !== 'factory' && n.kind !== 'stalled' && !SMALL.has(n.kind)) out.push({ plan: n.plan, plan_title: n.plan_title, node: n.node, title: n.title, word: n.kind === 'stopped' || n.kind === 'stop' ? 'Stopped' : n.kind === 'decision' ? 'Answer' : 'Your check', bad: n.kind === 'stopped' || n.kind === 'stop', since: n.since })
    }
    return out
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [needs, cur, curPath, plans])
}

function NeedRowPhone({ n, onOpen }: { n: HomeNeed; onOpen: (plan: string, node: string) => void }) {
  const I = KIND_ICON[n.word] ?? ClipboardCheck
  return (
    <li>
      <button className={'ph-row ph-need tone-' + (n.bad ? 'bad' : 'you')} onClick={() => onOpen(n.plan, n.node)} data-testid={'gneed-' + n.node}>
        <I size={18} className="ph-ico" aria-hidden />
        <span className="ph-rt"><b>{sentenceCase(n.title)}</b><small className="ph-sub"><span className="ph-kind">{n.word}</span>{n.since > 0 && <span className="ph-age num" title={ago(n.since)}>{agoShort(n.since)}</span>}</small></span>
        <ChevronRight size={18} className="ph-chev" />
      </button>
    </li>
  )
}

/** Grey placeholder bars where rows will appear, so a block that has not answered claims nothing (no count, no
 *  "nothing here"). `testid` is the handle a screen check can hold while the answer is still on its way. */
function LoadingBars({ n, testid, label }: { n: number; testid: string; label: string }) {
  return (
    <div className="ph-load" data-testid={testid} role="status" aria-label={label} aria-busy="true">
      {Array.from({ length: n }, (_, i) => <span key={i} className="ph-load-bar" />)}
    </div>
  )
}

function PlansTab(p: PhoneBase & { needs: NeedItem[] | null; rows: HomeNeed[]; older: HomeNeed[]; plansLoaded: boolean }) {
  const needs = p.needs
  const main = useMemo(() => [...p.rows].sort(byConsequence), [p.rows])
  const perPlan = useMemo(() => { const m = new Map<string, number>(); for (const n of main) m.set(n.plan, (m.get(n.plan) ?? 0) + 1); return m }, [main])
  const small = useMemo(() => (needs ?? []).filter((n) => SMALL.has(n.kind)), [needs])
  const byPlan = useMemo(() => {
    const m = new Map<string, HomeNeed[]>()
    const name = (n: HomeNeed) => { const t = p.plans.find((x) => x.path === n.plan)?.title || n.plan_title; return t.includes('/') ? t.split('/').slice(-2, -1)[0] || t : t.split(':')[0] }
    for (const n of main) { const k = name(n); const a = m.get(k) ?? []; a.push(n); m.set(k, a) }
    return [...m.entries()]
  }, [main, p.plans])
  const [showReplaced, setShowReplaced] = useState(false)
  const shown = liveOnly(p.plans, showReplaced, p.plan?.path)
  const shortNameOf = shortNames(shown)
  const L = p.loaded
  const only = main.length === 1 ? main[0] : null
  const busy = useMemo(() => (L ? busyWords(factoryItems(L.ix, L.acts)) : ''), [L])
  const smallRow = (n: NeedItem): HomeNeed => ({ plan: n.plan, plan_title: n.plan_title, node: n.node, title: n.title, word: n.kind === 'split' ? 'Split it' : 'Needs a check', bad: false, since: n.since })
  return (
    <div className="ph-pad">
      {L && <StatusLine plan={L.plan} auto={L.auto} working={L.atWork} onOpenPlan={p.onOpenPlan} onPause={L.onPause} />}
      <section className="ph-sec" aria-label="Needs">
        <h2 className="ph-sh"><span>Needs you</span>{needs !== null && <span className="ph-pill num">{main.length}</span>}</h2>
        {needs === null && <LoadingBars n={3} testid="home-loading" label="Loading what needs you" />}
        {needs && !main.length && !p.older.length && (
          <p className="ph-calm" data-testid="needs-empty">{nothingNeedsYou(L?.ix ?? null, 'in this plan')}{' '}
            {L && busy ? <button className="inline-node" onClick={() => p.setTab('factory')}>{busy} ›</button> : null}</p>
        )}
        {only && (
          <div className="ph-next mine" data-testid="needs-one">
            <p><span className={only.bad ? 't-bad' : 't-you'}>{only.word}</span> · {sentenceCase(only.title)}{only.since > 0 && <small className="ph-next-s">{ago(only.since)}</small>}</p>
            <div className="ph-next-act"><button className="btn primary amber" onClick={() => p.onOpenNeed(only.plan, only.node)} data-testid="needs-open">Open it</button></div>
          </div>
        )}
        {!only && byPlan.map(([ptitle, rows]) => (
          <div key={ptitle} className="ph-plan-grp">
            {byPlan.length > 1 && <h3 className="ph-sh2"><span className="ph-gname">{ptitle}</span><span className="ph-pill num">{rows.length}</span></h3>}
            <ul className="ph-list">{rows.map((n) => <NeedRowPhone key={n.plan + n.node} n={n} onOpen={p.onOpenNeed} />)}</ul>
          </div>
        ))}
        {p.older.length > 0 && (
          <details className="ph-small" data-testid="needs-older">
            <summary><span className="ph-rt"><b>{plural(p.older.length, 'older thing')}, stuck over a week</b><small>Still waiting on you, from before this week</small></span><ChevronRight size={18} className="ph-gchev" /></summary>
            <ul className="ph-list">{p.older.map((n) => <NeedRowPhone key={n.plan + n.node} n={n} onOpen={p.onOpenNeed} />)}</ul>
          </details>
        )}
        {small.length > 0 && (
          <details className="ph-small" data-testid="needs-small">
            <summary><span className="ph-rt"><b>{small.length} small {small.length === 1 ? 'thing' : 'things'}</b><small>Plan-checker findings: tasks to split or tighten</small></span><ChevronRight size={18} className="ph-gchev" /></summary>
            <ul className="ph-list">{small.map((n) => <NeedRowPhone key={n.plan + n.node} n={smallRow(n)} onOpen={p.onOpenNeed} />)}</ul>
          </details>
        )}
      </section>
      {p.tip && p.onTip && <FirstRunTip phone onClose={p.onTip} />}
      <section className="ph-sec" aria-label="Plans">
        <h2 className="ph-sh"><span>All plans</span>{p.plansLoaded && <span className="count">{shown.length}</span>}</h2>
        {!p.plansLoaded && <LoadingBars n={2} testid="plans-loading" label="Loading your plans" />}
        {p.plansLoaded && !p.plans.length && <p className="hint">No plans yet.</p>}
        <ReplacedToggle plans={p.plans} on={showReplaced} onChange={setShowReplaced} />
        <ul className="ph-list">
          {shown.map((pl) => {
            const total = pl.leaves ?? 0, done = pl.done ?? 0
            const waiting = perPlan.get(pl.path) ?? 0
            return (
              <li key={pl.path}>
                <button className={'ph-plan' + (p.plan?.path === pl.path ? ' cur' : '')} onClick={() => p.onOpenPlan(pl.path)} data-testid="ph-plan">
                  <span className="ph-plan-t" title={pl.title}>{shortNameOf.get(pl.path) || pl.title || pl.path}</span>
                  <span className="ph-plan-sub">
                    {pl.error ? <span className="bad">can't read this plan</span> : <>
                      {pl.superseded_by && <span>replaced</span>}
                      {pl.project && <span>{pl.project}</span>}
                      <span className="num">{done}/{total} done</span>
                      {(pl.ready ?? 0) > 0 && <span>{pl.ready} ready</span>}
                      {waiting > 0 && <span className="t-you">{waiting} need you</span>}
                      {(pl.errors ?? 0) > 0 && <span className="bad">{plural(pl.errors!, 'problem')}</span>}</>}
                  </span>
                  <span className="bar"><i style={{ width: (total ? (done / total) * 100 : 0) + '%' }} /></span>
                </button>
              </li>
            )
          })}
        </ul>
      </section>
    </div>
  )
}

// ---------------------------------------------------------------------------------------------- plan


function Group({ title, count, open, tone, children, id }: { title: string; count?: number; open?: boolean; tone?: string; children: ReactNode; id: string }) {
  return (
    <details className={'ph-group' + (tone ? ' ' + tone : '')} open={open} data-testid={'grp-' + id}>
      <summary><span className="ph-gt">{title}</span>{count !== undefined && <span className="ph-pill num">{count}</span>}<ChevronRight size={18} className="ph-gchev" /></summary>
      {children}
    </details>
  )
}

function Row({ n, ix, sub, tag, onOpen, start }: { n: PNode; ix: Index; sub: string; tag?: string; onOpen: (id: string) => void; start?: { toast: Toast; onChanged: () => void } }) {
  const held = start ? heldCardOf(n) : null
  const parent = n.parent && n.parent !== ix.plan.root ? ix.title(n.parent) : ''
  return (
    <li>
      <button className="ph-row" onClick={() => onOpen(n.id)} data-testid={'row-' + n.id}>
        <Glyph s={n.eff} size={16} />
        <span className="ph-rt"><b className={n.eff === 'dropped' ? 'struck' : ''}>{n.title}</b><small>{[sub, parent].filter(Boolean).join(' · ')}</small></span>
        {tag && <span className="ph-tag">{tag}</span>}
        <ChevronRight size={18} className="ph-chev" />
      </button>
      {held && start && <StartButton card={held} toast={start.toast} onChanged={start.onChanged} phone />}
    </li>
  )
}

/** Who is working, or why nobody is: one text row with the pause control. */
function WorkersBar({ L: p }: { L: PhoneLoaded }) {
  const code = isCodePlan(p.ix.plan.meta)
  const items = useMemo(() => factoryItems(p.ix, p.acts), [p.ix, p.acts])
  const w = workersLine(p.ix, items, p.auto, p.atWork, !!p.quiet)
  if (!code || !p.auto || !w) return null   // a plan with no repo has no builders to send to or pause
  return (
    <div className={'ph-workers' + (p.auto.paused ? ' paused' : '')} data-testid="stopline">
      <span className={'wk-dot' + (p.atWork && !p.auto.paused ? ' busy' : '')} />
      <span className="ph-wt" data-testid="workers-line">{w.head}<small data-testid="workers-why">{w.why}</small></span>
      <PauseControl auto={p.auto} onPause={p.onPause} phone />
    </div>
  )
}

/** Add a task from the phone: one line, tap Add. It lands at the top level of this plan, where the plan's desktop outline can move it. */
function AddTask({ onAdd }: { onAdd: (title: string) => void }) {
  const [on, setOn] = useState(false)
  const [t, setT] = useState('')
  const go = () => { const v = t.trim(); if (!v) return; onAdd(v); setT(''); setOn(false) }
  if (!on) return <button className="ph-add" onClick={() => setOn(true)} data-testid="add-task"><Plus size={18} aria-hidden /> Add a task</button>
  return (
    <form className="ph-addform" onSubmit={(e) => { e.preventDefault(); go() }} data-testid="add-task-form">
      <input autoFocus value={t} onChange={(e) => setT(e.target.value)} placeholder="What needs doing?" aria-label="New task" enterKeyHint="done" data-testid="add-task-input" />
      <button type="submit" className="btn primary" disabled={!t.trim()} data-testid="add-task-go">Add</button>
      <button type="button" className="btn" onClick={() => { setT(''); setOn(false) }}>Cancel</button>
    </form>
  )
}

/** A Needs item inside a plan: same row as Home. The choices (Try it, Accept, Send back, Overrule) are on its task page. */
function PlanNeedRow({ x, ix, onOpen }: { x: ReturnType<typeof needsYou>[number]; ix: Index; onOpen: (id: string) => void }) {
  const I = x.kind === 'stop' ? AlertTriangle : x.kind === 'answer' ? HelpCircle : ClipboardCheck
  const n = ix.by.get(x.id)
  const word = needWord(x, n)
  const sub = x.kind === 'answer' && x.unlocks ? `unblocks ${x.unlocks}` : x.kind === 'stop' && x.unlocks ? `${x.unlocks} waiting on this` : ''
  return (
    <li>
      <button className="ph-row you" onClick={() => onOpen(x.id)} data-testid={'need-' + x.id}>
        <I size={18} className="ph-ico" aria-hidden />
        <span className="ph-rt"><b>{sentenceCase(n?.title ?? x.id)}</b><small><span className="t-you">{word}</span>{sub ? ' · ' + sub : ''}</small></span>
        <ChevronRight size={18} className="ph-chev" />
      </button>
    </li>
  )
}

function PlanTab({ L: p }: { L: PhoneLoaded }) {
  const { plan, ix } = p
  const code = isCodePlan(plan.meta)
  const items = useMemo(() => factoryItems(ix, p.acts), [ix, p.acts])
  const needsAllNow = needsYou(ix)
  const needs = needsAllNow.filter(isOwnerAct)   // the same count as the desktop banner and Home (ownerCount)
  const parkedNeeds = needsAllNow.filter((x) => x.cls === 'parked')
  const agentNeeds = needsAllNow.filter((x) => x.cls === 'agent')
  const props = useLiveProposals().length
  const later = comingUp(ix)
  const lanes = byLane(items)
  const needIds = new Set(needsAllNow.map((x) => x.id))
  const laterIds = new Set(later.map((x) => x.id))
  const running = [...lanes.building, ...lanes.checking, ...lanes.reviewing].filter((f) => !needIds.has(f.id))
  const runIds = new Set(running.map((f) => f.id))
  const leaves = ix.plan.nodes.filter((n) => !n.children.length && n.id !== ix.plan.root)
  const sendOk = new Set(sendable(ix).map((n) => n.id))
  const heldWhy = new Map(notSendable(ix).map((w) => [w.n.id, w.why]))
  const server = ix.plan.nodes.some((n) => !!n.send)
  // Ready to send lists only what the dispatcher would send (the server's verdict); what it would hold goes in its own fold with the reason
  const readyAll = leaves.filter((n) => n.eff === 'ready' && !needIds.has(n.id) && !runIds.has(n.id) && !laterIds.has(n.id))
  const ready = readyAll.filter((n) => server ? sendOk.has(n.id) : !heldWhy.has(n.id))
  const heldRows = heldBack(ix, readyAll)
  const readyHeld = heldRows.map((h) => h.n)
  for (const h of heldRows) heldWhy.set(h.n.id, h.why)
  const readyIds = new Set(ready.map((n) => n.id))
  const done = leaves.filter((n) => n.eff === 'done' && !needIds.has(n.id)).reverse()
  const dropped = leaves.filter((n) => n.eff === 'dropped')
  const placed = new Set([...needIds, ...runIds, ...readyIds, ...readyHeld.map((n) => n.id), ...done.map((n) => n.id), ...dropped.map((n) => n.id)])
  // a server that says who: ready work is shown by who does it (WhoReady), so those tasks leave "Later"
  const wg = whoGroups(ix)
  const whoIds = new Set(wg ? [...wg.you, ...wg.agent, ...wg.researcher].map((n) => n.id) : [])
  const waiting = leaves.filter((n) => !placed.has(n.id) && !whoIds.has(n.id))
  const sendIds = ready.filter((n) => sendOk.has(n.id)).map((n) => n.id)
  const paused = code && !!p.auto?.paused   // no repo: nothing is ever paused or sent
  // one lead line for banner, phone and panel (the phone has no Needs list beside the line, so it is not shortened)
  const next = lead(ix, p.atWork, props, { paused, quiet: p.quiet, listShown: false })
  const pr = progress(ix)
  const nextText = next.parts.map((x) => x.t).join('')
  const a = next.action
  const nextNode = a?.kind === 'open' && a.id ? ix.by.get(a.id) : null
  const showTry = !!(next.you && nextNode && tryUrl(plan) && nextNode.pipeline?.stage !== 'stopped' && manualLines(nextNode, legacyManual(plan)).length > 0)
  const open = (id: string) => p.onSelect(id)
  const b = bottleneck(ix)
  const problems = plan.checks.filter((c) => c.severity !== 'info' && (code || !codeOnlyCheck(c.msg)))
  return (
    <div className="ph-pad" data-testid="ph-plan-tab">
      <ReplacedBanner by={plan.superseded_by} plans={p.plans} onOpen={p.onOpenPlan} />
      {p.onMakePlan && <ExampleBanner example={plan.meta.example} onNew={p.onMakePlan} />}
      <FactoryChecked path={plan.path} stamp={plan.generated} />
      <section className="ph-sum">
        <div className="ph-meter" data-testid="status-line"><span className="bar"><i style={{ width: (pr.total ? (pr.done / pr.total) * 100 : 0) + '%' }} /></span><span className="num">{pr.done}/{pr.total} done</span></div>
        {nextText && (
          <div className={'ph-next' + (next.you ? ' mine' : '')} data-testid="next-step">
            <p>{next.parts.map((ph, i) => ph.id ? <button key={i} className="inline-node" onClick={() => open(ph.id!)}>{ph.t}</button> : <span key={i}>{ph.t}</span>)}</p>
            {b && !next.you && <small className="ph-next-s"><button className="inline-node" onClick={() => open(b.id)}>{ix.title(b.id)}</button> is holding up {b.n} tasks</small>}
            <div className="ph-next-act" hidden={!showTry && !!a && a.kind === 'open' && next.parts.some((x) => x.id)}>
              {showTry && <TryIt plan={plan} phone={wantsPhone(manualLines(nextNode!, legacyManual(plan)))} />}
              {a && !(a.kind === 'open' && next.parts.some((x) => x.id) && !showTry) && <button className={'btn ' + (next.you && showTry ? '' : needs.length > 1 && next.you ? '' : 'primary' + (next.you ? ' amber' : ''))} data-testid="next-action" onClick={() => (a.kind === 'resume' ? p.onPause(false) : p.onNext(a))}>{a.label === 'Open it to try' ? (tryUrl(plan) ? 'Accept or send back' : 'Open it') : a.label}</button>}
            </div>
          </div>
        )}
        <WorkersBar L={p} />
      </section>

      <AddTask onAdd={p.onAdd} />

      <Group id="you" title="Needs you" count={ownerCount(ix, props)} open={ownerCount(ix, props) > 0}>
        {!needs.length && !props && <p className="hint ph-none" data-testid="needs-empty">{nothingNeedsYou(ix)}</p>}
        {needs.length + props > 0 && <p className="hint ph-none" data-testid="needs-counts">{needCountsText(needs, props)}</p>}
        {needs.length > 1 && needs.some((x) => x.kind === 'answer') && <p className="hint ph-none">Questions only you can answer; {code ? 'answering one frees the tasks waiting behind it.' : 'the tasks waiting behind it start once you answer.'}</p>}
        {needs.some((x) => x.cls === 'problem') && <><h3 className="ph-sh2"><span className="ph-gname">{NEED_CLASS_WORD.problem}</span></h3>
          <ul className="ph-list">{needs.filter((x) => x.cls === 'problem').map((x) => <PlanNeedRow key={x.id} x={x} ix={ix} onOpen={open} />)}</ul></>}
        {(needs.some((x) => x.cls === 'your_check') || props > 0) && <><h3 className="ph-sh2"><span className="ph-gname">{NEED_CLASS_WORD.your_check}</span></h3>
          <ul className="ph-list">{needs.filter((x) => x.cls === 'your_check').map((x) => <PlanNeedRow key={x.id} x={x} ix={ix} onOpen={open} />)}<ProposalRows ix={ix} /></ul></>}
      </Group>

      {agentNeeds.length > 0 && (
        <Group id="agent" title={NEED_CLASS_WORD.agent} count={agentNeeds.length}>
          <p className="hint ph-none">{NEED_CLASS_NOTE.agent}</p>
          <ul className="ph-list">{agentNeeds.map((x) => <PlanNeedRow key={x.id} x={x} ix={ix} onOpen={open} />)}</ul>
        </Group>
      )}
      {parkedNeeds.length > 0 && (
        <Group id="parked" title="Parked" count={parkedNeeds.length}>
          <p className="hint ph-none" data-testid="parked-why">{[NEED_CLASS_NOTE.parked, ...new Set(parkedNeeds.map((x) => x.parkedBy?.reason || (x.parkedBy?.id === 'waiting' ? x.parkedBy.title + '.' : '')).filter(Boolean))].join(' ')}</p>
          <ul className="ph-list">{parkedNeeds.map((x) => <PlanNeedRow key={x.id} x={x} ix={ix} onOpen={open} />)}</ul>
        </Group>
      )}

      {wg && <WhoReady ix={ix} onSelect={open} onSend={p.onSend} paused={paused} toast={p.toast} onChanged={p.onChanged} phone />}
      {!wg && <Group id="ready" title={code ? 'Ready to send' : 'Ready to start'} count={ready.length} open={ready.length > 0}>
        {code && sendIds.length > 0 && !paused && <div className="ph-groupact"><button className="btn primary" data-testid="send-ready" onClick={() => p.onSend(sendIds)}>Send {sendIds.length} to builders</button></div>}
        {code && sendIds.length > 0 && paused && <p className="hint ph-none">Workers are paused. Resume to send these.</p>}
        {!ready.length && <p className="hint ph-none">{code ? 'Nothing would be sent right now.' : 'Nothing is ready to start.'}</p>}
        <ul className="ph-list">{ready.map((n) => (
          <Row key={n.id} n={n} ix={ix} onOpen={open} tag={n.kind === 'task' ? n.size : ''} start={{ toast: p.toast, onChanged: p.onChanged }}
            sub={n.card ? 'queued, not started' : unlocks(ix, n.id) ? unlocksWord(unlocks(ix, n.id), code) : code ? 'ready to send' : 'ready'} />
        ))}</ul>
      </Group>}

      {readyHeld.length > 0 && (
        <Group id="held" title="Ready, but held back" count={readyHeld.length}>
          <ul className="ph-list">{readyHeld.map((n) => <Row key={n.id} n={n} ix={ix} onOpen={open} sub={heldWhy.get(n.id) ?? ''} />)}</ul>
        </Group>
      )}

      <Group id="later" title="Later" count={waiting.length}>
        <ul className="ph-list">{waiting.map((n) => <Row key={n.id} n={n} ix={ix} onOpen={open} sub={n.eff === 'waiting' ? blockedByText(ix, n) : agentLane(n) ? `on branch ${n.branch}; the agent merges it` : statusLabel(n.eff)} />)}</ul>
      </Group>

      <Group id="done" title="Done" count={done.length}>
        <ul className="ph-list">{done.map((n) => <Row key={n.id} n={n} ix={ix} onOpen={open} sub={n.pipeline?.commit && code ? `landed · ${n.pipeline.commit}` : 'done'} />)}</ul>
        {dropped.length > 0 && <>
          <p className="hint sub-h">Dropped ({dropped.length})</p>
          <ul className="ph-list">{dropped.map((n) => <Row key={n.id} n={n} ix={ix} onOpen={open} sub="dropped" />)}</ul></>}
      </Group>

      <Group id="history" title="History" count={p.landed.length || undefined} open={p.landed.length > 0}>
        <PlanHistory ix={ix} journal={p.journal} landed={p.landed.slice(0, 6)} onSelect={open} onUndo={p.onUndo} onSeen={p.onSeen} />
      </Group>

      {problems.length > 0 && (
        <Group id="issues" title="Worth fixing" count={problems.length}>
          <p className="hint ph-none">{code ? 'Things the plan checker found that could trip a worker up.' : 'Things the plan checker found that are worth a second look.'} They don’t stop anything by themselves.</p>
          <ul className="ph-list">{problems.map((c, i) => (
            <li key={i}><button className={'ph-row issue sev-' + c.severity} onClick={() => c.node && open(c.node)} disabled={!c.node}><span className="ph-rt"><b>{c.node ? sentenceCase(ix.title(c.node)) : 'The plan as a whole'}</b><small>{plainCheck(c.msg)}</small></span>{c.node && <ChevronRight size={18} className="ph-chev" />}</button></li>
          ))}</ul>
        </Group>
      )}
    </div>
  )
}

// ---------------------------------------------------------------------------------------------- more

function MoreTab({ base, L }: { base: PhoneBase; L: PhoneLoaded | null }) {
  const [accent, setAccent] = useState(storedAccent)
  const [mode, setMode] = useState(() => localStorage.getItem('pg.mode') || 'dark')
  useEffect(() => { localStorage.setItem('pg.accent', accent); localStorage.setItem('pg.mode', mode); applyTheme() }, [accent, mode])
  const m = L?.menu
  const Item = ({ icon: I, label, hint, onClick, id }: { icon: typeof Search; label: string; hint?: string; onClick: () => void; id: string }) => (
    <li><button className="ph-row" onClick={onClick} data-testid={'more-' + id}><I size={20} className="ph-ico" /><span className="ph-rt"><b>{label}</b>{hint && <small>{hint}</small>}</span><ChevronRight size={18} className="ph-chev" /></button></li>
  )
  return (
    <div className="ph-pad" data-testid="ph-more">
      <section className="ph-sec">
        <h2 className="ph-sh"><span>Tools</span></h2>
        <ul className="ph-list">
          <Item id="search" icon={Search} label="Search tasks and plans" onClick={base.onSearch} />
          {m?.agent && <Item id="chat" icon={MessageSquare} label={`Ask ${m.agent}`} hint="about this plan" onClick={m.onChat} />}
          {m?.onNewPlan && <Item id="newplan" icon={Plus} label={`Talk it through with ${m.agent}`} hint="think a new plan out loud; the + makes one from a goal" onClick={m.onNewPlan} />}
          {m && <Item id="canvas" icon={Share2} label="Write an Obsidian canvas" hint="saves a picture of the plan in your plans folder" onClick={m.onCanvas} />}
          {m?.onGraph && <Item id="graph" icon={RefreshCw} label={m.graphLabel} hint="spots tasks that share files" onClick={m.onGraph} />}
          {m && <Item id="guide" icon={BookOpen} label="How this works" hint="a two-minute guide" onClick={m.onGuide} />}
          {m && <Item id="help" icon={HelpCircle} label="What the words mean" onClick={m.onHelp} />}
          {m?.onSettings && <Item id="settings" icon={Settings2} label="Settings" hint="models, folders, defaults" onClick={m.onSettings} />}
        </ul>
        {m?.repo && <p className="ph-repo mono"><GitBranch size={14} /> {m.repo}</p>}
      </section>
      <section className="ph-sec">
        <h2 className="ph-sh"><span>Theme</span></h2>
        <div className="ph-themes" role="radiogroup" aria-label="Accent">
          {ACCENTS.map((a) => (
            <button key={a.id} role="radio" aria-checked={accent === a.id} className={'ph-theme' + (accent === a.id ? ' on' : '')} onClick={() => setAccent(a.id)} data-testid={'accent-' + a.id}>
              <span className="sw">{a.swatch.map((c) => <i key={c} style={{ background: c }} />)}</span><span>{a.label}</span>
            </button>
          ))}
        </div>
        <div className="ph-seg" role="radiogroup" aria-label="Mode">
          {(['dark', 'light'] as const).map((x) => <button key={x} role="radio" aria-checked={mode === x} className={mode === x ? 'on' : ''} onClick={() => setMode(x)}>{x === 'dark' ? 'Dark' : 'Light'}</button>)}
        </div>
      </section>
      <p className="hint ph-foot">Plangraph on your phone: the map is under Graph, and everything else is a list.</p>
    </div>
  )
}

