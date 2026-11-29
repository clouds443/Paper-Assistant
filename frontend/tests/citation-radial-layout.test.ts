import { describe, expect, it } from 'vitest'
import type { Graph } from '../src/api/citations'
import { buildRadialLayout, fitRadialCamera, zoomAtPoint, wrapNodeTitle } from '../src/features/citations/citationRadialLayout'

const paper = (id: string, title = id): Graph['nodes'][number] => ({ id, title, kind: 'paper', paper_id: id })
const edge = (source: string, target: string, count = 1, id = source + target): Graph['edges'][number] => ({ source, target, count, id })
const size = { width: 350, height: 410 }
const graph: Graph = {
  nodes: [paper('r'), paper('b', 'Beta'), paper('a', 'Alpha'), paper('c', 'Alpha'), paper('shared'), paper('child')],
  edges: [edge('r', 'c'), edge('r', 'a'), edge('r', 'b', 4), edge('b', 'child'), edge('a', 'shared'), edge('b', 'shared'), edge('b', 'r'), edge('r', 'r')],
  truncated: false,
}

describe('citation radial layout', () => {
  it('ranks direct targets by root edge count, title then id; another depth never shifts their positions', () => {
    const shallow = buildRadialLayout({ ...graph, edges: graph.edges.filter(e => e.source === 'r') }, 'r', true, size, null)
    const deep = buildRadialLayout(graph, 'r', true, size, null)
    const first = deep.nodes.filter(n => n.level === 1)
    expect(first.map(n => n.node.id)).toEqual(['b', 'a', 'c'])
    expect(first).toEqual(shallow.nodes.filter(n => n.level === 1))
    expect(deep.nodes.filter(n => n.node.id === 'shared')).toHaveLength(1)
    expect(deep.edges.map(e => e.edge.id)).toEqual(expect.arrayContaining(['ashared', 'bshared', 'br', 'rr']))
    const b = first[0]
    const child = deep.nodes.find(n => n.node.id === 'child')!
    expect(b.x * child.x + b.y * child.y).toBeGreaterThan(b.x * b.x + b.y * b.y)
  })

  it.each([[true, 6], [false, 12]] as const)('caps primary nodes and can substitute a hidden target, compact=%s', (compact, cap) => {
    const targets = Array.from({ length: 18 }, (_, i) => paper(String(i).padStart(2, '0')))
    const dense = { ...graph, nodes: [paper('r'), ...targets], edges: targets.map(n => edge('r', n.id)) }
    const layout = buildRadialLayout(dense, 'r', compact, size, '17')
    expect(layout.nodes.filter(n => n.level === 1)).toHaveLength(cap)
    expect(layout.nodes.some(n => n.node.id === '17')).toBe(true)
    expect(layout.hiddenPrimary.map(n => n.id)).toContain(targets[cap - 1].id)
    expect(layout.hiddenPrimary).toHaveLength(18 - cap)
    expect(layout.overflow).toBeTruthy()
  })

  it('keeps visible handles apart for reciprocal, parallel and self-loop edges and fits their bounds', () => {
    const complex = { ...graph, edges: [...graph.edges, edge('r', 'b', 1, 'again')] }
    const layout = buildRadialLayout(complex, 'r', true, size, null)
    const group = layout.edges.filter(e => ['br', 'rb', 'again', 'rr'].includes(e.edge.id))
    expect(new Set(group.map(e => JSON.stringify(e.handle))).size).toBe(4)
    expect(group.every(e => !/NaN|Infinity/.test(e.path))).toBe(true)
    const camera = fitRadialCamera(layout, size)
    for (const point of [...layout.nodes, ...layout.edges.map(e => e.handle)]) {
      expect(Math.abs(point.x * camera.zoom + camera.x)).toBeLessThan(size.width / 2)
      expect(Math.abs(point.y * camera.zoom + camera.y)).toBeLessThan(size.height / 2)
    }
  })

  it.each([[true, 6], [false, 12]] as const)('preserves both overflow endpoints and the previously revealed slot, compact=%s', (compact, cap) => {
    const papers = Array.from({ length: cap + 2 }, (_, i) => paper('n' + (i + 1)))
    const first = papers[cap].id, second = papers[cap + 1].id
    const focus = edge(first, second)
    const dense = { ...graph, nodes: [paper('r'), ...papers], edges: [...papers.map(n => edge('r', n.id)), focus] }
    const before = buildRadialLayout(dense, 'r', compact, size, first)
    const after = buildRadialLayout(dense, 'r', compact, size, second, [first, second])
    expect(after.nodes.find(n => n.node.id === first)).toEqual(before.nodes.find(n => n.node.id === first))
    expect(after.nodes.filter(n => n.level === 1)).toHaveLength(cap)
    expect(after.edges.some(e => e.edge.id === focus.id)).toBe(true)
    const lastRanked = papers[cap - 1].id
    const anchored = buildRadialLayout(dense, 'r', compact, size, second, [lastRanked, second])
    expect(anchored.nodes.filter(n => n.level === 1).map(n => n.node.id)).toEqual([
      ...papers.slice(0, cap - 2).map(n => n.id), second, lastRanked,
    ])
  })

  it('makes both required second-hop endpoints visible via their branches, preferring an already visible parent for a shared child', () => {
    const direct = Array.from({ length: 8 }, (_, i) => paper('n' + (i + 1)))
    const dense = { ...graph, nodes: [paper('r'), ...direct, paper('x'), paper('y')], edges: [
      ...direct.map(n => edge('r', n.id)), edge('n7', 'x'), edge('n8', 'y'), edge('x', 'y'),
    ] }
    const visible = (edges: Graph['edges']) => buildRadialLayout({ ...dense, edges }, 'r', true, size, 'n8', ['x', 'y'])
    const disjoint = visible(dense.edges)
    expect(disjoint.edges.some(e => e.edge.id === 'xy')).toBe(true)
    expect(disjoint.nodes.filter(n => n.level === 1)).toHaveLength(6)
    const shared = visible([...dense.edges, edge('n3', 'x')])
    expect(shared.nodes.some(n => n.node.id === 'n7')).toBe(false)
    expect(shared.edges.some(e => e.edge.id === 'xy')).toBe(true)
  })

  it('preserves focal world coordinates when wheel zooms or two fingers pan and zoom', () => {
    const camera = { x: 20, y: -10, zoom: 1 }
    expect(zoomAtPoint(camera, 2, { x: 50, y: 30 })).toEqual({ x: -10, y: -50, zoom: 2 })
    expect(zoomAtPoint(camera, 2, { x: 50, y: 30 }, { x: 65, y: 20 })).toEqual({ x: 5, y: -60, zoom: 2 })
  })

  it('routes a cross-branch edge around the center and the other paper along its path', () => {
    const rows = ['root', 'north', 'east', 'south', 'west', 'child']
    const dense = { ...graph, nodes: rows.map(id => paper(id)), edges: [
      edge('root', 'north', 4), edge('root', 'east', 3), edge('root', 'south', 2), edge('root', 'west'),
      edge('north', 'child'), edge('south', 'child'),
    ] }
    const layout = buildRadialLayout(dense, 'root', true, size, null)
    const route = layout.edges.find(e => e.edge.id === 'southchild')!
    const [x0, y0, cx, cy, x1, y1] = route.path.replace(/[MQ]/g, '').trim().split(/\s+/).map(Number)
    for (let i = 0; i <= 24; i++) {
      const t = i / 24, a = 1 - t
      const x = a * a * x0 + 2 * a * t * cx + t * t * x1
      const y = a * a * y0 + 2 * a * t * cy + t * t * y1
      for (const n of layout.nodes.filter(n => ['root', 'north'].includes(n.node.id))) {
        expect(Math.hypot(x - n.x, y - n.y)).toBeGreaterThan(n.radius + 4)
      }
    }
  })

  it('wraps Chinese and Latin titles to at most two lines with an ellipsis only when truncated', () => {
    expect(wrapNodeTitle('Alpha', 7)).toEqual(['Alpha'])
    expect(wrapNodeTitle('Graph search', 5)).toEqual(['Graph', 'search'])
    const long = wrapNodeTitle('论文阅读助手的引用网络与其他文章的关系', 4)
    expect(long).toHaveLength(2)
    expect(long[1]).toMatch(/…$/)
  })

  it('uses available desktop room for longer labels while keeping their full text boxes in view', () => {
    const wide = { width: 1120, height: 510 }
    const direct = { ...graph, edges: graph.edges.filter(e => e.source === 'r' && e.source !== e.target) }
    const layout = buildRadialLayout(direct, 'r', false, wide, null)
    expect(layout.labels.size).toBeGreaterThan(0)
    for (const [id, label] of layout.labels) {
      const node = layout.nodes.find(n => n.node.id === id)!
      expect(label.width).toBeGreaterThan(90)
      expect(Math.abs(node.x + label.x) + label.width / 2).toBeLessThan(wide.width / 2)
    }
    expect(buildRadialLayout(direct, 'r', true, size, null).labels.size).toBe(0)
  })
})
