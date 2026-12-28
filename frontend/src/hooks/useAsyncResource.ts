import { useCallback, useEffect, useRef, useState, type DependencyList } from 'react'

export interface AsyncResource<T> {
  data: T | null
  loading: boolean
  error: unknown
  reload: () => void
}

function isAbort(error: unknown): boolean {
  if (error instanceof DOMException && error.name === 'AbortError') return true
  return (
    typeof error === 'object' &&
    error !== null &&
    'code' in error &&
    (error as { code?: unknown }).code === 'aborted'
  )
}

/**
 * Loads an async resource with loading/error state and cancellation.
 * Re-runs whenever `deps` change or `reload()` is called.
 */
export function useAsyncResource<T>(
  loader: (signal: AbortSignal) => Promise<T>,
  deps: DependencyList,
): AsyncResource<T> {
  const [data, setData] = useState<T | null>(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<unknown>(null)
  const [reloadToken, setReloadToken] = useState(0)
  const hasDataRef = useRef(false)

  const reload = useCallback(() => {
    setError(null)
    setReloadToken((value) => value + 1)
  }, [])

  useEffect(() => {
    const controller = new AbortController()
    let cancelled = false
    // Keep showing already-loaded data during background refreshes; only show
    // the loading state before the first successful load.
    if (!hasDataRef.current) setLoading(true)

    loader(controller.signal)
      .then((result) => {
        if (cancelled) return
        hasDataRef.current = true
        setData(result)
        setError(null)
        setLoading(false)
      })
      .catch((caught: unknown) => {
        if (cancelled || isAbort(caught)) return
        setError(caught)
        setLoading(false)
      })

    return () => {
      cancelled = true
      controller.abort()
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [...deps, reloadToken])

  return { data, loading, error, reload }
}
