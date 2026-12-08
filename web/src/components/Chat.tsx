import { useEffect, useRef, useState } from 'react'
import { motion } from 'motion/react'
import { ArrowUp, Square, Trash2, X } from 'lucide-react'
import Markdown from './Markdown'
import { closeChat, takeDraft, useAgent } from '../hermes'
import type { Index } from '../graph'
import { jsonHeaders } from '../api'

interface Step { tool?: string; text?: string; ok?: boolean }
interface Msg { role: 'you' | 'agent'; text: string; ts: number; node?: string | null; error?: string | null; steps?: Step[]; secs?: number; edits?: Edit[] }
interface Edit { rev: string; what: string; reason?: string }
interface Prompt { prompt_id: string; kind: 'approval' | 'clarify'; command?: string | null; question?: string | null; description?: string | null; choices: string[] }
interface Thread { messages: Msg[]; running: { started: number; steps: Step[]; text?: string; prompts?: Prompt[] } | null; plan?: string | null }

const post = (url: string, body: unknown) => fetch(url, { method: 'POST', headers: jsonHeaders(), body: JSON.stringify(body) })

/** Talk to the configured agent about this plan, without leaving plangraph. One thread per plan, kept on the server.
 *  A path like `new:<id>` is a thread outside any plan: when the agent has written the plan, onPlan gets its path. */
