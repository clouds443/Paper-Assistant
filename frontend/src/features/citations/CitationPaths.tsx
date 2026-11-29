import { useMemo } from 'react'
import { Link } from 'react-router-dom'
import { citationNodeTitle, type Graph } from '../../api/citations'

type Node = Graph['nodes'][number]
type Edge = Graph['edges'][number]
type Branch = { node: Node; edge: Edge }
type SelectRoot = (paperId: string) => void

const enc = encodeURIComponent

function indexPaths(graph: Graph) {
  const nodes = new Map(graph.nodes.map(node => [node.id, node]))
  const branches = new Map<string, Branch[]>()
  for (const edge of graph.edges) {
    const node = nodes.get(edge.target)
    if (!node || !nodes.has(edge.source)) continue
    const outgoing = branches.get(edge.source) ?? []
    outgoing.push({ node, edge })
    branches.set(edge.source, outgoing)
  }
  return { nodes, branches }
}

function PathNode({ node, level, terminal, bibliographyPath, onSelect }: {
  node: Node; level: 0 | 1 | 2; terminal?: boolean; bibliographyPath?: string; onSelect?: SelectRoot
}) {
  const paperId = node.paper_id
  const kind = node.kind === 'paper' ? 'paper' : node.reference_entry_id ? 'external' : 'unresolved'
  const status = {
    paper: { text: '已导入', symbol: '✓' },
    external: { text: '外部文献', symbol: '↗' },
    unresolved: { text: '书目条目待核对', symbol: '?' },
  }[kind]
  const Heading = level === 0 ? 'h3' : level === 1 ? 'h4' : 'h5'
  return <article className="citation-path__node" data-kind={kind} data-level={level}>
    <div className="citation-path__node-meta">
      <span className="citation-path__status"><span aria-hidden="true">{status.symbol}</span><span>{status.text}</span></span>
      <span className="citation-path__level">{['起点', '第一跳', '第二跳'][level]}</span>
    </div>
    <Heading>{citationNodeTitle(node)}</Heading>
    {terminal && <p className="citation-path__cycle"><span aria-hidden="true">↶</span> 回到起点</p>}
    {paperId && <div className="citation-path__actions">
      <Link className="button" to={`/papers/${enc(paperId)}`} aria-label={`打开 ${node.title} 当前版本`}>打开当前版本</Link>
      {onSelect && !terminal && <button className="button" type="button" aria-label={`设 ${node.title} 为起点`}
        onClick={() => onSelect(paperId)}>设为起点</button>}
    </div>}
    {kind === 'external' && bibliographyPath && <div className="citation-path__actions">
      <Link className="button" to={bibliographyPath}>查看书目</Link>
    </div>}
  </article>
}

function PathStep({ branch, level, terminal, projectId, onSelect }: {
  branch: Branch; level: 1 | 2; terminal: boolean; projectId: string; onSelect: SelectRoot
}) {
  const { edge, node } = branch
  const mentions = edge.mention_ids ?? []
  const mentionPath = (id: string) => `/projects/${enc(projectId)}/citations/${enc(id)}`
  const bibliographyPath = mentions[0] && node.reference_entry_id
    ? `${mentionPath(mentions[0])}?${new URLSearchParams({ reference: node.reference_entry_id })}` : undefined
  return <div className="citation-path__step">
    <PathNode node={node} level={level} terminal={terminal} onSelect={onSelect} bibliographyPath={bibliographyPath} />
    <div className="citation-path__edge">
      <span>出现 {edge.count} 次</span>
      {mentions.length > 0 && <details>
        <summary>查看引用位置（{mentions.length} 处）</summary>
        <ul>{mentions.map((id, index) => <li key={id}>
          <Link to={mentionPath(id)}>查看引用位置 {index + 1}</Link>
        </li>)}</ul>
      </details>}
    </div>
  </div>
}

export function CitationPaths({ graph, projectId, root, depth, onSelect }: {
  graph: Graph; projectId: string; root?: string; depth: 1 | 2; onSelect: SelectRoot
}) {
  const { nodes, branches } = useMemo(() => indexPaths(graph), [graph])
  const sources = root ? [root] : [...branches.keys()]
  const missingIndexCount = graph.diagnostics?.filter(value => value.startsWith('citation_snapshot_missing:')).length ?? 0
  const pendingParseCount = graph.diagnostics?.filter(value => value.startsWith('source_not_parsed:')).length ?? 0
  return <section className="citation-paths__results">
    <h2>{root ? '引用路径' : '项目概览'}</h2>
    {graph.truncated && <p className="citation-paths__message" role="status">结果已截断。最多展示 100 个节点、300 条关系，可切换起点缩小范围。</p>}
    {missingIndexCount > 0 && <p className="citation-paths__message" role="status">{missingIndexCount} 篇论文缺少引用索引，可打开论文建立索引。</p>}
    {pendingParseCount > 0 && <p className="citation-paths__message" role="status">{pendingParseCount} 篇论文尚未解析，解析后可查看其引用。</p>}
    {!sources.length && <p role="status">当前项目尚无可展示的引用关系。</p>}
    {sources.map(id => {
      const source = nodes.get(id)
      const direct = branches.get(id) ?? []
      if (!source) return <p key={id} role="status">暂时无法显示起点论文的引用关系。</p>
      return <section key={id} className="citation-path__group" aria-label={`${source.title} 的直接引用`}>
        <PathNode node={source} level={0} onSelect={root ? undefined : onSelect} />
        {direct.length === 0 && <p className="citation-paths__message" role="status">这篇论文暂无可展示的引用关系。</p>}
        <ol className="citation-path__branches">
          {direct.map(branch => {
            const terminal = branch.node.id === id
            const children = depth === 2 && !terminal && branch.node.kind === 'paper'
              ? branches.get(branch.node.id) ?? [] : []
            return <li key={branch.edge.id}>
              <section className={`citation-path__branch${children.length ? ' citation-path__branch--expanded' : ''}`}
                aria-label={`经 ${citationNodeTitle(branch.node)} 的引用路径`}>
                <PathStep branch={branch} level={1} terminal={terminal} projectId={projectId} onSelect={onSelect} />
                {children.length > 0 && <ol className="citation-path__leaves">
                  {children.map(child => <li key={child.edge.id}>
                    <PathStep branch={child} level={2} terminal={child.node.id === id} projectId={projectId} onSelect={onSelect} />
                  </li>)}
                </ol>}
              </section>
            </li>
          })}
        </ol>
      </section>
    })}
  </section>
}
