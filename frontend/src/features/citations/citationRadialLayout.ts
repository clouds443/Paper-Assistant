import type { Graph } from '../../api/citations'

type GraphNode = Graph['nodes'][number]
type GraphEdge = Graph['edges'][number]
export type RadialPoint = { x: number; y: number }
export type RadialCamera = RadialPoint & { zoom: number }
export type RadialSize = { width: number; height: number }
export type PlacedNode = RadialPoint & { node: GraphNode; radius: number; level: 0 | 1 | 2 }
export type NodeCaption = RadialPoint & { width: number }
type PlacedEdge = { edge: GraphEdge; path: string; handle: RadialPoint; guides: RadialPoint[] }
type Layout = {
  nodes: PlacedNode[]
  edges: PlacedEdge[]
  hiddenPrimary: GraphNode[]
  overflow: (RadialPoint & { radius: number }) | null
  orbit: { rx: number; ry: number } | null
  labels: Map<string, NodeCaption>
}

const collator = new Intl.Collator('zh-Hans', { sensitivity: 'base', numeric: true })
const fullTurn = 2 * Math.PI
const atAngle = (angle: number, rx: number, ry: number): RadialPoint => ({
  x: Math.cos(angle) * rx, y: Math.sin(angle) * ry,
})

function rankedTargets(nodeIndex: Map<string, GraphNode>, outgoing: GraphEdge[], excluded: Set<string>) {
  const counts = new Map<string, number>()
  for (const { target, count } of outgoing) {
    if (nodeIndex.has(target) && !excluded.has(target)) counts.set(target, (counts.get(target) ?? 0) + count)
  }
  return [...counts.keys()].map(id => nodeIndex.get(id)!).sort((a, b) =>
    counts.get(b.id)! - counts.get(a.id)! || collator.compare(a.title, b.title) ||
    (a.id < b.id ? -1 : a.id > b.id ? 1 : 0))
}

function boundary(node: PlacedNode, toward: RadialPoint, clearance: number) {
  const dx = toward.x - node.x
  const dy = toward.y - node.y
  const length = Math.hypot(dx, dy) || 1
  const ux = dx / length
  const uy = dy / length
  const diamond = node.node.kind === 'external_reference' && !node.node.reference_entry_id
  const r = node.radius / (diamond ? Math.abs(ux) + Math.abs(uy) || 1 : 1) + clearance
  return { x: node.x + ux * r, y: node.y + uy * r }
}

function routeEdge(edge: GraphEdge, a: PlacedNode, b: PlacedNode, bend: number, lane: number, obstacles: PlacedNode[]): PlacedEdge {
  const xy = (p: RadialPoint) => `${p.x} ${p.y}`
  if (a === b) {
    // Put the loop beside the node so the arrow and its target are both visible.
    const reach = a.radius + 42 + lane * 29
    const p = { x: a.x + reach, y: a.y - reach * 1.65 }
    const q = { x: a.x + reach * 1.65, y: a.y + reach * .1 }
    const start = boundary(a, p, 3)
    const end = boundary(b, q, 6)
    const guides = Array.from({ length: 25 }, (_, i) => {
      const t = i / 24, u = 1 - t
      return { x: u ** 3 * start.x + 3 * u * u * t * p.x + 3 * u * t * t * q.x + t ** 3 * end.x,
        y: u ** 3 * start.y + 3 * u * u * t * p.y + 3 * u * t * t * q.y + t ** 3 * end.y }
    })
    return { edge, path: `M ${xy(start)} C ${xy(p)} ${xy(q)} ${xy(end)}`, handle: guides[12], guides }
  }
  const dx = b.x - a.x
  const dy = b.y - a.y
  const length = Math.hypot(dx, dy) || 1
  function candidate(offset: number) {
    const control = { x: (a.x + b.x) / 2 - dy / length * offset, y: (a.y + b.y) / 2 + dx / length * offset }
    const start = boundary(a, control, a.level === 0 ? 6 : 2)
    const end = boundary(b, control, b.level === 0 ? 9 : 5)
    const guides = Array.from({ length: 25 }, (_, i) => {
      const t = i / 24, u = 1 - t
      return { x: u * u * start.x + 2 * u * t * control.x + t * t * end.x,
        y: u * u * start.y + 2 * u * t * control.y + t * t * end.y }
    })
    return { edge, path: `M ${xy(start)} Q ${xy(control)} ${xy(end)}`, guides, handle: guides[12] }
  }
  // A shared target can sit directly beyond another branch. Prefer the least
  // curvature that clears the intervening paper circles, on either side.
  let best = candidate(bend)
  function penalty(route: typeof best) {
    let intrusion = 0
    for (const p of route.guides) for (const obstacle of obstacles) {
      const margin = obstacle.radius + 17
      if (Math.abs(p.x - obstacle.x) >= margin || Math.abs(p.y - obstacle.y) >= margin) continue
      intrusion += Math.max(0, margin - Math.hypot(p.x - obstacle.x, p.y - obstacle.y))
    }
    return intrusion
  }
  let score = penalty(best)
  for (const adjustment of [60, -60, 120, -120, 190, -190, 270, -270, 370, -370]) {
    if (!score) break
    const alternative = candidate(bend + adjustment), next = penalty(alternative)
    if (next < score) { best = alternative; score = next }
  }
  return best
}

