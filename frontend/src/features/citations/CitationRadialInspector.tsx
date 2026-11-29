import { useEffect, useId, useLayoutEffect, useRef, useState, type RefObject } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import { citationDetail, citationNodeTitle, spanEvidence, type Detail, type Graph } from '../../api/citations'
import { ErrorPanel } from '../../components/ErrorPanel/ErrorPanel'
import { buildEvidenceReaderPath } from '../../components/EvidenceLink/evidenceRoute'
import './citation-radial-inspector.css'

type Selection = { kind: 'node' | 'edge'; id: string }
type Props = {
  graph: Graph
  root: string
  projectId: string
  selection: Selection | null
  onSelect: (selection: Selection) => void
  onCenter: (paperId: string) => void
  onClose: () => void
}

type GraphNode = Graph['nodes'][number]
type GraphEdge = Graph['edges'][number]
type Locate = (mentionId: string, source: GraphNode, loaded: Detail | null) => Promise<void>

async function readOccurrence(projectId: string, source: GraphNode, mentionId: string, signal: AbortSignal) {
  const detail = await citationDetail(projectId, mentionId, undefined, signal)
  if (detail.mention.id !== mentionId || detail.source.project_id !== projectId ||
      detail.source.paper_id !== (source.paper_id ?? source.id) || detail.mention.snapshot_id !== detail.source.id) {
    throw new Error('引用位置与当前来源不匹配')
  }
  return detail
}

function Occurrence({ projectId, source, target, edge, mentionId, index, locate }: {
  projectId: string; source: GraphNode; target: GraphNode; edge: GraphEdge
  mentionId: string; index: number; locate: Locate
}) {
  const url = `/projects/${encodeURIComponent(projectId)}/citations/${encodeURIComponent(mentionId)}`
  const external = target.kind === 'external_reference'
  const unresolved = external && !target.reference_entry_id
  // Older graph snapshots contain only independent sets of mentions and entries.
  const entryIds = Object.keys(edge.bibliography ?? {})
  const hasPairs = entryIds.length > 0
  const references = hasPairs ? entryIds.filter(id => edge.bibliography![id].mention_ids?.includes(mentionId))
    : edge.reference_entry_ids ?? (target.reference_entry_id ? [target.reference_entry_id] : [])
  const needsPairLookup = !hasPairs && references.length > 1
  const needsDetail = unresolved || needsPairLookup
  const [detail, setDetail] = useState<Detail | null>(null)
  const [failure, setFailure] = useState<unknown>(null)
  useEffect(() => {
    if (!needsDetail) return
    const request = new AbortController()
    void readOccurrence(projectId, source, mentionId, request.signal).then(result => {
      if (!request.signal.aborted) setDetail(result)
    }).catch(error => { if (!request.signal.aborted) setFailure(error) })
    return () => request.abort()
  }, [projectId, source, mentionId, needsDetail])
  const matchedReferences = needsPairLookup
    ? references.filter(ref => detail?.links.some(item => item.link.reference_entry_id === ref))
    : references
  const unresolvedLink = unresolved && detail?.links.find(item => target.id === `unresolved:${item.link.id}`)
  const spans = detail?.mention.context_spans?.length ? detail.mention.context_spans : detail?.mention.source_spans

  return <li className="citation-radial-inspector__occurrence">
    <div className="citation-radial-inspector__actions">
      <Link to={url}>查看引用位置 {index + 1}</Link>
      <button type="button" onClick={() => void locate(mentionId, source, detail)}>定位原文 {index + 1}</button>
      {matchedReferences.map(ref => <Link key={ref} to={`${url}?${new URLSearchParams({ reference: ref })}`}>查看书目</Link>)}
    </div>
    {unresolved && detail && <>
      {unresolvedLink && <p className="citation-radial-inspector__token">原始标记 <code>{unresolvedLink.link.raw_target_token}</code></p>}
      {spans?.map((span, pos) => <blockquote key={pos}>{span.quote}</blockquote>)}
    </>}
    {needsDetail && !detail && !failure && <p className="hint" role="status">正在读取引用信息…</p>}
    {failure != null && <ErrorPanel title="无法读取引用信息" error={failure} />}
  </li>
}

