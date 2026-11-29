import { useCallback, useEffect, useState } from 'react'
import { useSearchParams } from 'react-router-dom'
import { getExactReview, getLatestReview, listReviewHistory, type ReviewDocumentView, type ReviewHistoryItem } from '../../api/research'
import type { PaperView } from '../../api/endpoints'
import { ErrorPanel } from '../../components/ErrorPanel/ErrorPanel'
import { EvidenceCitations } from '../../components/EvidenceLink/EvidenceCitations'
import { useEvidence } from '../../components/EvidenceLink/EvidenceProvider'
import { DeliveryComposer, useDelivery } from './DeliveryComposer'
import './delivery.css'

export function ReviewPanel({ projectId }: { projectId: string }) {
  return <ReviewProjectPanel key={projectId} projectId={projectId} />
}
function ReviewProjectPanel({ projectId }: { projectId: string }) {
  const delivery = useDelivery(projectId)
  const [query, setQuery] = useSearchParams()
  const id = query.get('review'), revision = Number(query.get('revision'))
  const [review, setReview] = useState<ReviewDocumentView | null>(null), [digest, setDigest] = useState<string | null>(null)
  const [history, setHistory] = useState<ReviewHistoryItem[]>([]), [cursor, setCursor] = useState<string | undefined>()
  const [error, setError] = useState<unknown>(null), [missing, setMissing] = useState(false), [loading, setLoading] = useState(false)
  const [historyError, setHistoryError] = useState<unknown>(null)
  const [epoch, setEpoch] = useState(0), [mode, setMode] = useState<'body' | 'matrix' | 'all'>('all')
  const [titles, setTitles] = useState<Record<string, string>>({})
  const papersLoaded = useCallback((papers: PaperView[]) => setTitles(Object.fromEntries(papers.map(p => [p.paper_id, p.title]))), [])
  const { seed, close } = useEvidence()
  useEffect(() => { if (review?.evidence) seed(review.evidence) }, [review, seed])
  useEffect(() => () => close(), [close])
  useEffect(() => {
    const abort = new AbortController(); setHistoryError(null)
    void listReviewHistory(projectId, undefined, abort.signal).then(page => {
      if (!abort.signal.aborted) { setHistory(page.items); setCursor(page.next_cursor ?? undefined) }
    }).catch(caught => { if (!abort.signal.aborted) setHistoryError(caught) })
    return () => abort.abort()
  }, [projectId, epoch])
  useEffect(() => {
    const abort = new AbortController(); setLoading(true); setError(null)
    const load = async () => {
      try {
        if (id) {
          if (!Number.isInteger(revision) || revision < 1) throw new Error('综述版本身份无效')
          const selected = await getExactReview(projectId, id, revision, abort.signal)
          if (selected.review.project_id !== projectId || selected.review.review_id !== id || selected.review.revision !== revision) throw new Error('综述版本归属不匹配')
          if (!abort.signal.aborted) { setReview(selected.review as ReviewDocumentView); setDigest(selected.validated_sha256); setMissing(false) }
        } else {
          const latest = await getLatestReview(projectId, undefined, abort.signal)
          if (latest.project_id !== projectId || !latest.review_id || !Number.isInteger(latest.revision) || latest.revision < 1) throw new Error('综述归属或版本不匹配')
          if (!abort.signal.aborted) {
            setDigest(null); setMissing(false)
            setQuery({ review: latest.review_id, revision: String(latest.revision) }, { replace: true })
          }
        }
      } catch (caught) {
        if (!abort.signal.aborted) {
          if ((caught as { status?: number }).status === 404 && !id) setMissing(true)
          else setError(caught)
        }
      } finally { if (!abort.signal.aborted) setLoading(false) }
    }
    void load(); return () => abort.abort()
  }, [projectId, id, revision, epoch, setQuery])
  const moreHistory = async () => {
    try { const page = await listReviewHistory(projectId, cursor); setHistory(items => [...items, ...page.items]); setCursor(page.next_cursor ?? undefined) }
    catch (caught) { setHistoryError(caught) }
  }
  const exportPinned = (formats: ('html' | 'zip' | 'pdf' | 'bib' | 'ris')[]) => {
    if (review && digest && review.review_id === id && review.revision === revision) delivery.submit({ kind: 'review_export', version: '1',
      review_id: review.review_id, review_revision: review.revision, expected_review_sha256: digest, formats }, [])
  }
  return <section className="panel delivery-panel">
    <DeliveryComposer projectId={projectId} kind="review" delivery={delivery} onPapers={papersLoaded} />
    <h2>综述版本</h2>
    <label>综述版本<select className="input" aria-label="综述版本" value={id ?? ''} onChange={event => {
      const item = history.find(row => row.review_id === event.target.value)
      if (item) setQuery({ review: item.review_id, revision: String(item.revision) })
    }}><option value="" disabled>选择已存版本</option>{id && review?.review_id === id && !history.some(item => item.review_id === id) && <option value={id}>{review.topic} · 第 {review.revision} 版（当前固定）</option>}{history.map(item => <option key={item.review_id} value={item.review_id}>{item.topic} · 第 {item.revision} 版</option>)}</select></label>
    {historyError ? <ErrorPanel error={historyError} title="读取综述历史失败" onRetry={() => setEpoch(value => value + 1)} /> : null}
    {cursor && <button className="button" onClick={() => void moreHistory()}>加载更多版本</button>}
    <button className="button" onClick={() => setEpoch(value => value + 1)}>刷新综述</button>
    {loading && <p role="status">正在加载综述…</p>}
    {missing && <p className="hint">这个项目还没有综述。选择论文和主题后明确提交生成任务。</p>}
    {error ? <ErrorPanel error={error} title="读取综述失败；先前有效结果保留" onRetry={() => setEpoch(value => value + 1)} /> : null}
    {review && <>
      <p className="muted">{review.topic} · 第 {review.revision} 版 · {review.matrix.length} 篇 · {review.themes.length} 个主题</p>
      <p className="hint">矩阵行表示已校验的比较字段，不代表全文或全部字段覆盖。引用来源关联仍需研究者核对。</p>
      <div className="row"><button className="button" onClick={() => setMode('body')}>正文</button><button className="button" onClick={() => setMode('matrix')}>比较矩阵</button><button className="button" onClick={() => setMode('all')}>全部内容</button></div>
      {mode !== 'body' && <div className="delivery-table" role="region" aria-label="比较矩阵，可横向滚动" tabIndex={0}><table className="table"><caption>论文比较矩阵（窄屏可横向滚动）</caption><thead><tr><th>论文</th><th>方法</th><th>数据集</th><th>可比性</th></tr></thead><tbody>
        {review.matrix.map(row => <tr key={row.paper_id}><td>{titles[row.paper_id] ?? row.paper_id}</td>
          {['method', 'dataset'].map(field => <td key={field}>{row.cells[field] ?? '-'}<EvidenceCitations evidenceIds={row.field_evidence_ids?.[field]} projectId={projectId} label={`${field === 'method' ? '方法' : '数据集'}证据：${row.paper_id}`} /></td>)}
          <td><span className="badge">{{ comparable: '可比较', not_comparable: '不可直接比较', unknown: '可比性未知' }[row.comparability] ?? row.comparability}</span></td></tr>)}
      </tbody></table></div>}
      {mode !== 'matrix' && <>
        <nav aria-label="综述章节">{review.sections.map((section, i) => <a key={i} href={`#section-${i}`} onClick={event => { event.preventDefault(); document.getElementById(`review-section-${i}`)?.scrollIntoView() }}>{section.title} </a>)}</nav>
        {review.sections.map((section, i) => <article key={i} id={`review-section-${i}`} className="review-section"><h3>{section.title}</h3><p>{section.text}</p>
          <ul className="claims">{section.claims.map(claim => <li key={claim.id}><span className="claim-kind">{{ reported_fact: '文献报告', interpretation: '解释', hypothesis: '假设' }[claim.kind] ?? claim.kind}</span><span className={`badge ${claim.support_status !== 'supported' ? 'badge--warn' : ''}`}>{{ supported: '有证据支持', partial: '部分支持', unsupported: '缺少支持', conflicting: '支持存在冲突' }[claim.support_status] ?? claim.support_status}</span><span>{claim.text}</span><EvidenceCitations evidenceIds={claim.evidence_ids} projectId={projectId} label={`论断证据：${claim.id}`} /></li>)}</ul>
          {section.warnings.map((warning, j) => <p key={j}>{warning}</p>)}</article>)}
      </>}
      {review.warnings.map((warning, i) => <p className="notes" key={i}>{warning}</p>)}
      <div className="row"><button className="button" disabled={!digest || loading || !!error || delivery.controller.operations.create.busy || !!delivery.controller.pendingCreate} onClick={() => exportPinned(['html', 'zip'])}>导出 HTML + ZIP</button>
        <button className="button" disabled={!digest || loading || !!error || delivery.controller.operations.create.busy || !!delivery.controller.pendingCreate} onClick={() => exportPinned(['html', 'pdf', 'zip', 'bib', 'ris'])}>导出全部（含 PDF/引用）</button></div>
      {digest && <details className="tech-details"><summary>固定版本技术详情</summary><p className="hint">固定版本 {review.review_id} / r{review.revision} · 校验摘要 {digest}</p></details>}
    </>}
  </section>
}
