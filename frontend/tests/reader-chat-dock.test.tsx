// @vitest-environment jsdom
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { MemoryRouter, useLocation } from 'react-router-dom'
import { afterEach, expect, it, vi } from 'vitest'
import { EvidenceProvider } from '../src/components/EvidenceLink/EvidenceProvider'
import type { ResearchContext } from '../src/features/reader/researchSelection'
import { ReaderChatDock } from '../src/features/reader/ReaderChatDock'

vi.mock('../src/api/events', async original => ({ ...await original<object>(), subscribeRun: vi.fn() }))
const page = { paper_id: 'paper/a', document_version_id: 'v:1', page_index: 1 }
const selection = { ...page, block_id: 'table', selected_text: '82 percent' }
const json = (data: unknown, status = 200) =>
  new Response(JSON.stringify(data), { status, headers: { 'Content-Type': 'application/json' } })
const conclusion = (run: string) => ({
  summary: '答案 ' + run, decision_id: 'final', kind: 'conclusion', step_id: 'read', evidence_ids: ['ev/7'],
})
function network() {
  const posts: RequestInit[] = []
  const config = { rejectPost: false, failDecisions: false, runStatus: 'succeeded' }
  const fetcher = vi.fn(async (url: string, init?: RequestInit) => {
    if (url.endsWith('/agent-runs')) {
      posts.push(init!)
      return config.rejectPost ? json({}, 503) : json({ project_id: 'p', run_id: 'r' + posts.length }, 202)
    }
    const runId = url.match(/\/runs\/([^/]+)/)?.[1]
    if (url.endsWith('/research-decisions')) {
      return config.failDecisions ? json({}, 503) : json({items: [conclusion(runId!)]})
    }
    if (url.endsWith('/steps')) return json([])
    if (runId) return json({ project_id: 'p', run_id: runId, task_type: 'research.question', status: config.runStatus, last_event_seq: 1 })
    if (url.includes('/evidence/')) return json({evidence_id:'ev/7', source_id:'paper/a', document_version_id:'v:1',
      page_index:1, source_level:'full_text', block_id:'table', quote:'The measured proportion was 82 percent.', support_status:'supported'})
    if (url.includes('/papers/')) return json({paper_id:'paper/a',project_id:'p',title:'试验',versions:[
      {document_version_id:'v:1',paper_id:'paper/a',status:'parsed',page_count:2},
    ]})
    throw new Error('Unexpected request ' + url)
  })
  vi.stubGlobal('fetch', fetcher)
  return { posts, config, fetcher }
}
function RouteProbe() { return <output aria-label="阅读地址">{useLocation().pathname}</output> }

