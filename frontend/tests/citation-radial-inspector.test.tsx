// @vitest-environment jsdom
import '@testing-library/jest-dom/vitest'
import { useState } from 'react'
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { MemoryRouter, useLocation } from 'react-router-dom'
import { afterEach, expect, it, vi } from 'vitest'
import { citationDetail, spanEvidence, type Detail, type Graph } from '../src/api/citations'
import { CitationRadialInspector } from '../src/features/citations/CitationRadialInspector'

vi.mock('../src/api/citations', async original => ({
  ...await original<object>(), citationDetail: vi.fn(), spanEvidence: vi.fn(),
}))
afterEach(() => { cleanup(); vi.resetAllMocks() })

const graph: Graph = {
  nodes: [
    { id: 'a', kind: 'paper', paper_id: 'a', title: 'Center paper with its complete title' },
    { id: 'b', kind: 'paper', paper_id: 'b', title: 'Target paper with its complete title' },
    { id: 'external', kind: 'external_reference', reference_entry_id: 'r-A', title: 'Exterior study' },
    { id: 'unresolved:bad-link', kind: 'external_reference', title: 'Unresolved reference 7' },
  ],
  edges: [
    { id: 'ab', source: 'a', target: 'b', count: 2, mention_ids: ['m/1', 'm2'] },
    { id: 'ba', source: 'b', target: 'a', count: 1, mention_ids: ['back'] },
    { id: 'ax', source: 'a', target: 'external', count: 2, mention_ids: ['xa1', 'xa2'], reference_entry_ids: ['r-A'] },
    { id: 'bx', source: 'b', target: 'external', count: 1, mention_ids: ['xb'], reference_entry_ids: ['r-B'] },
    { id: 'bad', source: 'a', target: 'unresolved:bad-link', count: 1, mention_ids: ['mixed'] },
  ],
  truncated: false,
}
const node = (id: string) => ({ kind: 'node' as const, id })
const edge = (id: string) => ({ kind: 'edge' as const, id })
type Selection = ReturnType<typeof node | typeof edge> | null
const sourceSpan = { block_id: 'block', page_index: 3, start_char: 7, end_char: 10, quote: '[7]' }
function detail(mention: string, paper = 'a'): Detail {
  return {
    source: { id: 's', project_id: 'p', paper_id: paper, document_version_id: 'v' },
    mention: { id: mention, snapshot_id: 's', marker_text: '[6–7]', source_spans: [sourceSpan],
      context_spans: [{ ...sourceSpan, quote: '原文完整上下文 [6–7]。' }] },
    links: [
      { link: { id: 'other-link', raw_target_token: '6', reference_entry_id: 'r-A' }, reference: { id: 'r-A' } },
      { link: { id: 'bad-link', raw_target_token: '7' } },
    ],
  } as unknown as Detail
}
function RouteProbe() {
  const location = useLocation()
  return <output data-testid="route">{location.pathname}{location.search}</output>
}
function open(initial: Selection, data = graph) {
  const onSelect = vi.fn(), onCenter = vi.fn(), onClose = vi.fn()
  const tree = (selection: Selection) => <MemoryRouter><RouteProbe /><CitationRadialInspector
    graph={data} root="a" projectId="p" selection={selection}
    onSelect={onSelect} onCenter={onCenter} onClose={onClose} /></MemoryRouter>
  const result = render(tree(initial))
  return { onSelect, onCenter, onClose, select: (selection: Selection) => result.rerender(tree(selection)) }
}

it('names the center and selected paper and navigates reciprocal edges in their real direction', () => {
  const ui = open(node('b'))
  const panel = screen.getByRole('region', { name: '引用图详情' })
  expect(within(panel).getByRole('heading', { name: graph.nodes[1].title })).toBeVisible()
  expect(panel).toHaveTextContent(graph.nodes[0].title)
  expect(screen.getByRole('link', { name: '打开当前版本' })).toHaveAttribute('href', '/papers/b')
  fireEvent.click(screen.getByRole('button', { name: '设为中心' }))
  expect(ui.onCenter).toHaveBeenCalledWith('b')
  const outgoing = within(screen.getByRole('region', { name: '引出的引用' }))
  const incoming = within(screen.getByRole('region', { name: '收到的引用' }))
  fireEvent.click(outgoing.getByRole('button', { name: /Center paper/ }))
  expect(ui.onSelect).toHaveBeenLastCalledWith(edge('ba'))
  fireEvent.click(incoming.getByRole('button', { name: /Center paper/ }))
  expect(ui.onSelect).toHaveBeenLastCalledWith(edge('ab'))
  ui.select(node('a'))
  expect(screen.queryByRole('button', { name: '设为中心' })).toBeNull()
})

