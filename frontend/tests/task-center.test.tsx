// @vitest-environment jsdom
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { Link, MemoryRouter, Route, Routes, useLocation, useNavigate } from 'react-router-dom'
import { afterEach, expect, it, vi } from 'vitest'
import { RunListPage } from '../src/features/runs/RunListPage'

const stamp = '2026-11-24T03:12:00Z'
const detail = (run: string) => ({ kind:'detail', label:'查看详情', run_id:run })
const reader = (run: string) => ({ kind:'reader', label:'查看回答', run_id:run, paper_id:'paper', document_version_id:'v1' })
const row = (run: string, extra = {}) => ({
  run_id:run, group_id:run, status:'succeeded', task_type:'research.question', title:run, paper_title:'论文 A',
  summary:'已生成带引文的回答', updated_at:stamp, action:reader(run), cancel_requested:false,
  attempts:[{ run_id:run, status:'succeeded', created_at:stamp, action:reader(run) }], ...extra,
})
const page = (extra = {}) => ({project_id:'p', attention:[], active:[], history:[], next_cursor:null, ...extra})
function Controls() {
  const loc = useLocation(), navigate = useNavigate()
  return <><output data-testid="url">{loc.pathname}{loc.search}</output>
    <button onClick={()=>void navigate(-1)}>后退</button><Link to="/projects/other/runs">另一个项目</Link></>
}
type Respond = (url: URL) => unknown | Promise<unknown>
function setup(respond: Respond, path = '/projects/p/runs') {
  const urls: URL[] = []
  vi.stubGlobal('fetch', vi.fn(async (path: string) => {
    const url = new URL(path,'http://test')
    urls.push(url)
    return new Response(JSON.stringify(await respond(url)))
  }))
  render(<MemoryRouter initialEntries={[path]}><Controls/><Routes>
    <Route path="/projects/:projectId/runs" element={<RunListPage/>}/>
    <Route path="/papers/:paperId" element={<h1>阅读器</h1>}/>
  </Routes></MemoryRouter>)
  return urls
}
afterEach(() => {cleanup(); vi.useRealTimers(); vi.unstubAllGlobals(); vi.restoreAllMocks()})

it('opens each resource lookup on its exact paper version and run',async()=>{
  const action = {kind:'resources', label:'查看资料', run_id:'r1', paper_id:'a', document_version_id:'old'}
  setup(()=>page({history:[row('r1',{task_type:'paper.resources.lookup', action})]}))
  const card = within(await screen.findByRole('article',{name:'r1'}))
  expect(card.getByRole('link',{name:'查看资料'}).getAttribute('href')).toBe('/papers/a?version=old&resources=r1')
  expect(card.getByRole('link',{name:'技术详情'}).getAttribute('href')).toBe('/runs/r1')
  expect(card.getByText('代码与复现资料')).toBeTruthy()
})

it('separates execution status, outcome, user action and technical history for the three sections', async () => {
  setup(()=>page({
    attention:[row('input',{status:'waiting_input',title:'模型选择',action:{...detail('input'),kind:'input',label:'补充信息'}})],
    active:[row('work',{status:'running',title:'构建索引',action:{...detail('work'),label:'查看进度'}})],
    history:[row('retry',{title:'如何验证实验？', action:reader('original'),attempts:[
      {run_id:'original',status:'succeeded',created_at:stamp,action:reader('original')},
      {run_id:'retry',status:'failed',created_at:stamp,action:detail('retry')},
    ],status:'failed',summary:'已有回答，后续核查失败'}),row('pdf',{title:'翻译第 3 页',
      action:{kind:'translation',run_id:'pdf',label:'下载中文 PDF',pdf_artifact_id:'pinned-pdf'}})],
  }))
  const attention = await screen.findByRole('region',{name:'需要我处理'})
  expect(within(attention).getByRole('link',{name:'补充信息'}).getAttribute('href')).toMatch(/runs\/input$/)
  expect(within(attention).getAllByRole('link')).toHaveLength(1)
  expect(within(screen.getByRole('region',{name:'正在执行'})).getByRole('heading',{name:'构建索引'})).toBeTruthy()
  const card = within(screen.getByRole('article',{name:'如何验证实验？'}))
  expect(card.getByLabelText('执行状态').textContent).toBe('失败')
  expect(card.getByText('已有回答，后续核查失败')).toBeTruthy()
  expect(card.getByRole('link',{name:'查看回答'}).getAttribute('href')).toBe('/papers/paper?version=v1&run=original')
  expect(card.getByRole('link',{name:'技术详情'}).getAttribute('href')).toMatch(/runs\/retry$/)
  fireEvent.click(card.getByText('执行记录（2 次）'))
  await waitFor(()=>expect(card.getAllByRole('link',{name:'查看回答'})).toHaveLength(2))
  expect(screen.getByRole('link',{name:'下载中文 PDF'}).getAttribute('href')).toBe('/api/v1/projects/p/artifacts/pinned-pdf')
})

