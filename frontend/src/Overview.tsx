import { useCallback } from 'react'
import { Activity, AlertTriangle, CheckCircle2, Clock3, Cloud, Layers, ListTodo, XCircle } from 'lucide-react'
import { Bar, BarChart, CartesianGrid, ResponsiveContainer, Tooltip, XAxis, YAxis } from 'recharts'
import { Link } from 'react-router-dom'
import type { Client, JobPage, Monitoring, QueueDepth } from './api'
import { usePoll } from './poll'
import { ErrorNotice, JobTable, PageTitle, Panel, Placeholder, Refresh, secondsLabel, timeLabel } from './ui'

const number = (value: number | null | undefined) => value == null ? '—' : value.toLocaleString()

const counters = [
  { title: 'Submitted', state: 'total', icon: Layers, tone: 'teal' },
  { title: 'Succeeded', state: 'SUCCEEDED', icon: CheckCircle2, tone: 'green' },
  { title: 'Running', state: 'RUNNING', icon: Activity, tone: 'blue' },
  { title: 'Queued', state: 'ACCEPTED', icon: Clock3, tone: 'amber' },
  { title: 'Failed', state: 'FAILED', icon: XCircle, tone: 'red' },
] as const

function activity(page: JobPage | null) {
  const counts = { total: 0, SUCCEEDED: 0, RUNNING: 0, ACCEPTED: 0, FAILED: 0 }
  const now = page ? Date.parse(page.asOf) : 0
  const duration = 5 * 60_000
  const start = now - 6 * duration + 1
  const bins = Array.from({ length: 6 }, (_, index) => ({
    time: new Intl.DateTimeFormat(undefined, { hour: 'numeric', minute: '2-digit' }).format(start + index * duration),
    succeeded: 0, failed: 0,
  }))
  const latencies: number[] = []
  let retries = 0
  let exhausted = 0

  for (const job of page?.items ?? []) {
    counts.total += 1
    counts[job.status] += 1
    retries += Math.max(0, job.attemptCount - 1)
    if (job.error?.code === 'RETRIES_EXHAUSTED') exhausted += 1
    if (!job.finishedAt) continue
    const finished = Date.parse(job.finishedAt)
    if (finished < start || finished > now) continue
    const index = Math.floor((finished - start) / duration)
    if (job.status === 'SUCCEEDED') bins[index].succeeded += 1
    if (job.status === 'FAILED') bins[index].failed += 1
    latencies.push((finished - Date.parse(job.createdAt)) / 1000)
  }

  latencies.sort((left, right) => left - right)
  return { counts, bins, retries, exhausted, completions: latencies.length,
    percentile: (quantile: number) => latencies[Math.ceil(quantile * latencies.length) - 1] }
}

function useQueueMetrics(client: Client) {
  const load = useCallback((signal: AbortSignal) => client.monitoring(signal), [client])
  return usePoll(load, 30_000)
}

function QueueSummary({ queue, title }: { queue: QueueDepth | null | undefined; title: string }) {
  return <div className="queue-summary">
    <h3>{title}</h3>
    <dl className="queue-grid">
      <div><dt>Visible</dt><dd>{number(queue?.visible)}</dd></div>
      <div><dt>In flight</dt><dd>{number(queue?.inFlight)}</dd></div>
      <div><dt>Delayed</dt><dd>{number(queue?.delayed)}</dd></div>
    </dl>
  </div>
}

function QueuePanel({ metrics, error, loading, refresh }: {
  metrics: Monitoring | null; error: Error | null; loading: boolean; refresh?: () => void
}) {
  return <Panel title="Message queues" subtitle="Approximate SQS counts across the stack"
    action={refresh && <Refresh onClick={refresh} />}>
    {error && <ErrorNotice error={error} stale={metrics !== null} />}
    {loading && !metrics ? <Placeholder loading /> : <div className="queue-body">
      <QueueSummary queue={metrics?.work} title="Work queue" />
      <QueueSummary queue={metrics?.deadLetter} title="Dead-letter queue" />
      <p className="panel-note">{metrics ? `Observed ${timeLabel(metrics.observedAt)}. ` : ''}
        A dash marks an unavailable count. DLQ messages can include duplicate deliveries.
      </p>
    </div>}
  </Panel>
}

