import { useEffect, useLayoutEffect, useRef, useState, type RefObject } from 'react'
import { useLocation } from 'react-router-dom'
import type { Graph } from '../../api/citations'
import { CitationRadialCanvas, type RadialCamera, type RadialSelection } from './CitationRadialCanvas'
import { CitationRadialInspector } from './CitationRadialInspector'

export type NetworkViewState = {
  camera: RadialCamera
  selection: RadialSelection
  revealedId: string | null
}

function restoredView(key: string, seed?: NetworkViewState): NetworkViewState | null {
  try {
    const saved = JSON.parse(sessionStorage.getItem(key) ?? 'null') as NetworkViewState | null
    if (saved && Number.isFinite(saved.camera?.x) && Number.isFinite(saved.camera.y)
      && Number.isFinite(saved.camera.zoom) && saved.camera.zoom > 0) return saved
  } catch { /* A fresh tab or unavailable storage can use the navigation seed. */ }
  return seed ?? null
}

export function CitationRadialNetwork({ projectId, graph, root, onCenter, lastView }: {
  projectId: string; graph: Graph; root: string; onCenter: (id: string) => void
  lastView: RefObject<NetworkViewState | null>
}) {
  const location = useLocation()
  const key = `citation-network:${projectId}:${root}:${location.key}:${location.search}`
  const [restored] = useState(() => restoredView(key, location.state?.networkView))
  const [view, setView] = useState(() => {
    const saved = restored ?? { camera: { x: 0, y: 0, zoom: 1 }, selection: null, revealedId: null }
    const selected = saved.selection
    const items = selected?.kind === 'node' ? graph.nodes : graph.edges
    return selected && !items.some(item => item.id === selected.id) ? { ...saved, selection: null } : saved
  })
  const workspace = useRef<HTMLDivElement>(null)
  const currentView = useRef(view)
  const [compact, setCompact] = useState(() => window.matchMedia?.('(max-width: 700px)').matches ?? false)
  useEffect(() => {
    const query = window.matchMedia?.('(max-width: 700px)')
    const update = () => setCompact(Boolean(query?.matches))
    query?.addEventListener('change', update)
    return () => query?.removeEventListener('change', update)
  }, [])
  useLayoutEffect(() => {
    currentView.current = view
    lastView.current = view
  }, [view, lastView])
  useLayoutEffect(() => {
    function save() {
      try { sessionStorage.setItem(key, JSON.stringify(currentView.current)) } catch { /* Storage can be disabled. */ }
    }
    window.addEventListener('pagehide', save)
    return () => { save(); window.removeEventListener('pagehide', save) }
  }, [key])

  function select(selection: RadialSelection) { setView(previous => ({ ...previous, selection })) }
  function inspectRelation(selection: NonNullable<RadialSelection>) {
    const edge = selection.kind === 'edge' && graph.edges.find(item => item.id === selection.id)
    const endpoints = edge ? [edge.source, edge.target] : [selection.id]
    const shown = new Set(Array.from(workspace.current?.querySelectorAll<SVGElement>('svg [data-node-id]') ?? [],
      element => element.dataset.nodeId))
    const missing = endpoints.filter(id => !shown.has(id))
    const firstHop = new Set(graph.edges.filter(item => item.source === root).map(item => item.target))
    // The inspector can also list connections outside the current fan. Reveal their branch.
    const reveal = missing.find(id => firstHop.has(id))
      ?? graph.edges.find(item => firstHop.has(item.source) && missing.includes(item.target))?.source
    setView(previous => ({ ...previous, selection, revealedId: reveal ?? previous.revealedId }))
  }
  function closeInspector() {
    const selected = view.selection
    const attribute = selected?.kind === 'node' ? 'data-node-id' : 'data-edge-id'
    const controls = workspace.current?.querySelectorAll<SVGElement>(`svg [role="button"][${attribute}]`)
    const trigger = Array.from(controls ?? []).find(item => item.getAttribute(attribute) === selected?.id)
    select(null)
    trigger?.focus({ preventScroll: true })
  }
  const rootPresent = graph.nodes.some(node => node.id === root)
  if (!rootPresent) return <p role="status">暂时无法显示起点论文的引用关系。</p>
  const missing = graph.diagnostics?.filter(d => d.startsWith('citation_snapshot_missing:')) ?? []
  const unparsed = graph.diagnostics?.filter(d => d.startsWith('source_not_parsed:')) ?? []
  const noEdges = !graph.edges.some(edge => edge.source === root)
  return <section aria-label="论文引用网络">
    <div className="citation-radial-notices" role="status">
      {graph.truncated && <p className="citation-paths__message">结果已截断。最多返回 100 个节点、300 条关系。</p>}
      {missing.length > 0 && <p className="citation-paths__message">{missing.length} 篇论文尚未建立引用索引。</p>}
      {unparsed.length > 0 && <p className="citation-paths__message">{unparsed.length} 篇论文尚未完成解析。</p>}
      {noEdges && !missing.includes(`citation_snapshot_missing:${root}`) && !unparsed.includes(`source_not_parsed:${root}`)
        && !graph.truncated && <p className="citation-paths__message">这篇论文暂无引用关系。</p>}
    </div>
    <div className="citation-radial-workspace" ref={workspace}>
      <div className="citation-radial-stage">
        <CitationRadialCanvas graph={graph} root={root} compact={compact} camera={view.camera}
          fitOnOpen={!restored && new URLSearchParams(location.search).get('depth') === '2'}
          onCamera={camera => setView(previous => ({ ...previous, camera }))} selection={view.selection}
          onSelect={select} revealedId={view.revealedId}
          onReveal={revealedId => setView(previous => ({ ...previous, revealedId, selection: { kind: 'node', id: revealedId } }))} />
      </div>
      <CitationRadialInspector graph={graph} projectId={projectId} root={root} selection={view.selection}
        onSelect={inspectRelation} onClose={closeInspector} onCenter={onCenter} />
    </div>
    <div className="citation-radial-legend" aria-label="引用网络图例">
      <span><b aria-hidden="true">●</b>已导入论文</span>
      <span><b aria-hidden="true">○</b>外部文献</span>
      <span><b aria-hidden="true">◇</b>书目待核对</span>
      <span><b aria-hidden="true">→</b>指向被引用文献</span>
    </div>
  </section>
}
