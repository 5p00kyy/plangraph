import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { AnimatePresence, motion } from 'motion/react'
import { ChevronDown, MessageSquare, Pause, Play, Plus, Search } from 'lucide-react'
import { api, ApiError, type GettingStarted as GettingStartedDoc } from './api'
import { buildIndex, type Index } from './graph'
import { warmUp } from './layout'
import { isHeld } from './types'
import type { ApplyResult, Autopilot, PauseLevel, Digest, DigestItem, JournalEntry, Op, PlanListItem, PlanView, WorkerActivity } from './types'
import { buildHash, parseHash, settingsFromHash } from './util'
import { proposalStore } from './proposals'
import { agentName, ask, chatButtonLabel, chatReady, loadAgent, planStarted, prompts, startPlan, toggleChat, useAgent } from './hermes'
import Chat from './components/Chat'
import { HUMAN_KINDS, OPEN, actorLabel, ago, bottleneck, comingUp, comingUpSub, describeEntry, isEmptyPlan, isNoise, lead, ownerCount, nextForSheet, plainCheck, notSendable, plansLoading, progress, sendable, statusLabel, unlocks, type NextAction } from './plan-text'
import PlanMap, { type MapHandle } from './components/Map'
import Outline from './components/Outline'
import Sheet from './components/Sheet'
import Palette from './components/Palette'
import Toasts, { Diff, type ToastItem } from './components/Toasts'
import { EffectsSummary } from './components/EffectsPreview'
import SplitModal from './components/SplitModal'
import { Modal } from './components/Modals'
import PauseControl from './components/PauseControl'
import { isCodePlan, unlocksWord } from './vocab'
import { shortName } from './plan-name'
import { searchKeys } from './task-state'
import { Glyph, Kbd, ReplacedBanner, ExampleBanner, Section } from './components/ui'
import MoreMenu from './components/MoreMenu'
import Guide from './components/Guide'
import Factory from './components/Factory'
import Floor from './components/Floor'
import Envelope from './components/Envelope'
import { Settings } from './components/Settings'
import GettingStarted from './components/GettingStarted'
import { shouldAutoOpen } from './getting-started'
import { sheetAfterAnswer } from './sheet'
import { DigestStrip, FactoryChecked, FirstRunTip, TIP_KEY, NeedsHome, WhoReady, TryIt, UndoConfirm, legacyManual, manualLines, tryUrl, unseen, wantsPhone } from './components/Home'
import StartButton from './components/StartButton'
import { factorySends } from './send'
import { heldCardOf } from './hold'
import { QUEUED_WORDS, anyRunning, factoryItems } from './pipeline'
import ProposalsHost, { ProposalsColumn, useProposalPanelOpen, useLiveProposals } from './components/Proposals'
import { heldToast } from './proposals'
import PhoneShell from './components/Phone'
import { serverHasWho } from './who'
import NewPlan from './components/NewPlan'
import SendModal from './components/SendModal'
import { drawerNav, showNewPlanFab, useIsPhone, type PhoneTab } from './phone'

/** A shield, for the Safety envelope entry on the phone (the desktop menu item carries no icon). */
const Shield = ({ s = 22 }: { s?: number }) => (
  <svg width={s} height={s} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinejoin="round" aria-hidden="true">
    <path d="M12 2l8 4v6c0 5-3.5 8-8 10-4.5-2-8-5-8-10V6z" />
  </svg>
)

export type EditOpts = { instant?: boolean; inverse?: Op[] | ((r: ApplyResult) => Op[]); closeSheet?: string }
export interface Pending { label: string; ops: Op[]; opts: EditOpts; result: ApplyResult | null; error: string | null; busy: boolean }

