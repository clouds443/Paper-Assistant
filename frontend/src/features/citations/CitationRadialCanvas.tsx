import { useEffect, useId, useLayoutEffect, useMemo, useRef, useState } from 'react'
import type { KeyboardEvent, MouseEvent, PointerEvent } from 'react'
import { citationNodeTitle, type Graph } from '../../api/citations'
import { buildRadialLayout, fitRadialCamera, nearestRadialEdge, wrapNodeTitle, zoomAtPoint } from './citationRadialLayout'
import type { NodeCaption, PlacedNode, RadialCamera, RadialPoint } from './citationRadialLayout'
import './citation-radial-canvas.css'

export type { RadialCamera } from './citationRadialLayout'
export type RadialSelection = { kind: 'node' | 'edge'; id: string } | null

type Props = {
  graph: Graph
  root: string
  compact: boolean
  selection: RadialSelection
  onSelect: (selection: RadialSelection) => void
  camera: RadialCamera
  onCamera: (camera: RadialCamera) => void
  revealedId: string | null
  onReveal: (id: string) => void
  fitOnOpen?: boolean
}
const origin = { x: 0, y: 0 }
const resetCamera = { ...origin, zoom: 1 }
const midpoint = (a: RadialPoint, b: RadialPoint) => ({ x: (a.x + b.x) / 2, y: (a.y + b.y) / 2 })
const distance = (a: RadialPoint, b: RadialPoint) => Math.hypot(a.x - b.x, a.y - b.y)

function SvgButtonKey(event: KeyboardEvent<SVGGElement>, activate: () => void) {
  if (event.key === 'Enter' || event.key === ' ') {
    event.preventDefault()
    event.stopPropagation()
    activate()
  }
}

function Icon({ name }: { name: 'plus' | 'minus' | 'center' | 'fit' | 'paper' | 'external' }) {
  const paths = {
    plus: 'M8 3v10M3 8h10', minus: 'M3 8h10',
    center: 'M8 1v3m0 8v3M1 8h3m8 0h3M11.5 8a3.5 3.5 0 1 1-7 0 3.5 3.5 0 0 1 7 0Z',
    fit: 'M2 6V2h4m4 0h4v4m0 4v4h-4m-4 0H2v-4',
    paper: 'M3.5 1.5h6L13 5v9.5H3.5zM9.5 1.5V5H13M6 8h4.5M6 10.5h4.5',
    external: 'M9 2.5h4.5V7M13.5 2.5 7 9M6.5 4H3v9h9V9.5',
  }
  return <svg viewBox="0 0 16 16" width="16" height="16" aria-hidden="true">
    <path d={paths[name]} fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" />
  </svg>
}

const kindOf = (node: Graph['nodes'][number]) => node.kind === 'paper' ? 'paper' : node.reference_entry_id ? 'external' : 'unresolved'
const statusText = { paper: '已导入', external: '外部文献', unresolved: '书目条目待核对' }

