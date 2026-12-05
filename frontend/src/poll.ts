import { useCallback, useEffect, useState } from 'react'
import { ApiError } from './api'

type Snapshot<T> = { data: T | null; error: Error | null; loading: boolean }
type Load<T> = (signal: AbortSignal) => Promise<T>

export function usePoll<T>(load: Load<T>, milliseconds: number, done?: (value: T) => boolean) {
  const [version, setVersion] = useState(0)
  const [state, setState] = useState<{ load: Load<T>; snapshot: Snapshot<T> }>()
  const refresh = useCallback(() => setVersion(previous => previous + 1), [])

  useEffect(() => {
    const controller = new AbortController()
    let timeout: ReturnType<typeof setTimeout> | undefined
    let failures = 0

    const schedule = (delay: number) => {
      timeout = setTimeout(() => void poll(false), delay)
    }

    async function poll(manual: boolean) {
      if (controller.signal.aborted) return
      if (!manual && document.hidden) {
        schedule(milliseconds)
        return
      }
      try {
        const data = await load(controller.signal)
        if (controller.signal.aborted) return
        failures = 0
        setState({ load, snapshot: { data, error: null, loading: false } })
        if (!done?.(data)) schedule(milliseconds + Math.floor(Math.random() * 500))
      } catch (error) {
        if (controller.signal.aborted) return
        failures += 1
        const failure = error instanceof Error ? error : new Error('The request failed.')
        setState(previous => ({
          load,
          snapshot: { data: previous?.load === load ? previous.snapshot.data : null, error: failure, loading: false },
        }))
        if (!(failure instanceof ApiError && [400, 401, 403, 404].includes(failure.status))) {
          schedule(Math.min(60_000, milliseconds * 2 ** Math.min(failures, 4)) + Math.floor(Math.random() * 500))
        }
      }
    }

    void poll(true)
    return () => {
      controller.abort()
      clearTimeout(timeout)
    }
  }, [load, milliseconds, done, version])

  const snapshot = state?.load === load ? state.snapshot : { data: null, error: null, loading: true }
  return { ...snapshot, refresh }
}