export default function App() {
  const initial = useMemo(() => parseHash(location.hash), [])
  const [plans, setPlans] = useState<PlanListItem[]>([])
  // true once the first plan list has come back (even an empty one): an empty vault is not "loading"
  const [plansLoaded, setPlansLoaded] = useState(false)
  const [path, setPath] = useState<string | null>(initial.path)
  const { open: chatOpen, newPlan } = useAgent()
  useEffect(() => { void loadAgent() }, [])
  const [plan, setPlan] = useState<PlanView | null>(null)
  const [down, setDown] = useState<string | null>(null)
  const [missing, setMissing] = useState<string | null>(null)  // the plan in the address does not exist (a stale link): say so instead of waiting
  const downRef = useRef<string | null>(null)
  const [badPlan, setBadPlan] = useState<string | null>(null)
  downRef.current = down
  const [selected, setSelected] = useState<string | null>(initial.node)
  const [collapsed, setCollapsed] = useState<Set<string>>(new Set())
  const [pending, setPending] = useState<Pending | null>(null)
  const [showDiff, setShowDiff] = useState(false)
  const [toasts, setToasts] = useState<ToastItem[]>([])
  const [palette, setPalette] = useState<null | 'all' | 'plans'>(null)
  const [split, setSplit] = useState<string | null>(null)
  const [linkFrom, setLinkFrom] = useState<string | null>(null)
  const [scrub, setScrub] = useState<number | null>(null)
  const [playing, setPlaying] = useState(false)
  const [showRounds, setShowRounds] = useState(false)
  const [journal, setJournal] = useState<JournalEntry[]>([])
  const [help, setHelp] = useState(false)
  const [settingsOpen, setSettingsOpen] = useState<string | null>(() => settingsFromHash(location.hash))
  const [envelopeOpen, setEnvelopeOpen] = useState(false)
  const [waveSend, setWaveSend] = useState<string[] | null>(null)
  const [pulse, setPulse] = useState(0)
  const [refreshing, setRefreshing] = useState(false)
  const [acts, setActs] = useState<Record<string, WorkerActivity>>({})
  const [guide, setGuide] = useState(false)
  const [intro, setIntro] = useState(false)
  // first open: the Getting started checklist, unless it was skipped (saved in plangraph's settings) or there is nothing left to do
  const [startOpen, setStartOpen] = useState(false)
  const [startDoc, setStartDoc] = useState<GettingStartedDoc | null>(null)
  const settingsOpenRef = useRef<string | null>(settingsOpen)
  settingsOpenRef.current = settingsOpen
  const startAsked = useRef(false)
  // Settings (its Getting started tab included) and the first-open dialog never stack: opening Settings puts the dialog away
  useEffect(() => { if (settingsOpen !== null) setStartOpen(false) }, [settingsOpen])
  useEffect(() => {
    if (!plansLoaded || startAsked.current) return
    startAsked.current = true
    // the quick answer reads files only, so the checklist is up within a moment; the panel then runs the full check
    void api.gettingStarted(false, true).then((d) => { if (shouldAutoOpen(d, plans.length, settingsOpenRef.current !== null)) { setStartDoc(d); setStartOpen(true) } }).catch(() => {})
  }, [plansLoaded, plans.length])
  const [tab, setTab] = useState<'plan' | 'factory' | 'floor' | null>(null)
  const [digest, setDigest] = useState<Digest | null>(null)
  const [auto, setAuto] = useState<Autopilot | null>(null)
  const [undoItem, setUndoItem] = useState<DigestItem | null>(null)
  const [seen, setSeen] = useState(0)
  const map = useRef<MapHandle>(null)
  // phone layout (<= 700 px): one column, a bottom tab bar, drawers instead of side panels
  const phone = useIsPhone()
  const propPanel = useProposalPanelOpen()
  const propsOpen = useLiveProposals().length
  const [ptab, setPtab] = useState<PhoneTab>(() => (initial.path ? 'plan' : 'plans'))
  const wantNode = useRef<{ path: string; node: string } | null>(null)
  // the no-chat intake path: "New plan from a goal". ?newplan=1 in the URL opens it on load (the preview's deep link)
  const [newPlanOpen, setNewPlanOpen] = useState(() => new URLSearchParams(location.search).has('newplan'))
  useEffect(() => { document.documentElement.classList.toggle('is-phone', phone) }, [phone])
  // a "waiting on you" row in another plan: open that plan, then the task once it has loaded
  useEffect(() => { const w = wantNode.current; if (plan && w && w.path === plan.path) { wantNode.current = null; setSelected(w.node) } }, [plan])
  // the intake job finished: open its plan, then its held proposal once the plan has loaded.
  // The check runs after every render, not just when plan changes: the plan can load BEFORE the
  // poller reports ready (the intake job creates the plan file early, and a late plan-list fetch
  // can open it on its own), so a one-shot effect keyed on plan would consume nothing and the
  // proposal would never open.
  const wantProposal = useRef<{ path: string; id: string } | null>(null)
  useEffect(() => {
    const w = wantProposal.current
    if (plan && w && w.path === plan.path) {
      wantProposal.current = null
      proposalStore.openDetail(w.id)
    }
  })
  const defaultTab = useRef<'plan' | 'factory'>('plan')
  const tid = useRef(1)

  const ix: Index | null = useMemo(() => (plan ? buildIndex(plan) : null), [plan])
  const toast = useCallback((t: Omit<ToastItem, 'id'>) => setToasts((x) => [...x.slice(-3), { ...t, id: tid.current++ }]), [])

  // ------------------------------------------------------------------ data
  const loadPlans = useCallback(async () => {
    try { const p = await api.plans(); setPlans(p); setPlansLoaded(true); setDown(null); return p } catch (e) { setDown((e as Error).message); return [] }
  }, [])
  const loadPlan = useCallback(async (p: string) => {
    try { const v = await api.plan(p); setPlan(v); setDown(null); setMissing(null); setBadPlan(null); api.journal(p).then(setJournal).catch(() => setJournal([])) }
    catch (e) { if (e instanceof ApiError && e.status === 0) setDown(e.message); else if (e instanceof ApiError && (e.status === 404 || e.status === 400)) { setMissing(p); setBadPlan(p) } else { setBadPlan(p); toast({ kind: 'error', title: 'Could not open plan', body: (e as Error).message }) } }
  }, [toast])
  const loadSide = useCallback(async (p: string) => {
    const [d, a] = await Promise.all([api.digest(p), api.autopilot(p)])
    setDigest(d); setAuto(a)
  }, [])
  // the auto-open's .then can resolve long after the render that scheduled it (a slow first
  // plan-list fetch): guard it with the latest path so it never re-opens the first plan once a
  // different one is already open — e.g. the plan an intake job just created
  const pathRef = useRef(path)
  pathRef.current = path
  useEffect(() => { warmUp(); void loadPlans().then((ps) => { if (!pathRef.current && ps[0]) setPath(ps[0].path) }) }, [loadPlans]) // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => { if (path) { setPlan(null); setScrub(null); setPending(null); setTab(null); setDigest(null); setAuto(null); void loadPlan(path); void loadSide(path) } }, [path, loadPlan, loadSide])
  // the digest and the stop-the-line state change without the plan file changing: look again every 20 s
  useEffect(() => { if (!path) return; const t = setInterval(() => void loadSide(path), 20000); return () => clearInterval(t) }, [path, loadSide])
  // "since you last looked": the time you last left this plan; saved when the tab is hidden or closed
  useEffect(() => {
    if (!path) return
    setSeen(Number(localStorage.getItem('pg.digestSeen.' + path)) || 0)
    const stamp = () => { if (document.visibilityState === 'hidden' || document.visibilityState === undefined) localStorage.setItem('pg.digestSeen.' + path, String(Date.now() / 1000)) }
    document.addEventListener('visibilitychange', stamp); window.addEventListener('pagehide', stamp)
    return () => { document.removeEventListener('visibilitychange', stamp); window.removeEventListener('pagehide', stamp) }
  }, [path])
  const markSeen = useCallback(() => { if (!path) return; const t = Date.now() / 1000; localStorage.setItem('pg.digestSeen.' + path, String(t)); setSeen(t) }, [path])
  useEffect(() => { if (down) { const t = setTimeout(() => { void loadPlans(); if (path) void loadPlan(path) }, 3000); return () => clearTimeout(t) } }, [down, loadPlans, loadPlan, path])

  // Big plans start with branches folded so the first view is readable.
  useEffect(() => {
    if (!plan) return
    const leaves = plan.summary.leaves
    if (leaves > 40) setCollapsed(new Set(plan.nodes.find((n) => n.id === plan.root)!.children.filter((c) => (plan.nodes.find((n) => n.id === c)?.children.length ?? 0) > 0)))
    else setCollapsed(new Set(plan.nodes.filter((n) => n.children.length && n.id !== plan.root && !OPEN(n)).map((n) => n.id)))
  }, [plan?.path]) // eslint-disable-line react-hooks/exhaustive-deps

  // live: edits from Obsidian, the agent (MCP or chat) or workers appear without a reload
  useEffect(() => {
    if (!path) return
    const es = new EventSource('/api/events?' + new URLSearchParams({ path }))
    es.addEventListener('changed', () => { void loadPlan(path); void loadPlans(); void loadSide(path); setPulse((x) => x + 1) })
    // the live stream is the first to notice the server going away (the 20 s refresh swallows errors): show it, and catch up when it is back
    let lost = false
    es.onerror = () => { if (es.readyState !== EventSource.OPEN) { lost = true; setDown('Cannot reach the plangraph server') } }
    es.onopen = () => { if (lost) { lost = false; setDown(null); void loadPlan(path); void loadPlans(); void loadSide(path) } }
    return () => es.close()
  }, [path, loadPlan, loadPlans, loadSide])

  // workers: poll their live trace every 2.5 s while any card on this plan is out with a worker
  const hasCards = !!plan?.nodes.some((n) => n.card)
  useEffect(() => {
    if (!path || !hasCards) { setActs({}); return }
    let live = true
    const tick = () => api.activity(path).then((a) => { if (live) setActs(a) }).catch(() => {})
    tick()
    const t = setInterval(tick, 2500)
    return () => { live = false; clearInterval(t) }
  }, [path, hasCards])
  const atWork = Object.values(acts).filter((a) => a.status === 'running').length
  // the header pill says "quiet", not "running", when nothing has checked this plan for a long time (the runner is off)
  const [quiet, setQuiet] = useState(false)
  useEffect(() => {
    if (!path) { setQuiet(false); return }
    let live = true
    const load = () => api.liveness(path).then((l) => { if (live) setQuiet(!!l && (l.state === 'stale' || l.state === 'never')) }).catch(() => {})
    load()
    const t = setInterval(load, 60000)
    return () => { live = false; clearInterval(t) }
  }, [path])

  // first-run tip: one dismissible line (right panel on desktop, top of Home on the phone). Dismissal is remembered per browser;
  // "Show the intro again" in the help dialog brings it back. It is never a toast, so it cannot cover the map or the lists.
  const dismissIntro = useCallback(() => { setIntro(false); localStorage.setItem(TIP_KEY, '1') }, [])
  useEffect(() => { setIntro(localStorage.getItem(TIP_KEY) !== '1') }, [])

  useEffect(() => { if (path) history.replaceState(history.state, '', buildHash({ path, node: selected, zoom: null, lens: null, expanded: false })) }, [path, selected])
  useEffect(() => { if (selected && ix && !ix.by.has(selected)) setSelected(null) }, [ix, selected])
  // links: opening or changing a #/plan/... link switches plan and task without a reload
  useEffect(() => {
    const onHash = () => {
      if (drawerNav.closing) { drawerNav.closing = false; if (path) history.replaceState(history.state, '', buildHash({ path, node: null, zoom: null, lens: null, expanded: false })); return }
      // #/settings/<tab> opens Settings over whatever is on screen: the plan stays open, and the URL goes back to the plan's
      // own, so the same link works again once Settings is closed
      const st = settingsFromHash(location.hash)
      if (st) { setSettingsOpen(st); history.replaceState(history.state, '', path ? buildHash({ path, node: selected, zoom: null, lens: null, expanded: false }) : location.pathname + location.search); return }
      const r = parseHash(location.hash)
      if ((r.path ?? null) === path) { if ((r.node ?? null) !== (selected ?? null)) setSelected(r.node) }
      else { wantNode.current = r.path && r.node ? { path: r.path, node: r.node } : null; setSelected(null); setPtab('plan'); setPath(r.path) }
    }
    window.addEventListener('hashchange', onHash)
    return () => window.removeEventListener('hashchange', onHash)
  }, [path, selected])

  // ------------------------------------------------------------------ editing
  const applyNow = useCallback(async (label: string, ops: Op[], opts: EditOpts) => {
    if (!plan || !path) return
    try {
      const r = await api.apply(path, ops, plan.base, false)
      if (isHeld(r)) { heldToast(r, toast, label); return }
      const inv = typeof opts.inverse === 'function' ? opts.inverse(r) : opts.inverse
      toast({ kind: 'effects', title: label, effects: r.effects, diff: r.diff, undo: inv?.length ? { ops: inv, label: 'Undo: ' + label } : undefined, ix: ix ?? undefined })
      await loadPlan(path)
      // an answered question's sheet would otherwise keep Home (with "Send N to builders") hidden behind it
      const done = opts.closeSheet
      if (done) setSelected((s) => sheetAfterAnswer(s, done))
    } catch (e) {
      if (e instanceof ApiError && e.status === 409) { toast({ kind: 'warn', title: 'Changed on disk, reloaded', body: 'Someone else edited the plan. Your change was not written; try again.' }); await loadPlan(path) }
      else toast({ kind: 'error', title: 'Edit failed', body: (e as Error).message })
    }
  }, [plan, path, ix, toast, loadPlan])

  const edit = useCallback(async (label: string, ops: Op[], opts: EditOpts = {}) => {
    if (!plan || !path) return
    if (opts.instant) return applyNow(label, ops, opts)
    setShowDiff(false)
    setPending({ label, ops, opts, result: null, error: null, busy: true })
    try {
      const r = await api.apply(path, ops, plan.base, true)
      if (isHeld(r)) return
      setPending((c) => (c && c.ops === ops ? { ...c, result: r, busy: false } : c))
    } catch (e) { setPending((c) => (c && c.ops === ops ? { ...c, error: (e as Error).message, busy: false } : c)) }
  }, [plan, path, applyNow])

  const commitPending = useCallback(async () => {
    if (!pending?.result) return
    const p = pending
    setPending(null)
    await applyNow(p.label, p.ops, p.opts)
  }, [pending, applyNow])

  const toggle = useCallback((id: string) => setCollapsed((s) => { const n = new Set(s); if (n.has(id)) n.delete(id); else n.add(id); return n }), [])
  const select = useCallback((id: string | null) => {
    setSelected(id)
    if (id && ix) {
      // reveal: unfold collapsed ancestors so the node can be seen
      const anc = ix.ancestors(id).filter((a) => collapsed.has(a))
      if (anc.length) setCollapsed((s) => { const n = new Set(s); anc.forEach((a) => n.delete(a)); return n })
      setTimeout(() => map.current?.flyTo(id), anc.length ? 300 : 0)
    }
  }, [ix, collapsed])

  // ------------------------------------------------------------------ timeline playback
  const nWaves = plan?.waves.length ?? 0
  useEffect(() => {
    if (!playing) return
    const t = setInterval(() => setScrub((s) => { const nx = (s ?? 0) + 1; if (nx > nWaves + 1) { setPlaying(false); return null } return nx }), 900)
    return () => clearInterval(t)
  }, [playing, nWaves])

  // ------------------------------------------------------------------ keys
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      const typing = (e.target as HTMLElement).closest('input, textarea, select, [contenteditable]')
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === 'k') { e.preventDefault(); setPalette((p) => (p ? null : 'all')); return }
      if (e.key === 'Escape') {
        if (palette || help || split || waveSend || undoItem) return
        if (linkFrom) { setLinkFrom(null); return }
        if (pending) { setPending(null); return }
        if (scrub !== null) { setScrub(null); setPlaying(false); return }
        if (selected && !typing) { setSelected(null); return }
      }
      if (typing || palette) return
      if (e.key === 'Enter' && pending?.result && !(e.target as HTMLElement).closest('.outline')) { e.preventDefault(); void commitPending() }
      else if (e.key === 'f' || e.key === 'F') map.current?.fit()
      else if (e.key === 'n' || e.key === 'N') map.current?.focusNow()
      else if (e.key === '?') { setHelp(true); setIntro(true) }
      else if (e.key === 'w' || e.key === 'W') setTab('factory')
      else if ((e.key === 'g' || e.key === 'G') && !e.metaKey && !e.ctrlKey) setTab((t) => (t === 'factory' || (t === null && defaultTab.current === 'factory') ? 'plan' : 'factory'))
      else if (e.key === 'l' && selected) setLinkFrom(selected)
      else if (e.key === '[' && nWaves) setScrub((s) => (s === null ? null : Math.max(1, s - 1)))
      else if (e.key === ']' && nWaves) setScrub((s) => (s === null ? 1 : Math.min(nWaves + 1, s + 1)))
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [palette, help, split, waveSend, undoItem, linkFrom, pending, scrub, selected, commitPending, nWaves])

  // ------------------------------------------------------------------ new plan from a goal (the no-chat intake path)
  const intakeReady = (planPath: string, proposalId: string) => {
    setNewPlanOpen(false)
    if (proposalId) wantProposal.current = { path: planPath, id: proposalId }
    setSelected(null)
    if (phone) setPtab('plan')
    void loadPlans()
    setPath(planPath)
  }
  const settingsPanel = settingsOpen ? <Settings start={settingsOpen} onClose={() => setSettingsOpen(null)} toast={toast} onMakePlan={() => setNewPlanOpen(true)} /> : null
  const startPanel = startOpen ? <GettingStarted initial={startDoc} onClose={() => setStartOpen(false)} onScreen={(t) => { setStartOpen(false); setSettingsOpen(t) }} onMakePlan={() => { setStartOpen(false); setNewPlanOpen(true) }} /> : null
  const newPlanPanel = newPlanOpen ? <NewPlan onReady={intakeReady} onClose={() => setNewPlanOpen(false)} /> : null
  const sheetOpen = phone && !!selected   // the task sheet is a full-width layer; a floating button over it hides the chips under it
  // an empty plan has one add control, the labelled Add a task, on This plan: the round new-plan plus hides there only
  const emptyPlan = !!ix && isEmptyPlan(ix)
  const newPlanFab = showNewPlanFab({ phone, emptyPlan, ptab, sheetOpen }) ? (
    <button onClick={() => setNewPlanOpen(true)} data-testid="new-plan-fab" aria-label="New plan from a goal" title="Start a new plan from a goal — the planner writes it, no chat"
      style={{ position: 'fixed', right: 16, bottom: 'calc(var(--tabh, 58px) + env(safe-area-inset-bottom) + 12px)', width: 52, height: 52, borderRadius: '50%', border: '1px solid var(--line-2)', background: 'var(--primary)', color: 'var(--on-primary)', display: 'flex', alignItems: 'center', justifyContent: 'center', boxShadow: 'var(--shadow)', zIndex: 45, cursor: 'pointer' }}>
      <Plus size={22} />
    </button>
  ) : null

  // ------------------------------------------------------------------ render
  if (phone && (!plan || !ix)) {
    return <div className="app phone" data-testid="app"><PhoneShell tab={ptab === 'graph' ? 'plans' : ptab} setTab={setPtab} plans={plans} plan={plan} down={down} badPlan={badPlan} loaded={null} onSearch={() => {}} onPickPlan={() => setPtab('plans')} tip={intro} onTip={dismissIntro}
      onOpenPlan={(p) => { setSelected(null); setPath(p); setPtab('plan') }} onOpenNeed={(pp, node) => { wantNode.current = { path: pp, node }; setPtab('plan'); setSelected(null); setPath(pp) }} />{newPlanFab}{newPlanPanel}{settingsPanel}{startPanel}</div>
  }
  if (down && !plan) return <Down msg={down} />
  if (!plans.length && !plan) return <>{newPlanPanel}{settingsPanel}{startPanel}<Empty loading={plansLoading(plansLoaded, down)} onNew={() => setNewPlanOpen(true)} onSettings={() => setSettingsOpen('agent')} /></>
  if (!plan && missing && path === missing) return <Missing path={missing} plans={plans} onOpen={(p) => { setMissing(null); setSelected(null); setPath(p) }} />
  if (!plan || !ix) return <div className="boot">{newPlanPanel}Opening plan…</div>

  const fx = pending?.result?.effects ?? null
  const items = factoryItems(ix, acts)
  defaultTab.current = anyRunning(items) || atWork > 0 ? 'factory' : 'plan'
  const view = tab ?? defaultTab.current
  const newlyLanded = unseen(digest, seen)
  const pause = async (level: PauseLevel) => {
    const was = auto
    setAuto((a) => (a ? { ...a, paused: !!level, pause: level === 'now' ? 'now' : undefined } : a))
    const r = await api.setPaused(plan.path, level)
    if (r && !('error' in r)) {
      setAuto(r)
      toast({ kind: 'info', title: level === 'now' ? 'Workers stopped now' : level ? 'Workers paused' : 'Workers running',
        body: level === 'now' ? 'Running tasks are parked and their builders stopped.' : level ? 'Nothing new starts. Work in progress finishes its step.' : undefined })
    } else {
      setAuto(was)
      toast({ kind: 'error', title: level === 'now' ? 'Could not stop the workers' : level ? 'Could not pause the workers' : 'Could not resume the workers', body: r && 'error' in r ? r.error : 'The server did not accept it. Nothing changed.' })
    }
  }
  const pr = progress(ix)
  const gr = plan.repo?.graph
  const needsShown = !phone && !selected && !chatOpen && !propPanel  // the Needs list is on screen beside the lead line
  const isPaused = isCodePlan(plan.meta) && !!auto?.paused
  // ONE lead line (plan-text `lead`): banner, phone and panel all read it
  const next1 = lead(ix, atWork, propsOpen, { paused: isPaused, quiet, listShown: needsShown })
  const next = phone ? next1 : nextForSheet(next1, selected)
  const bn = bottleneck(ix)
  const sendIds = sendable(ix).map((n) => n.id)
  const previewing = scrub !== null
  const runNext = (a: NextAction) => { if (a.kind === 'open' && a.id) select(a.id); else if (a.kind === 'resume') void pause(false); else if (a.kind === 'send' && a.ids) setWaveSend(a.ids); else if (a.kind === 'proposals') proposalStore.openList(); else if (a.kind === 'workroom') { setTab('factory'); if (phone) setPtab('factory'); const b = items.find((f) => f.lane === 'building'); if (b) select(b.id) } }
  const doRefreshGraph = async () => { setRefreshing(true); const r = await api.refreshGraph(plan.path).catch((e) => ({ ok: false, error: String(e) })); setRefreshing(false); toast({ kind: r.ok ? 'info' : 'error', title: r.ok ? 'Code graph rebuilt' : 'Code graph failed', body: 'error' in r ? r.error : undefined }); void loadPlan(plan.path) }

  // the amber line sits first in the tab order (right after the skip link) and is drawn below the header (.app > .lead { order })
  const leadLine = next && (
    <div className="lead" data-testid="lead">
        <div className={'next-line' + (next.you ? ' mine' : '')} data-testid="next-step">
          <span className="nx-p">{next.parts.map((ph, i) => ph.id
            ? <button key={i} className="inline-node" onClick={() => select(ph.id!)}>{ph.t}</button>
            : <span key={i}>{ph.t}</span>)}
            {!next.you && bn && <span className="nx-hold" data-testid="fact-holding"> <button className="inline-node" onClick={() => select(bn.id)}>{ix.title(bn.id)}</button> is holding up {bn.n} tasks.</span>}</span>
          {next.you && next.action?.kind === 'open' && next.action.id && tryUrl(plan) && ix.by.get(next.action.id)?.pipeline?.stage !== 'stopped' && manualLines(ix.by.get(next.action.id)!, legacyManual(plan)).length > 0 && <TryIt plan={plan} phone={wantsPhone(manualLines(ix.by.get(next.action.id)!, legacyManual(plan)))} />}
          {next.action && !(next.action.kind === 'open' && next.parts.some((x) => x.id)) && <button className={'btn sm ' + (next.you && tryUrl(plan) && next.action.label === 'Open it to try' ? '' : 'primary')} onClick={() => runNext(next.action!)} data-testid="next-action" disabled={(previewing || isPaused) && next.action.kind === 'send'}>{next.action.label === 'Open it to try' ? (tryUrl(plan) ? 'Accept or send back' : 'Open it') : next.action.label}</button>}
        </div>
      </div>
  )
  const skipToNeeds = () => {
    const root = document.querySelector('.app')
    const t = root?.querySelector<HTMLElement>('.needlist button') ?? root?.querySelector<HTMLElement>('.lead button, .lead a') ?? root?.querySelector<HTMLElement>('main')
    if (t) { if (!t.matches('button, a, [tabindex]')) t.tabIndex = -1; t.focus() }
  }

  const pendingBar = (
          <AnimatePresence>
      {pending && (
        <motion.div className="pending" initial={{ y: 16, opacity: 0 }} animate={{ y: 0, opacity: 1 }} exit={{ y: 16, opacity: 0 }} transition={{ duration: 0.16 }} data-testid="pending">
          <div className="pd-main">
            <div className="pd-label">{pending.label}</div>
            <div className="pd-fx">
              {pending.busy && !pending.result ? 'Working out what this changes…' : pending.error ? <span className="bad">{pending.error}</span> : fx && <FxSentence fx={fx} ix={ix} />}
            </div>
          </div>
          {pending.result && <button className="link" onClick={() => setShowDiff((x) => !x)} data-testid="pd-details">{showDiff ? 'Hide details' : 'Details'}</button>}
          <button className="btn ghost" onClick={() => setPending(null)} data-testid="pd-discard">Discard <Kbd>Esc</Kbd></button>
          <button className="btn primary" disabled={!pending.result} onClick={() => void commitPending()} data-testid="pd-apply">Apply <Kbd>↵</Kbd></button>
          {showDiff && pending.result && (
            <div className="pd-details">{fx && <EffectsSummary e={fx} ix={ix} onFocus={select} />}<Diff diff={pending.result.diff} open /></div>
          )}
        </motion.div>
      )}
    </AnimatePresence>
  )
  const repoLine = plan.repo?.git ? `${plan.repo.git.branch} · ${plan.repo.git.head}${plan.repo.git.dirty_files ? ` · ${plan.repo.git.dirty_files} uncommitted` : ''}` : null
  const openPlanPhone = (p: string) => { setSelected(null); setPath(p); setPtab('plan') }
  const chatNode = chatOpen && chatReady()
    ? <Chat key="chat" path={newPlan ?? plan.path} ix={ix} selected={selected} onChanged={() => { void loadPlans(); void loadPlan(plan.path); void loadSide(plan.path) }}
        onPlan={(p) => { planStarted(); setSelected(null); setPath(p); void loadPlans() }} />
    : null
  const phoneShell = (
    <PhoneShell tab={ptab} setTab={(t) => { setPtab(t); if (t !== 'graph') setLinkFrom(null); else setTimeout(() => map.current?.focusNow(), 200) }} plans={plans} plan={plan} down={down}
      onOpenPlan={openPlanPhone} onOpenNeed={(pp, node) => { if (pp === plan.path) { setPtab('plan'); select(node) } else { wantNode.current = { path: pp, node }; setPtab('plan'); setSelected(null); setPath(pp) } }}
      onSearch={() => setPalette('all')} onPickPlan={() => setPalette('plans')} tip={intro} onTip={dismissIntro}
      loaded={{
        plan, ix, plans, onOpenPlan: openPlanPhone, acts, atWork, digest, landed: newlyLanded, journal, auto, quiet, selected: selected && ix.by.has(selected) ? selected : null, onSelect: select, onCloseNode: () => setSelected(null),
        onPause: (v) => void pause(v), onUndo: setUndoItem, onSeen: markSeen, onNext: runNext, onSend: (ids) => setWaveSend(ids), onMakePlan: () => setNewPlanOpen(true),
        onAdd: (t) => { setPtab('plan'); void edit(`Added “${t}”`, [{ op: 'add', parent: ix.plan.root, title: t }], { instant: true, inverse: (res) => res.effects.added.map((id) => ({ op: 'remove', node: id })) }) }, toast, onChanged: () => { void loadPlan(plan.path); void loadSide(plan.path) },
        map: { ref: map, collapsed, onToggle: toggle, linkFrom, pulse, onLinkTarget: (to) => { const from = linkFrom!; setLinkFrom(null); if (to !== from) void edit(`${ix.title(from)} waits for ${ix.title(to)}`, [{ op: 'link', from, to }], { inverse: [{ op: 'unlink', from, to }] }) } },
        menu: { agent: chatReady() ? agentName() : null, repo: repoLine, onChat: toggleChat, onNewPlan: chatReady() ? startPlan : null, onGuide: () => setGuide(true), onHelp: () => setHelp(true), onSettings: () => setSettingsOpen('agent'),
          onCanvas: async () => { const r = await api.canvas(plan.path); toast({ kind: 'info', title: 'Canvas written', body: `${r.written} (open it in Obsidian)` }) },
          onGraph: gr?.available && (gr.stale || gr.commits_since) ? () => void doRefreshGraph() : null, graphLabel: refreshing ? 'Rebuilding the code map…' : `Rebuild the code map (${gr?.commits_since ?? 0} commits behind)` },
        nodeSheet: selected && ix.by.has(selected) && !chatNode
          ? <Sheet key={'s:' + selected} plan={plan} ix={ix} id={selected} edit={edit} act={acts[selected]} onChanged={() => { void loadPlan(plan.path); void loadSide(plan.path) }} onSelect={select} onClose={() => setSelected(null)}
              onSplit={() => setSplit(selected)} onPickDep={() => { setLinkFrom(selected); setSelected(null); setPtab('graph') }} toast={toast} />
          : null,
        chatSheet: chatNode, pendingBar,
      }} />
  )
  return (
    <div className={'app' + (phone ? ' phone' : '')} data-testid="app">
      {phone ? phoneShell : <>
      <button className="skip-link" onClick={skipToNeeds} data-testid="skip-needs">Skip to what needs you</button>
      {leadLine}
      <header className="top">
        <Mark />
        <button className="planpick" onClick={() => setPalette('plans')} data-testid="plan-switch">
          <span className="pp-title" title={plan.title}>{shortName(plan.title, plan.meta.project)}</span><ChevronDown size={14} />
        </button>
        <div className="meter top-meter" data-testid="status-line" title={`${pr.done} of ${pr.total} done, yours included`}><span className="bar"><i style={{ width: (pr.total ? (pr.done / pr.total) * 100 : 0) + '%' }} /></span><span className="num">{pr.done}/{pr.total} done</span></div>
        <nav className="viewtabs" role="tablist" aria-label="View" data-testid="viewtabs">
          {(['plan', 'factory', 'floor'] as const).map((v) => (
            <button key={v} role="tab" aria-selected={view === v} className={'vt' + (view === v ? ' on' : '')} onClick={() => setTab(v)} data-testid={'view-' + v}
              title={v === 'plan' ? 'The map of tasks and what waits for what (G)' : v === 'factory' ? 'The factory floor: each task moving from planned to landed (G)' : 'Every live plan at once: workers by stage, heartbeats, what waits on you'}>
              {v === 'plan' ? 'Plan' : v === 'factory' ? 'Factory' : 'Floor'}{v === 'factory' && atWork > 0 && <span className="vt-n num">{atWork}</span>}
            </button>
          ))}
        </nav>
        <span className="grow" />
        {down && <span className="live off" title="Disconnected from the plangraph server"><i />offline</span>}
        {auto && isCodePlan(plan.meta) && <PauseControl auto={auto} onPause={(v) => void pause(v)} atWork={atWork} quiet={quiet} />}
        {chatReady() && <button className={'tool txt' + (chatOpen ? ' on' : '')} onClick={toggleChat} data-testid="open-chat" title={`Talk to ${agentName()} about this plan`}><MessageSquare size={13} />{chatButtonLabel()}</button>}
        <button className="tool txt" onClick={() => setNewPlanOpen(true)} data-testid="new-plan-entry" title="Start a new plan from a goal — the planner writes it, no chat"><Plus size={13} />New plan</button>
        <button className="tool txt" onClick={() => setPalette('all')} data-testid="open-palette" title="Search tasks, switch plans, run actions (Ctrl K or ⌘K)"><Search size={13} />Search<Kbd>{searchKeys(typeof navigator === 'undefined' ? '' : navigator.platform || navigator.userAgent)}</Kbd></button>
        <MoreMenu repo={plan.repo?.git ? `${plan.repo.git.branch} · ${plan.repo.git.head}${plan.repo.git.dirty_files ? ` · ${plan.repo.git.dirty_files} uncommitted` : ''}` : null} items={[
          { id: 'canvas', icon: 'canvas', label: 'Write an Obsidian canvas', hint: 'saves a picture of the plan in your plans folder', run: async () => { const r = await api.canvas(plan.path); toast({ kind: 'info', title: 'Canvas written', body: `${r.written} (open it in Obsidian)` }) } },
          ...(gr?.available && (gr.stale || gr.commits_since) ? [{ id: 'graph', icon: 'graph' as const, label: refreshing ? 'Rebuilding the code map…' : `Rebuild the code map (${gr.commits_since} commit${gr.commits_since === 1 ? '' : 's'} behind)`, hint: 'spots tasks that share files', run: () => void doRefreshGraph() }] : []),
          { id: 'settings', icon: 'settings' as const, label: 'Settings', hint: 'models, folders, defaults', run: () => setSettingsOpen('agent') },
          { id: 'envelope', icon: 'safety' as const, label: 'Safety envelope', hint: 'what runs on its own and what always stops for you', run: () => setEnvelopeOpen(true) },
          { id: 'guide', icon: 'intro', label: 'How this works', hint: 'a two-minute guide', run: () => setGuide(true) },
          { id: 'help', icon: 'help', label: 'Shortcuts and words', hint: 'keys, and what the words mean', run: () => setHelp(true) },
        ]} />
      </header>

      <ReplacedBanner by={plan.superseded_by} plans={plans} onOpen={(p) => { setSelected(null); setPath(p) }} />
      <ExampleBanner example={plan.meta.example} onNew={() => setNewPlanOpen(true)} />
      <main className={'body' + (selected || chatOpen || propPanel ? ' with-sheet' : '') + (view === 'factory' || view === 'floor' ? ' fv' : '')}>
        <Outline ix={ix} selected={selected} onSelect={select} folded={collapsed} onFold={toggle} edit={edit as never} />
        <div className={'center' + (view === 'factory' || view === 'floor' ? ' fv' : '')}>
          {view === 'factory' && <Factory ix={ix} items={items} selected={selected} onSelect={select} autopilot={auto} sendCount={isPaused ? 0 : sendIds.length} onSend={() => setWaveSend(sendIds)} toast={toast} onChanged={() => { void loadPlan(plan.path); void loadSide(plan.path) }} />}
          {view === 'floor' && <Floor onOpenPlan={(p) => { setSelected(null); setPath(p) }}
            onOpenWorker={(p, node) => { if (p === path) select(node); else { wantNode.current = { path: p, node }; setSelected(null); setPath(p) } }} />}
                    {view === 'plan' && <>
          <PlanMap ref={map} ix={ix} collapsed={collapsed} acts={acts} onToggle={toggle} selected={selected} onSelect={select}
            scrub={scrub} effects={fx} linkFrom={linkFrom} pulse={pulse} nudge={null}
            rounds={{ on: showRounds || scrub !== null, n: nWaves, toggle: () => { if (showRounds || scrub !== null) { setShowRounds(false); setScrub(null); setPlaying(false) } else setShowRounds(true) } }}
            onLinkTarget={(to) => { const from = linkFrom!; setLinkFrom(null); if (to !== from) void edit(`${ix.title(from)} waits for ${ix.title(to)}`, [{ op: 'link', from, to }], { inverse: [{ op: 'unlink', from, to }] }) }} />
          {previewing && (
            <div className="preview-banner" data-testid="preview-banner" role="status">
              {scrub! > nWaves ? 'Previewing the finished plan.' : `Previewing round ${scrub}.`} Nothing has changed.
              <button className="link" onClick={() => { setScrub(null); setPlaying(false) }}>Back to today</button>
            </div>
          )}
          {nWaves > 0 && (showRounds || scrub !== null) && (
            <Timeline n={nWaves} value={scrub} playing={playing} plan={plan} ix={ix}
              onChange={(v) => { setPlaying(false); setScrub(v) }} onPlay={() => { if (playing) setPlaying(false); else { setScrub((x) => (x === null || x > nWaves ? 1 : x)); setPlaying(true) } }} />
          )}
          </>}
          {pendingBar}
        </div>
        <AnimatePresence mode="wait" initial={false}>
          {propPanel ? <ProposalsColumn key="proposals" plan={plan} ix={ix} toast={toast} onChanged={() => { void loadPlan(plan.path); void loadSide(plan.path) }} />
            : chatOpen && chatReady()
            ? <Chat key="chat" path={newPlan ?? plan.path} ix={ix} selected={selected} onChanged={() => { void loadPlans(); void loadPlan(plan.path); void loadSide(plan.path) }}
              onPlan={(p) => { planStarted(); setSelected(null); setPath(p); void loadPlans() }} />
            : selected && ix.by.has(selected)
            ? <Sheet key={'s:' + selected} plan={plan} ix={ix} id={selected} edit={edit} act={acts[selected]} onChanged={() => { void loadPlan(plan.path); void loadSide(plan.path) }} onSelect={select} onClose={() => setSelected(null)}
                onSplit={() => setSplit(selected)} onPickDep={() => setLinkFrom(selected)} toast={toast} />
            : <Overview key="overview" plan={plan} ix={ix} journal={journal} onSelect={select} onSend={(ids) => setWaveSend(ids)} previewing={previewing}
              items={items} digest={digest} landed={newlyLanded} onUndo={setUndoItem} onSeen={markSeen} tip={intro} onTip={dismissIntro} paused={isPaused} toast={toast} onChanged={() => { void loadPlan(plan.path); void loadSide(plan.path) }} />}
        </AnimatePresence>
      </main>
      </>}

      {phone && !envelopeOpen && !sheetOpen && plan && isCodePlan(plan.meta) && (
        <button className="icon-btn" data-testid="envelope-fab" aria-label="Safety envelope" title="Safety envelope" onClick={() => setEnvelopeOpen(true)}
          style={{ position: 'fixed', right: 14, bottom: 'calc(var(--tabh, 58px) + 18px)', borderRadius: 999, background: 'var(--raised)', border: '1px solid var(--line)', boxShadow: 'var(--shadow)', color: 'var(--text-2)', zIndex: 40 }}>
          <Shield />
        </button>
      )}

      {envelopeOpen && plan && (
        <div role="dialog" aria-label="Safety envelope" data-testid="envelope-screen"
          style={{ position: 'fixed', inset: 0, zIndex: 60, background: 'var(--bg)', display: 'flex', flexDirection: 'column', overflow: 'hidden' }}>
          <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'flex-end', padding: '6px 10px 0', flexShrink: 0, borderBottom: '1px solid var(--line)' }}>
            <button className="icon-btn" data-testid="envelope-close" onClick={() => setEnvelopeOpen(false)} aria-label="Close">×</button>
          </div>
          <div style={{ flex: 1, minHeight: 0, overflowY: 'auto' }}>
            <Envelope path={plan.path} />
          </div>
        </div>
      )}

      {palette && <Palette mode={palette} plans={plans} ix={ix} acts={acts} onClose={() => setPalette(null)}
        onPlan={(p) => { setPalette(null); setSelected(null); setPath(p) }} onNew={() => { setPalette(null); setNewPlanOpen(true) }} onNode={(id) => { setPalette(null); select(id) }}
        actions={[
          { id: 'fit', label: 'Fit the whole plan', key: 'F', run: () => map.current?.fit() },
          ...(chatReady() ? [{ id: 'ask', label: `Ask ${agentName()} to go over this plan`, run: () => ask(prompts.plan(), undefined, true) },
            { id: 'newplan', label: `Talk a new plan through with ${agentName()}`, run: startPlan }] : []),
          { id: 'play', label: 'Preview the plan round by round', run: () => { setScrub(1); setPlaying(true) } },
          ...(gr ? [{ id: 'graph', label: gr.available ? 'Rebuild the code map' : 'Build the code map (shows which tasks share files)', run: doRefreshGraph }] : []),
          ...(selected ? [
            { id: 'link', label: `Make “${ix.title(selected)}” wait for…`, key: 'L', run: () => setLinkFrom(selected) },
            { id: 'split', label: `Break down “${ix.title(selected)}”`, run: () => setSplit(selected) },
          ] : []),
          { id: 'canvas', label: 'Write Obsidian canvas', run: async () => { const r = await api.canvas(plan.path); toast({ kind: 'info', title: 'Canvas written', body: r.written }) } },
          { id: 'settings', label: 'Settings: agent, models and defaults', run: () => setSettingsOpen('agent') },
          { id: 'help', label: 'Shortcuts and what things mean', key: '?', run: () => setHelp(true) },
        ]} />}
      {split && <SplitModal plan={plan} ix={ix} id={split} onClose={() => setSplit(null)} onApply={async (ops, t) => { setSplit(null); await applyNow(t, ops, { inverse: (r) => r.effects.added.map((id) => ({ op: 'remove', node: id })) }) }} />}
      {undoItem && <UndoConfirm item={undoItem} plan={plan} toast={toast} onClose={() => setUndoItem(null)} onDone={() => { setUndoItem(null); void loadPlan(plan.path); void loadSide(plan.path) }} />}
      {waveSend && <SendModal plan={plan} ix={ix} ids={waveSend} onClose={() => setWaveSend(null)} toast={toast} onDone={() => { setWaveSend(null); void loadPlan(plan.path) }} />}
      {guide && <Guide onClose={() => setGuide(false)} auto={(plan.meta.autonomy ?? '').trim().toLowerCase() === 'auto'} sends={factorySends(plan.meta)} code={isCodePlan(plan.meta)} />}
      {settingsPanel}{startPanel}
      {help && <Help onClose={() => setHelp(false)} onIntro={() => { setIntro(true); localStorage.removeItem(TIP_KEY); setHelp(false) }} />}
      <ProposalsHost plan={plan} ix={ix} toast={toast} onChanged={() => { void loadPlan(plan.path); void loadSide(plan.path) }} />
      <Toasts items={toasts} onClose={(id) => setToasts((x) => x.filter((t) => t.id !== id))} onFocus={select}
        onUndo={(u, id) => { setToasts((x) => x.filter((t) => t.id !== id)); void applyNow(u.label, u.ops, {}) }} />
      {newPlanFab}
      {newPlanPanel}
    </div>
  )
}