it('sends URL filters to the server and preserves loaded history on a reader round trip',async()=>{
  vi.stubGlobal('scrollY',472)
  const scrollTo = vi.spyOn(window,'scrollTo').mockImplementation(()=>{})
  const urls = setup(url => url.searchParams.get('cursor') ? page({history:[row('Older')]})
    : page({history:[row('First')],next_cursor:'older-page'}),'/projects/p/runs?q=论文&status=succeeded&task_type=research.question')
  await screen.findByRole('heading',{name:'First'})
  expect(urls[0].pathname).toBe('/api/v1/projects/p/task-center')
  expect(Object.fromEntries(urls[0].searchParams)).toMatchObject({q:'论文',status:'succeeded',task_type:'research.question'})
  expect(screen.getByRole('searchbox',{name:'搜索任务或论文'})).toHaveProperty('value','论文')
  fireEvent.click(screen.getByRole('button',{name:'加载更多历史任务'}))
  const older = await screen.findByRole('article',{name:'Older'})
  fireEvent.click(within(older).getByRole('link',{name:'查看回答'}))
  await screen.findByRole('heading',{name:'阅读器'})
  vi.stubGlobal('scrollY',0)
  fireEvent.click(screen.getByRole('button',{name:'后退'}))
  await screen.findByRole('heading',{name:'Older'})
  await screen.findByRole('heading',{name:'First'})
  expect(screen.getByRole('combobox',{name:'状态'})).toHaveProperty('value','succeeded')
  expect(screen.getByRole('combobox',{name:'任务类型'})).toHaveProperty('value','research.question')
  await waitFor(()=>expect(scrollTo).toHaveBeenCalledWith(0,472))
})

it('drops old requests on project/filter switches and rejects a mismatched project response', async()=>{
  let complete!: (value:unknown)=>void
  setup(url=>url.pathname.includes('/other/') ? page({history:[row('错项目')]}) : new Promise(resolve=>{complete = resolve}))
  fireEvent.click(screen.getByRole('link',{name:'另一个项目'}))
  await screen.findByRole('alert')
  await act(async()=>{complete(page({history:[row('迟到的旧任务')]}))})
  expect(screen.queryByText('迟到的旧任务')).toBeNull()
  expect(screen.queryByText('错项目')).toBeNull()
})

it('updates the URL for keyword, type and status and ignores an older search completing last',async()=>{
  let reply!: (value:unknown)=>void
  const urls = setup(url=>url.searchParams.get('q') && !url.searchParams.get('task_type')
    ? new Promise(resolve=>{reply=resolve}) : page({history:[row(url.searchParams.get('status') || '初始记录')]}))
  await screen.findByRole('heading',{name:'初始记录'})
  fireEvent.change(screen.getByRole('searchbox',{name:'搜索任务或论文'}),{target:{value:'稳定性'}})
  await waitFor(()=>expect(reply).toBeTypeOf('function'))
  fireEvent.change(screen.getByRole('combobox',{name:'任务类型'}),{target:{value:'research.question'}})
  fireEvent.change(screen.getByRole('combobox',{name:'状态'}),{target:{value:'succeeded'}})
  await screen.findByRole('heading',{name:'succeeded'})
  await act(async()=>{reply(page({history:[row('过期搜索')]}))})
  expect(screen.queryByText('过期搜索')).toBeNull()
  expect(Object.fromEntries(urls.at(-1)!.searchParams)).toEqual({q:'稳定性',status:'succeeded',task_type:'research.question'})
  expect(screen.getByTestId('url').textContent).toContain('task_type=research.question')
  fireEvent.click(screen.getByRole('button',{name:'清除筛选'}))
  await screen.findByRole('heading',{name:'初始记录'})
  expect(screen.getByTestId('url').textContent).toBe('/projects/p/runs')
})

