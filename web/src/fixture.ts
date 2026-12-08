import { BUILD_ID } from './version'

/** Dev-only: `?fixture=factory` (or `empty`, or `readme`: the Recipe box plan the README screenshots are taken from) serves synthetic factory data from e2e/fixtures/factory.json instead of the API.
 *  Names and paths in it are made up. It is only reachable in `vite dev` or a build made with VITE_FIXTURES=1;
 *  a normal build never loads it. */
interface Scenario { needs?: unknown[]; extra_plans?: { path: string }[]; plans: { path: string }[]; plan: { nodes: { id: string }[] }; acts: Record<string, unknown>; digest: { items: Record<string, unknown>[] }; autopilot: { mode: string; paused: boolean; flow?: string; pause?: string }; journal: unknown[] }

/** "@-240" = an ISO time 240 s ago, "#-60" = epoch seconds 60 s ago, so a fixture never goes stale. */
function resolve<T>(v: T, now: number): T {
  if (typeof v === 'string') {
    const a = /^@-(\d+)$/.exec(v); if (a) return new Date(now - +a[1] * 1000).toISOString() as T
    const b = /^#-(\d+)$/.exec(v); if (b) return (now / 1000 - +b[1]) as T
    return v
  }
  if (Array.isArray(v)) return v.map((x) => resolve(x, now)) as T
  if (v && typeof v === 'object') return Object.fromEntries(Object.entries(v).map(([k, x]) => [k, resolve(x, now)])) as T
  return v
}

/** The real server (service.py) sends every node field as a list, because a `key::` line can repeat. Make a fixture's `fields`
 *  that shape, so a component that reads one as a string fails in a test instead of on a live plan. Idempotent. */
export function listShapeFields(nodes: { fields?: Record<string, unknown> }[]): void {
  for (const n of nodes) n.fields = Object.fromEntries(Object.entries(n.fields ?? {}).map(([k, v]) => [k, Array.isArray(v) ? v.map(String) : v == null || v === '' ? [] : [String(v)]]))
}

/** `?fixture=who`: the factory scenario as a newer server sends it (who on every task, who_counts, a plan with a repo and a board),
 *  plus mock intake and task-run answers. `?fixture=who-old` is the same plan with no who fields at all (an older server). */
function withWho(sc: Scenario): Scenario {
  const plan = sc.plan as unknown as { meta: Record<string, string>; nodes: Record<string, unknown>[]; who_counts?: unknown }
  plan.meta = { ...plan.meta, repo: '/home/user/projects/window-garden', board: 'window-garden', autonomy: 'auto' }
  const pick: Record<string, string> = { settings: 'agent', widget: 'researcher', name: 'you', beta: 'you', store: 'agent', share: 'builder', sync: 'builder', photo: 'builder' }
  for (const n of plan.nodes) {
    const kids = (n.children as string[]).length
    if (kids) continue
    const id = n.id as string
    const who = pick[id] ?? (n.kind === 'decision' || n.kind === 'gate' ? 'you' : 'builder')
    n.who = who; n.who_explicit = id in pick && id !== 'beta' && id !== 'name'
    if (id === 'widget') { n.fields = { ...(n.fields as object), finding: ['Projects/Window Garden/findings/widget.md'] }; n.eff = 'review'; n.status = 'review'; n.ready = false }
    if (who !== 'builder') n.send = { state: 'none', why: who === 'you' ? 'yours to do' : 'not a builder task' }
  }
  const c = { you: { ready: 0, total: 0 }, agent: { ready: 0, total: 0 }, researcher: { ready: 0, total: 0 }, builder: { ready: 0, total: 0 } } as Record<string, { ready: number; total: number }>
  for (const n of plan.nodes) { if ((n.children as string[]).length) continue; const k = c[n.who as string]; if (!k) continue; if (n.eff === 'done' || n.eff === 'dropped') continue; k.total++; if (n.ready) k.ready++ }
  plan.who_counts = c
  return sc
}
const DEMO_QUESTIONS = { questions: [
  { id: 'q1', q: 'Who is it for?', suggestions: ['Just me', 'My family', 'Anyone'], prefill: { answer: 'You and the family: a shared plant list, kept on the home server.', source: 'Notes/Network/Overview.md' } },
  { id: 'q2', q: 'What matters most on day one?', suggestions: ['Watering reminders', 'A photo log', 'Offline use'], prefill: { answer: 'Watering reminders on your phone.', source: 'daily note' } },
  { id: 'q3', q: 'Anything it must not do?', suggestions: ['Send data away', 'Need an account'] },
  { id: 'q4', q: 'When do you want to be using it?', suggestions: ['This month', 'Before summer'] },
], context: [
  { path: 'Notes/Network/Overview.md', name: 'Network overview', chars: 4210 },
  { path: 'Journal/2026-01-14.md', name: 'Daily note', chars: 1380 },
  { path: 'Projects/Garden/Notes.md', name: 'Garden notes', chars: 2975 },
] }
const add = (id: string, title: string, parent: string, fields: Record<string, unknown> = {}, desc = '') => ({ op: 'add', parent, title, desc, fields: { id, ...fields } })
const DEMO_DRAFT = { id: 'p-demo', status: 'open', plan: 'Projects/Plant Tracker/Plan.md', reason: 'Draft from your ideas and notes', diff: '', impact: [], problems: [], gates: [], source: 'intake', actor: 'planner', request: 'x', node: null, hint: '', created: 1, updated: 1, stale: false, can_accept: true, needs_override: false,
  ops: [
    add('s-find', 'Find out what exists', 'root'),
    add('r1', 'Which plant-care apps already do reminders?', 's-find', { kind: 'research', size: 'S', who: 'researcher', accept: ['file: notes/apps.md exists'] }),
    add('r2', 'What do my own notes say about the greenhouse?', 's-find', { size: 'S', who: 'agent', accept: ['file: notes/greenhouse.md exists'] }),
    add('d1', 'Pick the app name', 'root', { kind: 'decision', option: ['Leafy', 'Sprout'] }, 'What should it be called?'),
    add('s-build', 'Build the first version', 'root'),
    add('b1', 'Plant list and storage', 's-build', { size: 'M', who: 'builder', code: ['app/storage.py'], accept: ['run: pytest tests/test_storage.py'] }),
    add('b2', 'Watering reminders', 's-build', { size: 'M', who: 'builder', code: ['app/reminders.py'], accept: ['run: pytest tests/test_reminders.py'] }),
    add('y1', 'Buy a moisture sensor', 's-build', { size: 'S', who: 'you', accept: ['you: the sensor is on my desk'] }),
  ] }