it('keeps both endpoints, count and every distinct occurrence on the selected edge', () => {
  const ui = open(edge('ab'))
  expect(screen.getByRole('heading', { name: '引用关系' })).toBeVisible()
  expect(screen.getByText('出现 2 次')).toBeVisible()
  for (const [index, label] of ['引用方', '被引用方'].entries()) {
    fireEvent.click(screen.getByRole('button', { name: label + ' ' + graph.nodes[index].title }))
    expect(ui.onSelect).toHaveBeenLastCalledWith(node(graph.nodes[index].id))
  }
  expect(screen.getByRole('link', { name: '查看引用位置 1' })).toHaveAttribute('href', '/projects/p/citations/m%2F1')
  expect(screen.getByRole('link', { name: '查看引用位置 2' })).toHaveAttribute('href', '/projects/p/citations/m2')
  expect(citationDetail).not.toHaveBeenCalled()
})

it('pairs bibliography links with the source edge and the occurrence that owns them', () => {
  open(node('external'))
  expect(screen.queryByRole('link', { name: '打开当前版本' })).toBeNull()
  expect(screen.getAllByRole('link', { name: '查看书目' }).map(link => link.getAttribute('href'))).toEqual([
    '/projects/p/citations/xa1?reference=r-A', '/projects/p/citations/xa2?reference=r-A',
    '/projects/p/citations/xb?reference=r-B',
  ])
})

it('shows the full raw entry and both source jumps when the title needs review', () => {
  const raw = '[4] A. Lee. Incomplete source information. 2020.'
  const data: Graph = {
    ...graph,
    nodes: graph.nodes.map(n => n.id === 'external' ? { ...n, title: '题名待核对', authors: ['A. Lee'], year: 2020 } : n),
    edges: [{ ...graph.edges[2], bibliography: {
      'r-A': { raw_text: raw, label: '4', mention_ids: ['xa1', 'xa2'] },
    } }],
  }
  open(node('external'), data)
  expect(screen.getByRole('heading', { name: '题名待核对' })).toBeVisible()
  expect(screen.getByText('A. Lee')).toBeVisible()
  expect(screen.getByText('2020')).toBeVisible()
  expect(screen.getByText(raw)).toBeVisible()
  expect(screen.getAllByRole('button', { name: /定位原文/ })).toHaveLength(2)
  expect(citationDetail).not.toHaveBeenCalled()
})

it('resolves multiple bibliography ids against the individual mention instead of pairing arrays by index', async () => {
  const ax = { ...graph.edges[2], reference_entry_ids: ['r-A', 'r-Z'] }
  vi.mocked(citationDetail).mockImplementation(async (_p, id) => {
    const result = detail(id)
    const ref = id === 'xa1' ? 'r-Z' : 'r-A'
    result.links = [ { ...result.links[0], link: { ...result.links[0].link, reference_entry_id: ref },
      reference: { ...result.links[0].reference!, id: ref } } ]
    return result
  })
  open(node('external'), { ...graph, edges: [ax] })
  await waitFor(() => expect(screen.getAllByRole('link', { name: '查看书目' })).toHaveLength(2))
  expect(screen.getAllByRole('link', { name: '查看书目' }).map(link => link.getAttribute('href'))).toEqual([
    '/projects/p/citations/xa1?reference=r-Z', '/projects/p/citations/xa2?reference=r-A',
  ])
})

