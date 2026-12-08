import { useSyncExternalStore } from 'react'

/**
 * The agent you talk to from plangraph. Configured on the server (agent.yaml); the UI only knows its name and
 * whether the chat is open to this browser. Any button can open the chat with a message ready to send.
 */
export interface AgentInfo { enabled: boolean; allowed: boolean; name: string }

type Draft = { text: string; node?: string; send?: boolean } | null
let info: AgentInfo = { enabled: false, allowed: false, name: 'Agent' }
let open = false
let draft: Draft = null
let newPlan: string | null = null   // id of the chat thread that is not about any plan yet
const subs = new Set<() => void>()
let snap: { info: AgentInfo; open: boolean; draft: Draft; newPlan: string | null } = { info, open, draft, newPlan }
const refresh = () => { snap = { info, open, draft, newPlan }; subs.forEach((f) => f()) }

export async function loadAgent() {
  try {
    const r = await fetch('/api/agent')
    if (r.ok && /json/.test(r.headers.get('content-type') ?? '')) { info = await r.json(); refresh() }
  } catch { /* older server: no chat */ }
}

export const useAgent = () => useSyncExternalStore((f) => { subs.add(f); return () => { subs.delete(f) } }, () => snap)
export const agentName = () => info.name
/** The header chat button: 'Ask <name>' when a name is configured, plain 'Chat' when there is none. */
export const chatButtonLabel = () => {
  const n = (info.name || '').trim()
  return n && n.toLowerCase() !== 'agent' ? `Ask ${n}` : 'Chat'
}
export const chatReady = () => info.enabled && info.allowed

/** Open the chat. With text: put it in the box, and send it straight away when send is set. */
export function ask(text?: string, node?: string, send = false) {
  open = true; newPlan = null
  if (text) draft = { text, node, send }
  refresh()
}
export function toggleChat() { open = !open; newPlan = null; refresh() }
export function closeChat() { open = false; newPlan = null; refresh() }
export function takeDraft(): Draft { const d = draft; draft = null; snap = { info, open, draft, newPlan }; return d }
/** Open the chat outside any plan, on a fresh thread: the agent writes the plan and plangraph switches to it. */
export function startPlan() { open = true; draft = null; newPlan = 'new:' + crypto.randomUUID(); refresh() }
/** The new plan exists: the chat carries on as that plan's thread. */
export function planStarted() { newPlan = null; refresh() }

export const prompts = {
  node: (title: string) => `Look at “${title}”. What does it need before a worker can take it? Make the changes if they're clear.`,
  plan: () => `Go over this plan: what's ready, what's stuck, and what you'd change.`,
  split: (title: string) => `Break “${title}” down into tasks one worker can finish in a sitting.`,
  explain: (title: string, why: string) =>
    `“${title}” is waiting on me${why ? `: ${why}` : ''}. I can't judge the technical side. Look at its checks, the review and the code, tell me in plain words what happened, and fix it if it's yours to fix.`,
  brief: (title: string) => `Work on “${title}” yourself, following its brief, and tell me when it's done.`,
}
