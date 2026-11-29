import { useEffect, useRef, useState, type FormEvent } from 'react'
import { Link } from 'react-router-dom'
import { searchPaperText } from '../../api/retrieval'
import { buildEvidenceReaderPath } from '../../components/EvidenceLink/evidenceRoute'
import { ErrorPanel } from '../../components/ErrorPanel/ErrorPanel'
import type { components } from '../../api/generated'

export function ProjectTextSearch({ projectId, titles }: {projectId: string; titles: Map<string,string>}) {
  const [query, setQuery] = useState('')
  const [result, setResult] = useState<components['schemas']['EvidenceBundle'] | null>(null)
  const [error, setError] = useState<unknown>(null)
  const [busy, setBusy] = useState(false)
  const active = useRef<AbortController | null>(null)
  useEffect(() => () => active.current?.abort(), [])

  async function search(event: FormEvent) {
    event.preventDefault()
    const value = query.trim()
    if (!value) return
    active.current?.abort()
    const request = new AbortController()
    active.current = request
    setBusy(true)
    setError(null)
    setResult(null)
    try {
      const response = await searchPaperText(projectId, value, request.signal)
      if (!request.signal.aborted) setResult(response)
    } catch (cause) {
      if (!request.signal.aborted) setError(cause)
    } finally {
      if (!request.signal.aborted) setBusy(false)
    }
  }

  return <section className="library-text-search" aria-label="论文正文检索">
    <form onSubmit={search} className="row">
      <label>搜索论文正文 <input type="search" className="input" value={query} maxLength={2000}
        onChange={event => setQuery(event.target.value)} /></label>
      <button type="submit" className="button" disabled={!query.trim()}>检索正文</button>
    </form>
    {busy && <p role="status">正在检索项目原文…</p>}
    {error != null && <ErrorPanel title="正文检索失败" error={error} />}
    {result && <><p role="status">“{result.query}”找到 {result.chunks?.length ?? 0} 个片段</p>
      <ol>{result.chunks?.map(chunk => {
        const evidence = chunk.evidence?.find(item => item.source_id === chunk.paper_id &&
          item.document_version_id === chunk.document_version_id && buildEvidenceReaderPath(item))
        const href = evidence && buildEvidenceReaderPath(evidence)
        return <li key={chunk.chunk_id}>
          <strong>{titles.get(chunk.paper_id) || '项目论文'}</strong>
          <p>{(evidence?.quote || chunk.text).slice(0, 300)}</p>
          {href && evidence && <Link to={href}>查看原文 · 第 {(evidence.page_index ?? 0) + 1} 页</Link>}
        </li>
      })}</ol></>}
  </section>
}
