import { useCallback, useEffect, useRef, useState } from 'react'
import { listProjectTasks, type TaskCenterItem, type TaskCenterPage } from '../../api/taskCenter'

export type TaskWindow = { page:TaskCenterPage; depth:number }

// Every response carries current attention and active sections. An item can move
// between sections while the user is loading history.
function appendHistory(current:TaskCenterPage, next:TaskCenterPage):TaskCenterPage {
  const seen = new Set([...next.attention, ...next.active].map(item => item.group_id))
  const updated = new Map(next.history.map(item => [item.group_id, item]))
  const history:TaskCenterItem[] = []
  for (const item of [...current.history, ...next.history]) {
    if (!seen.has(item.group_id)) {
      history.push(updated.get(item.group_id) ?? item)
      seen.add(item.group_id)
    }
  }
  return {...next, history}
}

/** The caller keys the component by project, filters and navigation entry. */
export function useTaskCenter(project:string, filters:string, restored?:TaskWindow) {
  const [result, setResult] = useState(restored)
  const current = useRef(result)
  const pending = useRef<AbortController | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<unknown>(null)

  const load = useCallback(async (more = false) => {
    const prior = current.current
    if (pending.current || (more && !prior?.page.next_cursor)) return
    const abort = new AbortController()
    pending.current = abort
    setBusy(true)
    setError(null)
    try {
      let page = await listProjectTasks(project, filters, more ? prior!.page.next_cursor! : null, abort.signal)
      if (abort.signal.aborted) return
      let depth = 1
      if (more && prior) {
        page = appendHistory(prior.page, page)
        depth = prior.depth + 1
      } else {
        // Rebuild the open window with fresh cursors when jobs move sections.
        // A focus/visibility refresh must not fold a user's second page away.
        while (depth < (prior?.depth ?? 1) && page.next_cursor) {
          const next = await listProjectTasks(project, filters, page.next_cursor, abort.signal)
          if (abort.signal.aborted) return
          page = appendHistory(page, next)
          depth++
        }
      }
      current.current = {page, depth}
      setResult(current.current)
    } catch (caught) {
      if (!abort.signal.aborted) setError(caught)
    } finally {
      if (pending.current === abort) {
        pending.current = null
        setBusy(false)
      }
    }
  }, [project, filters])

  useEffect(() => {
    void load()
    const refresh = () => { if (document.visibilityState === 'visible') void load() }
    document.addEventListener('visibilitychange', refresh)
    window.addEventListener('focus', refresh)
    return () => {
      pending.current?.abort()
      pending.current = null
      document.removeEventListener('visibilitychange', refresh)
      window.removeEventListener('focus', refresh)
    }
  }, [load])

  const active = Boolean(result?.page.active.length)
  useEffect(() => {
    if (!active) return
    const timer = window.setInterval(() => {
      if (document.visibilityState === 'visible') void load()
    }, 5000)
    return () => window.clearInterval(timer)
  }, [active, load])
  return {result, busy, error, load}
}
