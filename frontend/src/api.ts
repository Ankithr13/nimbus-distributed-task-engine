export type Status = 'ACCEPTED' | 'RUNNING' | 'SUCCEEDED' | 'FAILED'
export type Operation = 'csv_profile_v1' | 'csv_aggregate_v1'
export type Job = {
  jobId: string
  operation: Operation
  status: Status
  attemptCount: number
  createdAt: string
  updatedAt: string
  firstClaimAt?: string
  finishedAt?: string
  resultUrl?: string
  error?: { code: string }
  lastFailure?: { code: string; at: string; attempt: number }
}
export type JobPage = { items: Job[]; nextCursor: string | null; asOf: string }
export type QueueDepth = { visible: number | null; inFlight: number | null; delayed: number | null }
export type Monitoring = { observedAt: string; work: QueueDepth | null; deadLetter: QueueDepth | null }
export type Result =
  | { rowCount: number; columns: { name: string; nonEmptyCount: number }[] }
  | { rowCount: number; column: string; count: number; sum: string; mean: string | null; minimum: string | null; maximum: string | null }

export const UUID = /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/
export const csvLimit = 64 * 1024
const endpoint = import.meta.env.VITE_NIMBUS_API_BASE_URL?.trim() || ''

export const environmentLabel = endpoint.includes('.execute-api.') ? 'AWS API' : endpoint ? 'Configured API' : 'Local emulator'

export class ApiError extends Error {
  constructor(readonly status: number, readonly code: string, message: string, readonly requestId?: string) {
    super(message)
    this.name = 'ApiError'
  }
}

function apiBase() {
  if (!endpoint) return ''
  const url = new URL(endpoint)
  const local = ['localhost', '127.0.0.1', '[::1]'].includes(url.hostname)
  if ((url.protocol !== 'https:' && !(local && url.protocol === 'http:')) ||
      url.username || url.password || url.search || url.hash) {
    throw new Error('Set the API base to HTTPS or a loopback HTTP address.')
  }
  return url.href.replace(/\/+$/, '')
}

export function apiClient(token: string) {
  async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
    const url = apiBase() + path
    const timeout = AbortSignal.timeout(20_000)
    const signal = init.signal ? AbortSignal.any([init.signal, timeout]) : timeout
    let reply: Response
    try {
      reply = await fetch(url, {
        ...init,
        signal,
        redirect: 'error',
        headers: { Accept: 'application/json', Authorization: `Bearer ${token}`, ...init.headers },
      })
    } catch (error) {
      if (init.signal?.aborted) throw error
      throw new ApiError(0, 'NETWORK_ERROR', timeout.aborted ? 'The API request timed out.' : 'Could not reach the Nimbus API.')
    }

    const value: unknown = await reply.json().catch(() => null)
    if (!reply.ok) {
      const envelope = value as { error?: { code?: string; message?: string; requestId?: string } } | null
      const failure = envelope?.error
      const fallback = reply.status === 401 ? 'The access token is missing, expired, or invalid.'
        : reply.status === 403 ? 'The access token does not have the required scope.'
        : reply.status === 429 ? 'The API is throttling requests.' : `The API returned HTTP ${reply.status}.`
      throw new ApiError(reply.status, failure?.code ?? 'HTTP_ERROR', failure?.message ?? fallback, failure?.requestId)
    }
    if (value === null) throw new ApiError(0, 'INVALID_RESPONSE', 'The API returned an unreadable response.')
    return value as T
  }

  return {
    jobs: (limit: number, signal?: AbortSignal, status?: Status, cursor?: string) => {
      const params = new URLSearchParams({ limit: String(limit) })
      if (status) params.set('status', status)
      if (cursor) params.set('cursor', cursor)
      return request<JobPage>(`/v1/jobs?${params}`, { signal })
    },
    job: (id: string, signal?: AbortSignal) => request<Job>(`/v1/jobs/${encodeURIComponent(id)}`, { signal }),
    result: (id: string, signal?: AbortSignal) =>
      request<{ jobId: string; result: Result }>(`/v1/jobs/${encodeURIComponent(id)}/result`, { signal }),
    monitoring: (signal?: AbortSignal) => request<Monitoring>('/v1/monitoring', { signal }),
    submit: (payload: { operation: Operation; csv: string; column?: string }, idempotencyKey: string) =>
      request<{ jobId: string; status: Status; statusUrl: string }>('/v1/jobs', {
        method: 'POST', headers: { 'Content-Type': 'application/json', 'Idempotency-Key': idempotencyKey },
        body: JSON.stringify(payload),
      }),
  }
}

export type Client = ReturnType<typeof apiClient>
