// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import { EvidenceProvider } from '../src/components/EvidenceLink/EvidenceProvider'
import { ReaderPage } from '../src/features/reader/ReaderPage'
import { loadTranslation, sourceBoxes, type Alignment } from '../src/features/reader/translationArtifacts'
vi.mock('../src/api/events',async original=>({...await original<object>(),subscribeRun:vi.fn()}))
vi.mock('../src/features/reader/PdfViewer',()=>({PdfViewer:(p:{fileUrl:string;pageIndex:number;onAnchor?:(id:string)=>void;anchors?:{id:string}[];selectedAnchor?:string})=><div data-testid="pdf" data-url={p.fileUrl} data-page={p.pageIndex} data-anchor={p.selectedAnchor}>{p.anchors?.map(a=><button key={a.id} onClick={()=>p.onAnchor?.(a.id)}>锚点 {a.id}</button>)}</div>}))
const paper={paper_id:'a',project_id:'p',title:'论文',versions:[{document_version_id:'v',paper_id:'a',status:'parsed',page_count:2,created_at:'2026-11-04'}]}
const box={x0:0,y0:10,x1:100,y1:40}
const publication={project_id:'p',paper_id:'a',document_version_id:'v',target_language:'zh-CN',pdf_artifact_id:'pdf',alignment_artifact_id:'alignment',run_id:'r'}
const alignment={pdf_artifact_id:'pdf',paper_id:'a',document_version_id:'v',target_language:'zh-CN',pages:[{source_page_index:0,translated_page_index:0,continuation:0},{source_page_index:0,translated_page_index:1,continuation:1},{source_page_index:1,translated_page_index:2,continuation:0}],anchors:[{block_id:'b',source_page_index:0,translated_page_index:1,source_bbox:box,translated_bbox:box}]}
let published=true, mapping:Alignment=alignment
const savedCheckpoint={project_id:'p',paper_id:'a',document_version_id:'v',target_language:'zh-CN',
  run_id:'prior',total_units:8,translated_units:5,pending_page_indices:[1],reasons:['含未译英文（MethodAlpha）'],stop_reason:'missing_units'}
