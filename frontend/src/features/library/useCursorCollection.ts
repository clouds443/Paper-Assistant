import { useCallback, useEffect, useRef, useState } from 'react'

import type { Page } from '../../api/endpoints'

/** Keep loaded cursor pages when refreshing worker-driven states. */
export function useCursorCollection<T>(
  fetchPage: (signal: AbortSignal, cursor?: string) => Promise<Page<T>>,
) {
  const [items, setItems] = useState<T[]>([])
  const [cursor, setCursor] = useState<string | null>(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<unknown>(null)
  const pages = useRef(1)
  const request = useRef<AbortController | null>(null)
  const mounted = useRef(false)
  const retryCursor = useRef<string | undefined>(undefined)

  const load = useCallback(
    async (next?: string) => {
      request.current?.abort()
      const controller = new AbortController()
      request.current = controller
      retryCursor.current = next
      setLoading(true)
      setError(null)
      try {
        let page = await fetchPage(controller.signal, next)
        const rows = [...page.items]
        if (!next) {
          for (let i = 1; i < pages.current && page.next_cursor; i++) {
            page = await fetchPage(controller.signal, page.next_cursor)
            rows.push(...page.items)
          }
        }
        if (!mounted.current || controller.signal.aborted) {
          return
        }
        setItems((current) => (next ? [...current, ...rows] : rows))
        if (next) {
          pages.current++
        }
        setCursor(page.next_cursor ?? null)
      } catch (caught) {
        if (mounted.current && !controller.signal.aborted) {
          setError(caught)
        }
      } finally {
        if (mounted.current && !controller.signal.aborted) {
          setLoading(false)
        }
      }
    },
    [fetchPage],
  )

  useEffect(() => {
    mounted.current = true
    void load()
    return () => {
      mounted.current = false
      request.current?.abort()
    }
  }, [load])

  return {
    items,
    loading,
    error,
    cursor,
    refresh: load,
    retry: () => load(retryCursor.current),
    more: () => (cursor && !loading ? load(cursor) : undefined),
  }
}