function placeEdges(edges: GraphEdge[], placed: Map<string, PlacedNode>) {
  const byDirection = new Map<string, GraphEdge[]>()
  const key = (a: string, b: string) => JSON.stringify([a, b])
  for (const edge of edges) {
    if (!placed.has(edge.source) || !placed.has(edge.target)) continue
    const direction = key(edge.source, edge.target)
    const group = byDirection.get(direction) ?? []
    group.push(edge)
    byDirection.set(direction, group)
  }
  const result: PlacedEdge[] = []
  for (const group of byDirection.values()) {
    group.sort((a, b) => collator.compare(a.id, b.id)).forEach((edge, i) => {
      const a = placed.get(edge.source)!
      const b = placed.get(edge.target)!
      const reciprocal = byDirection.has(key(edge.target, edge.source))
      const bend = reciprocal ? 32 + i * 42 : (i - (group.length - 1) / 2) * 46
      result.push(routeEdge(edge, a, b, bend, i, [...placed.values()].filter(n => n !== a && n !== b)))
    })
  }
  return result
}

function placeCaptions(nodes: PlacedNode[], edges: PlacedEdge[], size: RadialSize, compact: boolean) {
  const labels = new Map<string, NodeCaption>()
  if (compact || size.width < 650) return labels
  const occupied = nodes.map(n => ({ x: n.x, y: n.y, width: n.radius * 2 + 10, height: n.radius * 2 + 10 }))
  const curves = edges.flatMap(e => e.guides)
  for (const n of nodes) {
    if (n.level !== 1 || (n.node.kind === 'external_reference' && !n.node.reference_entry_id)) continue
    const beside = Math.abs(n.x) > 80
    for (const width of [190, 148, 106]) {
      const dx = beside ? Math.sign(n.x) * (n.radius + 8 + width / 2) : 0
      const dy = beside ? 0 : Math.sign(n.y) * (n.radius + 22)
      const x = n.x + dx, y = n.y + dy, height = 32
      if (Math.abs(x) + width / 2 > size.width / 2 - 6 || Math.abs(y) + height / 2 > size.height / 2 - 6) continue
      if (occupied.some(b => Math.abs(b.x - x) < (width + b.width) / 2 && Math.abs(b.y - y) < (height + b.height) / 2)) continue
      if (curves.some(p => Math.abs(p.x - x) < width / 2 + 4 && Math.abs(p.y - y) < height / 2 + 4)) continue
      occupied.push({ x, y, width, height })
      labels.set(n.node.id, { x: dx, y: dy, width })
      break
    }
  }
  return labels
}