function NodeButton({ placed, caption, gradient, selected, muted, compact, zoom, onClick, onHint }: {
  placed: PlacedNode; caption?: NodeCaption; gradient: string; selected: boolean; muted: boolean; compact: boolean; zoom: number
  onClick: () => void; onHint: (text: string | null) => void
}) {
  const { node, x, y, radius, level } = placed
  const kind = kindOf(node)
  const root = level === 0
  const font = caption ? 12.5 : root ? (compact ? 12 : 14) : (compact ? 10.5 : level === 1 ? 12 : 11)
  const title = citationNodeTitle(node)
  const lines = wrapNodeTitle(title, (caption?.width ?? radius * (kind === 'unresolved' ? 1.26 : 1.57)) / font)
  const firstBaseline = caption ? caption.y + (lines.length === 1 ? 4 : -2) : lines.length === 1 ? font * .85 : font * .24
  const labelX = caption ? caption.x - Math.sign(caption.x) * caption.width / 2 : 0
  const align = caption?.x ? (caption.x > 0 ? 'start' : 'end') : 'middle'
  const shape = kind === 'unresolved' ? 'diamond' : 'circle'
  const halo = radius + (root ? 9 : 5)
  return <g role="button" tabIndex={0} className="citation-radial__node" data-node-id={node.id} data-level={level}
    data-kind={kind} data-muted={muted} aria-pressed={selected} aria-label={`${root ? '当前论文' : statusText[kind]}，${title}`}
    transform={`translate(${x} ${y})`} onClick={onClick} onKeyDown={e => SvgButtonKey(e, onClick)}
    onPointerEnter={e => { if (e.pointerType === 'mouse') onHint(title) }} onPointerLeave={() => onHint(null)}
    onFocus={() => onHint(title)} onBlur={() => onHint(null)}>
    <title>{title}</title>
    <circle className="citation-radial__node-hit" r={Math.max(radius, 22 / zoom)} fill="transparent" />
    <circle className="citation-radial__halo" r={halo} />
    {root && <circle className="citation-radial__root-rim" r={radius + 4} />}
    {shape === 'diamond'
      ? <path className="citation-radial__shape" d={`M0 ${-radius} L${radius} 0 0 ${radius} ${-radius} 0Z`} />
      : <circle className="citation-radial__shape" r={radius} style={root ? { fill: `url(#${gradient})` } : undefined} />}
    {root ? <text className="citation-radial__root-label" y={-radius * .40} textAnchor="middle">当前论文</text>
      : <g className="citation-radial__glyph" transform={caption ? 'translate(-12 -12) scale(1.5)' : `translate(-7 ${-radius * .68}) scale(.875)`}>
        {kind === 'unresolved' ? <text x="8" y="13" textAnchor="middle" fontSize="15" fontWeight="700">?</text>
          : <Icon name={kind} />}
      </g>}
    {caption && <rect x={caption.x - caption.width / 2 - 4} y={caption.y - 18} width={caption.width + 8} height={36} fill="transparent" />}
    <text className="citation-radial__title" data-caption={!!caption} textAnchor={align} fontSize={font}>
      {lines.map((line, i) => <tspan key={i} x={labelX} y={firstBaseline + i * font * 1.12}>{line}</tspan>)}
    </text>
  </g>
}

