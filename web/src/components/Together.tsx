import { useEffect, useState, type CSSProperties } from 'react'
import { Section } from './ui'
import {
  fetchBoard, handBackTask, startPolling, takeTask, togetherView,
  type BoardRow, type TogetherBoard, type TogetherView,
} from '../together'

// Rows are a flex line: the text column may shrink to nothing (min-width: 0) and the title and sub line
// break inside a long word (overflow-wrap: anywhere), so a 90-character title and a 39-character name
// on a 360 px wide column never push the button off the edge. The button itself never shrinks.
const rowStyle: CSSProperties = { display: 'flex', alignItems: 'center', gap: 8, padding: '5px 0', minWidth: 0 }
// `.list`'s negative side margin reaches into the section's padding; zero it here so the rows stay inside
// the section at every width (the phone media query trims that padding to 4 px).
const listStyle: CSSProperties = { margin: 0 }
const mainStyle: CSSProperties = { flex: '1 1 auto', minWidth: 0, display: 'flex', flexDirection: 'column', gap: 1 }
const titleStyle: CSSProperties = { fontSize: 14, fontWeight: 500, lineHeight: 1.35, overflowWrap: 'anywhere', minWidth: 0 }
const subStyle: CSSProperties = { display: 'block', overflowWrap: 'anywhere' }
const headStyle: CSSProperties = { minWidth: 0, overflowWrap: 'anywhere' }
const btnStyle: CSSProperties = { flex: 'none' }
const linkStyle: CSSProperties = { ...titleStyle, color: 'inherit' }

/** The panel from the board's data: the three groups in order (Yours, <name>'s, Free to take), then the
 *  short "Not from the plan" list when there is any. Presentational only, so a test can render the 360 px
 *  case with a fixed clock and no server. */
export function TogetherBoardView({ view, busy = '', error = '', onTake, onHandBack }: {
  view: TogetherView
  /** id of the task whose button is working, or '' */
  busy?: string
  /** the server's plain sentence when the last action was refused, or '' */
  error?: string
  onTake?: (id: string) => void
  onHandBack?: (id: string) => void
}) {
  const list = (rows: BoardRow[], testid: string) => (
    <ul className="list" style={listStyle} data-testid={testid}>
      {rows.map((r) => (
        <li key={r.id} style={rowStyle} data-testid={'together-row-' + r.id}>
          <div style={mainStyle}>
            <span style={titleStyle}>{r.title}</span>
            {r.sub && <span className="it-sub" style={subStyle} data-testid={'together-sub-' + r.id}>{r.sub}</span>}
          </div>
          {r.button && (
            <button type="button" className={'btn sm' + (r.action === 'take' ? ' primary' : '')} style={btnStyle}
              disabled={r.disabled || (!!busy && busy === r.id)} data-testid={'together-' + r.action + '-' + r.id}
              onClick={() => (r.action === 'take' ? onTake?.(r.id) : onHandBack?.(r.id))}>
              {busy === r.id ? (r.action === 'take' ? 'Taking…' : 'Handing back…') : r.button}
            </button>
          )}
        </li>
      ))}
    </ul>
  )
  return (
    <Section title={view.title} count={view.count}>
      <div data-testid="together-panel">
        {view.kept && <p className="hint warn" data-testid="together-kept">{view.kept.text}</p>}
        {view.offline && <p className="hint warn" role="status" data-testid="together-offline">{view.offlineLine}</p>}
        {error && <p className="hint warn" role="status" data-testid="together-error">{error}</p>}
        {view.groups.map((g) => (
          <div key={g.key} data-testid={'together-group-' + g.key}>
            <h3 className="need-grp" style={headStyle} data-testid={'together-head-' + g.key}>
              {g.title}<span className="count num">{g.rows.length}</span>
            </h3>
            {g.rows.length > 0
              ? list(g.rows, 'together-list-' + g.key)
              : <p className="hint" data-testid={'together-empty-' + g.key}>{g.empty}</p>}
          </div>
        ))}
        {view.outside.length > 0 && (
          <div data-testid="together-outside">
            <h3 className="need-grp" style={headStyle}>
              Not from the plan<span className="count num">{view.outside.length + view.outsideMore}</span>
            </h3>
            <ul className="list" style={listStyle}>
              {view.outside.map((o) => (
                <li key={o.key} style={rowStyle} data-testid="together-outside-row">
                  <div style={mainStyle}>
                    {o.url
                      ? <a href={o.url} target="_blank" rel="noreferrer" style={linkStyle}>{o.title}</a>
                      : <span style={titleStyle}>{o.title}</span>}
                    {o.sub && <span className="it-sub" style={subStyle}>{o.sub}</span>}
                  </div>
                </li>
              ))}
            </ul>
            {view.outsideMore > 0 && <p className="hint">and {view.outsideMore} more.</p>}
          </div>
        )}
      </div>
    </Section>
  )
}

/** At the top of Home for a shared plan: loads GET /api/together and shows the panel. Nothing appears for
 *  a plan that isn't shared (`{shared: false}`) or before the answer is in. `stamp` (the plan's
 *  `generated`) reloads it when the plan changes; it also asks again every 30 s while the page is visible,
 *  because GitHub coming back or going away is not in the plan's stamp, and reloads itself after an action,
 *  so the panel never shows a task as free after someone took it. */
export function TogetherPanel({ path, stamp, onChanged }: { path: string; stamp?: number; onChanged?: () => void }) {
  const [state, setState] = useState<{ path: string; board: TogetherBoard } | null>(null)
  const [busy, setBusy] = useState('')
  const [error, setError] = useState('')
  const [, tick] = useState(0)
  useEffect(() => {
    let live = true
    setError('')
    const load = () => {
      fetchBoard(path).then((b) => { if (live) setState({ path, board: b }) }).catch(() => { /* stay as we were */ })
    }
    load()
    // "held 12 min" should move on, and the offline notice should clear, while the page stays open
    const stop = startPolling(load, () => document.visibilityState === 'visible', () => tick((x) => x + 1))
    return () => { live = false; stop() }
  }, [path, stamp])
  if (!state || state.path !== path) return null
  const view = togetherView(state.board, Date.now() / 1000)
  if (!view) return null
  const act = async (kind: 'take' | 'hand-back', id: string) => {
    setBusy(id); setError('')
    try {
      if (kind === 'take') await takeTask(path, id)
      else await handBackTask(path, id)
      const b = await fetchBoard(path).catch(() => state.board)
      setState({ path, board: b })
      onChanged?.()
    } catch (e) {
      setError((e as Error).message || 'The server did not answer.')
      const b = await fetchBoard(path).catch(() => state.board)
      setState({ path, board: b })
    }
    setBusy('')
  }
  return <TogetherBoardView view={view} busy={busy} error={error}
    onTake={(id) => void act('take', id)} onHandBack={(id) => void act('hand-back', id)} />
}
