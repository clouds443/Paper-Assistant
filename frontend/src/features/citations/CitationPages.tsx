import { useCallback, useEffect, useRef, useState, type RefObject } from 'react'
import { useLocation, useParams, useSearchParams } from 'react-router-dom'
import { citationNetwork, type Graph } from '../../api/citations'
import { toDisplayError } from '../../api/client'
import { listPapers } from '../../api/endpoints'
import { ErrorPanel } from '../../components/ErrorPanel/ErrorPanel'
import { CitationPanel } from './CitationPanel'
import { CitationPaths } from './CitationPaths'
import { CitationRadialNetwork, type NetworkViewState } from './CitationRadialNetwork'
import { useCursorCollection } from '../library/useCursorCollection'
import '../reader/reader.css'
import './citation-paths.css'

export function CitationDetailPage() {
  const { projectId, mentionId } = useParams()
  const params = new URLSearchParams(useLocation().search)
  return projectId && mentionId ? <div className="page">
    <CitationPanel key={mentionId} projectId={projectId} mentionId={mentionId}
      snapshotId={params.get('snapshot')} referenceId={params.get('reference')} />
  </div> : <p>缺少引用标识</p>
}

export function CitationNetworkPage() {
  const { projectId } = useParams()
  return projectId ? <ProjectCitationPaths key={projectId} projectId={projectId} /> : null
}

function ProjectCitationPaths({ projectId }: { projectId: string }) {
  const [params, setParams] = useSearchParams()
  const location = useLocation()
  const [searchText, setSearchText] = useState('')
  const [query, setQuery] = useState('')
  const [reload, setReload] = useState(0)
  const lastView = useRef<NetworkViewState | null>(null)
  const root = params.get('paper') || undefined
  const depth = root && params.get('depth') === '2' ? 2 : 1
  const view = params.get('view') === 'list' ? 'list' : 'network'

  function selectRoot(paperId: string, nextDepth: 1 | 2 = 1, nextView = view) {
    const previousView = view === 'list' ? location.state?.networkView : lastView.current
    const networkView = paperId === root ? previousView : null
    if (paperId !== root) lastView.current = null
    setParams(previous => {
      const next = new URLSearchParams(previous)
      if (paperId) {
        next.set('paper', paperId)
        next.set('depth', String(nextDepth))
        next.set('view', nextView)
      } else {
        next.delete('paper')
        next.delete('depth')
        next.delete('view')
      }
      return next
    }, { state: { networkView } })
  }

  const paperSelector = <section className="panel citation-paths__controls" aria-label="引用链筛选">
      <form className="citation-paths__filter" onSubmit={event => { event.preventDefault(); setQuery(searchText.trim()) }}>
        <label>按标题搜索论文<input type="search" className="input" maxLength={200} value={searchText}
          onChange={event => setSearchText(event.currentTarget.value)} /></label>
        <button className="button" type="submit">搜索</button>
      </form>
      <div className="citation-paths__selectors">
        <CitationPaperPicker key={query} projectId={projectId} query={query} root={root} onSelect={selectRoot} />
      </div>
    </section>
  return <div className="page citation-paths">
    <header className="page__header"><h1>引用链</h1><button type="button" className="button"
      onClick={() => setReload(value => value + 1)}>刷新引用链</button></header>
    {!root && paperSelector}
    {root && <div className="citation-network-options">
      <div className="citation-view-switch" role="group" aria-label="引用链视图">
        <button type="button" aria-pressed={view === 'network'} onClick={() => { if (view !== 'network') selectRoot(root, depth, 'network') }}>网络图</button>
        <button type="button" aria-pressed={view === 'list'} onClick={() => { if (view !== 'list') selectRoot(root, depth, 'list') }}>路径列表</button>
      </div>
      <label>展开深度<select className="input" value={depth}
        onChange={event => selectRoot(root, event.currentTarget.value === '2' ? 2 : 1)}>
        <option value={1}>一跳</option><option value={2}>两跳</option>
      </select></label>
    </div>}
    <CitationPathResults key={JSON.stringify([root, depth, reload])} projectId={projectId}
      root={root} depth={depth} view={view} lastView={lastView} selectRoot={selectRoot} onRetry={() => setReload(value => value + 1)} />
    {root && paperSelector}
  </div>
}

function CitationPaperPicker({ projectId, query, root, onSelect }: {
  projectId: string; query: string; root?: string; onSelect: (paperId: string) => void
}) {
  const fetchPage = useCallback((signal: AbortSignal, cursor?: string) =>
    listPapers(projectId, signal, { cursor, limit: 20, query: query || undefined }), [projectId, query])
  const catalog = useCursorCollection(fetchPage)
  return <div className="citation-paths__picker">
    <div className="citation-paths__filter">
      <label>起点论文<select className="input" value={root ?? ''} onChange={event => onSelect(event.currentTarget.value)}>
        <option value="">项目概览</option>
        {root && !catalog.items.some(paper => paper.paper_id === root) && <option value={root}>当前起点</option>}
        {catalog.items.map(paper => <option key={paper.paper_id} value={paper.paper_id}>{paper.title}</option>)}
      </select></label>
      {catalog.cursor && <button type="button" className="button" disabled={catalog.loading} onClick={catalog.more}>加载更多论文</button>}
    </div>
    {catalog.loading && <p className="hint" role="status">正在加载论文…</p>}
    {catalog.error != null && <ErrorPanel error={catalog.error} onRetry={catalog.retry} title="无法加载论文列表" />}
    {!catalog.loading && catalog.error == null && catalog.items.length === 0 && (
      <p className="hint" role="status">{query ? '未找到标题匹配的论文。' : '当前项目尚未导入论文。'}</p>
    )}
  </div>
}

function CitationPathResults({ projectId, root, depth, view, lastView, selectRoot, onRetry }: {
  projectId: string; root?: string; depth: 1 | 2; selectRoot: (paperId: string) => void; onRetry: () => void
  view: 'network' | 'list'; lastView: RefObject<NetworkViewState | null>
}) {
  const location = useLocation()
  const [result, setResult] = useState<{ graph: Graph } | { error: unknown } | null>(null)
  useEffect(() => {
    const abort = new AbortController()
    void citationNetwork(projectId, root, depth, abort.signal).then(graph => {
      if (!abort.signal.aborted) setResult({ graph })
    }).catch((error: unknown) => {
      if (!abort.signal.aborted) setResult({ error })
    })
    return () => abort.abort()
  }, [projectId, root, depth])

  if (!result) return <p role="status">正在加载引用链…</p>
  if ('error' in result) {
    if (root && toDisplayError(result.error).status === 404) return <section className="panel" role="alert">
      <p>起点论文已不可用，请重新选择。</p><button className="button" type="button" onClick={() => selectRoot('')}>返回项目概览</button>
    </section>
    return <ErrorPanel error={result.error} title="无法加载引用链" onRetry={onRetry} />
  }
  return root && view === 'network'
    ? <CitationRadialNetwork key={location.key} projectId={projectId} graph={result.graph} root={root} onCenter={selectRoot} lastView={lastView} />
    : <CitationPaths graph={result.graph} projectId={projectId} root={root} depth={depth} onSelect={selectRoot} />
}