export function CitationRadialCanvas({ graph, root, compact, selection, onSelect, camera, onCamera, revealedId, onReveal, fitOnOpen = false }: Props) {
  const svg = useRef<SVGSVGElement>(null)
  const overflowButton = useRef<SVGGElement>(null)
  const popup = useRef<HTMLDivElement>(null)
  const uid = useId().replace(/[^a-zA-Z0-9_-]/g, '')
  const gradient = 'citation-sphere-' + uid
  const marker = 'citation-direction-' + uid
  const [size, setSize] = useState({ width: compact ? 350 : 740, height: compact ? 390 : 480, measured: false })
  const [open, setOpen] = useState(false)
  const [hint, setHint] = useState<string | null>(null)
  const points = useRef(new Map<number, RadialPoint>())
  const start = useRef<RadialPoint>(origin)
  const suppressClick = useRef(false)
  const liveCamera = useRef(camera)
  liveCamera.current = camera
  const cameraSink = useRef(onCamera)
  cameraSink.current = onCamera
  const move = (next: RadialCamera) => {
    liveCamera.current = next
    cameraSink.current(next)
  }
  const selectedEdge = selection?.kind === 'edge' ? graph.edges.find(edge => edge.id === selection.id) : undefined
  const selectedNodeId = selection?.kind === 'node' ? selection.id : null
  const layout = useMemo(() => {
    const required = selectedEdge ? [selectedEdge.source, selectedEdge.target] : selectedNodeId ? [selectedNodeId] : []
    return buildRadialLayout(graph, root, compact, size, revealedId, required)
  }, [graph, root, compact, size, revealedId, selectedEdge, selectedNodeId])
  const fit = useMemo(() => fitRadialCamera(layout, size), [layout, size])
  const minZoom = Math.min(.3, fit.zoom)
  const clampZoom = (value: number) => Math.min(3.5, Math.max(minZoom, value))
  const changeZoom = (factor: number) => move(zoomAtPoint(liveCamera.current, clampZoom(liveCamera.current.zoom * factor), origin))
  const names = useMemo(() => new Map(graph.nodes.map(n => [n.id, citationNodeTitle(n)])), [graph.nodes])
  const related = useMemo(() => {
    const nodes = new Set<string>()
    const edges = new Set<string>()
    if (selection?.kind === 'node') nodes.add(selection.id)
    for (const { edge } of layout.edges) {
      if (selection?.kind === 'node' ? edge.source === selection.id || edge.target === selection.id : edge.id === selection?.id) {
        nodes.add(edge.source)
        nodes.add(edge.target)
        edges.add(edge.id)
      }
    }
    return { nodes, edges }
  }, [selection, layout])
  const active = !!(related.nodes.size || related.edges.size)

  useLayoutEffect(() => {
    const element = svg.current
    if (!element) return
    function measure() {
      const bounds = element!.getBoundingClientRect()
      if (bounds.width > 0 && bounds.height > 0) {
        setSize(old => old.measured && old.width === bounds.width && old.height === bounds.height
          ? old : { width: bounds.width, height: bounds.height, measured: true })
      }
    }
    measure()
    if (typeof ResizeObserver === 'undefined') {
      window.addEventListener('resize', measure)
      return () => window.removeEventListener('resize', measure)
    }
    const observer = new ResizeObserver(measure)
    observer.observe(element)
    return () => observer.disconnect()
  }, [])

  const initialFitPending = useRef(fitOnOpen)
  useLayoutEffect(() => {
    if (!initialFitPending.current || !size.measured) return
    initialFitPending.current = false
    const framed = fitRadialCamera(layout, size, true)
    if (framed.zoom < 1) move(framed)
  }, [layout, size])

  useEffect(() => {
    const element = svg.current
    if (!element) return
    function wheel(event: WheelEvent) {
      event.preventDefault()
      const bounds = element!.getBoundingClientRect()
      const focal = { x: event.clientX - bounds.left - bounds.width / 2, y: event.clientY - bounds.top - bounds.height / 2 }
      const delta = event.deltaY * (event.deltaMode === 1 ? 16 : event.deltaMode === 2 ? bounds.height : 1)
      const zoom = Math.min(3.5, Math.max(minZoom, liveCamera.current.zoom * Math.exp(-delta * .002)))
      move(zoomAtPoint(liveCamera.current, zoom, focal))
    }
    element.addEventListener('wheel', wheel, { passive: false })
    return () => element.removeEventListener('wheel', wheel)
  }, [minZoom])

  // A restored camera already includes its previous reveal; only an explicit new reveal moves it.
  const previousReveal = useRef(revealedId)
  useLayoutEffect(() => {
    if (previousReveal.current === revealedId) return
    previousReveal.current = revealedId
    const paper = layout.nodes.find(n => n.node.id === revealedId)
    if (!paper) return
    const zoom = Math.max(1, liveCamera.current.zoom)
    move({ x: -paper.x * zoom, y: -paper.y * zoom, zoom })
    const button = Array.from(svg.current?.querySelectorAll<SVGGElement>('[data-node-id]') ?? [])
      .find(n => n.dataset.nodeId === revealedId)
    button?.focus({ preventScroll: true })
  }, [revealedId, layout])
  useEffect(() => {
    if (open) popup.current?.querySelector<HTMLButtonElement>('.citation-radial__choices button')?.focus({ preventScroll: true })
  }, [open])

  function localPoint(event: PointerEvent<SVGSVGElement>) {
    const box = event.currentTarget.getBoundingClientRect()
    return { x: event.clientX - box.left - box.width / 2, y: event.clientY - box.top - box.height / 2 }
  }
  function pointerDown(event: PointerEvent<SVGSVGElement>) {
    if (event.button !== 0) return
    const point = localPoint(event)
    if (points.current.size === 0) {
      start.current = point
      suppressClick.current = false
    } else suppressClick.current = true
    points.current.set(event.pointerId, point)
    // Capture at the original element so a stationary pointer still clicks its node/edge.
    if (event.target instanceof Element) event.target.setPointerCapture?.(event.pointerId)
  }
  function pointerMove(event: PointerEvent<SVGSVGElement>) {
    const old = points.current.get(event.pointerId)
    if (!old) return
    const point = localPoint(event)
    const other = [...points.current.entries()].find(([id]) => id !== event.pointerId)?.[1]
    points.current.set(event.pointerId, point)
    const current = liveCamera.current
    if (other) {
      const before = distance(old, other)
      if (before > 1) move(zoomAtPoint(current, clampZoom(current.zoom * distance(point, other) / before),
        midpoint(old, other), midpoint(point, other)))
    } else {
      const from = suppressClick.current ? old : start.current
      if (!suppressClick.current && distance(point, from) < 6) return
      suppressClick.current = true
      move({ ...current, x: current.x + point.x - from.x, y: current.y + point.y - from.y })
    }
  }
  function keyboard(event: KeyboardEvent<SVGSVGElement>) {
    const deltas: Record<string, RadialPoint> = {
      ArrowLeft: { x: 40, y: 0 }, ArrowRight: { x: -40, y: 0 }, ArrowUp: { x: 0, y: 40 }, ArrowDown: { x: 0, y: -40 },
    }
    if (event.altKey || event.ctrlKey || event.metaKey) return
    if (event.key === '+' || event.key === '=') changeZoom(1.25)
    else if (event.key === '-') changeZoom(.8)
    else if (event.key === 'Home') move(resetCamera)
    else if (deltas[event.key]) move({ ...camera, x: camera.x + deltas[event.key].x, y: camera.y + deltas[event.key].y })
    else return
    event.preventDefault()
  }
  function pickPhysicalEdge(event: MouseEvent<SVGSVGElement>) {
    if (suppressClick.current) { event.preventDefault(); event.stopPropagation(); return }
    if (!event.detail || !(event.target instanceof Element)) return
    const narrow = event.target.classList.contains('citation-radial__node-hit')
    if (!narrow && !event.target.closest('[data-hit-edge], [data-edge-id]')) return
    const bounds = event.currentTarget.getBoundingClientRect()
    const point = { x: (event.clientX - bounds.left - size.width / 2 - camera.x) / camera.zoom,
      y: (event.clientY - bounds.top - size.height / 2 - camera.y) / camera.zoom }
    const id = nearestRadialEdge(layout.edges, point, camera.zoom, narrow ? 4 : 22)
    if (id) { event.stopPropagation(); onSelect({ kind: 'edge', id }) }
  }
  function closeOverflow() {
    setOpen(false)
    overflowButton.current?.focus({ preventScroll: true })
  }
  const openOverflow = () => setOpen(true)
  const overflowLabel = `展开其余 ${layout.hiddenPrimary.length} 篇`
  const rootTitle = names.get(root)

  return <div className="citation-radial" data-compact={compact}>
    <div className="citation-radial__tools" role="group" aria-label="图谱视图控制">
      <strong className="citation-radial__current" title={rootTitle}>{rootTitle}</strong>
      <button type="button" aria-label="缩小" title="缩小" onClick={() => changeZoom(.8)} disabled={camera.zoom <= minZoom}><Icon name="minus" /></button>
      <output aria-label="图谱缩放比例">{Math.round(camera.zoom * 100)}%</output>
      <button type="button" aria-label="放大" title="放大" onClick={() => changeZoom(1.25)} disabled={camera.zoom >= 3.5}><Icon name="plus" /></button>
      <i aria-hidden="true" />
      <button type="button" aria-label="回到中心" title="回到中心" onClick={() => move(resetCamera)}><Icon name="center" /><span>回到中心</span></button>
      <button type="button" aria-label="适应全图" title="适应全图" onClick={() => move(fit)}><Icon name="fit" /><span>适应全图</span></button>
    </div>
    <div className="citation-radial__viewport">
      <svg className="citation-radial__svg" data-testid="citation-radial-canvas" data-camera-x={camera.x} data-camera-y={camera.y} data-camera-zoom={camera.zoom}
        ref={svg} role="group" aria-label="论文引用网络画布" tabIndex={0} onKeyDown={keyboard}
        onPointerDown={pointerDown} onPointerMove={pointerMove} onPointerUp={e => points.current.delete(e.pointerId)}
        onPointerCancel={e => { points.current.delete(e.pointerId); suppressClick.current = true }}
        onLostPointerCapture={e => points.current.delete(e.pointerId)}
        onClickCapture={pickPhysicalEdge}>
        <defs>
          <radialGradient id={gradient} cx="32%" cy="24%" r="86%">
            <stop offset="0%" stopColor="#7395e3" /><stop offset="55%" stopColor="#4269b5" /><stop offset="100%" stopColor="#28457f" />
          </radialGradient>
          {[false, true].map(emphasis => <marker key={String(emphasis)} id={marker + emphasis} viewBox="0 0 10 10" refX="9" refY="5"
            markerWidth="7" markerHeight="7" orient="auto" markerUnits="userSpaceOnUse">
            <path d="M0 0 10 5 0 10 2.2 5Z" className={emphasis ? 'citation-radial__arrow--on' : 'citation-radial__arrow'} />
          </marker>)}
        </defs>
        <g transform={`translate(${size.width / 2 + camera.x} ${size.height / 2 + camera.y}) scale(${camera.zoom})`}>
          {layout.orbit && <ellipse className="citation-radial__orbit" {...layout.orbit} aria-hidden="true" />}
          <g aria-hidden="true">{layout.edges.map(({ edge, path }) =>
            <path key={edge.id} d={path} data-hit-edge={edge.id} className="citation-radial__edge-hit" vectorEffect="non-scaling-stroke"
              onClick={() => onSelect({ kind: 'edge', id: edge.id })} />
          )}</g>
          {layout.edges.map(({ edge, path, handle }) => {
            const selected = selection?.kind === 'edge' && selection.id === edge.id
            const highlighted = related.edges.has(edge.id)
            const label = `${names.get(edge.source)} 引用 ${names.get(edge.target)}，正文出现 ${edge.count} 次`
            const activate = () => onSelect({ kind: 'edge', id: edge.id })
            return <g key={edge.id} className="citation-radial__edge" role="button" tabIndex={0} data-edge-id={edge.id}
              data-highlighted={highlighted} data-muted={active && !highlighted} aria-pressed={selected} aria-label={label}
              onClick={activate} onKeyDown={e => SvgButtonKey(e, activate)}>
              <title>{label}</title>
              <path d={path} className="citation-radial__line" strokeWidth={(selected ? 2.5 : 1) + Math.min(2.5, Math.log2(1 + edge.count) * .47)}
                markerEnd={`url(#${marker + highlighted})`} />
              <circle className="citation-radial__edge-handle" cx={handle.x} cy={handle.y} r={22 / camera.zoom} />
              <circle className="citation-radial__edge-dot" cx={handle.x} cy={handle.y} r={selected ? 4 : 2.6} />
            </g>
          })}
          {layout.nodes.map(n => <NodeButton key={n.node.id} placed={n} caption={layout.labels.get(n.node.id)} gradient={gradient} compact={compact} zoom={camera.zoom} onHint={setHint}
            selected={selection?.kind === 'node' && selection.id === n.node.id} muted={active && !related.nodes.has(n.node.id)}
            onClick={() => onSelect({ kind: 'node', id: n.node.id })} />)}
          {layout.overflow && <g className="citation-radial__overflow" ref={overflowButton} role="button" tabIndex={0}
            aria-label={overflowLabel} aria-expanded={open} aria-controls={'citation-overflow-' + uid} onClick={openOverflow}
            transform={`translate(${layout.overflow.x} ${layout.overflow.y})`} onKeyDown={e => SvgButtonKey(e, openOverflow)}>
            <title>{overflowLabel}</title><circle r={Math.max(layout.overflow.radius, 22 / camera.zoom)} fill="transparent" />
            <circle className="citation-radial__overflow-ring" r={layout.overflow.radius} />
            <text textAnchor="middle" y="6">+{layout.hiddenPrimary.length}</text>
          </g>}
        </g>
      </svg>
      {selectedEdge && <output className="citation-radial__count">正文出现 {selectedEdge.count} 次</output>}
      {hint && !open && <div role="tooltip" className="citation-radial__hint">{hint}</div>}
      {open && layout.hiddenPrimary.length > 0 && <div className="citation-radial__popup" role="group" ref={popup} id={'citation-overflow-' + uid}
        aria-label="其余直接引用" onKeyDown={e => { if (e.key === 'Escape') { e.stopPropagation(); closeOverflow() } }}>
        <div className="citation-radial__popup-heading"><strong>其余直接引用</strong>
          <button type="button" aria-label="关闭其余直接引用" onClick={closeOverflow}>×</button></div>
        <div className="citation-radial__choices">{layout.hiddenPrimary.map(n => <button type="button" key={n.id}
          onClick={() => { setOpen(false); onReveal(n.id); onSelect({ kind: 'node', id: n.id }) }}>{citationNodeTitle(n)}</button>)}</div>
      </div>}
    </div>
  </div>
}
