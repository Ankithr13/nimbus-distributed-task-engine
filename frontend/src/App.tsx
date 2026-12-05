import { lazy, Suspense, useMemo, useState, type FormEvent } from 'react'
import { Activity, Cloud, LayoutDashboard, List, LogOut, Plus, Upload } from 'lucide-react'
import { Link, NavLink, Navigate, Route, Routes } from 'react-router-dom'
import { apiClient, environmentLabel } from './api'
import { JobDetails, JobHistory } from './Jobs'
import { SubmitJob } from './Submit'
import { ErrorNotice, Placeholder } from './ui'

const Overview = lazy(() => import('./Overview').then(module => ({ default: module.Overview })))
const SystemMonitoring = lazy(() => import('./Overview').then(module => ({ default: module.SystemMonitoring })))

function Logo() {
  return <div className="brand"><span className="brand-icon"><Cloud size={25} strokeWidth={2.3} /></span>
    <div><strong>Nimbus</strong><span>Operations Console</span></div>
  </div>
}

function Login({ connect }: { connect: (token: string) => void }) {
  const [value, setValue] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<Error | null>(null)

  async function signIn(event: FormEvent) {
    event.preventDefault()
    const token = value.trim().replace(/^Bearer\s+/i, '')
    if (busy || !token) return
    setBusy(true)
    setError(null)
    try {
      await apiClient(token).jobs(1)
      connect(token)
    } catch (failure) {
      setError(failure instanceof Error ? failure : new Error('Unable to connect.'))
    } finally {
      setBusy(false)
    }
  }

  return <main className="login-view"><section className="login-card">
    <Logo />
    <h1>Connect to Nimbus</h1>
    <p>Enter the bearer token for the {environmentLabel.toLowerCase()}.</p>
    <form onSubmit={signIn}>
      <label className="field">Access token<input required type="password" autoComplete="off" spellCheck={false}
        value={value} onChange={event => setValue(event.target.value)} /></label>
      {error && <ErrorNotice error={error} />}
      <button className="button primary" disabled={busy} type="submit">{busy ? 'Connecting…' : 'Connect'}</button>
    </form>
  </section></main>
}

const pages = [
  { path: '/', label: 'Overview', icon: LayoutDashboard },
  { path: '/jobs', label: 'Job history', icon: List },
  { path: '/submit', label: 'Submit job', icon: Upload },
  { path: '/monitoring', label: 'Monitoring', icon: Activity },
] as const

export default function App() {
  const [token, setToken] = useState('')
  const client = useMemo(() => apiClient(token), [token])
  if (!token) return <Login connect={setToken} />

  return <div className="app">
    <a className="skip-link" href="#main">Skip to content</a>
    <aside className="sidebar">
      <Link to="/" className="brand-link" aria-label="Nimbus overview"><Logo /></Link>
      <nav aria-label="Main navigation">
        {pages.map(({ path, label, icon: Icon }) => <NavLink key={path} to={path} end={path === '/'}>
          <Icon size={19} /><span>{label}</span>
        </NavLink>)}
      </nav>
      <button className="disconnect" onClick={() => setToken('')}><LogOut size={17} /> End session</button>
    </aside>
    <div className="workspace">
      <header className="topbar">
        <span className="environment"><Cloud size={17} /> {environmentLabel}</span>
        <Link className="button primary" to="/submit"><Plus size={18} /> New job</Link>
      </header>
      <main id="main" className="content">
        <Suspense fallback={<Placeholder loading />}><Routes>
          <Route path="/" element={<Overview client={client} />} />
          <Route path="/jobs" element={<JobHistory client={client} />} />
          <Route path="/jobs/:jobId" element={<JobDetails client={client} />} />
          <Route path="/submit" element={<SubmitJob client={client} />} />
          <Route path="/monitoring" element={<SystemMonitoring client={client} />} />
          <Route path="*" element={<Navigate to="/" replace />} />
        </Routes></Suspense>
      </main>
    </div>
  </div>
}
