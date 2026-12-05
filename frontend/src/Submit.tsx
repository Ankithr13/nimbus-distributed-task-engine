import { useRef, useState, type ChangeEvent, type FormEvent } from 'react'
import { ChevronDown, FileSpreadsheet, Upload } from 'lucide-react'
import { useNavigate } from 'react-router-dom'
import { csvLimit, type Client, type Operation } from './api'
import { ErrorNotice, PageTitle, Panel } from './ui'

export function SubmitJob({ client }: { client: Client }) {
  const navigate = useNavigate()
  const key = useRef<string | null>(null)
  const [file, setFile] = useState<{ name: string; size: number; csv: string } | null>(null)
  const [operation, setOperation] = useState<Operation>('csv_profile_v1')
  const [column, setColumn] = useState('')
  const [reading, setReading] = useState(false)
  const [submitting, setSubmitting] = useState(false)
  const [error, setError] = useState<Error | null>(null)
  const aggregate = operation === 'csv_aggregate_v1'

  async function pick(event: ChangeEvent<HTMLInputElement>) {
    const candidate = event.target.files?.[0]
    event.target.value = ''
    if (!candidate) return
    setFile(null)
    setError(null)
    key.current = null
    if (!candidate.name.toLowerCase().endsWith('.csv') || candidate.size < 1 || candidate.size > csvLimit) {
      setError(new Error('Choose a nonempty .csv file no larger than 64 KiB.'))
      return
    }
    setReading(true)
    try {
      const csv = new TextDecoder('utf-8', { fatal: true }).decode(await candidate.arrayBuffer())
      if (!csv.trim()) throw new Error()
      setFile({ name: candidate.name, size: candidate.size, csv })
    } catch {
      setError(new Error('The file must contain UTF-8 CSV text.'))
    } finally {
      setReading(false)
    }
  }

  async function submit(event: FormEvent) {
    event.preventDefault()
    if (submitting) return
    if (!file || (aggregate && !column.trim())) {
      setError(new Error(file ? 'Enter the exact header of the numeric column.' : 'Choose a CSV file to submit.'))
      return
    }
    key.current ??= crypto.randomUUID()
    setSubmitting(true)
    setError(null)
    try {
      const job = await client.submit({ operation, csv: file.csv, ...(aggregate ? { column } : {}) }, key.current)
      navigate(`/jobs/${job.jobId}`)
    } catch (failure) {
      setError(failure instanceof Error ? failure : new Error('The submission failed.'))
    } finally {
      setSubmitting(false)
    }
  }

  return <>
    <PageTitle title="Submit job" subtitle="Queue a CSV for asynchronous processing" />
    <Panel title="CSV processing" subtitle="Each job processes one UTF-8 CSV file." className="submit-panel">
      <form className="submit-form" onSubmit={submit} aria-busy={submitting || reading}>
        <fieldset disabled={submitting || reading}>
          <label className="field"><span id="operation-label">Operation</span>
            <span className="select-wrap"><select aria-labelledby="operation-label" aria-describedby="operation-help" value={operation} onChange={event => {
              setOperation(event.target.value as Operation)
              key.current = null
              setError(null)
            }}>
              <option value="csv_profile_v1">CSV profile</option>
              <option value="csv_aggregate_v1">CSV aggregate</option>
            </select><ChevronDown size={17} /></span>
            <small id="operation-help">{aggregate ? 'Calculate count, sum, mean, minimum, and maximum for one numeric column.'
              : 'Count data rows and nonempty values in each column.'}</small>
          </label>
          {aggregate && <label className="field"><span id="column-label">Numeric column</span>
            <input required aria-labelledby="column-label" aria-describedby="column-help" value={column} placeholder="Example: amount" onChange={event => {
              setColumn(event.target.value); key.current = null; setError(null)
            }} />
            <small id="column-help">Enter the header exactly as it appears in the file.</small>
          </label>}
          <label className="upload-zone">
            <input type="file" accept=".csv,text/csv" aria-label="CSV file" onChange={event => void pick(event)} />
            <span className="upload-icon">{file ? <FileSpreadsheet size={24} /> : <Upload size={23} />}</span>
            <strong>{reading ? 'Reading CSV…' : file ? file.name : 'Choose a CSV file'}</strong>
            <small>{file ? `${file.size.toLocaleString()} bytes · Click to replace` : 'UTF-8 CSV · Maximum 64 KiB'}</small>
          </label>
        </fieldset>
        {error && <ErrorNotice error={error} />}
        <div className="form-actions">
          <button className="button primary" type="submit" disabled={submitting || reading}>
            {submitting ? 'Submitting…' : error && key.current ? 'Retry submission' : 'Submit job'}
          </button>
          {submitting && <span role="status">Waiting for the API to accept the job.</span>}
        </div>
      </form>
    </Panel>
  </>
}
