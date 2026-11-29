// @vitest-environment jsdom
import '@testing-library/jest-dom/vitest'
import { useState } from 'react'
import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import type { Graph } from '../src/api/citations'
import { CitationRadialCanvas, type RadialCamera, type RadialSelection } from '../src/features/citations/CitationRadialCanvas'

afterEach(cleanup)
const nodes: Graph['nodes'] = Array.from({ length: 9 }, (_, i) => ({ id: String(i), title: `Paper ${i}`, kind: 'paper' }))
const graph: Graph = { nodes, edges: nodes.slice(1).map(n => ({ id: 'e' + n.id, source: '0', target: n.id, count: Number(n.id) })), truncated: false }

function mount(network = graph, fitOnOpen = false) {
  const select = vi.fn()
  function Canvas() {
    const [camera, setCamera] = useState<RadialCamera>({ x: 0, y: 0, zoom: 1 })
    const [selection, setSelection] = useState<RadialSelection>(null)
    const [revealed, setRevealed] = useState<string | null>(null)
    return <CitationRadialCanvas graph={network} root="0" compact selection={selection} fitOnOpen={fitOnOpen}
      camera={camera} onCamera={setCamera} onSelect={s => { select(s); setSelection(s) }}
      revealedId={revealed} onReveal={setRevealed} />
  }
  render(<Canvas />)
  return { select, svg: screen.getByTestId('citation-radial-canvas') }
}

it('selects by keyboard and click, highlights only neighboring graph items and exposes selected edge count', () => {
  const { svg, select } = mount()
  const paper = svg.querySelector('[data-node-id="8"]')!
  fireEvent.keyDown(paper, { key: 'Enter' })
  expect(select).toHaveBeenLastCalledWith({ kind: 'node', id: '8' })
  expect(svg.querySelector('[data-node-id="0"]')).not.toHaveAttribute('data-muted', 'true')
  expect(svg.querySelector('[data-node-id="7"]')).toHaveAttribute('data-muted', 'true')
  fireEvent.click(svg.querySelector('[data-edge-id="e8"]')!)
  expect(select).toHaveBeenLastCalledWith({ kind: 'edge', id: 'e8' })
  expect(screen.getByText('正文出现 8 次')).toBeVisible()
})

function largeFan() {
  const names = ['0', ...Array.from({ length: 8 }, (_, i) => 'n' + (i + 1)), ...Array.from({ length: 23 }, (_, i) => 'E' + i)]
  const links = (s: string, t: string, count = 1) => ({ id: s + '-' + t, source: s, target: t, count })
  return { nodes: names.map(id => ({ id, kind: 'paper' as const, title: id })), truncated: false,
    edges: [...names.slice(1, 9).map((id, i) => links('0', id, 9 - i)), links('n1', '0'), links('n7', 'n8'),
      ...names.slice(9).map(id => links('n1', id)), links('n2', 'E0')] }
}

it('selects the visible reciprocal dot under a neighboring enlarged hit area at full-graph zoom', () => {
  const { svg, select } = mount(largeFan())
  fireEvent.click(screen.getByRole('button', { name: '适应全图' }))
  const dot = svg.querySelector('[data-edge-id="0-n1"] .citation-radial__edge-dot')!
  const wrong = svg.querySelector('[data-edge-id="n1-0"] .citation-radial__edge-handle')!
  const zoom = Number(svg.getAttribute('data-camera-zoom'))
  expect(zoom).toBeLessThan(.6)
  const x = 175 + Number(svg.getAttribute('data-camera-x')) + zoom * Number(dot.getAttribute('cx'))
  const y = 195 + Number(svg.getAttribute('data-camera-y')) + zoom * Number(dot.getAttribute('cy'))
  fireEvent.click(wrong, { clientX: x, clientY: y, detail: 1 })
  expect(select).toHaveBeenLastCalledWith({ kind: 'edge', id: '0-n1' })
})

