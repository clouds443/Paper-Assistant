import { useCallback, useEffect, useRef, useState } from 'react'

/** Requests belong to this mounted project; retry supersedes every older request. */
export function useProjectResource<T>(read: (signal: AbortSignal) => Promise<T>) {
  const controller = useRef<AbortController | null>(null)
  const [data, setData] = useState<T | null>(null)
  const [error, setError] = useState<unknown>(null)
  const [missing, setMissing] = useState(false)
  const [loading, setLoading] = useState(true)
  const load = useCallback(async () => {
    controller.current?.abort()
    const request = new AbortController()
    controller.current = request
    setLoading(true); setData(null); setError(null); setMissing(false)
    try {
      const value = await read(request.signal)
      if (!request.signal.aborted) setData(value)
    } catch (caught) {
      if (request.signal.aborted) return
      if ((caught as { code?: string }).code === 'RESOURCE_NOT_FOUND') setMissing(true)
      else setError(caught)
    } finally {
      if (!request.signal.aborted) setLoading(false)
    }
  }, [read])
  useEffect(() => { void load(); return () => controller.current?.abort() }, [load])
  return { data, error, missing, loading, load }
}