function Occurrences({ projectId, source, target, edge, locate }: {
  projectId: string; source: GraphNode; target: GraphNode; edge: GraphEdge; locate: Locate
}) {
  return <>
    {Object.entries(edge.bibliography ?? {}).map(([id, entry]) => <figure key={id} className="citation-radial-inspector__entry">
      <figcaption>书目原文{entry.label && ` [${entry.label}]`}</figcaption>
      <blockquote>{entry.raw_text}</blockquote>
    </figure>)}
    {edge.mention_ids?.length ? <ol className="citation-radial-inspector__list">{edge.mention_ids.map((mentionId, index) =>
      <Occurrence key={mentionId} {...{ projectId, source, target, edge, mentionId, index, locate }} />)}</ol>
      : <p className="hint">当前关系没有可用的引用位置。</p>}
  </>
}

function Connections({ outgoing, node, nodes, edges, projectId, onSelect, locate }: {
  outgoing: boolean; node: GraphNode; nodes: Map<string, GraphNode>; edges: GraphEdge[]
  projectId: string; onSelect: Props['onSelect']; locate: Locate
}) {
  const heading = outgoing ? '引出的引用' : '收到的引用'
  return <section className="citation-radial-inspector__section" aria-label={heading}>
    <h4>{heading}<span>{edges.length}</span></h4>
    {edges.length === 0 && <p className="hint">当前图中没有{heading}。</p>}
    {edges.map(edge => {
      const other = nodes.get(outgoing ? edge.target : edge.source)
      if (!other) return null
      return <div key={edge.id} className="citation-radial-inspector__source" data-edge-id={edge.id}>
        <button type="button" className="citation-radial-inspector__relation" data-inspect-edge={edge.id}
          onClick={() => onSelect({ kind: 'edge', id: edge.id })}>
          <span>{citationNodeTitle(other)}</span><small>{edge.count} 次</small>
        </button>
        {!outgoing &&
          <Occurrences projectId={projectId} source={other} target={node} edge={edge} locate={locate} />}
      </div>
    })}
  </section>
}