let checkpoint:typeof savedCheckpoint|null, runStatus:string, listingWait:Promise<void>|null
const requests:{url:string;body:Record<string,unknown>}[]=[]
function setup(mode:string,width=1200) {
  vi.spyOn(HTMLElement.prototype,'getBoundingClientRect').mockReturnValue({width} as DOMRect)
  return render(<MemoryRouter initialEntries={['/papers/a?version=v&mode='+mode]}><Routes><Route path="/papers/:paperId" element={<EvidenceProvider><ReaderPage/></EvidenceProvider>}/></Routes></MemoryRouter>)
}
beforeEach(()=>{
  published=true;mapping=alignment;requests.length=0;checkpoint=null;runStatus='running';listingWait=null
  vi.stubGlobal('fetch',vi.fn(async (url:string,options?:RequestInit)=>{
    const u=String(url)
    if(options?.method==='POST')requests.push({url:u,body:JSON.parse(options.body as string)})
    if(u.includes('/translations?')&&listingWait)await listingWait
    const result=u.endsWith('/papers/a')?paper:u.includes('/content?')?{paper_id:'a',document_version_id:'v',page_index:Number(new URL(u,'http://test').searchParams.get('page_index')??0),page_count:2,blocks:[],pages:[],sections:[]}
    :u.includes('/translations?')?{items:published?[publication]:[],...(checkpoint&&{checkpoint})}
    :u.endsWith('/artifacts/alignment')?mapping
    :u.endsWith('/steps')?[]
    :u.endsWith('/agent-runs')||u.endsWith('/runs/r')?{run_id:'r',project_id:'p',task_type:requests[0]?.body.task_type??'deep_read',status:runStatus,output_steps:{},artifact_ids:[],last_event_seq:0}
    :{mentions:[],snapshot_status:'ready'}
    return new Response(JSON.stringify(result))
  }))
})
afterEach(()=>{cleanup();sessionStorage.clear();vi.unstubAllGlobals();vi.restoreAllMocks()})
it('keeps each column of a reference independently hittable without covering the gutter',()=>{
  const left={x0:10,y0:630,x1:210,y1:645}, right={x0:265,y0:45,x1:490,y1:65}
  const a={...alignment.anchors[0],source_bbox:left,source_parts:[
    {block_id:'head',bbox:left,column_index:0,page_index:0},
    {block_id:'continuation',bbox:right,column_index:1,page_index:0},
    {block_id:'last',bbox:{...right,y0:65,y1:76},column_index:1,page_index:0},
  ]}
  expect(sourceBoxes(a,0)).toEqual([left,{...right,y1:76}])
  expect(sourceBoxes(a,1)).toEqual([])
})
it('opens a continued reference from its second source page without jumping back to its first page',async()=>{
  mapping={...alignment,anchors:[{...alignment.anchors[0],source_parts:[
    {block_id:'first',page_index:0,bbox:box},
    {block_id:'tail',page_index:1,bbox:{x0:50,y0:30,x1:140,y1:60}},
  ]}]}
  setup('compare')
  await screen.findByRole('link',{name:'下载中文 PDF'})
  fireEvent.click(screen.getByRole('button',{name:'下一页'}))
  const [source,target]=screen.getAllByTestId('pdf')
  await waitFor(()=>expect(source.getAttribute('data-page')).toBe('1'))
  const tail=source.querySelector('button')
  expect(tail).toBeTruthy()
  fireEvent.click(tail!)
  expect(source.getAttribute('data-page')).toBe('1')
  expect(target.getAttribute('data-page')).toBe('1')
  expect(source.getAttribute('data-anchor')).toBe(target.getAttribute('data-anchor'))
})
it('reader submits current version and exact current zero-based page through the real run controller',async()=>{
  setup('reading')
  await screen.findByRole('button',{name:'精读第 1 页'})
  fireEvent.click(screen.getByRole('button',{name:'下一页'}))
  await screen.findByRole('button',{name:'精读第 2 页'})
  fireEvent.click(screen.getByRole('button',{name:'精读第 2 页'}))
  await waitFor(()=>expect(requests).toHaveLength(1))
  expect(requests[0].body).toMatchObject({task_type:'deep_read',paper_ids:['a'],options:{document_version_id:'v',scope:{kind:'pages',start_page_index:1,end_page_index:1}}})
  expect(await screen.findByRole('link',{name:'查看任务进度与用量'})).toBeTruthy()
})
it('wide reader opens published PDF pair and maps continuation back to its source page',async()=>{
  const view=setup('compare')
  await screen.findByRole('link',{name:'下载中文 PDF'})
  expect(view.container.querySelector('.comparison-pages--wide')).toBeTruthy()
  expect(screen.getAllByTestId('pdf')).toHaveLength(2)
  fireEvent.change(screen.getByLabelText('译文页码'),{target:{value:'2'}})
  await waitFor(()=>expect(screen.getAllByTestId('pdf')[0].getAttribute('data-page')).toBe('1'))
  fireEvent.change(screen.getByLabelText('译文页码'),{target:{value:'1'}})
  await waitFor(()=>expect(screen.getAllByTestId('pdf')[0].getAttribute('data-page')).toBe('0'))
  expect(screen.getAllByTestId('pdf')[1].getAttribute('data-page')).toBe('1')
  fireEvent.click(screen.getByLabelText('同步页码与段落'))
  fireEvent.change(screen.getByLabelText('译文页码'),{target:{value:'2'}})
  expect(screen.getAllByTestId('pdf')[0].getAttribute('data-page')).toBe('0')
})
it('narrow comparison switches PDF language while retaining selected paragraph anchor',async()=>{
  setup('compare',390)
  await screen.findByRole('button',{name:'专注中文'})
  expect(screen.getAllByTestId('pdf')).toHaveLength(2)
  fireEvent.click(screen.getByRole('button',{name:'专注原文'}))
  fireEvent.click(screen.getByRole('button',{name:'锚点 0'}))
  fireEvent.click(screen.getByRole('button',{name:'专注中文'}))
  expect(screen.getAllByTestId('pdf')).toHaveLength(1)
  expect(screen.getByTestId('pdf').getAttribute('data-url')).toContain('/artifacts/pdf')
  expect(screen.getByTestId('pdf').getAttribute('data-page')).toBe('1')
  expect(screen.getByTestId('pdf').getAttribute('data-anchor')).toBe('0')
})
it('missing published PDF offers whole-document translation, not legacy fragments',async()=>{
  published=false;setup('compare')
  const generate = await screen.findByRole('button',{name:'生成全文中文 PDF'})
  expect(screen.getByTestId('pdf').getAttribute('data-url')).toContain('/papers/a/file')
  fireEvent.click(generate)
  await waitFor(()=>expect(requests).toHaveLength(1))
  expect(requests[0].body).toMatchObject({task_type:'translate',options:{document_version_id:'v',scope:{kind:'document'}}})
})
it('rejects alignment from another version and refuses a missing pinned task PDF',async()=>{
  mapping={...alignment,document_version_id:'wrong'}
  await expect(loadTranslation('p','a','v',new AbortController().signal)).rejects.toThrow('当前文档版本不符')
  await expect(loadTranslation('p','a','v',new AbortController().signal,'old')).rejects.toThrow('固定译文')
})
it('restores saved units on a fresh visit and keeps the continue action and source visible while checking publication',async()=>{
  published=false;checkpoint=savedCheckpoint;setup('compare')
  const resume=await screen.findByRole('button',{name:'继续生成中文 PDF'})
  expect(screen.getByText(/5\s*\/\s*8/)).toBeTruthy()
  expect(screen.getByText(/剩余 3 个/)).toBeTruthy()
  expect(screen.getByText(/第 2 页/)).toBeTruthy()
  expect(screen.getAllByText(/含未译英文（MethodAlpha）/)).toHaveLength(1)
  expect(requests).toHaveLength(0)
  let finish!:()=>void
  listingWait=new Promise<void>(resolve=>{finish=resolve})
  fireEvent.click(screen.getByRole('button',{name:'检查已发布译本'}))
  expect(resume.isConnected).toBe(true)
  expect(screen.getAllByTestId('pdf')).toHaveLength(1)
  published=true;finish()
  await screen.findByRole('link',{name:'下载中文 PDF'})
  expect(screen.getAllByTestId('pdf')).toHaveLength(2)
})
it('shows the newly saved checkpoint when a submitted translation ends partial and continues the same version and scope',async()=>{
  published=false;setup('compare')
  const generate=await screen.findByRole('button',{name:'生成全文中文 PDF'})
  runStatus='partial';checkpoint=savedCheckpoint
  fireEvent.click(generate)
  const resume=await screen.findByRole('button',{name:'继续生成中文 PDF'})
  expect(screen.queryByRole('link',{name:'下载中文 PDF'})).toBeNull()
  expect(screen.getAllByTestId('pdf')).toHaveLength(1)
  expect(screen.getByText(/剩余 3 个/)).toBeTruthy()
  fireEvent.click(resume)
  await waitFor(()=>expect(requests).toHaveLength(2))
  expect(requests[1].body).toMatchObject({task_type:'translate',paper_ids:['a'],options:{document_version_id:'v',scope:{kind:'document'}}})
})
it('ignores checkpoints for a different version on the current comparison page',async()=>{
  published=false;checkpoint={...savedCheckpoint,document_version_id:'older'};setup('compare')
  await screen.findByRole('button',{name:'生成全文中文 PDF'})
  expect(screen.queryByText(/MethodAlpha/)).toBeNull()
})
it('source exposes each inline formula and one paragraph target despite multiple text runs',async()=>{
  const base=alignment.anchors[0]
  mapping={...alignment,anchors:[base,
    {...base,role:'formula',formula_id:'f1',source_bbox:{x0:20,y0:15,x1:30,y1:25}},
    base,
    {...base,role:'formula',formula_id:'f2',source_bbox:{x0:40,y0:15,x1:50,y1:25}},
    base]}
  setup('compare')
  await screen.findByRole('link',{name:'下载中文 PDF'})
  const source=screen.getAllByTestId('pdf')[0]
  expect(source.querySelectorAll('button')).toHaveLength(3)
  fireEvent.click(source.querySelectorAll('button')[1])
  expect(source.getAttribute('data-anchor')).toBe('1')
  expect(screen.getAllByTestId('pdf')[1].getAttribute('data-page')).toBe('1')
})