function FxSentence({ fx, ix }: { fx: NonNullable<ApplyResult['effects']>; ix: Index }) {
  const held = new Set(fx.newly_ready_held ?? [])
  const ready = fx.newly_ready.filter((x) => !held.has(x))
  const parts: React.ReactNode[] = []
  const leafChanges = fx.status_changed.filter((c) => ix.by.get(c.id)?.children.length === 0)
  if (fx.added.length) parts.push(`${fx.added.length} added`)
  if (fx.removed.length) parts.push(`${fx.removed.length} removed`)
  if (ready.length) parts.push(<span key="r" className="good">{ready.length} become ready</span>)
  if (held.size) parts.push(<span key="h">{held.size} ready but waiting its turn</span>)
  if (fx.no_longer_ready.length) parts.push(<span key="n" className="bad">{fx.no_longer_ready.length} no longer ready</span>)
  const [a, b] = fx.critical_weight
  if (a !== b) parts.push(<span key="c" className={b < a ? 'good' : 'bad'}>longest chain {a} → {b}</span>)
  if (fx.waves[0] !== fx.waves[1]) parts.push(`rounds ${fx.waves[0]} → ${fx.waves[1]}`)
  if (fx.new_checks.length) parts.push(<span key="w" className="warn">{fx.new_checks.length} new warning{fx.new_checks.length === 1 ? '' : 's'}</span>)
  if (fx.cleared_checks.length) parts.push(<span key="cl" className="good">{fx.cleared_checks.length} warning{fx.cleared_checks.length === 1 ? '' : 's'} cleared</span>)
  if (!parts.length) parts.push(leafChanges.length ? 'Only the edited node changes.' : 'No change to what is ready, the longest chain or rounds.')
  return <>{parts.map((p, i) => <span key={i}>{i > 0 && <span className="sep"> · </span>}{p}</span>)}</>
}