function InspectorPanel({ graph, root, projectId, selection, node, edge, onSelect, onCenter, onClose, focusHeading }: Omit<Props, 'selection'> & {
  selection: Selection; node?: GraphNode; edge?: GraphEdge; focusHeading: RefObject<boolean>
}) {
  const [expanded, setExpanded] = useState(true)
  const [error, setError] = useState<unknown>(null)
  const [locating, setLocating] = useState(false)
  const request = useRef<AbortController | null>(null)
  const panel = useRef<HTMLElement>(null)
  const heading = useRef<HTMLHeadingElement>(null)
  const navigate = useNavigate()
  const bodyId = useId()
  const nodes = new Map(graph.nodes.map(item => [item.id, item]))
  const center = nodes.get(root)
  const source = edge && nodes.get(edge.source)
  const target = edge && nodes.get(edge.target)
  const kind = node?.kind === 'paper' ? '已导入' : node?.reference_entry_id ? '外部文献' : '书目条目待核对'
  useLayoutEffect(() => () => { request.current?.abort() }, [])
  useLayoutEffect(() => {
    if (focusHeading.current) {
      heading.current?.focus({ preventScroll: true })
      focusHeading.current = false
    }
    if (window.matchMedia?.('(max-width: 850px)').matches) {
      panel.current?.scrollIntoView({ block: 'nearest', inline: 'nearest' })
    }
  }, [focusHeading])

  const locate: Locate = async (mentionId, sourceNode, loaded) => {
    request.current?.abort()
    const controller = new AbortController()
    request.current = controller
    setError(null)
    setLocating(true)
    try {
      const detail = loaded ?? await readOccurrence(projectId, sourceNode, mentionId, controller.signal)
      if (controller.signal.aborted) return
      const span = detail.mention.source_spans[0]
      if (!span) throw new Error('这次引用缺少原文位置')
      const { paper_id, document_version_id } = detail.source
      const evidence = await spanEvidence(paper_id, document_version_id, span, controller.signal)
      if (controller.signal.aborted) return
      const path = buildEvidenceReaderPath(evidence)
      if (!path || evidence.source_id !== paper_id || evidence.document_version_id !== document_version_id) {
        throw new Error('原文位置与引用版本不匹配')
      }
      const citation = new URLSearchParams({ citation: mentionId, citation_snapshot: detail.source.id })
      navigate(`${path}&${citation}`)
    } catch (caught) {
      if (!controller.signal.aborted) setError(caught)
    } finally {
      if (!controller.signal.aborted) setLocating(false)
    }
  }
  function toggleExpanded() {
    request.current?.abort()
    setLocating(false)
    setExpanded(value => !value)
  }

  return <section ref={panel} className="citation-radial-inspector" aria-label="引用图详情"
    data-selection-kind={selection.kind} data-selection-id={selection.id} data-expanded={expanded}
    onKeyDown={event => {
      if (event.key === 'Escape') { event.stopPropagation(); event.preventDefault(); onClose() }
    }}>
    <header className="citation-radial-inspector__header">
      <strong>{node ? '节点详情' : '关系详情'}</strong>
      <button type="button" aria-expanded={expanded} aria-controls={bodyId}
        onClick={toggleExpanded}>{expanded ? '折叠详情' : '展开详情'}</button>
      <button type="button" className="citation-radial-inspector__close" onClick={onClose}
        aria-label="关闭详情" title="关闭详情"><span aria-hidden="true">×</span></button>
    </header>
    <div id={bodyId} hidden={!expanded} className="citation-radial-inspector__body">
      {node && <>
        <div className="citation-radial-inspector__intro">
          <p className="citation-radial-inspector__kind">{kind}{node.id === root && ' · 当前中心'}</p>
          <h3 ref={heading} tabIndex={-1}>{citationNodeTitle(node)}</h3>
          {(node.kind === 'paper' || node.reference_entry_id) && <dl className="citation-radial-inspector__metadata">
            <dt>作者</dt><dd>{node.authors?.length ? node.authors.join(', ') : '未提取'}</dd>
            <dt>年份</dt><dd>{node.year ?? '未提取'}</dd>
          </dl>}
          {node.kind === 'paper' && node.paper_id && <div className="citation-radial-inspector__actions">
            <Link className="button" to={`/papers/${encodeURIComponent(node.paper_id)}`}>打开当前版本</Link>
            {node.id !== root && <button className="button" type="button" onClick={() => onCenter(node.paper_id!)}>设为中心</button>}
          </div>}
          {center && node.id !== root && <p className="citation-radial-inspector__center">图中心 · {center.title}</p>}
        </div>
        {[true, false].map(outgoing => <Connections key={String(outgoing)} {...{ outgoing, node, nodes, projectId, onSelect, locate }}
          edges={graph.edges.filter(item => outgoing ? item.source === node.id : item.target === node.id)} />)}
      </>}
      {edge && source && target && <>
        <div className="citation-radial-inspector__intro">
          <h3 ref={heading} tabIndex={-1}>引用关系</h3>
          <dl className="citation-radial-inspector__endpoints">
            {([[source, '引用方'], [target, '被引用方']] as const).map(([endpoint, label]) => <div key={label}>
              <dt>{label}</dt><dd><button type="button" aria-label={`${label} ${citationNodeTitle(endpoint)}`}
                onClick={() => onSelect({ kind: 'node', id: endpoint.id })}>{citationNodeTitle(endpoint)}</button></dd>
            </div>)}
          </dl>
        </div>
        <section className="citation-radial-inspector__section" aria-label="引用位置">
          <h4>引用位置<span>出现 {edge.count} 次</span></h4>
          <Occurrences {...{ source, target, edge, projectId, locate }} />
        </section>
      </>}
      {locating && <p role="status">正在定位原文…</p>}
      {error != null && <ErrorPanel title="无法定位原文" error={error} />}
    </div>
  </section>
}

export function CitationRadialInspector(props: Props) {
  const { selection, graph, root, projectId } = props
  const focusHeading = useRef(false)
  if (!selection) return null
  const node = selection.kind === 'node' ? graph.nodes.find(item => item.id === selection.id) : undefined
  const edge = selection.kind === 'edge' ? graph.edges.find(item => item.id === selection.id) : undefined
  if (!node && !edge) return null
  return <InspectorPanel key={JSON.stringify([projectId, root, selection.kind, selection.id])}
    {...props} selection={selection} node={node} edge={edge} focusHeading={focusHeading}
    onSelect={next => { focusHeading.current = true; props.onSelect(next) }} />
}
