import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import './styles.css'
import './who.css'
import './getting-started.css'
import App from './App'
import ErrorBoundary from './components/ErrorBoundary'
import { warmUp } from './layout'
import UpdateBar from './components/UpdateBar'
import { applyTheme } from './components/ThemeMenu'

applyTheme()

warmUp()

async function boot() {
  // dev only (vite dev, or a build made with VITE_FIXTURES=1): ?fixture=factory shows synthetic factory data
  // without a backend (see src/fixture.ts). A normal build never reaches this branch.
  const fx = import.meta.env.DEV || import.meta.env.VITE_FIXTURES ? new URLSearchParams(location.search).get('fixture') : null
  if (fx) await (await import('./fixture')).installFixture(fx)
  createRoot(document.getElementById('root')!).render(<StrictMode><ErrorBoundary><App /></ErrorBoundary><UpdateBar /></StrictMode>)
}
void boot()