function Timeline({ n, value, playing, plan, ix, onChange, onPlay }: {
  n: number; value: number | null; playing: boolean; plan: PlanView; ix: Index
  onChange: (v: number | null) => void; onPlay: () => void
}) {
  const steps = Array.from({ length: n }, (_, i) => i + 1)
  const cur = value !== null && value <= n ? plan.waves[value - 1] : null
  const workers = cur ? cur.nodes.filter((x) => !HUMAN_KINDS.has(ix.by.get(x)!.kind)) : []
  return (
    <div className="timeline" data-testid="timeline">
      <button className="tool" onClick={onPlay} aria-label={playing ? 'Pause' : 'Preview the plan'} title="Preview the plan round by round (changes nothing)">{playing ? <Pause size={13} /> : <Play size={13} />}</button>
      <button className={'tl-step today' + (value === null ? ' on' : '')} onClick={() => onChange(null)}>Today</button>
      <div className="tl-track">
        {steps.map((w) => {
          const ns = plan.waves[w - 1].nodes
          return (
            <button key={w} className={'tl-step' + (value === w ? ' on' : '') + (value !== null && w < value ? ' past' : '')} onClick={() => onChange(w)} data-testid={'wave-' + w}
              title={ns.map((x) => ix.title(x)).join('\n')}>
              <span className="tl-n">{w === 1 ? 'Round 1 (now)' : 'Round ' + w}</span>
              <span className="tl-dots">{ns.map((x) => <i key={x} className={HUMAN_KINDS.has(ix.by.get(x)!.kind) ? 'h' : ''} />)}</span>
            </button>
          )
        })}
        <button className={'tl-step' + (value === n + 1 ? ' on' : '')} onClick={() => onChange(n + 1)}>All done</button>
      </div>
      <div className="tl-info">
        {value === null ? <span className="dim">Rounds: tasks in a round run together; a round starts when the one before is done. Click one to preview it. <Kbd>[</Kbd><Kbd>]</Kbd></span>
          : value > n ? <span>Everything done. {plan.summary.leaves - plan.summary.done} tasks left from today, {n} rounds.</span>
          : <span><b>Round {value}{value === 1 ? ' (now)' : ''}:</b> {cur!.nodes.length} run together{cur!.deferred.length ? `, ${cur!.deferred.length} waiting their turn` : ''}.
            {workers.length > 0 && isCodePlan(plan.meta) && <button className="link" disabled title="You are previewing. Go back to Today to send." data-testid="send-wave">Send {workers.length} to workers (not while previewing)</button>}</span>}
      </div>
    </div>
  )
}