it('shows the unresolved link’s original token and full mention context', async () => {
  vi.mocked(citationDetail).mockResolvedValue(detail('mixed'))
  open(node('unresolved:bad-link'))
  expect(screen.getByRole('heading', { name: '引用 [7] · 书目待核对' })).toBeVisible()
  expect(await screen.findByText('原文完整上下文 [6–7]。')).toBeVisible()
  expect(screen.getByText('7', { exact: true })).toBeVisible()
  expect(screen.queryByText('6', { exact: true })).toBeNull()
  expect(screen.queryByRole('link', { name: '查看书目' })).toBeNull()
})

it('locates the requested occurrence using its actual source version and evidence', async () => {
  vi.mocked(citationDetail).mockResolvedValue(detail('m2'))
  vi.mocked(spanEvidence).mockResolvedValue({ source_level: 'full_text', source_id: 'a',
    document_version_id: 'v', evidence_id: 'evid', ...sourceSpan } as Awaited<ReturnType<typeof spanEvidence>>)
  open(edge('ab'))
  fireEvent.click(screen.getByRole('button', { name: '定位原文 2' }))
  await waitFor(() => expect(screen.getByTestId('route').textContent)
    .toBe('/papers/a?evidence=evid&citation=m2&citation_snapshot=s'))
  expect(citationDetail).toHaveBeenCalledWith('p', 'm2', undefined, expect.any(AbortSignal))
  expect(spanEvidence).toHaveBeenCalledWith('a', 'v', sourceSpan, expect.any(AbortSignal))
})

it('ignores late original-location results after the relation changes', async () => {
  vi.mocked(citationDetail).mockResolvedValue(detail('m2'))
  let finish!: (value: Awaited<ReturnType<typeof spanEvidence>>) => void
  vi.mocked(spanEvidence).mockImplementation(() => new Promise(resolve => { finish = resolve }))
  const ui = open(edge('ab'))
  fireEvent.click(screen.getByRole('button', { name: '定位原文 2' }))
  await waitFor(() => expect(spanEvidence).toHaveBeenCalledOnce())
  ui.select(edge('ba'))
  const request = vi.mocked(spanEvidence).mock.calls[0][3]
  expect(request?.aborted).toBe(true)
  await act(async () => finish({ source_level: 'full_text', source_id: 'a', document_version_id: 'v',
    evidence_id: 'old', ...sourceSpan } as Awaited<ReturnType<typeof spanEvidence>>))
  expect(screen.getByTestId('route')).toHaveTextContent(/^\/$/)
})

it('collapses and reopens the details and exposes close to keyboard users', () => {
  const ui = open(node('a'))
  const collapse = screen.getByRole('button', { name: '折叠详情' })
  fireEvent.click(collapse)
  expect(screen.getByRole('button', { name: '展开详情' })).toHaveAttribute('aria-expanded', 'false')
  expect(screen.queryByRole('link', { name: '打开当前版本' })).toBeNull()
  fireEvent.click(screen.getByRole('button', { name: '展开详情' }))
  expect(screen.getByRole('link', { name: '打开当前版本' })).toBeVisible()
  fireEvent.keyDown(screen.getByRole('button', { name: '关闭详情' }), { key: 'Escape' })
  expect(ui.onClose).toHaveBeenCalledOnce()
  ui.select(null)
  expect(screen.queryByRole('region', { name: '引用图详情' })).toBeNull()
})

it('moves keyboard focus to the new heading when navigating inside the inspector', () => {
  function Demo() {
    const [selection, onSelect] = useState<Selection>(node('b'))
    return <CitationRadialInspector graph={graph} root="a" projectId="p" selection={selection}
      onSelect={onSelect} onCenter={vi.fn()} onClose={vi.fn()} />
  }
  render(<MemoryRouter><Demo /></MemoryRouter>)
  const edgeButton = within(screen.getByRole('region', { name: '收到的引用' })).getByRole('button', { name: /Center paper/ })
  edgeButton.focus()
  fireEvent.click(edgeButton)
  expect(screen.getByRole('heading', { name: '引用关系' })).toHaveFocus()
  fireEvent.click(screen.getByRole('button', { name: '引用方 ' + graph.nodes[0].title }))
  expect(screen.getByRole('heading', { name: graph.nodes[0].title })).toHaveFocus()
})