const DEMO_FINDING = '# Widget sizes\n\nThe launcher supports **2x2** and **4x2** widgets on this phone.\n\n- 2x2 fits one plant and its next watering\n- 4x2 fits a list of three\n\nI would build 2x2 first.'

/** The scenario a fixture name stands for, shaped like the real server (pure: tests build it too). */
export function buildScenario(all: Record<string, Scenario>, name: string): Scenario {
  const base = name === 'who' || name === 'who-old' ? 'factory' : name
  const sc0 = resolve(all[base] ?? all.factory, Date.now())
  const sc = name === 'who' ? withWho(sc0) : sc0
  listShapeFields(sc.plan.nodes as { fields?: Record<string, unknown> }[])
  return sc
}

export async function installFixture(name: string) {
  const all = (await import('../e2e/fixtures/factory.json')).default as unknown as Record<string, Scenario>
  const hasWho = name === 'who'
  const sc = buildScenario(all, name)
  const q = new URLSearchParams(location.search)
  // `&drafted=1`: the plan as New plan writes it (auto, but autosend off), with a repo and board so Send is on offer
  if (q.get('drafted')) for (const n of sc.plan.nodes as unknown as { id: string; who?: string; send?: unknown }[]) if (n.id === 'settings' && n.who) { n.who = 'builder'; n.send = { state: 'go', why: '' } }
  if (q.get('drafted')) (sc.plan as unknown as { meta: Record<string, string> }).meta = { ...(sc.plan as unknown as { meta: Record<string, string> }).meta, repo: '/home/user/projects/window-garden', board: 'garden', assignee: 'builder', autonomy: 'auto', autosend: 'false' }
  const slow = new Set((q.get('slow') ?? '').split(',').filter(Boolean))
  let runStart = 0
  const json = (b: unknown, status = 200) => new Response(JSON.stringify(b), { status, headers: { 'Content-Type': 'application/json' } })
  const real = window.fetch.bind(window)
  window.fetch = async (input, init) => {
    const u = new URL(typeof input === 'string' ? input : input instanceof URL ? input.href : input.url, location.href)
    if (u.pathname === '/version') return json({ build: BUILD_ID })   // no server behind a fixture: the update check must not 404, and must not say this page is out of date
    if (u.pathname === '/api/agent' && name === 'readme') return json({ enabled: true, allowed: true, name: 'Hermes' })   // the README shots show the chat button
    if (!u.pathname.startsWith('/api/')) return real(input, init)
    const body = init?.body ? JSON.parse(String(init.body)) : {}
    switch (u.pathname) {
      case '/api/plans': return json(sc.plans)
      case '/api/plan': return json(sc.extra_plans?.find((x) => x.path === u.searchParams.get('path')) ?? sc.plan)
      case '/api/activity': return json(sc.acts)
      case '/api/digest': return json(sc.digest)
      case '/api/journal': return json(sc.journal)
      // &slow=needs holds the answer back 8 s, like the real server on a big vault, so a loading state can be judged
      case '/api/needs': if (slow.has('needs')) await new Promise((r) => setTimeout(r, 8000)); return json(sc.needs ?? [])
      case '/api/proposals': return json({ items: [], counts: { open: 0, accepted: 0, dropped: 0 } })
      case '/api/autopilot':
        if (init?.method === 'POST') {
          // like the server: true == 'sending'; 'now' only on a lane plan, else a 400 with a plain sentence
          if (body.paused === 'now' && sc.autopilot.flow !== 'lane') return json({ detail: 'Stop now needs a lane-flow plan (flow: lane)' }, 400)
          const { pause: _p, ...rest } = sc.autopilot
          sc.autopilot = { ...rest, paused: !!body.paused, ...(body.paused === 'now' ? { pause: 'now' } : {}) }
        }
        return json(sc.autopilot)
      case '/api/undo': { const it = sc.digest.items.find((i) => i.node === body.node); if (it) it.undone = true; return json({ ok: true, commit: 'f00dfee' }) }
      case '/api/node': return json({ node: sc.plan.nodes.find((n) => n.id === u.searchParams.get('id')), downstream: [], upstream: [], conflicts: [], path_to_root: [] })
      case '/api/changes': return json({ files: [{ file: 'app/example.py', state: 'modified' }], diff: '--- a/app/example.py\n+++ b/app/example.py\n@@ -1 +1,2 @@\n-x = 1\n+x = 2\n+y = 3\n' })
      case '/api/proposals': return json({ items: [], counts: { open: 0, stale: 0, accepted: 0, dropped: 0 } })
      case '/api/apply': return json({ applied: false, proposal_id: 'p9', message: 'held', gates: ['autosend'] }, 202)
      case '/api/proposal/accept': return json({ proposal: { id: 'p9' }, result: {} })
      case '/api/dispatch': return json(body.dry_run ? { cards: [{ node: 'settings', title: 'Settings screen', skip: null, parents: [] }], errors: [] } : { created: [{ node: 'settings', card: 'c-settings' }], errors: [] })
      case '/api/start': return json({ started: body.cards ?? [], skipped: [], errors: [] })
      case '/api/new/questions': return json(hasWho ? DEMO_QUESTIONS : { questions: DEMO_QUESTIONS.questions.map(({ prefill: _p, ...q }) => q) })
      case '/api/new/repos': return json([{ name: 'window-garden', path: '/home/user/projects/window-garden', last_commit_age: '2 days ago' }, { name: 'star-hop', path: '/home/user/projects/star-hop', last_commit_age: '3 weeks ago' }])
      case '/api/new': return json({ plan: 'Projects/Plant Tracker/Plan.md', job: 'demo-draft' })
      case '/api/new/demo-draft': return json({ state: 'ready', proposal: DEMO_DRAFT, error: null, seconds: 12 })
      case '/api/task/run': runStart = Date.now(); return json({ job: 'demo-run' })
      case '/api/task/run/demo-run': return json(Date.now() - runStart > 4000 ? { state: 'ready', finding_path: 'Projects/Window Garden/findings/widget.md', seconds: 4 } : { state: 'running', seconds: Math.round((Date.now() - runStart) / 1000) })
      case '/api/note': return hasWho ? new Response(DEMO_FINDING.replace(/\\n/g, '\n'), { headers: { 'Content-Type': 'text/plain' } }) : json({ detail: 'no' }, 404)
      case '/api/getting-started': return json({ steps: [], all_ok: true, dismissed: true, checked_at: Date.now() / 1000 })   // a fixture has no machine to check; without this the first-run panel opens on nothing
      case '/api/kanban': return json({ boards: ['garden', 'window-garden'], assignees: ['builder'] })
      default: return json({ ok: true, effects: { added: [], removed: [], status_changed: [], newly_ready: [], no_longer_ready: [], critical_before: [], critical_after: [], critical_weight: [0, 0], waves: [0, 0], new_checks: [], cleared_checks: [] }, diff: '', log: [], commit: null })
    }
  }
  ;(window as unknown as { EventSource: unknown }).EventSource = class { addEventListener() {} close() {} }
  // &hash=/plan/<path>/<node> opens a link the way Telegram would (a screen check's URL carries a query, not a hash)
  const h = q.get('hash'); if (h) history.replaceState(null, '', '#' + h)
  // &at=home leaves the hash alone, so the app opens where a cold start lands (Home on a phone)
  if (q.get('at') !== 'home' && !h && !location.hash.startsWith('#/plan/')) history.replaceState(null, '', '#/plan/' + encodeURI(sc.plans[0]?.path ?? ''))
}
