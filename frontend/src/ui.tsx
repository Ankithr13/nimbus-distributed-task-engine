import type { ReactNode } from 'react'
import { AlertCircle, Inbox, RefreshCw } from 'lucide-react'
import { Link } from 'react-router-dom'
import { ApiError, type Job, type Status } from './api'

export const statusLabels: Record<Status, string> = {
  ACCEPTED: 'Queued', RUNNING: 'Running', SUCCEEDED: 'Succeeded', FAILED: 'Failed',
}

export const statusColors: Record<Status, string> = {
  ACCEPTED: 'queued', RUNNING: 'running', SUCCEEDED: 'successful', FAILED: 'failed',
}

export const operationLabel = (operation: Job['operation']) => operation === 'csv_aggregate_v1' ? 'CSV aggregate' : 'CSV profile'
export const timeLabel = (value?: string) => value
  ? new Intl.DateTimeFormat(undefined, { dateStyle: 'medium', timeStyle: 'short' }).format(new Date(value)) : '—'
export const secondsLabel = (value: number) => {
  if (value < 60) return `${value.toLocaleString(undefined, { maximumFractionDigits: 1 })} s`
  return `${Math.floor(value / 60)}m ${Math.floor(value % 60)}s`
}
export const isTerminal = (job: Job) => job.status === 'SUCCEEDED' || job.status === 'FAILED'
export const isRetrying = (job: Job) => job.status === 'RUNNING' && job.lastFailure?.attempt === job.attemptCount
export const failureLabel = (code: string) => code.toLowerCase().replaceAll('_', ' ')

export function StatusBadge({ job }: { job: Job }) {
  return <span className={`status ${statusColors[job.status]}`} data-testid="job-status">
    <span aria-hidden="true" />{statusLabels[job.status]}
  </span>
}

export function PageTitle({ title, subtitle, action }: { title: string; subtitle: string; action?: ReactNode }) {
  return <header className="page-title"><div><h1>{title}</h1><p>{subtitle}</p></div>{action}</header>
}

export function Panel({ title, subtitle, action, children, className = '' }: {
  title: string; subtitle?: string; action?: ReactNode; children: ReactNode; className?: string
}) {
  return <section className={`panel ${className}`}>
    <header className="panel-head"><div><h2>{title}</h2>{subtitle && <p>{subtitle}</p>}</div>{action}</header>
    {children}
  </section>
}

export function Refresh({ onClick }: { onClick: () => void }) {
  return <button className="button secondary" type="button" onClick={onClick}><RefreshCw size={16} /> Refresh</button>
}

export function ErrorNotice({ error, stale = false }: { error: Error; stale?: boolean }) {
  return <div className="error" role="alert"><AlertCircle size={19} /><div>
    <strong>{stale ? 'Showing the last successful refresh' : 'Request failed'}</strong>
    <p>{error.message}</p>
    {error instanceof ApiError && error.requestId && <small>Request {error.requestId}</small>}
  </div></div>
}

export function Placeholder({ loading = false, children }: { loading?: boolean; children?: ReactNode }) {
  return <div className="placeholder" role="status">{!loading && <Inbox size={24} />}
    {loading ? 'Loading…' : children}
  </div>
}

export function JobTable({ jobs }: { jobs: Job[] }) {
  return <div className="table-scroll"><table>
    <thead><tr><th>Job ID</th><th>Operation</th><th>Status</th><th>Attempts</th><th>Submitted</th></tr></thead>
    <tbody>{jobs.map(job => <tr key={job.jobId}>
      <td><Link className="job-link" title={job.jobId} to={`/jobs/${job.jobId}`}>{job.jobId}</Link></td>
      <td>{operationLabel(job.operation)}</td>
      <td><StatusBadge job={job} />{isRetrying(job) && <span className="retry-inline">Retry pending</span>}</td>
      <td>{job.attemptCount}</td><td>{timeLabel(job.createdAt)}</td>
    </tr>)}</tbody>
  </table></div>
}