export function Overview({ client }: { client: Client }) {
  const load = useCallback((signal: AbortSignal) => client.jobs(100, signal), [client])
  const sample = usePoll(load, 15_000)
  const monitor = useQueueMetrics(client)
  const stats = activity(sample.data)
  const bothQueues = monitor.data && [monitor.data.work, monitor.data.deadLetter].every(queue => queue?.visible != null)
  return <>
    <PageTitle title="Overview" subtitle="Job activity and queue health" action={<Refresh onClick={() => {
      sample.refresh()
      monitor.refresh()
    }} />} />
    {sample.error && <ErrorNotice error={sample.error} stale={sample.data !== null} />}
    <div className="scope-line">
      <span>Latest {sample.data?.nextCursor ? '100' : 'up to 100'} retained jobs for this identity</span>
      {sample.data && <time dateTime={sample.data.asOf}>Updated {timeLabel(sample.data.asOf)}</time>}
    </div>
    <section className="metric-grid" aria-label="Job counts">
      {counters.map(({ title, state, icon: Icon, tone }) => <div className="metric-card" key={state}>
        <div className={`metric-icon ${tone}`}><Icon size={20} /></div>
        <p>{title}</p><strong>{number(sample.data ? stats.counts[state] : null)}</strong>
      </div>)}
    </section>

    <div className="overview-columns">
      <Panel title="Completion activity" subtitle="Latest job sample · 30 minutes · 5-minute buckets" className="chart-panel">
        {sample.data ? <>
          <div className="chart-summary">
            <div><strong>{stats.completions}</strong><span> completed</span></div>
            <div><strong>{(stats.completions / 30).toFixed(2)}</strong><span> jobs/min</span></div>
          </div>
          <div className="chart" role="img" aria-label={`${stats.completions} sampled jobs completed in 30 minutes`}>
            <ResponsiveContainer width="100%" height={205}>
              <BarChart data={stats.bins} margin={{ left: -12, right: 12, top: 8, bottom: 0 }} barSize={22}>
                <CartesianGrid stroke="#e7edf1" vertical={false} />
                <XAxis dataKey="time" tick={{ fill: '#526676', fontSize: 12 }} tickLine={false} axisLine={false} />
                <YAxis allowDecimals={false} tick={{ fill: '#526676', fontSize: 12 }} tickLine={false} axisLine={false} domain={[0, 'auto']} />
                <Tooltip cursor={{ fill: '#e8f4f2' }} />
                <Bar dataKey="succeeded" name="Succeeded" fill="#16847b" stackId="completion" isAnimationActive={false} />
                <Bar dataKey="failed" name="Failed" fill="#c75562" stackId="completion" isAnimationActive={false} />
              </BarChart>
            </ResponsiveContainer>
          </div>
          <div className="chart-legend"><span><i />Succeeded</span><span><i />Failed</span></div>
        </> : <Placeholder loading={sample.loading}>Completion activity is unavailable.</Placeholder>}
      </Panel>

      <Panel title="Service signals" subtitle="Latest API observations">
        <div className="signal-list">
          <div><Cloud size={19} /><span>Nimbus API</span><strong className={sample.error ? 'signal-warn' : 'signal-good'}>
            {sample.error ? 'Refresh failed' : sample.data ? 'Responding' : 'Checking'}
          </strong></div>
          <div><ListTodo size={19} /><span>Queue metrics</span><strong className={bothQueues && !monitor.error ? 'signal-good' : 'signal-warn'}>
            {monitor.error ? 'Refresh failed' : bothQueues ? 'Available' : monitor.loading ? 'Checking' : 'Unavailable'}
          </strong></div>
          <div><AlertTriangle size={19} /><span>DLQ visible</span><strong>{number(monitor.data?.deadLetter?.visible)}</strong></div>
        </div>
        <div className="latency">
          <h3>Completion latency</h3><p>Submission to terminal status · last 30 minutes</p>
          <dl><div><dt>p50</dt><dd>{stats.completions ? secondsLabel(stats.percentile(.5)) : '—'}</dd></div>
            <div><dt>p95</dt><dd>{stats.completions ? secondsLabel(stats.percentile(.95)) : '—'}</dd></div></dl>
        </div>
      </Panel>
    </div>

    <Panel title="Recent jobs" subtitle={`Latest sample · ${sample.data ? stats.retries : '—'} retries · ${sample.data ? stats.exhausted : '—'} retry-exhausted jobs`}
      action={<Link className="button secondary" to="/jobs">View job history</Link>}>
      {sample.data?.items.length ? <JobTable jobs={sample.data.items.slice(0, 6)} />
        : <Placeholder loading={sample.loading}>{sample.data ? 'No jobs have been submitted for this identity.' : 'Job activity is unavailable.'}</Placeholder>}
    </Panel>
  </>
}

export function SystemMonitoring({ client }: { client: Client }) {
  const load = useCallback((signal: AbortSignal) => client.jobs(100, signal), [client])
  const sample = usePoll(load, 30_000)
  const monitor = useQueueMetrics(client)
  const stats = activity(sample.data)
  return <>
    <PageTitle title="Monitoring" subtitle="Queue occupancy and processing outcomes" />
    <QueuePanel metrics={monitor.data} error={monitor.error} loading={monitor.loading} refresh={monitor.refresh} />
    <Panel title="Processing statistics" subtitle="Latest 100 retained jobs for this identity">
      {sample.error && <ErrorNotice error={sample.error} stale={sample.data !== null} />}
      {sample.loading ? <Placeholder loading /> : <dl className="monitor-stats">
        <div><dt>Extra work attempts</dt><dd>{number(sample.data ? stats.retries : null)}</dd></div>
        <div><dt>Failed jobs</dt><dd>{number(sample.data ? stats.counts.FAILED : null)}</dd></div>
        <div><dt>Retry-exhausted jobs</dt><dd>{number(sample.data ? stats.exhausted : null)}</dd></div>
        <div><dt>Completions in 30 min</dt><dd>{number(sample.data ? stats.completions : null)}</dd></div>
      </dl>}
    </Panel>
  </>
}
