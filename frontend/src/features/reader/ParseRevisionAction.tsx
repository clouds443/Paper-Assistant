import { useEffect, useRef, useState } from 'react'
import { Link } from 'react-router-dom'
import { apiRequest } from '../../api/client'
import { getRun } from '../../api/runs'
import { ErrorPanel } from '../../components/ErrorPanel/ErrorPanel'

export function ParseRevisionAction({ project, paper, version, onReady }: {
  project: string; paper: string; version: string; onReady: (version: string) => Promise<void>
}) {
  const [pending, setPending] = useState(false)
  const [error, setError] = useState<unknown>(null)
  const [receipt, setReceipt] = useState<{ run: string; version: string } | null>(null)
  const life = useRef<AbortController | null>(null)
  const ready = useRef(onReady)
  ready.current = onReady
  useEffect(() => () => life.current?.abort(), [])
  useEffect(() => {
    if (!receipt) return
    const abort = new AbortController()
    let timer: ReturnType<typeof setTimeout> | undefined
    const poll = async () => {
      try {
        const run = await getRun(receipt.run, abort.signal)
        if (abort.signal.aborted) return
        if (run.project_id !== project || run.run_id !== receipt.run) throw new Error('解析任务归属不匹配')
        if (['succeeded', 'partial'].includes(run.status)) {
          await ready.current(receipt.version)
          if (!abort.signal.aborted) setPending(false)
        } else if (['failed', 'cancelled'].includes(run.status)) {
          throw new Error(run.error?.message || '新版解析未完成，可重试')
        } else timer = setTimeout(() => void poll(), 1500)
      } catch (caught) {
        if (!abort.signal.aborted) { setError(caught); setPending(false) }
      }
    }
    void poll()
    return () => { abort.abort(); clearTimeout(timer) }
  }, [receipt, project])
  const start = async () => {
    if (pending) return
    life.current?.abort()
    const abort = new AbortController()
    life.current = abort
    setPending(true); setError(null)
    try {
      const enc = encodeURIComponent
      const value = await apiRequest<{ paper_id: string; document_version_id: string; ingestion_run_id: string }>(
        '/api/v1/projects/' + enc(project) + '/papers/' + enc(paper) + '/versions/' + enc(version) + '/reparse',
        { method: 'POST', signal: abort.signal },
      )
      if (abort.signal.aborted) return
      if (value.paper_id !== paper || !value.document_version_id || !value.ingestion_run_id) throw new Error('解析回执不匹配')
      setReceipt({ run: value.ingestion_run_id, version: value.document_version_id })
    } catch (caught) {
      if (!abort.signal.aborted) { setError(caught); setPending(false) }
    }
  }
  return <section className="panel">
    <h2>准备双栏对照</h2>
    <p>这份论文使用较早的解析。重新解析可改善双栏顺序，完成后将打开新的解析版本。</p>
    <button type="button" className="button" disabled={pending} onClick={() => void start()}>
      {pending ? '正在重新解析…' : '重新解析并打开新版'}
    </button>
    {receipt && <Link to={'/runs/' + encodeURIComponent(receipt.run)}>查看解析进度</Link>}
    {error != null && <ErrorPanel error={error} title="重新解析失败" onRetry={() => void start()}/>}
  </section>
}
