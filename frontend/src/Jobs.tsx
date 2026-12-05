import { useCallback, useState, type FormEvent } from 'react'
import { ChevronDown, Download, Search } from 'lucide-react'
import { Link, useNavigate, useParams } from 'react-router-dom'
import { UUID, type Client, type Job, type Status } from './api'
import { usePoll } from './poll'
import { ErrorNotice, JobTable, PageTitle, Panel, Placeholder, Refresh, StatusBadge, failureLabel,
  isRetrying, isTerminal, operationLabel, secondsLabel, statusLabels, timeLabel } from './ui'

export function JobHistory({ client }: { client: Client }) {
  const [filter, setFilter] = useState<Status | ''>('')
  const [cursors, setCursors] = useState<string[]>([])
  const [search, setSearch] = useState('')
  const [searchError, setSearchError] = useState('')
  const navigate = useNavigate()
  const cursor = cursors.at(-1)
  const load = useCallback((signal: AbortSignal) => client.jobs(20, signal, filter || undefined, cursor), [client, filter, cursor])
  const page = usePoll(load, 12_000)

  function find(event: FormEvent) {
    event.preventDefault()
    const id = search.trim().toLowerCase()
    if (!UUID.test(id)) {
      setSearchError('Enter a complete job ID.')
      return
    }
    navigate(`/jobs/${id}`)
  }

  return <>
    <PageTitle title="Job history" subtitle="Browse retained jobs or open a job by its ID" />
    <Panel title="Jobs" subtitle="Newest submissions first" action={<Refresh onClick={page.refresh} />}>
      <div className="history-controls">
        <form className="search-form" onSubmit={find}>
          <div className="search-input"><Search size={17} /><input aria-label="Search by job ID" placeholder="Search by job ID"
            value={search} onChange={event => { setSearch(event.target.value); setSearchError('') }} /></div>
          <button className="button secondary" type="submit">Find job</button>
        </form>
        <label className="status-filter">Status
          <span className="select-wrap"><select value={filter} onChange={event => {
            setFilter(event.target.value as Status | '')
            setCursors([])
          }}>
            <option value="">All statuses</option>
            {Object.entries(statusLabels).map(([key, name]) => <option key={key} value={key}>{name}</option>)}
          </select><ChevronDown size={16} /></span>
        </label>
      </div>
      {searchError && <p className="field-error" role="alert">{searchError}</p>}
      {page.error && <ErrorNotice error={page.error} stale={page.data !== null} />}
      {page.data?.items.length ? <JobTable jobs={page.data.items} /> : <Placeholder loading={page.loading}>
        {page.data?.nextCursor ? 'No matching jobs on this page. Continue to the next page.'
          : page.data ? 'No jobs match this view.' : 'Job history is unavailable.'}
      </Placeholder>}
      <footer className="pagination">
        <span>Page {cursors.length + 1}{page.data ? ` · ${page.data.items.length} shown` : ''}</span>
        <div><button className="button secondary" disabled={!cursors.length} onClick={() => setCursors(previous => previous.slice(0, -1))}>Previous</button>
          <button className="button secondary" disabled={!page.data?.nextCursor}
            onClick={() => { if (page.data?.nextCursor) setCursors([...cursors, page.data.nextCursor]) }}>Next</button></div>
      </footer>
    </Panel>
  </>
}

function AttemptTimeline({ job }: { job: Job }) {
  const entries = [
    { label: 'Submitted', at: job.createdAt },
    ...(job.firstClaimAt ? [{ label: 'First claimed', at: job.firstClaimAt }] : []),
    ...(job.lastFailure ? [{ label: `Attempt ${job.lastFailure.attempt} · ${failureLabel(job.lastFailure.code)}`, at: job.lastFailure.at }] : []),
    ...(job.finishedAt ? [{ label: statusLabels[job.status], at: job.finishedAt }] : []),
  ]
  return <ol className="timeline">{entries.map(event => <li key={event.label}>
    <span>{event.label}</span><time dateTime={event.at}>{timeLabel(event.at)}</time>
  </li>)}</ol>
}

const once = () => true