function Overview({ plan, ix, journal, onSelect, onSend, previewing, items, digest, landed, onUndo, onSeen, tip, onTip, paused, toast, onChanged }: {
  plan: PlanView; ix: Index; journal: JournalEntry[]; onSelect: (id: string) => void; onSend: (ids: string[]) => void; previewing: boolean
  items: ReturnType<typeof factoryItems>; digest: Digest | null; landed: DigestItem[]; onUndo: (i: DigestItem) => void; onSeen: () => void; tip: boolean; onTip: () => void; paused: boolean; toast: (t: Omit<ToastItem, 'id'>) => void; onChanged: () => void
}) {
  const later = comingUp(ix)
  const ready = sendable(ix)
  const waitTurn = notSendable(ix)
  const running = plan.nodes.filter((n) => !n.children.length && (n.eff === 'active' || (n.live?.kanban && n.live.kanban.status === 'blocked' && n.status !== 'done')))
  const issues = plan.checks.filter((c) => c.severity !== 'info')
  const auto = (plan.meta.autonomy ?? '').trim().toLowerCase() === 'auto'
  const title = (id: string) => (ix.by.has(id) ? ix.title(id) : id)
  // the work board and the plan edit both log a hand-off; show a line once
  // a short Needs list leaves the column half empty: open the worth-reading folds by default
  const short = ownerCount(ix, useLiveProposals().length) <= 2
  const feed = journal.filter((e) => !isNoise(e)).map((e) => ({ e, t: describeEntry(e, title) })).filter((x, i, a) => !a.slice(Math.max(0, i - 3), i).some((y) => y.t === x.t)).slice(0, 12)
  return (
    <motion.aside className="overview" initial={{ opacity: 0 }} animate={{ opacity: 1 }} exit={{ opacity: 0 }} transition={{ duration: 0.12 }} data-testid="overview">
      <FactoryChecked path={plan.path} stamp={plan.generated} />
      <NeedsHome plan={plan} ix={ix} items={items} digest={digest} onSelect={onSelect} onUndo={onUndo} />
      {tip && <FirstRunTip onClose={onTip} />}
      <DigestStrip items={landed.slice(0, 6)} onSelect={onSelect} onUndo={onUndo} onSeen={onSeen} />
      {serverHasWho(plan.nodes) && <WhoReady ix={ix} onSelect={onSelect} onSend={onSend} previewing={previewing} paused={paused} toast={toast} onChanged={onChanged} />}
      {!serverHasWho(plan.nodes) && !(auto && !ready.length && !waitTurn.length) && ready.length > 0 && <Section title="Ready to send" count={ready.length} action={paused ? undefined : <button className="btn sm" disabled={previewing} onClick={() => onSend(ready.map((n) => n.id))} data-testid="send-ready">Send {ready.length} to builders</button>}>
        <ul className="list">{ready.slice(0, 8).map((n) => <li key={n.id}><button className="item plain" onClick={() => onSelect(n.id)}><span className="it-t">{n.title}</span>
          <span className="it-sub">{[n.size, unlocks(ix, n.id) ? unlocksWord(unlocks(ix, n.id), isCodePlan(plan.meta)) : null].filter(Boolean).join(' · ') || 'ready'}</span></button></li>)}</ul>
        {ready.length > 8 && <p className="hint">and {ready.length - 8} more. They are all in the outline.</p>}
      </Section>}
      <div className="sec fold">
        {waitTurn.length > 0 && <details className="fold-d"><summary>Ready, but not in the first send <span className="count num">{waitTurn.length}</span></summary>
          {waitTurn.some((w) => w.why === 'next round') && <p className="hint">Tasks that share files take turns; “next round” waits for the round now running to finish.</p>}
          <ul className="list">{waitTurn.map(({ n, why }) => <li key={n.id}><button className="item" onClick={() => onSelect(n.id)}><Glyph s="waiting" /><span className="it-t">{n.title}</span>
            <span className="it-sub">{why}</span></button></li>)}</ul></details>}
        {later.length > 0 && <details className="fold-d"><summary>Coming up <span className="count num">{later.length}</span></summary>
          <ul className="list">{later.map((x) => { const n = ix.by.get(x.id)!; return (
            <li key={x.id}><button className="item" onClick={() => onSelect(x.id)}><Glyph s={n.eff} /><span className="it-t">{n.title}</span>
              <span className="it-sub">{comingUpSub(ix, n)}</span></button></li>) })}</ul></details>}
        {running.length > 0 && <details className="fold-d"><summary>With builders <span className="count num">{running.length}</span></summary>
          <ul className="list">{running.map((n) => <li key={n.id} className={heldCardOf(n) ? 'li-held' : undefined}><button className="item" onClick={() => onSelect(n.id)}><Glyph s={n.eff} /><span className="it-t">{n.title}</span>
            <span className="it-sub">{n.live?.kanban ? `${n.live.kanban.status === 'blocked' ? QUEUED_WORDS : n.live.kanban.status === 'running' ? 'builder running' : n.live.kanban.status}` : n.branch ? n.branch : 'not tracked'}</span></button>{heldCardOf(n) && <StartButton card={heldCardOf(n)!} toast={toast} onChanged={onChanged} />}</li>)}</ul></details>}
        {issues.length > 0 && <details className="fold-d" open={short}><summary>Worth fixing <span className="count num">{issues.length}</span></summary>
          <ul className="list">{issues.slice(0, 8).map((c, i) => <li key={i}><button className={'item issue sev-' + c.severity} onClick={() => c.node && onSelect(c.node)}>
            <span className="it-t">{c.node ? ix.title(c.node) : 'Plan'}</span><span className="it-sub">{plainCheck(c.msg)}</span></button></li>)}</ul></details>}
        <details className="fold-d" open={short}><summary>Recent changes <span className="count num">{feed.length || ''}</span></summary>
          {!feed.length && <p className="hint">Edits by you, your agent and builders appear here.</p>}
          <ul className="list feed">{feed.map(({ e, t }, i) => (
            <li key={i} className="feed-i"><span className={'who a-' + e.actor}>{actorLabel(e.actor, isCodePlan(plan.meta))}</span>
              <span className="feed-t">{t}</span><span className="feed-ago">{ago(e.ts)}</span></li>))}</ul></details>
      </div>
    </motion.aside>
  )
}

