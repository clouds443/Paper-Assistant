// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { MemoryRouter, Route, Routes, useLocation } from 'react-router-dom'
import { afterEach, expect, it, vi } from 'vitest'
import { ReaderPage } from '../src/features/reader/ReaderPage'
import { EvidenceProvider } from '../src/components/EvidenceLink/EvidenceProvider'

vi.mock('../src/features/reader/PdfViewer', () => ({
  PdfViewer: ({pageIndex}:{pageIndex:number}) => <div data-testid="pdf">{pageIndex+1}</div>,
}))
vi.mock('../src/api/endpoints', async original => ({
  ...await original<object>(),
  getPaper: async () => ({paper_id:'p', project_id:'project', title:'Paper A',
    versions:['current','old'].map(id=>({paper_id:'p',document_version_id:id,status:'uploaded',page_count:3,created_at:'2026-11-26'}))}),
}))
const base='/api/v1/projects/project/papers/p/external-resources'
const stamp='2026-11-26T11:24:00Z'
const preview={paper_id:'p',document_version_id:'old',title:'Public paper title',authors:['Researcher'],year:2024,
  doi:null,arxiv_id:null,requires_confirmation:true,preview_token:'token',source_urls:['https://github.com/author/project']}
const progress={channel:'github',action:'read',status:'ok',at:stamp,elapsed_ms:133,target:'https://github.com/author/project'}
const availability={code:'confirmed',weights:'unknown',data:'unknown'}
const repo='https://github.com/author/project'
const candidate={url:repo,title:'Author repository',kind:'repository',classification:'official',reason:'Linked by the authors in the paper.',
  evidence:[{source:'paper',url:repo,page:3,quote:'Our implementation is available here.',checked_at:stamp},
    {source:'repository',url:repo+'/blob/main/README.md',page:null,quote:'Official implementation',checked_at:stamp}],
  availability,checked_at:stamp}
const result={status:'completed',verdict:'official',candidates:[candidate],availability,calls:[progress],warnings:[],checked_at:stamp}
const saved={run_id:'r1',paper_id:'p',document_version_id:'old',status:'succeeded',cancel_requested:false,progress:[progress],result}
const absent=()=>new Response(JSON.stringify({error:{code:'NOT_FOUND',message:'No stored lookup',retryable:false,details:{},request_id:'req'}}),{status:404})
type Handle=(path:string,init:RequestInit)=>unknown
function Visit() {
  const location=useLocation()
  return <output data-testid="reader-visit">{location.key}</output>
}
function open(query:string,handle:Handle) {
  const requests:{path:string;init:RequestInit}[]=[]
  vi.stubGlobal('fetch', vi.fn(async (url:string,init:RequestInit={})=>{
    const path = new URL(url,'http://test').pathname
    if (!path.includes('external-resources') && !path.endsWith('/cancel')) return Response.json({})
    requests.push({path:url,init})
    const value = await handle(path,init)
    return value instanceof Response ? value : Response.json(value)
  }))
  render(<MemoryRouter initialEntries={['/papers/p?'+query]}><Visit/><EvidenceProvider><Routes>
    <Route path="/papers/:paperId" element={<ReaderPage/>}/>
  </Routes></EvidenceProvider></MemoryRouter>)
  return requests
}
afterEach(()=>{cleanup();vi.unstubAllGlobals();sessionStorage.clear()})

it('previews outbound metadata and submits only after explicit consent while preserving the reading surface',async()=>{
  const requests=open('version=old&page=2',(path,init)=>{
    if(path.endsWith('/latest')) return absent()
    if(path.endsWith('/preview')) return preview
    if(path===base && init.method==='POST') return {run_id:'r1'}
    return saved
  })
  const pdf=await screen.findByTestId('pdf')
  expect(requests).toHaveLength(0)
  fireEvent.click(screen.getByRole('button',{name:'查找代码与复现资料'}))
  const panel=within(await screen.findByRole('dialog',{name:'代码与复现资料'}))
  const submit=await panel.findByRole('button',{name:'开始查找'})
  expect(submit).toHaveProperty('disabled',true)
  expect(panel.getByText(preview.title)).toBeTruthy()
  expect(requests.every(r=>r.init.method==='GET')).toBe(true)
  fireEvent.click(panel.getByRole('checkbox',{name:/确认.*标题/}))
  fireEvent.click(submit)
  await panel.findByRole('link',{name:candidate.title})
  const writes=requests.filter(r=>r.init.method==='POST')
  expect(writes).toHaveLength(1)
  expect(JSON.parse(writes[0].init.body as string)).toMatchObject({document_version_id:'old',preview_token:'token',confirm_public_metadata:true})
  expect(writes[0].init.headers).toHaveProperty('Idempotency-Key')
  fireEvent.click(panel.getByRole('button',{name:'关闭资料面板'}))
  expect(screen.getByTestId('pdf')).toBe(pdf)
  expect(pdf.textContent).toBe('2')
})