function Results({ client, id }: { client: Client; id: string }) {
  const load = useCallback((signal: AbortSignal) => client.result(id, signal), [client, id])
  const { data, loading, error, refresh } = usePoll(load, 8_000, once)
  const result = data?.result

  function download() {
    if (!result) return
    const uri = URL.createObjectURL(new Blob([JSON.stringify(result, null, 2) + '\n'], { type: 'application/json' }))
    const anchor = document.createElement('a')
    anchor.href = uri
    anchor.download = `nimbus-${id}.json`
    anchor.click()
    setTimeout(() => URL.revokeObjectURL(uri), 1000)
  }

  return <Panel title="Results" subtitle={result ? `${result.rowCount} CSV data rows` : 'Result artifact'}
    action={result ? <button className="button secondary" onClick={download}><Download size={16} />Download JSON</button>
      : <Refresh onClick={refresh} />}>
    {error && <ErrorNotice error={error} />}
    {loading && <Placeholder loading />}
    {result && ('columns' in result ? <div className="table-scroll"><table>
      <thead><tr><th>Column</th><th>Nonempty values</th></tr></thead>
      <tbody>{result.columns.map(column => <tr key={column.name}><td>{column.name}</td><td>{column.nonEmptyCount}</td></tr>)}</tbody>
    </table></div> : <dl className="result-grid">
      <div><dt>Column</dt><dd>{result.column}</dd></div>
      <div><dt>Count</dt><dd>{result.count}</dd></div>
      <div><dt>Sum</dt><dd>{result.sum}</dd></div>
      <div><dt>Mean</dt><dd>{result.mean ?? '—'}</dd></div>
      <div><dt>Minimum</dt><dd>{result.minimum ?? '—'}</dd></div>
      <div><dt>Maximum</dt><dd>{result.maximum ?? '—'}</dd></div>
    </dl>)}
  </Panel>
}

function Details({ client, id }: { client: Client; id: string }) {
  const load = useCallback((signal: AbortSignal) => client.job(id, signal), [client, id])
  const { data: job, loading, error, refresh } = usePoll(load, 4_000, isTerminal)
  const interval = job?.firstClaimAt && job.finishedAt
    ? secondsLabel((Date.parse(job.finishedAt) - Date.parse(job.firstClaimAt)) / 1000) : '—'

  return <>
    <PageTitle title="Job details" subtitle={id} action={<Refresh onClick={refresh} />} />
    {error && <ErrorNotice error={error} stale={job !== null} />}
    {loading && <Panel title="Job status"><Placeholder loading /></Panel>}
    {job && <>
      <div className="detail-columns">
        <Panel title="Processing" action={<StatusBadge job={job} />}>
          <dl className="detail-list">
            <div><dt>Operation</dt><dd>{operationLabel(job.operation)}</dd></div>
            <div><dt>Submitted</dt><dd>{timeLabel(job.createdAt)}</dd></div>
            <div><dt>Completed</dt><dd>{timeLabel(job.finishedAt)}</dd></div>
            <div><dt>Processing interval</dt><dd>{interval}</dd></div>
            <div><dt>Attempts</dt><dd>{job.attemptCount}</dd></div>
          </dl>
          {job.error && <p className="job-message failed"><strong>Failure reason</strong><span>{failureLabel(job.error.code)}</span></p>}
          {isRetrying(job) && <p className="job-message running"><strong>Retry pending</strong><span>{failureLabel(job.lastFailure!.code)}</span></p>}
        </Panel>
        <Panel title="Lifecycle milestones" subtitle="Recorded timestamps and latest retry">
          <AttemptTimeline job={job} />
        </Panel>
      </div>
      {job.status === 'SUCCEEDED' ? <Results client={client} id={id} /> :
        <Panel title="Results"><Placeholder>{job.status === 'FAILED' ? 'This job has no completed result.' : 'Results will appear when processing succeeds.'}</Placeholder></Panel>}
    </>}
  </>
}

export function JobDetails({ client }: { client: Client }) {
  const { jobId } = useParams()
  if (!jobId || !UUID.test(jobId)) return <>
    <PageTitle title="Job details" subtitle="The job ID is invalid." />
    <Link className="button secondary" to="/jobs">Back to job history</Link>
  </>
  return <Details client={client} id={jobId} />
}