function Help({ onClose, onIntro }: { onClose: () => void; onIntro: () => void }) {
  const rows: [string, string][] = [
    ['⌘K / Ctrl K', 'Search tasks, switch plans, run actions'], ['F', 'Fit the whole plan'], ['N', 'Zoom to the work happening now'],
    ['G', 'Switch between the Plan map and the Factory floor'], ['W', 'Go to the Factory (live workers)'], ['Tab, then ↵ or Space', 'Move between tasks on the map, open one'], ['Esc', 'Close a dialog, then the open task'],
    ['L', 'Make the selected task wait for another (then click it)'], ['[ ]', 'Step through the rounds'],
    ['↵ / Esc', 'Apply or discard a pending edit'], ['Outline: ↵ ⇧↵', 'New item / new child'], ['Outline: Tab ⇧Tab', 'Indent / outdent'],
    ['Outline: F2', 'Rename'], ['Double-click a folded branch', 'Unfold it'],
  ]
  const words: [string, string][] = [
    ['task', 'one piece of work a worker can finish'], ['question', 'a choice only you can make; answer it and the tasks that depend on it unlock'],
    ['your check', 'a step you do yourself, like playing the result'], ['round', 'tasks that can run together; a round starts when the one before is done'],
    ['waiting its turn', 'ready, but shares a file with a running task, so it takes turns'], ['longest chain', 'the run of tasks that each wait for the one before; it sets the minimum time'],
    ['ticket', 'a task queued for a worker on the work board'], ['lands itself', 'checks pass and the risk is low: it is done without you, and counted'],
    ['lands, in digest', 'it lands, then shows under “Landed since you last looked” with an Undo'], ['needs your look', 'a check is yours, or the risk is high: it waits for you'], ['stopped', 'a check failed, it left its own files, or it touched a protected file'],
  ]
  return <Modal title="Shortcuts and what things mean" onClose={onClose} wide testid="help">
    <dl className="keys2">{rows.map(([k, v]) => <div key={k}><dt>{k}</dt><dd>{v}</dd></div>)}</dl>
    <h4 className="help-h">Words</h4>
    <dl className="keys2">{words.map(([k, v]) => <div key={k}><dt>{k}</dt><dd>{v}</dd></div>)}</dl>
    <p className="hint"><button className="link" onClick={onIntro} data-testid="show-intro">Show the intro again</button></p>
  </Modal>
}

