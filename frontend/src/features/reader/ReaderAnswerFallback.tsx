import { useEffect, useState, type ReactNode } from 'react'
import { getAnswerFormatFailure, type VerifiedAnswerQuote } from '../../api/runs'
import type { EvidenceRef } from '../../api/endpoints'
import { EvidenceLink } from '../../components/EvidenceLink/EvidenceLink'
import { OperationError } from '../runs/RunViews'

export function ReaderAnswerFallback({runId, version, project, onEvidence, children}: {
  runId: string; version: string; project: string; onEvidence?: (ref: EvidenceRef) => void; children?: ReactNode
}) {
  const [quotes, setQuotes] = useState<VerifiedAnswerQuote[] | null>(null)
  const [error, setError] = useState<unknown>(null)
  const [attempt, setAttempt] = useState(0)
  useEffect(() => {
    const abort = new AbortController()
    setQuotes(null)
    setError(null)
    void getAnswerFormatFailure(runId, abort.signal).then(receipt => {
      if (abort.signal.aborted) return
      if (receipt.run_id !== runId || !Array.isArray(receipt.quotes)) throw new Error('原文回执与本轮任务不匹配。')
      setQuotes(receipt.quotes.filter(item => item.document_version_id === version && item.evidence_id
        && typeof item.quote === 'string' && item.quote.trim() && Number.isInteger(item.page) && item.page > 0).slice(0, 3))
    }).catch(reason => { if (!abort.signal.aborted) setError(reason) })
    return () => abort.abort()
  }, [runId, version, attempt])
  return <section className="reader-chat__fallback" aria-label="已核验原文">
    <strong>{quotes?.length ? '答案格式校验失败，本轮已核验的原文如下' : '答案格式校验失败'}</strong>
    {error ? <>
      <OperationError error={error} label="读取原文失败"/>
      <button type="button" className="reader-chat__text-action" onClick={() => setAttempt(n => n + 1)}>重新读取原文</button>
    </> : quotes === null ? <p role="status">正在读取本轮原文…</p> : !quotes.length ? <p>本轮未取得可展示的原文</p> :
      quotes.map(item => <blockquote key={item.evidence_id}>
        <p>{item.quote}</p>
        <EvidenceLink evidenceId={item.evidence_id} projectId={project} onOpen={onEvidence} label={`第 ${item.page} 页 · 查看原文`}/>
      </blockquote>)}
    {quotes !== null && !error ? children : null}
  </section>
}