export default function Chat({ path, ix, selected, onChanged, onPlan }: { path: string; ix: Index | null; selected: string | null; onChanged: () => void; onPlan: (p: string) => void }) {
  const { info, draft } = useAgent()
  const [t, setT] = useState<Thread>({ messages: [], running: null })
  const [text, setText] = useState('')
  const [about, setAbout] = useState<string | null>(null)
  const [err, setErr] = useState<string | null>(null)
  const [now, setNow] = useState(Date.now() / 1000)
  const log = useRef<HTMLDivElement>(null)
  const box = useRef<HTMLTextAreaElement>(null)
  const wasRunning = useRef(false)
  const name = info.name
  const fresh = path.startsWith('new:')

  const load = async () => {
    const r = await fetch('/api/chat?' + new URLSearchParams({ path }))
    if (r.ok) setT(await r.json())
  }
  useEffect(() => { setT({ messages: [], running: null }); void load() }, [path])
  useEffect(() => { if (fresh && t.plan && !t.running) onPlan(t.plan) }, [t.plan, t.running, fresh])
  // poll while it works; when it finishes, refresh the plan (it may have edited it)
  useEffect(() => {
    if (!t.running) { if (wasRunning.current) { wasRunning.current = false; onChanged() } return }
    wasRunning.current = true
    const a = setInterval(() => void load(), 600), b = setInterval(() => setNow(Date.now() / 1000), 1000)
    return () => { clearInterval(a); clearInterval(b) }
  }, [!!t.running, path])
  const pinned = useRef(true)
  useEffect(() => {
    const el = log.current
    if (!el) return
    const onScroll = () => { pinned.current = el.scrollHeight - el.scrollTop - el.clientHeight < 24 }
    const mo = new MutationObserver(() => { if (pinned.current) el.scrollTop = el.scrollHeight })
    mo.observe(el, { childList: true, subtree: true, characterData: true })
    el.addEventListener('scroll', onScroll, { passive: true })
    el.scrollTop = el.scrollHeight
    return () => { mo.disconnect(); el.removeEventListener('scroll', onScroll) }
  }, [])

  const send = async (msg: string, node: string | null) => {
    const m = msg.trim()
    if (!m || t.running) return
    setErr(null)
    const r = await post('/api/chat', { path, text: m, node: fresh ? null : node })
    if (!r.ok) { setErr((await r.json().catch(() => ({}))).detail ?? 'Could not send'); return }
    setText(''); setAbout(null); setT(await r.json())
  }
  // a button elsewhere opened the chat with something to say
  useEffect(() => {
    if (!draft) return
    const d = takeDraft()
    if (!d) return
    if (d.send) void send(d.text, d.node ?? null)
    else { setText(d.text); setAbout(d.node ?? null); setTimeout(() => box.current?.focus(), 50) }
  }, [draft])

  const node = fresh ? null : about ?? selected
  const empty = !t.messages.length && !t.running
  return (
    <motion.aside className="chat" initial={{ x: 24, opacity: 0 }} animate={{ x: 0, opacity: 1 }} transition={{ duration: 0.16 }} data-testid="chat">
      <header className="ct-head">
        <b>{name}</b><span className="dim">{fresh ? '' : path ? 'about this plan' : 'new plans and anything else'}</span>
        <span className="grow" />
        {t.messages.length > 0 && !t.running && <button className="tool" title="Start a fresh conversation" aria-label="Clear"
          onClick={async () => { await post('/api/chat/clear', { path }); void load() }}><Trash2 size={13} /></button>}
        <button className="tool" onClick={closeChat} aria-label="Close" data-testid="chat-close"><X size={15} /></button>
      </header>
      <div className="ct-log" ref={log}>
        {empty && !fresh && (
          <div className="ct-empty">
            <p>Ask {name} anything about {path ? 'this plan' : 'your plans'}: what something means, what to do next, or to change it for you. Changes show up here by themselves.</p>
            <div className="ct-sugg">
              {(path
                ? ['What\u2019s happening right now?', 'What should I look at next?', 'Add a task: ']
                : ['Start a new plan for ', 'What plans do I have going?']).map((s) => (
                <button key={s} className="btn sm ghost" onClick={() => { if (s.endsWith(' ')) { setText(s); box.current?.focus() } else void send(s, null) }}>{s.trim()}</button>
              ))}
            </div>
          </div>
        )}
        {t.messages.map((m, i) => (
          <div key={i} className={'ct-m ' + (m.role === 'you' ? 'me' : 'them')} data-testid={'chat-' + m.role}>
            {m.role === 'you' && m.node && ix?.by.has(m.node) && <span className="ct-about">about “{ix.title(m.node)}”</span>}
            {m.role === 'agent' && (m.steps?.length ?? 0) > 0 && (
              <details className="ct-steps"><summary>{m.steps!.length} step{m.steps!.length === 1 ? '' : 's'}{m.secs ? ` · ${m.secs < 60 ? m.secs + 's' : Math.round(m.secs / 60) + ' min'}` : ''}</summary>
                <ul>{m.steps!.map((s, j) => <li key={j} className={s.ok === false ? 'bad' : ''}><b>{s.tool}</b> <span className="mono">{s.text}</span></li>)}</ul></details>
            )}
            {m.error ? <p className="ct-err">{name} couldn't answer: {m.error}</p> : m.role === 'agent' ? <Markdown text={m.text} /> : <p>{m.text}</p>}
            {m.role === 'agent' && (m.edits?.length ?? 0) > 0 && <Edits edits={m.edits!} path={path} />}
          </div>
        ))}
        {t.running && (
          <div className="ct-m them working" data-testid="chat-working">
            {t.running.steps.slice(-4).map((s, j) => <div key={j} className={'ct-step mono' + (s.ok === false ? ' bad' : '')}><b>{s.tool}</b> {s.text}</div>)}
            {(t.running.prompts ?? []).map((q) => <AskCard key={q.prompt_id} q={q} path={path} onDone={() => void load()} />)}
            {t.running.text
              ? <div data-testid="chat-live"><Markdown text={t.running.text} /></div>
              : <span className="dim"><span className="ct-dots" aria-hidden><i /><i /><i /></span> {(t.running.prompts ?? []).length ? 'waiting for you' : t.running.steps.length ? 'working' : 'thinking'} · {Math.max(0, Math.round(now - t.running.started))}s</span>}
          </div>
        )}
      </div>
      <form className="ct-form" onSubmit={(e) => { e.preventDefault(); void send(text, node) }}>
        {node && ix?.by.has(node) && <span className="ct-ctx">about <b>{ix.title(node)}</b>{about && <button type="button" className="link" onClick={() => setAbout(null)}>×</button>}</span>}
        {err && <p className="ct-err">{err}</p>}
        <div className="ct-row">
          <textarea ref={box} rows={2} autoFocus={fresh} value={text} onChange={(e) => setText(e.target.value)} placeholder={fresh ? 'Describe what you want to build' : `Message ${name}`} data-testid="chat-input"
            onKeyDown={(e) => { if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); void send(text, node) } }} />
          {t.running
            ? <button type="button" className="btn sm" onClick={() => void post('/api/chat/stop', { path })} title="Stop"><Square size={12} /></button>
            : <button type="submit" className="btn primary sm" disabled={!text.trim()} aria-label="Send" data-testid="chat-send"><ArrowUp size={14} /></button>}
        </div>
      </form>
    </motion.aside>
  )
}