function Mark() {
  return (
    <svg className="mark" width="20" height="20" viewBox="0 0 16 16" aria-label="plangraph">
      <path className="mk-a" fillRule="evenodd" d="M1 1H15V15H1ZM3.793 9.207L7.108 12.522L12.3 5.6L10.7 4.4L6.892 9.478L5.207 7.793Z" />
    </svg>
  )
}

function Down({ msg }: { msg: string }) {
  return <div className="boot"><div><b>Can't reach plangraph.</b><p className="dim">{msg}. Retrying every few seconds.</p></div></div>
}
/** A link to a plan that is not in the vault (moved, renamed or mistyped): say it, and offer the real ones. */
function Missing({ path, plans, onOpen }: { path: string; plans: { path: string; title: string; superseded_by?: string }[]; onOpen: (p: string) => void }) {
  const live = plans.filter((p) => !p.superseded_by)
  return (
    <div className="boot" data-testid="plan-missing"><div>
      <b>That plan isn’t here.</b>
      <p className="dim">There is no plan at <code>{path}</code>. It may have been moved or renamed.</p>
      {live.length > 0 && <ul className="miss-list">{live.slice(0, 8).map((p) => <li key={p.path}><button className="btn" onClick={() => onOpen(p.path)}>{p.title}</button></li>)}</ul>}
    </div></div>
  )
}

function Empty({ loading, onNew, onSettings }: { loading: boolean; onNew?: () => void; onSettings?: () => void }) {
  return <div className="boot">{loading ? 'Loading…' : <div><b>No plans yet.</b><p className="dim">A plan is any markdown note with <code>type: plan</code> in its frontmatter. Ask your agent to create one, or start one here — the planner writes it from the goal.</p>
    <div className="st-actions">{onNew && <button className="btn primary" onClick={onNew} data-testid="new-plan-empty">New plan from a goal</button>}
    {onSettings && <button className="btn" onClick={onSettings} data-testid="settings-empty">Set up the agent and models</button>}</div></div>}</div>
}

export { statusLabel }