it('allows a public paper identifier URL without sending the local title',async()=>{
  const requests=open('version=old',(path,init)=>path.endsWith('/latest')?absent():path.endsWith('/preview')?preview:init.method==='POST'?{run_id:'r1'}:saved)
  fireEvent.click(await screen.findByRole('button',{name:'查找代码与复现资料'}))
  const field=await screen.findByRole('textbox',{name:/公开论文链接/})
  fireEvent.change(field,{target:{value:'https://arxiv.org/abs/2201.01234'}})
  fireEvent.click(screen.getByRole('button',{name:'开始查找'}))
  await screen.findByRole('link',{name:candidate.title})
  const post=requests.find(r=>r.init.method==='POST')!
  expect(JSON.parse(post.init.body as string)).toMatchObject({confirm_public_metadata:false,public_url:'https://arxiv.org/abs/2201.01234'})
})

it.each([false,true])('keeps bibliographic fields optional for papers with a DOI (%s)',async confirmed=>{
  const record={...preview,doi:'10.1234/robot',requires_confirmation:false}
  const requests=open('version=old',(path,init)=>path.endsWith('/latest')?absent():path.endsWith('/preview')?record:init.method==='POST'?{run_id:'r1'}:saved)
  fireEvent.click(await screen.findByRole('button',{name:'查找代码与复现资料'}))
  const panel=within(await screen.findByRole('dialog',{name:'代码与复现资料'}))
  const consent=await panel.findByRole('checkbox',{name:/确认.*标题/})
  expect(panel.getByText(record.title)).toBeTruthy()
  expect(consent).toHaveProperty('checked',false)
  if(confirmed) fireEvent.click(consent)
  fireEvent.click(panel.getByRole('button',{name:'开始查找'}))
  await panel.findByRole('link',{name:candidate.title})
  expect(JSON.parse(requests.find(r=>r.init.method==='POST')!.init.body as string).confirm_public_metadata).toBe(confirmed)
})

it('reads the exact historical result, shows paper and external evidence, and never starts a new search from history',async()=>{
  const requests=open('version=old&resources=r1',()=>saved)
  const panel=within(await screen.findByRole('dialog',{name:'代码与复现资料'}))
  expect((await panel.findByRole('link',{name:candidate.title})).getAttribute('href')).toBe(repo)
  expect(panel.getAllByText('官方资料').length).toBeGreaterThan(0)
  expect(panel.getByText(candidate.reason)).toBeTruthy()
  expect(panel.getByText('代码').nextElementSibling?.textContent).toBe('已确认公开')
  expect(panel.getByText('权重').nextElementSibling?.textContent).toBe('尚未确认')
  expect(panel.getByText(candidate.evidence[0].quote)).toBeTruthy()
  expect(panel.getByRole('link',{name:'论文第 3 页'}).getAttribute('href')).toBe('/papers/p?version=old&page=3')
  expect(panel.getByRole('link',{name:'仓库说明'}).getAttribute('href')).toBe(candidate.evidence[1].url)
  expect(requests.map(r=>r.path)).toEqual([base+'/runs/r1?document_version_id=old'])
  fireEvent.click(panel.getByRole('button',{name:'重新查找'}))
  expect(requests.every(r=>r.init.method==='GET')).toBe(true)
})

it('renders a real channel receipt and requests cancellation of the pinned run',async()=>{
  let cancelled=false
  const requests=open('version=old&resources=r1',path=>{
    if(path.endsWith('/cancel')) {cancelled=true;return {run_id:'r1',status:'running'}}
    return {...saved,status:cancelled?'cancelled':'running',result:null}
  })
  const panel=within(await screen.findByRole('dialog',{name:'代码与复现资料'}))
  await panel.findByText(/最近调用.*GitHub.*读取/)
  fireEvent.click(panel.getByRole('button',{name:'取消查找'}))
  await panel.findByText('已取消',{}, {timeout:4500})
  expect(requests.filter(r=>r.init.method==='POST').map(r=>r.path)).toEqual(['/api/v1/runs/r1/cancel'])
})