it('places a collapsed live trail above the answer and restores that turn on return from evidence', async () => {
  const {fetcher, posts} = network()
  const respond = fetcher.getMockImplementation()!
  fetcher.mockImplementation((url, init) => {
    if (url.endsWith('/runs/r1')) return Promise.resolve(json({project_id:'p',run_id:'r1',task_type:'research.question',
      status:'succeeded', last_event_seq:8, plan:{goal:'核对实验平台',steps:[{step_id:'read',skill_id:'paper.grounded_qa',depends_on:[]}]}}))
    if (url.endsWith('/r1/steps')) return Promise.resolve(json([{id:'row',run_id:'r1',step_id:'read',attempt:1,
      seq:1,skill_id:'paper.grounded_qa',status:'succeeded',evidence_count:1}]))
    return respond(url, init)
  })
  const reader = mount(selection)
  type('表里的结果来自实机吗？')
  send()
  const answer = await screen.findByText('答案 r1')
  const toggle = screen.getByRole('button',{name:/研究过程/})
  expect(toggle.getAttribute('aria-expanded')).toBe('false')
  expect(toggle.compareDocumentPosition(answer) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
  fireEvent.click(toggle)
  const trail = screen.getByRole('region',{name:'研究过程详情'})
  expect(within(trail).getByText('核对实验平台')).toBeTruthy()
  expect(trail.textContent).toContain('82 percent')
  fireEvent.click(within(trail).getByRole('button',{name:'原文证据 1'}))
  const drawer = await screen.findByRole('complementary')
  await within(drawer).findByText('The measured proportion was 82 percent.')
  fireEvent.click(within(drawer).getByRole('button',{name:'查看原文'}))
  reader.show(page,'visit')
  expect(screen.queryByRole('region',{name:'研究过程详情'})).toBeNull()
  reader.show(page)
  expect(await screen.findByRole('region',{name:'研究过程详情'})).toBeTruthy()
  expect(posts).toHaveLength(1)
})
function mount(initial: ResearchContext = page) {
  const onClearPick = vi.fn(), onEvidence = vi.fn()
  const view = (context: ResearchContext, evidenceVisit?: string) => <MemoryRouter initialEntries={['/papers/a']}><EvidenceProvider>
    <RouteProbe/><ReaderChatDock project="p" context={context} available onClearPick={onClearPick} onEvidence={onEvidence} evidenceVisit={evidenceVisit}/>
  </EvidenceProvider></MemoryRouter>
  const mounted = render(view(initial))
  return { ...mounted, onClearPick, onEvidence, show: (context: ResearchContext, evidenceVisit?: string) => mounted.rerender(view(context,evidenceVisit)) }
}

it('retains the confirmed follow-up count for a collapsed historical turn across the next question and reload', async () => {
  const {fetcher} = network()
  const respond = fetcher.getMockImplementation()!
  fetcher.mockImplementation((url, init) => {
    if (url.endsWith('/r1/steps')) return Promise.resolve(json([{id:'row', run_id:'r1', step_id:'read',
      skill_id:'paper.grounded_qa', seq:1, attempt:1, status:'succeeded', evidence_count:1}]))
    if (url.endsWith('/r1/research-decisions')) return Promise.resolve(json({items:[
      {...conclusion('r1'), decision_id:'gap', kind:'follow_up', summary:'需核实实验平台', evidence_ids:[]}, conclusion('r1'),
    ]}))
    return respond(url, init)
  })
  const reader = mount()
  type('核对平台'); send()
  const previousSummary = () => within(screen.getByRole('article',{name:'核对平台'})).getByRole('button',{name:/完成 1 次补查/})
  await waitFor(() => expect(previousSummary()).toBeTruthy())
  type('再问一题'); send()
  await screen.findByText('答案 r2')
  expect(previousSummary().getAttribute('aria-expanded')).toBe('false')
  reader.unmount()
  mount()
  expect(previousSummary().getAttribute('aria-expanded')).toBe('false')
})

it('hides historical findings if the fetched run belongs to another project', async () => {
  const {fetcher} = network()
  const respond = fetcher.getMockImplementation()!
  mount()
  type('先问'); send(); await screen.findByText('答案 r1')
  type('再问'); send(); await screen.findByText('答案 r2')
  fetcher.mockImplementation((url, init) => url.endsWith('/runs/r1') ? Promise.resolve(json({
    project_id:'other', run_id:'r1', task_type:'research.question', status:'succeeded',
  })) : respond(url, init))
  const first = within(screen.getByRole('article',{name:'先问'}))
  fireEvent.click(first.getByRole('button',{name:/研究过程/}))
  await first.findByText(/任务归属或步骤身份不匹配/)
  expect(first.queryByText('答案 r1')).toBeNull()
  expect(first.queryByRole('button',{name:'原文证据 1'})).toBeNull()
})
const field = () => screen.getByRole('textbox', {name: '向论文提问'})
const type = (value: string) => fireEvent.change(field(), {target: {value}})
const send = () => fireEvent.click(screen.getByRole('button', {name: '发送问题'}))
const menu = () => fireEvent.click(screen.getByRole('button', {name: '更多对话操作'}))
const mode = () => screen.getByRole('combobox', {name: '回答模式'})
const body = (post: RequestInit) => JSON.parse(String(post.body))
afterEach(() => { cleanup(); vi.unstubAllGlobals(); sessionStorage.clear(); vi.clearAllMocks() })

it('isolates historical trails and preserves the answer when a detail read must be retried', async () => {
  const {fetcher, posts} = network()
  const respond = fetcher.getMockImplementation()!
  let failRead = false
  fetcher.mockImplementation((url, init) => failRead && url.endsWith('/r1/steps') ? Promise.resolve(json({},503)) : respond(url,init))
  mount()
  type('第一轮的问题'); send()
  await screen.findByText('答案 r1')
  type('第二轮的问题'); send()
  await screen.findByText('答案 r2')
  const first = within(screen.getByRole('article',{name:'第一轮的问题'}))
  const second = within(screen.getByRole('article',{name:'第二轮的问题'}))
  failRead = true
  fireEvent.click(first.getByRole('button',{name:/研究过程/}))
  const retry = await first.findByRole('button',{name:'重试读取过程'})
  expect(first.getAllByText('答案 r1').length).toBeGreaterThan(0)
  expect(second.getByRole('button',{name:/研究过程/}).getAttribute('aria-expanded')).toBe('false')
  failRead = false
  fireEvent.click(retry)
  await waitFor(()=>expect(first.queryByRole('button',{name:'重试读取过程'})).toBeNull())
  expect(posts).toHaveLength(2)
})

it('keeps the answer and its actual source in the reader; only a follow-up in this thread references its predecessor', async () => {
  const {posts} = network()
  const reader = mount(selection)
  expect(screen.getByRole('region', {name: '阅读对话'})).toBeTruthy()
  expect(screen.getByText(/已选区域/)).toBeTruthy()
  menu()
  fireEvent.click(screen.getByText('改为本页'))
  expect(reader.onClearPick).toHaveBeenCalledTimes(1)
  fireEvent.change(mode(), {target:{value:'quick'}})
  type('  数据是什么？  ')
  send()
  await screen.findByText('答案 r1')
  expect(screen.getByLabelText('阅读地址').textContent).toBe('/papers/a')
  expect(body(posts[0])).toEqual({task_type:'research.question',message:'数据是什么？',paper_ids:['paper/a'],dataset_ids:[],
    options:{research_context:selection, reader_turn:{mode:'quick'}}})
  fireEvent.click(screen.getByRole('button', {name:'原文证据 1'}))
  const drawer = await screen.findByRole('complementary')
  await within(drawer).findByText('The measured proportion was 82 percent.')
  fireEvent.click(within(drawer).getByRole('button',{name:'查看原文'}))
  expect(reader.onEvidence).toHaveBeenCalledWith(expect.objectContaining({evidence_id:'ev/7'}))
  reader.show({...page,page_index:0})
  type('这说明什么？')
  send()
  await screen.findByText('答案 r2')
  expect(body(posts[1]).options).toEqual({research_context:{...page,page_index:0},reader_turn:{mode:'quick',previous_run_id:'r1'}})
  fireEvent.click(screen.getByRole('button',{name:'收起对话'}))
  expect(screen.queryByText('答案 r1')).toBeNull()
  type('我的草稿')
  reader.unmount()
  mount()
  expect((field() as HTMLTextAreaElement).value).toBe('我的草稿')
  fireEvent.click(screen.getByRole('button',{name:'展开对话'}))
  await screen.findByText('答案 r1')
  await screen.findByText('答案 r2')
  menu()
  fireEvent.click(screen.getByText('新对话'))
  expect(screen.queryByText('答案 r1')).toBeNull()
  type('独立问题')
  send()
  await screen.findByText('答案 r3')
  expect(body(posts[2]).options.reader_turn.previous_run_id).toBeUndefined()
})

it('restores an unacknowledged request within its own version and retries the original key, body and scope', async () => {
  const {posts, config} = network()
  config.rejectPost = true
  const reader = mount(selection)
  type('比较表格')
  send()
  await screen.findByRole('button', {name: '重试原提交'})
  reader.show({...page,document_version_id:'other'})
  expect(screen.queryByRole('button',{name:'重试原提交'})).toBeNull()
  type('另一个版本')
  reader.unmount()
  mount({...page,page_index:0})
  const retry = await screen.findByRole('button',{name:'重试原提交'})
  config.rejectPost = false
  fireEvent.click(retry)
  await screen.findByText('答案 r2')
  expect(posts).toHaveLength(2)
  expect(posts[1].body).toBe(posts[0].body)
  const key = new Headers(posts[0].headers).get('Idempotency-Key')
  expect(key).toBeTruthy()
  expect(new Headers(posts[1].headers).get('Idempotency-Key')).toBe(key)
  expect(body(posts[1]).options.research_context).toEqual(selection)
})

it('honors IME and Shift+Enter, prevents a duplicate submit, and lets a failed answer read be retried in place',async()=>{
  const {posts, config} = network()
  config.failDecisions = true
  mount()
  type('第一行')
  fireEvent.compositionStart(field())
  fireEvent.keyDown(field(),{key:'Enter',code:'Enter'})
  fireEvent.compositionEnd(field())
  fireEvent.keyDown(field(),{key:'Enter',code:'Enter',shiftKey:true})
  fireEvent.keyDown(field(),{key:'Enter',code:'Enter',keyCode:229})
  expect(posts).toHaveLength(0)
  act(() => {
    fireEvent.keyDown(field(),{key:'Enter',code:'Enter'})
    fireEvent.keyDown(field(),{key:'Enter',code:'Enter'})
  })
  const retry = await screen.findByRole('button',{name:'重试读取回答'})
  expect(posts).toHaveLength(1)
  config.failDecisions = false
  fireEvent.click(retry)
  await screen.findByText('答案 r1')
})

it('ignores an out-of-scope completion and preserves both version drafts without creating another run on return', async () => {
  const {posts, fetcher} = network()
  let resolve!: (response: Response) => void
  fetcher.mockImplementationOnce(async (_url, init) => {
    posts.push(init!)
    return new Promise<Response>(done => { resolve = done })
  })
  const reader = mount(page)
  type('第一版本的问题')
  send()
  await waitFor(()=>expect(posts).toHaveLength(1))
  reader.show({...page, document_version_id:'v2'})
  type('第二版本的草稿')
  await act(async () => resolve(json({run_id:'late',project_id:'p'})))
  expect(screen.queryByText('答案 late')).toBeNull()
  reader.show(page)
  await screen.findByRole('button',{name:'重试原提交'})
  expect(posts).toHaveLength(1)
})

it('preserves a long draft across modes and enforces the quick question length before submitting', async () => {
  const {posts} = network()
  mount()
  const long = '测'.repeat(2001)
  type(long)
  fireEvent.change(mode(), {target:{value:'quick'}})
  expect((field() as HTMLTextAreaElement).value).toBe(long)
  expect((screen.getByRole('button',{name:'发送问题'}) as HTMLButtonElement).disabled).toBe(true)
  expect(screen.getByText(/快速问答最多.*2000/)).toBeTruthy()
  fireEvent.change(mode(), {target:{value:'research'}})
  send()
  await screen.findByText('答案 r1')
  expect(body(posts[0]).message).toBe(long)
})

it('restores a running turn without resubmitting and starts a new conversation independently', async () => {
  const {posts, config} = network()
  config.runStatus = 'running'
  const reader = mount()
  type('较慢的问题')
  send()
  await screen.findByText('执行中')
  type('等待时写下的问题')
  reader.unmount()
  mount()
  await screen.findByText('执行中')
  expect(posts).toHaveLength(1)
  expect((field() as HTMLTextAreaElement).value).toBe('等待时写下的问题')
  expect((screen.getByRole('button',{name:'发送问题'}) as HTMLButtonElement).disabled).toBe(true)
  menu()
  fireEvent.click(screen.getByText('新对话'))
  expect(screen.queryByText('较慢的问题')).toBeNull()
  config.runStatus = 'succeeded'
  type('新问题')
  send()
  await screen.findByText('答案 r2')
  expect(body(posts[1]).options.reader_turn.previous_run_id).toBeUndefined()
})

it('continues from the last successful turn after a failed turn', async () => {
  const {posts, config} = network()
  mount()
  type('第一问')
  send()
  await screen.findByText('答案 r1')
  config.runStatus = 'failed'
  type('第二问')
  send()
  await screen.findByText('失败')
  config.runStatus = 'succeeded'
  type('第三问')
  send()
  await screen.findByText('答案 r3')
  expect(body(posts[2]).options.reader_turn.previous_run_id).toBe('r1')
})

it('leaves narrow-screen Enter available for newlines and sends only on tapping the arrow', async () => {
  const {posts} = network()
  vi.stubGlobal('innerWidth', 390)
  mount()
  type('前一行')
  expect(fireEvent.keyDown(field(), {key:'Enter'})).toBe(true)
  expect(posts).toHaveLength(0)
  type('前一行\n下一行')
  send()
  await screen.findByText('答案 r1')
  expect(body(posts[0]).message).toBe('前一行\n下一行')
})

it('temporarily collapses replies on a source visit and restores the expanded chat on browser Back', async () => {
  network()
  const reader = mount()
  type('证据是什么？')
  send()
  await screen.findByText('答案 r1')
  reader.show(page,'evidence-visit')
  expect(screen.queryByText('答案 r1')).toBeNull()
  fireEvent.click(screen.getByRole('button',{name:'展开对话'}))
  await screen.findByText('答案 r1')
  fireEvent.click(screen.getByRole('button',{name:'收起对话'}))
  reader.show(page)
  await screen.findByText('答案 r1')
})

it('re-runs a confirmed failure with a new key and its frozen question, selection, mode and predecessor', async () => {
  const {posts, config} = network()
  const reader = mount(page)
  type('先读引言')
  send()
  await screen.findByText('答案 r1')
  reader.show(selection)
  fireEvent.change(mode(),{target:{value:'quick'}})
  config.runStatus = 'failed'
  type('比较这些数字')
  send()
  await screen.findByText('失败')
  reader.unmount()
  mount({...page,page_index:2})
  fireEvent.change(mode(),{target:{value:'research'}})
  type('另一个未发送的问题')
  const retry = await screen.findByRole('button',{name:'重试问题'})
  await waitFor(()=>expect((retry as HTMLButtonElement).disabled).toBe(false))
  config.runStatus = 'succeeded'
  fireEvent.click(retry)
  await screen.findByText('答案 r3')
  expect(posts[2].body).toBe(posts[1].body)
  expect(body(posts[2]).options).toEqual({research_context:selection,reader_turn:{mode:'quick',previous_run_id:'r1'}})
  expect(new Headers(posts[2].headers).get('Idempotency-Key')).not.toBe(new Headers(posts[1].headers).get('Idempotency-Key'))
  expect((field() as HTMLTextAreaElement).value).toBe('另一个未发送的问题')
})

it('tracks the visible keyboard viewport and reserves its inset alongside the actual dock height', () => {
  const viewport = Object.assign(new EventTarget(), {height:844, offsetTop:0})
  vi.stubGlobal('innerHeight',844)
  vi.stubGlobal('visualViewport',viewport)
  const reader = mount()
  const anchor = screen.getByRole('region',{name:'阅读对话'}).parentElement!
  const frame = anchor.firstElementChild!
  const rect = vi.spyOn(frame,'getBoundingClientRect').mockReturnValue({...new DOMRect(0,0,374,120),height:120} as DOMRect)
  viewport.height = 425
  viewport.offsetTop = 15
  viewport.dispatchEvent(new Event('resize'))
  expect(anchor.style.getPropertyValue('--keyboard-inset')).toBe('404px')
  expect(anchor.style.height).toBe('524px')
  expect(document.documentElement.style.getPropertyValue('--reader-chat-reserve')).toBe('524px')
  viewport.height = 844
  viewport.offsetTop = 0
  viewport.dispatchEvent(new Event('scroll'))
  expect(anchor.style.height).toBe('120px')
  rect.mockRestore()
  reader.unmount()
  expect(document.documentElement.style.getPropertyValue('--reader-chat-reserve')).toBe('')
})

it('shows a repeated finding once while retaining a separately evidenced observation from another step', async () => {
  const {fetcher, config} = network()
  config.runStatus = 'partial'
  const respond = fetcher.getMockImplementation()!
  fetcher.mockImplementation((url, init) => {
    if (url.endsWith('/r1/steps')) return Promise.resolve(json(['read','recheck','other'].map((step_id, index) => ({
      id:'row'+index, run_id:'r1', step_id, attempt:1, seq:index+1, skill_id:'paper.grounded_qa', status:'succeeded',
    }))))
    if (!url.endsWith('/research-decisions')) return respond(url, init)
    const finding = {decision_id:'a',kind:'finding',summary:'只有仿真结果。',step_id:'read',evidence_ids:['ev/1','ev/2']}
    return Promise.resolve(json({items:[
      finding, {...finding,decision_id:'b',step_id:'recheck',evidence_ids:['ev/2','ev/1']},
      {...finding,decision_id:'c',step_id:'other',evidence_ids:['ev/4']},
      {...finding,decision_id:'final',kind:'limitation',summary:'还没有找到实机验证的证据。',evidence_ids:[]},
    ]}))
  })
  mount()
  type('有没有实机验证？')
  send()
  await waitFor(()=>expect(screen.getAllByText('只有仿真结果。')).toHaveLength(2))
  expect(screen.getAllByRole('button',{name:/^原文证据 \d+$/})).toHaveLength(3)
  expect(screen.getByRole('article').querySelector('p')?.textContent).toBe('还没有找到实机验证的证据。')
})

it('keeps preparatory readings in the trail and shows findings owned by completed answering steps in the reply', async () => {
  const {fetcher} = network()
  const respond = fetcher.getMockImplementation()!
  const findings = [
    {step_id:'inspect',summary:'现有证据只显示文档标题。',evidence_ids:['title']},
    {step_id:'inspect',summary:'作者署名。',evidence_ids:['timing']},
    {step_id:'answer',summary:'50 Hz 系统每 0.5 秒重新推理。',evidence_ids:['timing']},
    {step_id:'answer',summary:'此前的猜测。',evidence_ids:['unconfirmed']},
    {step_id:'aborted',summary:'失败步骤的猜测。',evidence_ids:['timing']},
  ].map((item, i) => ({...item,decision_id:String(i),kind:'finding'}))
  const rows = [
    {step_id:'inspect',skill_id:'paper.deep_read',status:'partial'},
    {step_id:'answer',skill_id:'paper.grounded_qa',status:'succeeded'},
    {step_id:'aborted',skill_id:'paper.grounded_qa',status:'failed'},
  ].map((row,i) => ({...row,id:'row'+i,run_id:'r1',attempt:1,seq:i+1}))
  fetcher.mockImplementation((url,init) => {
    if (url.endsWith('/r1/steps')) return Promise.resolve(json(rows))
    if (url.endsWith('/r1/research-decisions')) return Promise.resolve(json({items:[...findings,
      {decision_id:'final',step_id:'answer',kind:'conclusion',summary:'已核对各项结果。',evidence_ids:['timing']},
    ]}))
    return respond(url,init)
  })
  mount(); type('多久重新推理？'); send()
  await screen.findByText('50 Hz 系统每 0.5 秒重新推理。')
  const answer = screen.getByRole('article').querySelector('.reader-chat__answer')!
  for (const i of [0,1,3,4]) expect(answer.textContent).not.toContain(findings[i].summary)
  fireEvent.click(screen.getByRole('button',{name:/研究过程/}))
  const trail = screen.getByRole('region',{name:'研究过程详情'})
  for (const item of findings) expect(trail.textContent).toContain(item.summary)
})

it('replaces a superseded absence claim with the partial recheck quote and retains the separately evidenced assessment', async () => {
  const {fetcher,config} = network()
  config.runStatus = 'partial'
  const respond = fetcher.getMockImplementation()!
  const decision = (id:string,kind:string,step:string,summary:string,ids:string[]) => ({
    decision_id:id, kind, step_id:step, summary, evidence_ids:ids,
  })
  const items = [
    decision('a','finding','initial','找不到作者结论。',['title']),
    decision('b','finding','initial','独立评议：需要真实环境定量验证。',['robot']),
    decision('follow-up','follow_up','again','查找结论段。',[]),
    decision('c','finding','again','作者原句：目前依赖人工指标。',['conclusion']),
    decision('d','finding','again','真实机器人仅有定性描述。',['robot']),
    decision('final','limitation','again','仍待核实定量成功率。',['title','robot','conclusion']),
  ]
  fetcher.mockImplementation((url,init) => {
    if (url.endsWith('/r1/steps')) return Promise.resolve(json(['initial','again'].map((step_id, i) => ({
      step_id,run_id:'r1',id:'row'+i,seq:i+1,attempt:1,status:'succeeded',skill_id:'paper.grounded_qa',
    }))))
    if (url.endsWith('/r1/research-decisions')) return Promise.resolve(json({items}))
    return respond(url,init)
  })
  mount(); type('作者局限和独立评议？'); send()
  await screen.findByText('作者原句：目前依赖人工指标。')
  const answer = screen.getByRole('article').querySelector('.reader-chat__answer')!
  expect(answer.textContent).not.toContain(items[0].summary)
  for (const index of [1,3,4,5]) expect(answer.textContent).toContain(items[index].summary)
})
it('keeps verified excerpts and the draft on format failure, and regenerates the answer once', async () => {
  const {fetcher, posts} = network()
  const respond = fetcher.getMockImplementation()!
  let retryCount = 0
  const question = '两次推理间隔是多少？'
  const quote = 'The measured proportion was 82 percent.'
  fetcher.mockImplementation(async (url,init) => {
    if (url.endsWith('/runs/r1')) return json({project_id:'p',run_id:'r1',task_type:'research.question',
      status:'failed',error:{code:'ANSWER_FORMAT_INVALID',message:'invalid model text'},last_event_seq:4})
    if (url.endsWith('/answer-format-failure')) return json({run_id:'r1', quotes:[
      {evidence_id:'ev/7',document_version_id:'v:1',page:2,quote},
      {evidence_id:'foreign',document_version_id:'v:2',page:1,quote:'Other version.'},
    ],diagnostics:[]})
    if (url.endsWith('/regenerate-answer')) {
      expect(init?.method).toBe('POST')
      expect(init?.body).toBeUndefined()
      retryCount++
      return json({run_id:'recovered',project_id:'p',task_type:'research.question',status:'queued'},202)
    }
    return respond(url,init)
  })
  const reader = mount()
  type(question); send()
  const failed = within(await screen.findByRole('article',{name:question}))
  await failed.findByText('答案格式校验失败，本轮已核验的原文如下')
  expect(failed.queryByText('答案 r1')).toBeNull()
  expect(failed.queryByText('Other version.')).toBeNull()
  expect(failed.queryByText('invalid model text')).toBeNull()
  type('保留我的草稿')
  fireEvent.click(failed.getByRole('button',{name:/第 2 页.*查看原文/}))
  const drawer = await screen.findByRole('complementary')
  await within(drawer).findByText(quote)
  fireEvent.click(within(drawer).getByRole('button',{name:'查看原文'}))
  reader.show(page,'visit'); reader.show(page)
  const regenerate = await screen.findByRole('button',{name:'重新生成回答'})
  await waitFor(() => expect((regenerate as HTMLButtonElement).disabled).toBe(false))
  fireEvent.click(regenerate); fireEvent.click(regenerate)
  await screen.findByText('答案 recovered')
  expect(retryCount).toBe(1)
  expect(posts).toHaveLength(1)
  expect((field() as HTMLTextAreaElement).value).toBe('保留我的草稿')
  expect(screen.getAllByRole('article',{name:question})).toHaveLength(2)
  reader.unmount(); mount()
  await screen.findByText('答案 recovered')
  expect(await screen.findByText('答案格式校验失败，本轮已核验的原文如下')).toBeTruthy()
})

it('distinguishes a failed excerpt read from an empty verified collection', async () => {
  const {fetcher,posts} = network()
  const respond = fetcher.getMockImplementation()!
  let unavailable = true
  fetcher.mockImplementation(async (url,init) => {
    if (url.endsWith('/runs/r1')) return json({project_id:'p',run_id:'r1',task_type:'research.question',
      status:'failed',error:{code:'ANSWER_FORMAT_INVALID',message:'raw draft'},last_event_seq:2})
    if (url.endsWith('/answer-format-failure')) return unavailable ? json({},503) : json({run_id:'r1',quotes:[],diagnostics:[]})
    return respond(url,init)
  })
  mount(); type('缺少原文？'); send()
  const reload = await screen.findByRole('button',{name:'重新读取原文'})
  expect(screen.queryByText('本轮未取得可展示的原文')).toBeNull()
  unavailable = false
  fireEvent.click(reload)
  await screen.findByText('本轮未取得可展示的原文')
  expect(posts).toHaveLength(1)
})
it('marks an automatically recovered answer only when the QA step receipt records recovery', async () => {
  const {fetcher} = network()
  const respond = fetcher.getMockImplementation()!
  fetcher.mockImplementation(async (url,init) => url.endsWith('/r1/steps') ? json([{
    id:'receipt',run_id:'r1',step_id:'answer',attempt:1,seq:1,skill_id:'paper.grounded_qa',
    status:'succeeded',warnings:['reader_answer_format_recovered'],
  }]) : respond(url,init))
  mount(); type('经过格式恢复的回答'); send()
  await screen.findByText('答案 r1')
  expect(await screen.findByText('回答格式已自动恢复')).toBeTruthy()
  type('新的问题'); send()
  const fresh = within(await screen.findByRole('article',{name:'新的问题'}))
  await fresh.findByText('答案 r2')
  expect(fresh.queryByText('回答格式已自动恢复')).toBeNull()
})
it('waits for a historical failure receipt before offering a full question retry', async () => {
  const {fetcher,posts} = network()
  const respond = fetcher.getMockImplementation()!
  const scope = JSON.stringify(['p',page.paper_id,page.document_version_id])
  const body = {task_type:'research.question',message:'先前失败',paper_ids:[page.paper_id],dataset_ids:[],
    options:{research_context:page,reader_turn:{mode:'research'}}}
  sessionStorage.setItem('paper-assistant:reader-chat:v1:'+scope,JSON.stringify({draft:'',expanded:true,mode:'research',turns:[
    {runId:'r1',question:'先前失败',mode:'research',pageIndex:1,status:'failed',error:'private draft fragment',request:body},
    {runId:'r2',question:'后来回答',mode:'research',pageIndex:1,status:'succeeded'},
  ]}))
  let finishRead!: (value: Response) => void
  const pending = new Promise<Response>(resolve => {finishRead=resolve})
  fetcher.mockImplementation((url,init) => url.endsWith('/runs/r1') ? pending :
    url.endsWith('/answer-format-failure') ? Promise.resolve(json({run_id:'r1',quotes:[]})) : respond(url,init))
  mount()
  await screen.findByText('答案 r2')
  const old = within(screen.getByRole('article',{name:'先前失败'}))
  expect(old.queryByRole('button',{name:'重试问题'})).toBeNull()
  expect(old.queryByText('private draft fragment')).toBeNull()
  expect(old.queryByText('答案 r1')).toBeNull()
  finishRead(json({run_id:'r1',project_id:'p',task_type:'research.question',status:'failed',
    error:{code:'ANSWER_FORMAT_INVALID',message:'failure'}}))
  await old.findByText('本轮未取得可展示的原文')
  expect(await old.findByRole('button',{name:'重新生成回答'})).toBeTruthy()
  expect(posts).toHaveLength(0)
})

it('reopens an archived parent chain read-only, keeps the draft and follows up from the selected branch', async () => {
  const {fetcher, posts} = network()
  const respond = fetcher.getMockImplementation()!
  const updated = '2026-11-20T10:00:00Z'
  const branch = {run_id:'archive6',question:'这是哪一种验证？',updated_at:updated}
  fetcher.mockImplementation((url, init) => {
    if (url.endsWith('/reader-conversations')) return Promise.resolve(json({items:[{
      conversation_id:'conv1',first_question:'导航的成功率是多少？',latest_question:'另一条分支',updated_at:updated,
      latest_run_id:'archive7',branches:[{...branch,run_id:'archive7',question:'另一条分支'},branch],
    }]}))
    if (url.includes('/reader-conversations/conv1?run_id=archive6')) return Promise.resolve(json({
      conversation_id:'conv1',turns:Array.from({length:6},(_,i)=>({
        project_id:'p',paper_id:page.paper_id,document_version_id:page.document_version_id,
        run_id:'archive'+(i+1),question:i===5?branch.question:'旧问题 '+(i+1),mode:'research',page_index:2,
        status:'succeeded',error_code:null,recall:[],clarification:null,
      })),
    }))
    return respond(url, init)
  })
  mount()
  type('草稿保存在本机')
  menu(); fireEvent.click(screen.getByRole('button',{name:'历史对话'}))
  const history = await screen.findByRole('region',{name:'历史对话'})
  await within(history).findByText('导航的成功率是多少？')
  fireEvent.click(within(history).getByRole('button',{name:branch.question}))
  await screen.findByText('答案 archive6')
  expect(screen.getAllByRole('article')).toHaveLength(6)
  expect((field() as HTMLTextAreaElement).value).toBe('草稿保存在本机')
  expect(posts).toHaveLength(0)
  type('最开始那个结果来自哪里？'); send()
  await waitFor(() => expect(posts).toHaveLength(1))
  expect(body(posts[0]).options.reader_turn.previous_run_id).toBe('archive6')
})
