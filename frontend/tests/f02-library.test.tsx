// @vitest-environment jsdom
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import { MemoryRouter, Route, Routes, useNavigate } from 'react-router-dom'
import { ProjectListPage } from '../src/features/library/ProjectListPage'
import { ProjectCreatePage } from '../src/features/library/ProjectCreatePage'
import { ProjectLibraryPage } from '../src/features/library/ProjectLibraryPage'
import { UploadPanel } from '../src/features/library/UploadPanel'
vi.mock('../src/components/RunTimeline/RunTimeline', () => ({ RunTimeline: () => <p>执行过程</p> }))
const json = (body: unknown) => new Response(JSON.stringify(body), { headers: { 'Content-Type': 'application/json' } })
const project = (id = 'a') => ({ project_id: id, name: `项目 ${id}`, research_topic: '导航研究', updated_at: '2026-10-24' })
const paper = (id: string, status = 'parsed') => ({ paper_id: id, title: `论文 ${id}`, versions: [{ document_version_id: `v-${id}`, status, page_count: 3 }] })
let navigate: ReturnType<typeof useNavigate>
function View() { navigate = useNavigate(); return <ProjectLibraryPage /> }
function setup() { return render(<MemoryRouter initialEntries={['/projects/a']}><Routes><Route path="/projects/:projectId" element={<View />} /></Routes></MemoryRouter>) }
it('retries a scan upload OCR request with the same key and links to its run', async () => {
 const keys: string[] = []
 vi.stubGlobal('fetch', vi.fn((url: string, options: RequestInit) => {
  if (url.endsWith('/papers/scan/versions/v-scan/ocr')) {
   keys.push((options.headers as Record<string, string>)['Idempotency-Key'])
   if (keys.length === 1) return Promise.reject(new Error('offline'))
   return Promise.resolve(json({ run_id: 'ocr-run' }))
  }
  return Promise.resolve(json(url.includes('/papers?') ? { items: [paper('scan', 'needs_ocr')] } : project()))
 }))
 setup()
 const button = await screen.findByRole('button', { name: '识别扫描件' })
 fireEvent.click(button)
 await screen.findByText('提交 OCR 失败')
 fireEvent.click(button)
 const link = await screen.findByRole('link', { name: '查看识别任务' })
 expect(link.getAttribute('href')).toBe('/projects/a/runs/ocr-run')
 expect(keys[0]).toBeTruthy()
 expect(keys).toEqual([keys[0], keys[0]])
})
afterEach(() => { cleanup(); vi.unstubAllGlobals() })
it('loads the next project cursor and scopes search to loaded projects', async () => {
 const fetch = vi.fn((url: string) => Promise.resolve(json(url.includes('cursor=next') ? { items: [project('b')] } : { items: [project()], next_cursor: 'next' })))
 vi.stubGlobal('fetch', fetch); render(<MemoryRouter><ProjectListPage /></MemoryRouter>)
 await screen.findByText('项目 a'); fireEvent.change(screen.getByLabelText('搜索已加载项目'), { target: { value: 'missing' } })
 expect(screen.getByText('已加载项目中没有匹配结果')).toBeTruthy()
 fireEvent.click(screen.getByRole('button', { name: '加载更多项目' })); await waitFor(() => expect(fetch.mock.calls.some(([u]) => u.includes('cursor=next'))).toBe(true))
 fireEvent.change(screen.getByLabelText('搜索已加载项目'), { target: { value: '项目 b' } }); await screen.findByText('项目 b')
})
it('requests global recent activity for every page and shows its server timestamp', async () => {
 const fetch = vi.fn((url: string) => Promise.resolve(json({ items: [{ ...project(url.includes('cursor=recent-tail') ? 'b' : 'a'), last_activity_at: url.includes('cursor=recent-tail') ? '2031-01-02T03:04:05Z' : '2030-01-02T03:04:05Z' }], next_cursor: url.includes('cursor=recent-tail') ? null : 'recent-tail' })))
 vi.stubGlobal('fetch', fetch)
 const view = render(<MemoryRouter><ProjectListPage /></MemoryRouter>)
 await screen.findByText('项目 a')
 const time = screen.getByText(/2030/).closest('time')
 expect(time?.getAttribute('datetime')).toBe('2030-01-02T03:04:05Z')
 expect(time?.getAttribute('title')).toBe('2030-01-02T03:04:05Z')
 expect(time?.textContent).toMatch(/^2030\/\d{2}\/\d{2} \d{2}:\d{2}$/)
 expect(screen.getByText(/按项目、论文、任务与产物的最近更新排序；查看不改变顺序/)).toBeTruthy()
 expect(screen.queryByText(/更新时间：/)).toBeNull()
 fireEvent.click(screen.getByRole('button', { name: '加载更多项目' }))
 await screen.findByText('项目 b')
 // Later server rows may have newer timestamps; the client preserves server order.
 expect(screen.getAllByRole('link').map(link => link.textContent)).toEqual(['新建项目', '项目 a', '项目 b'])
 view.unmount()
 render(<MemoryRouter><ProjectListPage /></MemoryRouter>)
 await screen.findByText('项目 a')
 const queries = fetch.mock.calls
  .map(([url]) => String(url))
  .filter(url => url.includes('/api/v1/projects?'))
  .map(url => new URL(url, 'http://localhost').searchParams)
 expect(queries).toHaveLength(3)
 expect(queries.every(query => query.get('order') === 'recent_activity')).toBe(true)
 expect(queries.map(query => query.get('cursor'))).toEqual([null, 'recent-tail', null])
})
it('discloses missing or invalid activity time without substituting project metadata time', async () => {
 vi.stubGlobal('fetch', vi.fn(() => Promise.resolve(json({ items: [project('missing'), { ...project('invalid'), last_activity_at: 'not-a-date' }] }))))
 const view = render(<MemoryRouter><ProjectListPage /></MemoryRouter>)
 await screen.findByText('项目 invalid')
 expect(screen.getAllByText('最近活动：时间未知')).toHaveLength(2)
 expect(view.container.querySelectorAll('time')).toHaveLength(0)
 expect(screen.queryByText(/2026-10-24/)).toBeNull()
})
it('retains recent ordering and the boundary when retrying a failed project page', async () => {
 let attempts = 0
 const fetch = vi.fn((url: string) => {
  attempts++
  if (attempts === 1 || attempts === 3) return Promise.reject(new Error('offline'))
  return Promise.resolve(json(url.includes('cursor=recent-tail') ? { items: [project('b')] } : { items: [project('a')], next_cursor: 'recent-tail' }))
 })
 vi.stubGlobal('fetch', fetch)
 render(<MemoryRouter><ProjectListPage /></MemoryRouter>)
 await screen.findByText('加载项目失败')
 fireEvent.click(screen.getByRole('button', { name: '重试' }))
 await screen.findByText('项目 a')
 fireEvent.click(screen.getByRole('button', { name: '加载更多项目' }))
 await screen.findByText('加载项目失败')
 fireEvent.click(screen.getByRole('button', { name: '重试' }))
 await screen.findByText('项目 b')
 const queries = fetch.mock.calls
  .map(([url]) => String(url))
  .filter(url => url.includes('/api/v1/projects?'))
  .map(url => new URL(url, 'http://localhost').searchParams)
 expect(queries.every(query => query.get('order') === 'recent_activity')).toBe(true)
 expect(queries.map(query => query.get('cursor'))).toEqual([null, null, 'recent-tail', 'recent-tail'])
})
it('offers a separate create-project page from the project list', async () => {
  vi.stubGlobal('fetch', vi.fn(() => Promise.resolve(json({ items: [project()], next_cursor: null }))))
  render(<MemoryRouter><Routes><Route path="/" element={<ProjectListPage />} /><Route path="/projects/new" element={<p>Create page</p>} /></Routes></MemoryRouter>)
  const link = await screen.findByRole('link', { name: '新建项目' })
  expect(link.getAttribute('href')).toBe('/projects/new')
  expect(screen.queryByLabelText('新项目名称')).toBeNull()
})
it('starts with an actionable empty project library and retries creation itself', async () => {
  let posts = 0
  vi.stubGlobal('fetch', vi.fn((_: string, opts?: RequestInit) => opts?.method === 'POST' ? (++posts === 1 ? Promise.reject(new Error('offline')) : Promise.resolve(json(project('b')))) : Promise.resolve(json({ items: [] }))))
  render(<MemoryRouter initialEntries={['/projects/new']}><Routes><Route path="/projects/new" element={<ProjectCreatePage />} /><Route path="/projects/b" element={<p>Created destination</p>} /></Routes></MemoryRouter>)
  await screen.findByRole('heading', { name: '新建项目' }); fireEvent.change(screen.getByLabelText('新项目名称'), { target: { value: 'new' } }); fireEvent.click(screen.getByRole('button', { name: '创建项目' }))
 await screen.findByText('创建项目失败'); fireEvent.click(screen.getByRole('button', { name: '重试' })); await screen.findByText('Created destination'); expect(posts).toBe(2)
})
it('keeps parsed separate from index coverage, exposes OCR and submits one index build', async () => {
 let posts = 0; let resolvePost!: (r: Response) => void
 vi.stubGlobal('fetch', vi.fn((url: string, opts?: RequestInit) => {
  if (opts?.method === 'POST') { posts++; return new Promise<Response>(resolve => { resolvePost = resolve }) }
  return Promise.resolve(json(url.includes('/runs/') ? { run_id: 'index', status: 'queued' } : url.includes('/papers?') ? { items: [paper('one'), paper('scan','needs_ocr')] } : url.endsWith('/retrieval/status') ? { project_id: 'a', has_index: true, chunk_count: 8 } : project()))
 })); setup(); await screen.findByText('论文 one'); expect(screen.getByText('已解析')).toBeTruthy(); expect(screen.getByText(/无法确认各论文最新版本的覆盖/)).toBeTruthy(); expect(screen.getByText(/无可提取文本/)).toBeTruthy()
 const button = screen.getByRole('button', { name: '构建检索索引' }); fireEvent.click(button); fireEvent.click(button); expect(posts).toBe(1)
 await act(async () => resolvePost(json({ run_id: 'index', status: 'queued' }))); await screen.findByText('执行过程')
})
it('does not render a prior project after a slow response resolves', async () => {
 let old!: (r: Response) => void
 vi.stubGlobal('fetch', vi.fn((url: string) => url.includes('/a/papers?') ? new Promise<Response>(resolve => { old = resolve }) : Promise.resolve(json(url.includes('/papers?') ? { items: [paper('new')] } : url.endsWith('/retrieval/status') ? { has_index: false, chunk_count: 0 } : project('b')))))
 setup(); await act(async () => navigate('/projects/b')); await screen.findByText('论文 new'); await act(async () => old(json({ items: [paper('old')] }))); expect(screen.queryByText('论文 old')).toBeNull()
})
it('retries the exact dropped file and rejects overlapping uploads', async () => {
 const fetch = vi.fn().mockRejectedValueOnce(new Error('offline')).mockResolvedValueOnce(json({ paper_id: 'one', ingestion_run_id: 'ingest' }))
 vi.stubGlobal('fetch', fetch); render(<UploadPanel projectId="a" />); const file = new File(['pdf'], 'dropped.pdf', { type:'application/pdf' }); const drop = screen.getByRole('button', { name: /拖拽 PDF/ })
 fireEvent.drop(drop, { dataTransfer: { files: [file] } }); fireEvent.drop(drop, { dataTransfer: { files: [file] } }); await screen.findByText('上传失败'); expect(fetch).toHaveBeenCalledTimes(1)
 fireEvent.click(screen.getByRole('button', { name: '重试' })); await screen.findByText(/已接收/); const retried = (fetch.mock.calls[1][1].body as FormData).get('file') as File; expect(retried.name).toBe(file.name); expect(retried.size).toBe(file.size)
})
it('paginates papers with real cursor and distinguishes a filtered list from empty upload state', async () => {
 const fetch = vi.fn((url: string) => Promise.resolve(json(url.includes('/papers?') ? (url.includes('cursor=tail') ? { items: [paper('tail')] } : { items: [paper('first')], next_cursor: 'tail' }) : url.endsWith('/retrieval/status') ? { has_index: false, chunk_count: 0 } : project())))
 vi.stubGlobal('fetch', fetch); setup(); await screen.findByText('论文 first')
 fireEvent.change(screen.getByLabelText('搜索已加载论文'), { target: { value: 'tail' } }); expect(screen.getByText('已加载论文中没有匹配结果')).toBeTruthy()
 fireEvent.click(screen.getByRole('button', { name: '加载更多论文' })); await screen.findByText('论文 tail')
 expect(fetch.mock.calls.some(([url]) => url.includes('cursor=tail'))).toBe(true)
 fireEvent.change(screen.getByLabelText('处理状态'), { target: { value:'attention' } }); expect(screen.getByText('已加载论文中没有匹配结果')).toBeTruthy(); expect(screen.queryByText('还没有论文')).toBeNull()
})
it('retries index submission and failed builds, refreshing index facts only after success', async () => {
 let posts = 0; let checks = 0
 const fetch = vi.fn((url: string, opts?: RequestInit) => {
  if (opts?.method === 'POST') {
   posts++
   return posts === 1 ? Promise.reject(new Error('offline')) : Promise.resolve(json({ run_id: `r${posts}`, status:'queued' }))
  }
  if (url.includes('/runs/')) return Promise.resolve(json({ run_id: url.endsWith('r2') ? 'r2' : 'r3', status: url.endsWith('r2') ? 'failed' : 'succeeded', error: url.endsWith('r2') ? { message:'embedding unavailable' } : null }))
  if (url.endsWith('/retrieval/status')) { checks++; return Promise.resolve(json({ has_index:checks > 1, chunk_count: checks > 1 ? 7 : 0 })) }
  return Promise.resolve(json(url.includes('/papers?') ? { items:[paper('one')] } : project()))
 })
 vi.stubGlobal('fetch', fetch); setup(); await screen.findByText('论文 one')
 fireEvent.click(screen.getByRole('button', { name:'构建检索索引' })); await screen.findByText('提交索引失败'); fireEvent.click(screen.getByRole('button', { name:'重试' })); await screen.findByText(/embedding unavailable/); expect(checks).toBe(1)
 expect(screen.getByText('执行过程').closest('details')).toBeNull()
 fireEvent.click(screen.getByRole('button', { name:'构建检索索引' })); await screen.findByText(/已有项目索引 · 7 个文本块/); expect(posts).toBe(3); expect(checks).toBe(2)
 expect(fetch.mock.calls.filter(([, opts]) => opts?.method === 'POST').every(([url]) => url.endsWith('/projects/a/index'))).toBe(true)
})
it('blocks duplicate project creation while awaiting the server', async () => {
 let resolvePost!: (value: Response) => void; let posts = 0
 vi.stubGlobal('fetch', vi.fn((_: string, opts?: RequestInit) => opts?.method === 'POST' ? (posts++, new Promise<Response>(resolve => { resolvePost = resolve })) : Promise.resolve(json({ items:[] }))))
 render(<MemoryRouter initialEntries={['/projects/new']}><Routes><Route path="/projects/new" element={<ProjectCreatePage />} /></Routes></MemoryRouter>); await screen.findByRole('heading', { name: '新建项目' }); fireEvent.change(screen.getByLabelText('新项目名称'), { target:{ value:'new' } })
 fireEvent.click(screen.getByRole('button', { name:'创建项目' })); fireEvent.submit(screen.getByLabelText('新项目名称').closest('form')!); expect(posts).toBe(1)
 await act(async () => resolvePost(json(project('b'))))
})
it('ignores an old project run response after switching projects', async () => {
 let oldRun!: (value: Response) => void
 vi.stubGlobal('fetch', vi.fn((url: string, opts?: RequestInit) => {
  if (opts?.method === 'POST') return Promise.resolve(json({ run_id:'old-run', status:'queued' }))
  if (url.includes('/runs/')) return new Promise<Response>(resolve => { oldRun = resolve })
  return Promise.resolve(json(url.includes('/papers?') ? { items:[paper(url.includes('/a/') ? 'old' : 'new')] } : url.endsWith('/retrieval/status') ? { has_index:false, chunk_count:0 } : project(url.endsWith('/b') ? 'b' : 'a')))
 }))
 setup(); await screen.findByText('论文 old'); fireEvent.click(screen.getByRole('button', { name:'构建检索索引' })); await screen.findByText('执行过程')
 await act(async () => navigate('/projects/b')); await screen.findByText('论文 new'); await act(async () => oldRun(json({ run_id:'old-run', status:'failed', error:{ message:'old error' } })))
 expect(screen.queryByText('old error')).toBeNull(); expect(screen.queryByText('执行过程')).toBeNull(); expect(screen.queryByText('论文 old')).toBeNull()
})
it('does not deliver upload receipts after unmount', async () => {
 let finish!: (value: Response) => void
 vi.stubGlobal('fetch', vi.fn(() => new Promise<Response>(resolve => { finish = resolve })))
 const onUploaded = vi.fn(); const view = render(<UploadPanel projectId="a" onUploaded={onUploaded} />)
 fireEvent.drop(screen.getByRole('button', { name:/拖拽 PDF/ }), { dataTransfer:{ files:[new File(['x'],'a.pdf')] } }); view.unmount()
 await act(async () => finish(json({ paper_id:'old', ingestion_run_id:'old' }))); expect(onUploaded).not.toHaveBeenCalled()
})
it('warns when parsed papers are missing from the published index', async () => {
 vi.stubGlobal('fetch', vi.fn((url: string) => {
   if (url.includes('operation=index.build')) return Promise.resolve(json({ items: [], next_cursor: null }))
   if (url.includes('/papers?')) return Promise.resolve(json({ items: [paper('one'), paper('two')] }))
   if (url.endsWith('/retrieval/status')) return Promise.resolve(json({ has_index: true, chunk_count: 8, embedding_model: 'fixture', created_at: '2026-10-24T12:00:00Z', parsed_version_count: 2, unindexed_parsed_version_count: 1, stale: true }))
   return Promise.resolve(json(project()))
 }))
 render(<MemoryRouter initialEntries={['/projects/a']}><Routes><Route path="/projects/:projectId" element={<ProjectLibraryPage />} /></Routes></MemoryRouter>)
 await screen.findByText(/1 篇已解析论文尚未进入索引/)
 expect(screen.getByRole('button', { name: '重新构建检索索引' })).toBeTruthy()
})
it('does not warn when the published index covers every parsed paper', async () => {
 vi.stubGlobal('fetch', vi.fn((url: string) => {
   if (url.includes('operation=index.build')) return Promise.resolve(json({ items: [], next_cursor: null }))
   if (url.includes('/papers?')) return Promise.resolve(json({ items: [paper('one'), paper('two')] }))
   if (url.endsWith('/retrieval/status')) return Promise.resolve(json({ has_index: true, chunk_count: 8, embedding_model: 'fixture', created_at: '2026-10-24T12:00:00Z', parsed_version_count: 2, unindexed_parsed_version_count: 0, stale: false }))
   return Promise.resolve(json(project()))
 }))
 render(<MemoryRouter initialEntries={['/projects/a']}><Routes><Route path="/projects/:projectId" element={<ProjectLibraryPage />} /></Routes></MemoryRouter>)
 await screen.findByText(/已有项目索引 · 8 个文本块/)
 expect(screen.queryByText(/尚未进入索引/)).toBeNull()
})
it('restores the latest index build summary from the backend after remount', async () => {
 const latest = { run_id: 'idx-1', project_id: 'a', task_type: 'index.build', operation: 'index.build', status: 'succeeded', cancel_requested: false, parent_run_id: null, artifact_ids: [], usage: {}, usage_source: 'unavailable', usage_scope: 'unavailable', error: null, created_at: '2026-10-24T12:00:00Z', updated_at: '2026-10-24T12:05:00Z' }
 const stub = () => vi.stubGlobal('fetch', vi.fn((url: string) => {
   if (url.includes('operation=index.build')) return Promise.resolve(json({ items: [latest], next_cursor: null }))
   if (url.includes('/papers?')) return Promise.resolve(json({ items: [paper('one')] }))
   if (url.endsWith('/retrieval/status')) return Promise.resolve(json({ has_index: true, chunk_count: 8, embedding_model: 'fixture', created_at: '2026-10-24T12:05:00Z' }))
   return Promise.resolve(json(project()))
 }))
 stub()
 const view = render(<MemoryRouter initialEntries={['/projects/a']}><Routes><Route path="/projects/:projectId" element={<ProjectLibraryPage />} /></Routes></MemoryRouter>)
 await screen.findByText(/索引构建完成/, { exact: false })
 expect(screen.getByText(/已有项目索引 · 8 个文本块（最近构建/)).toBeTruthy()
 expect(screen.getByRole('link', { name: '查看本次任务' }).getAttribute('href')).toBe('/projects/a/runs/idx-1')
 view.unmount()
 render(<MemoryRouter initialEntries={['/projects/a']}><Routes><Route path="/projects/:projectId" element={<ProjectLibraryPage />} /></Routes></MemoryRouter>)
 expect(await screen.findByText(/索引构建完成/, { exact: false })).toBeTruthy()
})
it('keeps a failed index build visible with its error after remount', async () => {
 const failed = { run_id: 'idx-2', project_id: 'a', task_type: 'index.build', operation: 'index.build', status: 'failed', cancel_requested: false, parent_run_id: null, artifact_ids: [], usage: {}, usage_source: 'unavailable', usage_scope: 'unavailable', error: { code: 'EMBEDDING_UNAVAILABLE', message: 'embedding unavailable', retryable: true }, created_at: '2026-10-24T12:10:00Z', updated_at: '2026-10-24T12:11:00Z' }
 vi.stubGlobal('fetch', vi.fn((url: string) => {
   if (url.includes('operation=index.build')) return Promise.resolve(json({ items: [failed], next_cursor: null }))
   if (url.includes('/papers?')) return Promise.resolve(json({ items: [paper('one')] }))
   if (url.endsWith('/retrieval/status')) return Promise.resolve(json({ has_index: true, chunk_count: 8, embedding_model: 'fixture', created_at: '2026-10-24T12:00:00Z' }))
   return Promise.resolve(json(project()))
 }))
 render(<MemoryRouter initialEntries={['/projects/a']}><Routes><Route path="/projects/:projectId" element={<ProjectLibraryPage />} /></Routes></MemoryRouter>)
 await screen.findByText(/最近一次索引构建失败/)
 expect(screen.getByText(/embedding unavailable/)).toBeTruthy()
 expect(screen.getByText(/已有项目索引 · 8 个文本块/)).toBeTruthy()
})
it('keeps running index progress visible and collapses completed history and technical metadata', async () => {
 let finishRun!: (value: Response) => void
 vi.stubGlobal('fetch', vi.fn((url: string, opts?: RequestInit) => {
  if (opts?.method === 'POST') return Promise.resolve(json({ run_id: 'history-run', status: 'queued' }))
  if (url.includes('/runs/')) return new Promise<Response>(resolve => { finishRun = resolve })
  return Promise.resolve(json(url.includes('/papers?') ? { items: [paper('one')] } : url.endsWith('/retrieval/status') ? { has_index: true, chunk_count: 8, embedding_model: 'fixture-embedding', created_at: '2026-10-24T12:00:00Z' } : project()))
 }))
 setup(); await screen.findByText('论文 one')
 const technical = screen.getByText('范围与技术详情').closest('details')
 expect(technical?.open).toBe(false)
 expect(screen.getByText(/嵌入模型：fixture-embedding/).closest('details')).toBe(technical)
 expect(screen.getByText(/构建范围：/).closest('details')).toBe(technical)
 expect(screen.getByText(/无法确认各论文最新版本的覆盖/).closest('details')).toBe(technical)
 fireEvent.click(screen.getByRole('button', { name: '构建检索索引' }))
 await screen.findByText('执行过程'); expect(screen.getByText('执行过程').closest('details')).toBeNull()
 await act(async () => finishRun(json({ run_id: 'history-run', status: 'succeeded' })))
 await screen.findByText('索引构建完成', { exact: false })
 const history = screen.getByText('查看索引执行历史').closest('details')
 expect(history?.open).toBe(false)
 expect(screen.getByText('执行过程').closest('details')).toBe(history)
})
it('offers the first upload only after the paper list succeeds and is empty', async () => {
 let listAttempts = 0
 vi.stubGlobal('fetch', vi.fn((url: string) => {
   if (url.includes('/papers?') && ++listAttempts === 1) return Promise.reject(new Error('offline'))
   return Promise.resolve(json(url.includes('/papers?') ? { items: [] } : url.endsWith('/retrieval/status') ? { has_index: false } : project()))
 }))
 setup()
 await screen.findByText('加载论文失败')
 expect(screen.queryByText('还没有论文')).toBeNull()
 expect(screen.queryByRole('button', { name: /拖拽 PDF/ })).toBeNull()
 fireEvent.click(screen.getByRole('button', { name: '重试' }))
 await screen.findByRole('heading', { name: '还没有论文' })
 expect(screen.getByRole('button', { name: /拖拽 PDF/ })).toBeTruthy()
 expect(screen.queryByRole('textbox', { name: '搜索已加载论文' })).toBeNull()
 expect(screen.queryByRole('button', { name: '构建检索索引' })).toBeNull()
})
it('places one reader link per title before the index and focuses section destinations', async () => {
 vi.stubGlobal('fetch', vi.fn((url: string) => Promise.resolve(json(url.includes('/papers?') ? { items: [paper('one')] } : url.endsWith('/retrieval/status') ? { has_index: false } : project()))))
 const view = setup()
 const title = await screen.findByRole('link', { name: '论文 one' })
 expect(view.container.querySelectorAll('a[href="/papers/one"]')).toHaveLength(1)
 expect(view.container.querySelectorAll('a[href="/"]')).toHaveLength(0)
 expect(screen.getByRole('heading', { level: 1 }).textContent).toBe('项目 a')
 const indexHeading = screen.getByRole('heading', { name: '检索索引' })
 expect(title.compareDocumentPosition(indexHeading) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
 const toggle = screen.getByRole('button', { name: '上传论文' })
 expect(toggle.getAttribute('aria-expanded')).toBe('false')
 expect(screen.queryByRole('button', { name: /拖拽 PDF/ })).toBeNull()
 await act(async () => navigate('/projects/a?section=upload'))
 expect(document.activeElement).toBe(screen.getByRole('heading', { name: '上传论文' }))
 expect(screen.getByRole('button', { name: /拖拽 PDF/ })).toBeTruthy()
 await act(async () => navigate('/projects/a?section=index'))
 expect(document.activeElement).toBe(indexHeading)
 expect(screen.getByText('范围与技术详情').closest('details')?.open).toBe(true)
})
it('keeps the same upload input, receipts and remaining retry queue when the first paper arrives', async () => {
 const uploads: string[] = []
 let received = false
 let finishSecond!: () => void
 vi.stubGlobal('fetch', vi.fn((url: string, opts?: RequestInit) => {
   if (opts?.method === 'POST') {
     const file = (opts.body as FormData).get('file') as File
     uploads.push(file.name)
     if (uploads.length === 2) return new Promise<Response>((_, reject) => { finishSecond = () => reject(new Error('offline')) })
     received = true
     return Promise.resolve(json({ ingestion_run_id: file.name }))
   }
   return Promise.resolve(json(url.includes('/papers?') ? { items: received ? [paper('first')] : [] } : url.includes('/runs/') ? { status: 'queued' } : url.endsWith('/retrieval/status') ? { has_index: false } : project()))
 }))
 setup()
 await screen.findByRole('heading', { name: '还没有论文' })
 const input = screen.getByLabelText('论文 PDF 文件')
 fireEvent.change(input, { target: { files: ['one.pdf', 'two.pdf', 'three.pdf'].map(name => new File(['pdf'], name)) } })
 await screen.findByRole('link', { name: '论文 first' })
 expect(screen.getByLabelText('论文 PDF 文件')).toBe(input)
 await screen.findByText(/上传中：two.pdf/)
 await act(async () => finishSecond())
 await screen.findByText('上传失败')
 fireEvent.click(screen.getByRole('button', { name: '重试' }))
 await screen.findByText(/已接收：three.pdf/)
 expect(screen.getByText(/已接收：one.pdf/)).toBeTruthy()
 expect(uploads).toEqual(['one.pdf', 'two.pdf', 'two.pdf', 'three.pdf'])
})
it('keeps index construction available after a non-retryable submission error', async () => {
  vi.stubGlobal('fetch', vi.fn((url: string, opts?: RequestInit) => Promise.resolve(
    opts?.method === 'POST' ? new Response(null, { status: 422 })
      : json(url.includes('/papers?') ? { items: [paper('one')] } : project()),
  )))
  setup()
  await screen.findByText('论文 one')
  fireEvent.click(screen.getByRole('button', { name: '构建检索索引' }))
  await screen.findByText('提交索引失败')
  expect(screen.getByRole('button', { name: '构建检索索引' })).toBeTruthy()
})