it('refreshes all loaded history pages with fresh cursors, keeping rows on a refresh error',async()=>{
  let stage = 0
  const urls = setup(url=>{
    if (stage===2) throw new Error('API offline')
    if (url.searchParams.get('cursor')) return page({history:[row('早期记录')]})
    return page({active:stage ? [] : [row('运行中的任务',{status:'running'})],
      history:stage ? [row('刚完成的任务'),row('原记录')] : [row('原记录')],next_cursor:stage?'fresh':'initial'})
  })
  fireEvent.click(await screen.findByRole('button',{name:'加载更多历史任务'}))
  await screen.findByRole('heading',{name:'早期记录'})
  stage = 1
  await act(async()=>{window.dispatchEvent(new Event('focus'))})
  expect(urls.at(-1)!.searchParams.get('cursor')).toBe('fresh')
  expect(screen.getByRole('heading',{name:'刚完成的任务'})).toBeTruthy()
  expect(screen.getByRole('heading',{name:'早期记录'})).toBeTruthy()
  stage = 2
  fireEvent.click(screen.getByRole('button',{name:'刷新任务列表'}))
  await screen.findByRole('alert')
  expect(screen.getByRole('heading',{name:'早期记录'})).toBeTruthy()
})

it('polls visible active work at five seconds, stops for hidden or settled work and refreshes on focus', async()=>{
  vi.useFakeTimers()
  let active = true
  const urls = setup(()=>active ? page({active:[row('working',{status:'running'})]}) : page({history:[row('settled')]}))
  await act(async()=>{})
  expect(urls).toHaveLength(1)
  await act(async()=>{await vi.advanceTimersByTimeAsync(5000)})
  expect(urls).toHaveLength(2)
  const visibility = vi.spyOn(document,'visibilityState','get').mockReturnValue('hidden')
  fireEvent(document,new Event('visibilitychange'))
  await act(async()=>{await vi.advanceTimersByTimeAsync(5000)})
  expect(urls).toHaveLength(2)
  visibility.mockReturnValue('visible'); active=false
  await act(async()=>{document.dispatchEvent(new Event('visibilitychange'))})
  expect(screen.getByRole('heading',{name:'settled'})).toBeTruthy()
  await act(async()=>{await vi.advanceTimersByTimeAsync(5000)})
  expect(urls).toHaveLength(3)
  await act(async()=>{window.dispatchEvent(new Event('focus'))})
  expect(urls).toHaveLength(4)
})

it.each(['focus','poll'])('keeps the visible task at the same viewport offset after a %s refresh',async(trigger)=>{
  vi.useFakeTimers()
  vi.stubGlobal('scrollY',540)
  const scrollBy = vi.spyOn(window,'scrollBy').mockImplementation(()=>{})
  let refreshed = false
  setup(()=>{
    const tracked = row('在读任务')
    const active = [row('排在前面的任务',{status:'running'})]
    if (trigger === 'poll' && !refreshed) return page({active:[...active,tracked]})
    if (refreshed) active.push(row('刚加入的任务',{status:'running'}))
    return page({active,history:[tracked]})
  })
  await act(async()=>{})
  vi.spyOn(HTMLElement.prototype,'getBoundingClientRect').mockImplementation(function(this:HTMLElement) {
    const isTracked = this.getAttribute('aria-label') === '在读任务'
    // Positions depend on the committed DOM, not on when the network reply arrives.
    const top = isTracked ? (screen.queryByRole('heading',{name:'刚加入的任务'}) ? 107 : -23) : -240
    return new DOMRect(0,top,500,130)
  })
  refreshed = true
  await act(async()=>{
    if (trigger === 'focus') window.dispatchEvent(new Event('focus'))
    else await vi.advanceTimersByTimeAsync(5000)
  })
  expect(within(screen.getByRole('region',{name:'历史任务'})).getByRole('article',{name:'在读任务'})).toBeTruthy()
  expect(scrollBy).toHaveBeenCalledWith(0,130)
})

it('shows verified coverage, completed sections and missing pages for the pinned full reading',async()=>{
  const action = {...detail('full'),paper_id:'paper',document_version_id:'v1'}
  const reading_coverage = {reading_mode:'full_document',processed_sections:1,total_sections:3,
    processed_source_chars:20,total_source_chars:100,source_char_ratio:0.2,
    pending_ranges:[{page_index:1,block_id:'p1',section_path:'Experiments',start_char:0,end_char:12}],
    failed_ranges:[],completed_batches:1,total_batches:3,current_round:1,synthesis_status:'pending'}
  setup(()=>page({attention:[row('full',{action,reading_coverage,task_type:'deep_read',status:'partial'})]}))
  const card=within(await screen.findByRole('article',{name:'full'}))
  expect(card.getByText('已完整读完 1 / 3 节')).toBeTruthy()
  expect(card.getByText('已核验正文 20%')).toBeTruthy()
  expect(card.getByText('待核验页 · 第 2 页')).toBeTruthy()
  expect(card.getByRole('link',{name:'查看覆盖'}).getAttribute('href')).toContain('fullRead=full')
})