function visiblePrimary(direct: GraphNode[], outgoing: Map<string, GraphEdge[]>, limit: number,
  requiredIds: readonly string[], revealedId: string | null) {
  const shown = direct.slice(0, limit)
  if (shown.length === direct.length) return shown
  const byId = new Map(direct.map(n => [n.id, n]))
  const requested = new Set(requiredIds)
  if (revealedId) requested.add(revealedId)
  const pinned = new Set([...requested].filter(id => byId.has(id)))
  // A secondary node needs one of its actual first-hop parents. Prefer a
  // branch already required, then a ranked visible branch, before replacing a slot.
  for (const id of requested) {
    if (byId.has(id)) continue
    const parents = direct.filter(n => n.kind === 'paper' && outgoing.get(n.id)?.some(e => e.target === id))
    const branch = parents.find(n => pinned.has(n.id)) ?? parents.find(n => shown.includes(n)) ?? parents[0]
    if (branch) pinned.add(branch.id)
  }
  // Assign the newly revealed branch last so the previous endpoint retains its last slot.
  const order = [...pinned].filter(id => id !== revealedId)
  if (revealedId && pinned.has(revealedId)) order.push(revealedId)
  let slot = shown.length - 1
  for (const id of order) {
    const node = byId.get(id)!
    if (shown.includes(node)) continue
    while (slot >= 0 && pinned.has(shown[slot].id)) slot--
    if (slot >= 0) shown[slot--] = node
  }
  return shown
}

export function buildRadialLayout(graph: Graph, root: string, compact: boolean, size: RadialSize, revealedId: string | null,
  requiredIds: readonly string[] = []): Layout {
  const index = new Map(graph.nodes.map(n => [n.id, n]))
  const source = index.get(root)
  if (!source) return { nodes: [], edges: [], hiddenPrimary: [], overflow: null, orbit: null, labels: new Map() }
  const outgoing = new Map<string, GraphEdge[]>()
  for (const edge of graph.edges) {
    const group = outgoing.get(edge.source) ?? []
    group.push(edge)
    outgoing.set(edge.source, group)
  }
  const direct = rankedTargets(index, outgoing.get(root) ?? [], new Set([root]))
  const limit = compact ? 6 : 12
  const shown = visiblePrimary(direct, outgoing, limit, requiredIds.filter(id => id !== root), revealedId === root ? null : revealedId)
  const hiddenPrimary = direct.filter(n => !shown.includes(n))
  const slots = shown.length + Number(hiddenPrimary.length > 0)
  const step = fullTurn / Math.max(1, slots)
  // Anchor slot positions in the viewport independently of second-hop fan size.
  const angleFor = (slot: number) => (slots === 1 ? 0 : -Math.PI / 2) + slot * step
  const r1 = compact ? 32 : 40
  const r2 = compact ? 26 : 31
  const rx = Math.min(compact ? 174 : 268, Math.max(66, size.width / 2 - r1 - 14))
  const ry = Math.min(compact ? 156 : 173, Math.max(76, size.height / 2 - r1 - 18))
  const nodes: PlacedNode[] = [{ node: source, level: 0, radius: compact ? 44 : 58, x: 0, y: 0 }]
  shown.forEach((node, slot) => nodes.push({ node, level: 1, radius: r1, ...atAngle(angleFor(slot), rx, ry) }))
  const used = new Set([root, ...direct.map(n => n.id)])
  shown.forEach((parent, slot) => {
    if (parent.kind !== 'paper') return
    const children = rankedTargets(index, outgoing.get(parent.id) ?? [], used)
    // Keep descendants in the parent's angular sector. Dense branches grow outward in rows.
    let row = 0
    let cursor = 0
    while (cursor < children.length) {
      const extra = r1 + r2 + 52 + row * (2 * r2 + 26)
      const spread = Math.min(step * .84, Math.PI * .86)
      const capacity = Math.max(1, Math.floor(spread * (Math.min(rx, ry) + extra) / (2 * r2 + 18)))
      const count = Math.min(capacity, children.length - cursor)
      const gapAngle = Math.min(spread / Math.max(1, count - 1), (2 * r2 + 30) / (Math.min(rx, ry) + extra))
      for (let i = 0; i < count; i++) {
        const node = children[cursor + i]
        const angle = angleFor(slot) + (i - (count - 1) / 2) * gapAngle
        nodes.push({ node, level: 2, radius: r2, ...atAngle(angle, rx + extra, ry + extra) })
        used.add(node.id)
      }
      cursor += count
      row++
    }
  })
  const overflow = hiddenPrimary.length ? { ...atAngle(angleFor(shown.length), rx, ry), radius: compact ? 25 : 28 } : null
  const edges = placeEdges(graph.edges, new Map(nodes.map(n => [n.node.id, n])))
  return { nodes, edges, hiddenPrimary, overflow, orbit: slots ? { rx, ry } : null,
    labels: placeCaptions(nodes, edges, size, compact) }
}