it('rejects a mismatched historical response without falling back to latest',async()=>{
  const requests=open('version=old&resources=r1',()=>({...saved,document_version_id:'current'}))
  const panel=within(await screen.findByRole('dialog',{name:'代码与复现资料'}))
  await panel.findByRole('alert')
  expect(panel.queryByRole('link',{name:candidate.title})).toBeNull()
  expect(requests.map(r=>r.path)).toEqual([base+'/runs/r1?document_version_id=old'])
})

it('shows the live channel read alongside an earlier saved candidate',async()=>{
  const pending={...progress,channel:'web',status:'running',elapsed_ms:undefined}
  open('version=old&resources=r1',()=>({...saved,status:'running',progress:[progress,pending],result:{...result,calls:[progress]}}))
  const panel=within(await screen.findByRole('dialog',{name:'代码与复现资料'}))
  await panel.findByText(/正在核查.*网页.*读取/)
  expect(panel.getByText('来源核查记录（已结束 1 次）')).toBeTruthy()
  expect(panel.queryByText(/undefined ms/)).toBeNull()
})

it('shows partial and rate-limited results truthfully and distinguishes third-party resources',async()=>{
  open('version=old&resources=r1',()=>({...saved,status:'partial',result:{...result,status:'partial',verdict:'third_party',
    calls:[{...progress,status:'error',code:'RATE_LIMITED'}],warnings:['RATE_LIMITED'],
    candidates:[{...candidate,classification:'third_party',kind:'dataset'}]}}))
  const panel=within(await screen.findByRole('dialog',{name:'代码与复现资料'}))
  await panel.findByText('部分完成')
  expect(panel.getAllByText('第三方资料').length).toBeGreaterThan(0)
  expect(panel.getByText('数据集')).toBeTruthy()
  expect(panel.getAllByText(/限流/).length).toBeGreaterThan(0)
})

it('shows a completed lookup with no candidates and offers explicit relookup',async()=>{
  open('version=old&resources=r1',()=>({...saved,result:{...result,verdict:'not_found',candidates:[]}}))
  await waitFor(()=>expect(screen.getByText(/本次未找到/)).toBeTruthy())
  expect(screen.getByRole('button',{name:'重新查找'})).toBeTruthy()
})

it('keeps the same reader visit on open/close and restores keyboard focus on Escape',async()=>{
  open('version=old&page=2',()=>saved)
  const opener=await screen.findByRole('button',{name:'查找代码与复现资料'})
  const visit=screen.getByTestId('reader-visit').textContent
  opener.focus()
  fireEvent.click(opener)
  const dialog=await screen.findByRole('dialog',{name:'代码与复现资料'})
  await within(dialog).findByRole('link',{name:candidate.title})
  expect(screen.getByTestId('reader-visit').textContent).toBe(visit)
  fireEvent(dialog,new Event('cancel',{cancelable:true}))
  await waitFor(()=>expect(screen.queryByRole('dialog')).toBeNull())
  expect(document.activeElement).toBe(opener)
  expect(screen.getByTestId('reader-visit').textContent).toBe(visit)
})

it('does not enable a title-only lookup when no outbound title is available',async()=>{
  open('version=old',path=>path.endsWith('/latest')?absent():{...preview,title:''})
  fireEvent.click(await screen.findByRole('button',{name:'查找代码与复现资料'}))
  const checkbox=await screen.findByRole('checkbox',{name:/确认.*标题/})
  expect(checkbox).toHaveProperty('disabled',true)
  expect(screen.getByRole('button',{name:'开始查找'})).toHaveProperty('disabled',true)
})

it('retains per-candidate licensing, unreleased weights and source release links',async()=>{
  open('version=old&resources=r1',()=>({...saved,result:{...result,candidates:[{...candidate,
    license:'Apache-2.0', revision:'v1.2',start_url:repo+'#installation', availability:{...availability,weights:'unreleased'},
    evidence:[{...candidate.evidence[1],resource:'code',resource_url:repo+'/releases'}]}]}}))
  const article=within(await screen.findByRole('article',{name:candidate.title}))
  expect(article.getByText(/Apache-2.0/)).toBeTruthy()
  expect(article.getByText(/v1.2/)).toBeTruthy()
  expect(article.getByRole('link',{name:'从 README 开始复现'}).getAttribute('href')).toBe(repo+'#installation')
  expect(article.getByText('已声明暂未发布')).toBeTruthy()
  expect(article.getByRole('link',{name:'代码地址'}).getAttribute('href')).toBe(repo+'/releases')
})
