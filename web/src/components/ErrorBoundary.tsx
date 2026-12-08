import { Component, type ReactNode } from 'react'

/** A render fault in one screen used to blank the whole app (a list-shaped field read as a string).
 *  This keeps the page up, says what went wrong in plain words, and offers a way back. */
export default class ErrorBoundary extends Component<{ children: ReactNode }, { err: Error | null }> {
  state: { err: Error | null } = { err: null }
  static getDerivedStateFromError(err: Error) { return { err } }
  componentDidCatch(err: Error) { console.error('plangraph screen fault:', err) }
  render() {
    if (!this.state.err) return this.props.children
    const back = () => { const h = location.hash.split('/').slice(0, -1).join('/'); this.setState({ err: null }); location.hash = h || '#/' }
    return (
      <div className="crash" role="alert" data-testid="crash">
        <h2>This screen hit a fault</h2>
        <p>Nothing was lost: your plan is saved. The screen could not draw this part.</p>
        <p className="hint mono">{this.state.err.message}</p>
        <div className="row gap">
          <button className="btn primary" onClick={back}>Go back</button>
          <button className="btn" onClick={() => location.reload()}>Reload</button>
        </div>
      </div>
    )
  }
}