export function fitRadialCamera(layout: Layout, size: RadialSize, centerRoot = false): RadialCamera {
  const points = [
    ...layout.nodes, ...(layout.overflow ? [layout.overflow] : []),
    ...layout.edges.flatMap(edge => edge.guides.map(point => ({ ...point, radius: 4 }))),
    ...layout.nodes.flatMap(n => {
      const label = layout.labels.get(n.node.id)
      if (!label) return []
      return [{ x: n.x + label.x - label.width / 2, y: n.y + label.y - 16, radius: 0 },
        { x: n.x + label.x + label.width / 2, y: n.y + label.y + 16, radius: 0 }]
    }),
  ]
  if (!points.length) return { x: 0, y: 0, zoom: 1 }
  const left = Math.min(...points.map(p => p.x - p.radius))
  const right = Math.max(...points.map(p => p.x + p.radius))
  const top = Math.min(...points.map(p => p.y - p.radius))
  const bottom = Math.max(...points.map(p => p.y + p.radius))
  const width = centerRoot ? 2 * Math.max(-left, right) : right - left
  const height = centerRoot ? 2 * Math.max(-top, bottom) : bottom - top
  const zoom = Math.min(1.2, Math.max(1, size.width - 44) / width, Math.max(1, size.height - 44) / height)
  if (centerRoot) return { x: 0, y: 0, zoom: Math.min(1, zoom) }
  return { x: -(left + right) * zoom / 2, y: -(top + bottom) * zoom / 2, zoom }
}

// Large transparent touch targets overlap at fit-to-graph zoom. Resolve by
// distance to visible geometry, independent of SVG insertion/painting order.
export function nearestRadialEdge(edges: PlacedEdge[], point: RadialPoint, zoom: number, tolerancePx: number) {
  let dot: string | undefined
  let shortest = (2.6 + 2 / zoom) ** 2
  for (const { edge, handle } of edges) {
    const distance = (point.x - handle.x) ** 2 + (point.y - handle.y) ** 2
    if (distance < shortest) { shortest = distance; dot = edge.id }
  }
  if (dot) return dot
  let line: string | undefined
  shortest = (tolerancePx / zoom) ** 2
  for (const { edge, guides } of edges) {
    for (let i = 1; i < guides.length; i++) {
      const a = guides[i - 1], b = guides[i], dx = b.x - a.x, dy = b.y - a.y
      const along = Math.max(0, Math.min(1, ((point.x - a.x) * dx + (point.y - a.y) * dy) / (dx * dx + dy * dy || 1)))
      const distance = (point.x - a.x - along * dx) ** 2 + (point.y - a.y - along * dy) ** 2
      if (distance < shortest) { shortest = distance; line = edge.id }
    }
  }
  return line
}

export function zoomAtPoint(camera: RadialCamera, zoom: number, from: RadialPoint, to = from): RadialCamera {
  const scale = zoom / camera.zoom
  return { x: to.x - (from.x - camera.x) * scale, y: to.y - (from.y - camera.y) * scale, zoom }
}

// Approximate em widths keep East Asian glyphs and long unbroken identifiers inside the circle.
const em = (char: string) => /[\u0021-\u007e]/u.test(char) ? .56 : /\s/u.test(char) ? .3 : 1
const emWidth = (word: string) => Array.from(word).reduce((width, char) => width + em(char), 0)
export function wrapNodeTitle(title: string, maxEm: number): string[] {
  const words = title.trim().match(/[A-Za-z0-9]+|\s+|[^\s]/gu) ?? []
  const lines: string[] = []
  let line = ''
  for (const word of words) {
    if (line && line.trimEnd() && emWidth(line + word) > maxEm && emWidth(word) <= maxEm && word.trim()) {
      lines.push(line.trimEnd())
      line = ''
    }
    for (const char of word) {
      if (!line && !char.trim()) continue
      if (line && emWidth(line + char) > maxEm && char.trim()) {
        lines.push(line.trimEnd())
        line = ''
      }
      line += char
    }
  }
  if (line.trim()) lines.push(line.trimEnd())
  if (lines.length <= 2) return lines
  let last = Array.from(lines[1])
  while (last.length && emWidth(last.join('') + '…') > maxEm) last = last.slice(0, -1)
  return [lines[0], last.join('').trimEnd() + '…']
}