const CHOICE_LABEL: Record<string, string> = { once: 'Allow once', session: 'Allow for this chat', always: 'Always allow', deny: 'Don\u2019t' }

/** The agent stopped mid-reply to ask something: answer it here instead of in Hermes. */
function AskCard({ q, path, onDone }: { q: Prompt; path: string; onDone: () => void }) {
  const [text, setText] = useState('')
  const [busy, setBusy] = useState(false)
  const go = async (body: { choice?: string; text?: string }) => {
    setBusy(true)
    try { await post('/api/chat/answer', { path, prompt_id: q.prompt_id, ...body }) } finally { setBusy(false); onDone() }
  }
  const approval = q.kind === 'approval'
  return (
    <div className="ct-ask" data-testid="chat-ask">
      <div className="ct-ask-q">{approval ? 'It wants to run this. OK?' : q.question}</div>
      {approval && q.description && <div className="dim">{q.description}</div>}
      {approval && q.command && <pre className="mono ct-ask-cmd">{q.command}</pre>}
      <div className="ct-ask-row">
        {(approval ? q.choices : q.choices ?? []).map((c) =>
          <button key={c} type="button" className={'btn sm' + (c === 'deny' ? '' : ' primary')} disabled={busy}
            data-testid="chat-ask-choice" onClick={() => void go({ choice: c })}>{approval ? (CHOICE_LABEL[c] ?? c) : c}</button>)}
      </div>
      {!approval && (
        <form className="ct-ask-row" onSubmit={(e) => { e.preventDefault(); if (text.trim()) void go({ text: text.trim() }) }}>
          <input className="input" value={text} onChange={(e) => setText(e.target.value)} placeholder="Or type an answer" data-testid="chat-ask-input" />
          <button className="btn sm" disabled={busy || !text.trim()}>Answer</button>
        </form>
      )}
    </div>
  )
}

/** What the agent changed in the plan during this reply, each with its own Undo. */
function Edits({ edits, path }: { edits: Edit[]; path: string }) {
  const [undone, setUndone] = useState<Record<string, 'busy' | 'done' | string>>({})
  const undo = async (rev: string) => {
    setUndone((u) => ({ ...u, [rev]: 'busy' }))
    const r = await post('/api/apply', { path, ops: [{ op: 'undo', rev }], dry_run: false })
    const j = await r.json().catch(() => ({}))
    setUndone((u) => ({ ...u, [rev]: r.status === 200 && !j.error && j.applied !== false ? 'done' : j.applied === false ? 'held for review (see Proposals)' : String(j.error || j.detail || 'could not undo') }))
  }
  return (
    <div className="ct-edits" data-testid="chat-edits">
      <div className="dim">Changed in the plan:</div>
      {edits.map((e) => (
        <div key={e.rev} className="ct-edit">
          <span title={e.reason}>{e.what}</span>
          {undone[e.rev] === 'done' ? <span className="dim">undone</span>
            : <button type="button" className="btn sm" disabled={undone[e.rev] === 'busy'} data-testid="chat-undo" onClick={() => void undo(e.rev)}>Undo</button>}
          {undone[e.rev] && !['busy', 'done'].includes(undone[e.rev]) && <span className="ct-err">{undone[e.rev]}</span>}
        </div>
      ))}
    </div>
  )
}