it('fits a requested fresh deep link once after real measurement while preserving the centered root and later zoom', () => {
  vi.spyOn(SVGElement.prototype, 'getBoundingClientRect').mockReturnValue(new DOMRect(0, 0, 350, 390))
  const { svg } = mount(largeFan(), true)
  const initial = Number(svg.getAttribute('data-camera-zoom'))
  expect(initial).toBeLessThan(.6)
  expect(svg).toHaveAttribute('data-camera-x', '0')
  expect(svg).toHaveAttribute('data-camera-y', '0')
  fireEvent.click(screen.getByRole('button', { name: '放大' }))
  fireEvent(window, new Event('resize'))
  expect(Number(svg.getAttribute('data-camera-zoom'))).toBeGreaterThan(initial)
})

it('keeps the full central title visible and provides a full title on keyboard focus', () => {
  const { svg } = mount()
  expect(screen.getByRole('group', { name: '图谱视图控制' })).toHaveTextContent('Paper 0')
  fireEvent.focus(svg.querySelector('[data-node-id="8"]')!)
  expect(screen.getByRole('tooltip')).toHaveTextContent('Paper 8')
})

it('puts a bibliography title on the external node in two lines and keeps the full title accessible', () => {
  const title = 'Single Image Super-Resolution Using Deep Learning'
  const { svg } = mount({ ...graph, nodes: graph.nodes.map(n => n.id === '8'
    ? { ...n, kind: 'external_reference', reference_entry_id: 'r', title } : n) })
  const external = svg.querySelector('[data-node-id="8"]')!
  const lines = external.querySelectorAll('text.citation-radial__title tspan')
  expect(lines).toHaveLength(2)
  expect(lines[0]).toHaveTextContent('Single')
  expect(lines[1]).toHaveTextContent(/…$/)
  expect(external).toHaveAccessibleName(`外部文献，${title}`)
})

it('distinguishes a pan or pinch from activation and preserves a subsequent tap', () => {
  const { svg, select } = mount()
  const node = svg.querySelector('[data-node-id="8"]')!
  function pointer(target: Element, type: string, id: number, x: number, y: number) {
    fireEvent(target, new PointerEvent(type, { bubbles: true, pointerId: id, clientX: x, clientY: y, button: 0 }))
  }
  pointer(node, 'pointerdown', 1, 60, 60)
  pointer(node, 'pointermove', 1, 90, 70)
  pointer(node, 'pointerup', 1, 90, 70)
  fireEvent.click(node)
  expect(select).not.toHaveBeenCalled()
  expect(svg).toHaveAttribute('data-camera-x', '30')
  pointer(node, 'pointerdown', 1, 70, 70)
  pointer(node, 'pointerdown', 2, 90, 70)
  pointer(node, 'pointermove', 2, 110, 70)
  pointer(node, 'pointerup', 2, 110, 70)
  pointer(node, 'pointerup', 1, 70, 70)
  fireEvent.click(node)
  expect(svg).toHaveAttribute('data-camera-zoom', '2')
  expect(select).not.toHaveBeenCalled()
  pointer(node, 'pointerdown', 3, 80, 60)
  pointer(node, 'pointerup', 3, 80, 60)
  fireEvent.click(node)
  expect(select).toHaveBeenLastCalledWith({ kind: 'node', id: '8' })
  fireEvent.click(screen.getByRole('button', { name: '回到中心' }))
  expect(svg).toHaveAttribute('data-camera-x', '0')
  expect(svg).toHaveAttribute('data-camera-zoom', '1')
})

it('reveals and centers an overflow paper without exceeding the primary limit', () => {
  const { svg, select } = mount()
  fireEvent.click(screen.getByRole('button', { name: '展开其余 2 篇' }))
  fireEvent.click(screen.getByRole('button', { name: 'Paper 1' }))
  expect(select).toHaveBeenLastCalledWith({ kind: 'node', id: '1' })
  expect(svg.querySelector('[data-node-id="1"]')).toBeInTheDocument()
  expect(svg.querySelectorAll('[data-node-id][data-level="1"]')).toHaveLength(6)
  expect([svg.getAttribute('data-camera-x'), svg.getAttribute('data-camera-y')]).not.toEqual(['0', '0'])
})
