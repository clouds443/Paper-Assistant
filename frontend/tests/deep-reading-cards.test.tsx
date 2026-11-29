// @vitest-environment jsdom
import { cleanup, render, screen, within } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, expect, it, vi } from 'vitest'
import { EvidenceProvider } from '../src/components/EvidenceLink/EvidenceProvider'
import { RunResultPanel } from '../src/features/runs/RunResultPanel'
import type { RunController } from '../src/features/runs/useRunController'

afterEach(() => { cleanup(); vi.unstubAllGlobals() })

function evidence(id: string, quote: string, page = 0) {
  return { evidence_id: id, source_id: 'paper-a', source_level: 'full_text', document_version_id: 'v1',
    page_index: page, block_id: id, start_char: 0, end_char: Array.from(quote).length, quote, support_status: 'supports' }
}
function claim(id: string, text: string, ids: string[]) {
  return { id, text, kind: 'reported_fact', support_status: 'supported', evidence_ids: ids }
}

it('keeps front matter in supplementary findings when synthesis stopped before substantive findings', async () => {
  const title = 'The paper title is Structured Signal Prediction.'
  const authors = 'The listed authors include Kai Zhang.'
  const fragment = 'The source excerpt is truncated before stating a finding.'
  const method = 'The method links nonadjacent feature layers.'
  show({synthesis_completed:false, analyst_observations:[
    claim('a',title,['title']),claim('b',authors,['authors']),claim('u','https://example.org/research',['url']),
    claim('e','Contact email is test@example.org.',['email']),claim('fragment',fragment,['fragment']),claim('c',method,['method']),
  ], evidence:[evidence('title',title),evidence('authors',authors),evidence('method',method,1),
    evidence('email','Contact email is test@example.org.'),evidence('url','https://example.org/research'),
    evidence('fragment',fragment,3)]})
  const region = await screen.findByRole('region',{name:'核心结论'})
  expect(within(region).getAllByRole('article')).toHaveLength(1)
  expect(within(region).getByText(method,{selector:'h4'})).toBeTruthy()
  expect(screen.getByText(/^其余发现/)).toBeTruthy()
  expect(screen.getByText(title,{selector:'.reading-report__more h4'})).toBeTruthy()
  expect(screen.getByText(authors,{selector:'.reading-report__more h4'})).toBeTruthy()
})
function show(result: Record<string, unknown>, pageContent?: (url:string)=>unknown) {
  const step = { id: 'row-1', run_id: 'run-1', step_id: 'read', attempt: 1, skill_id: 'paper.deep_read', status: 'partial', result_ref: 'result-1' }
  const run = { run_id: 'run-1', task_type: 'deep_read', status: 'partial', project_id: 'project-a',
    accepted_input: {paper_ids:['paper-a'], document_version_id:'v1', scope:{kind:'pages',start_page_index:0,end_page_index:1}},
    output_steps: {read:{status:'partial'}} }
  vi.stubGlobal('fetch', vi.fn(async (url:string) => {
    const body = url.includes('/content?') ? pageContent?.(url) ?? {} : { ...step, result:{
      paper_id:'paper-a', document_version_id:'v1', summary:'Duplicated summary', ...result,
    }}
    return new Response(JSON.stringify(body))
  }))
  render(<MemoryRouter><EvidenceProvider><RunResultPanel controller={{ run, steps:[step] } as unknown as RunController}/></EvidenceProvider></MemoryRouter>)
}

it('puts five distinct grounded findings first and keeps both sources of a multilingual comparison', async () => {
  const left = evidence('e1','An earlier trial was inconclusive. The camera reached 90% on clear days. Night samples were scarce.')
  const right = evidence('e2','At night the camera reached 70%.',1)
  const items = ['We used radar.', 'We calibrated both lenses.', 'We excluded rainy days.', 'We measured latency.', 'We measured energy.']
  const comparison = claim('contrast','摄像头在晴天和夜间的成功率分别为 90% 和 70%。',['e1','e2'])
  show({
    contributions: items.map((t,i)=>claim('c'+i,t,['q'+i])),
    experimental_findings: [{...comparison,key_quotes:[{evidence_id:'e1',quote:'The camera reached 90% on clear days.',start_in_quote:35},{evidence_id:'e2',quote:right.quote,start_in_quote:0}]}],
    evidence: [left,right,...items.map((t,i)=>evidence('q'+i,t))],
  })
  const core = await screen.findByRole('region',{name:'核心结论'})
  const cards = within(core).getAllByRole('article')
  expect(cards).toHaveLength(5)
  const result = cards.find(card => card.textContent?.includes(comparison.text))!
  expect(within(result).getByText('第 1 页')).toBeTruthy()
  expect(within(result).getByText('第 2 页')).toBeTruthy()
  expect(result.textContent).toContain('The camera reached 90% on clear days.')
  expect(result.textContent).not.toContain('An earlier trial')
  expect(within(result).getAllByRole('button',{name:'查看证据'})).toHaveLength(2)
  expect(within(core).queryByText('Duplicated summary')).toBeNull()
  expect(screen.getByText(/其余发现/)).toBeTruthy()
})

it('uses section names from matching frozen pages and shares a page lookup between findings', async () => {
  const pageContent = vi.fn((url:string) => {
    expect(url).toContain('version_id=v1')
    return {paper_id:'paper-a',document_version_id:'v1',page_index:0,blocks:[
      {block_id:'x',page_index:0,section_path:['Methods','Calibration']},
      {block_id:'y',page_index:0,section_path:['Results']},
    ]}
  })
  show({contributions:[claim('one','We calibrated both cameras.',['x']),claim('two','We measured accuracy.',['y'])],
    evidence:[evidence('x','We calibrated both cameras.'),evidence('y','We measured accuracy.')]}, pageContent)
  expect(await screen.findByText('Methods / Calibration')).toBeTruthy()
  expect(screen.getByText('Results')).toBeTruthy()
  expect(pageContent).toHaveBeenCalledTimes(1)
})

it('keeps genuine author statements apart from truncated analysis and returns only two supported cards', async () => {
  const author = 'We evaluated our method only in simulation.'
  const findings = ['We used two sensors.', 'We recorded scans.']
  const duplicate = claim('dupe', findings[0], ['a'])
  show({
    contributions: [claim('a',findings[0],['a']),claim('b',findings[1],['b']),duplicate],
    evidence:[evidence('a',findings[0]),evidence('b',findings[1]),evidence('author',author)],
    author_limitations:[claim('author',author,['author']),claim('clipped','The given excerpt is truncated.',['a'])],
    coverage_details:{processed_source_chars:5573,total_source_chars:5744,source_char_ratio:.9702,processed_sections:2,total_sections:3,stop_reason:'call_budget'},
  })
  const core = await screen.findByRole('region',{name:'核心结论'})
  expect(within(core).getAllByRole('article')).toHaveLength(2)
  expect(screen.getByRole('region',{name:'作者明确说明的局限'}).textContent).toContain(author)
  const limits = screen.getByRole('region',{name:'本次分析的限制'})
  expect(limits.textContent).toContain('The given excerpt is truncated.')
  expect(limits.textContent).toContain('调用预算')
  expect(screen.getByText(/5,573.*5,744/)).toBeTruthy()
})

it('flags unresolved, wrong-version or unsupported numerical findings and preserves the original wording', async () => {
  show({
    contributions:[claim('x','Accuracy reached 98%.',['x']),claim('y','Measured at noon.',['missing']),claim('z','Wrong version.',['z'])],
    author_limitations:[claim('unknown','Other methods lack robustness.',['x'])],
    evidence:[evidence('x','Accuracy reached 89%.'),{...evidence('z','Wrong version.'),document_version_id:'v2'}],
  })
  const core = await screen.findByRole('region',{name:'核心结论'})
  expect(within(core).queryAllByRole('article')).toHaveLength(0)
  expect(core.textContent).toContain('当前范围内还没有可定位的核心结论')
  expect(screen.getByText(/本次所读范围未找到作者明确说明的局限/)).toBeTruthy()
  const pending = screen.getByText(/待核对的发现/).closest('details')!
  expect(pending.textContent).toContain('Accuracy reached 98%.')
  expect(pending.textContent).toContain('Measured at noon.')
  expect(pending.textContent).toContain('Wrong version.')
  expect(pending.textContent).toContain('Accuracy reached 89%.')
  expect(within(pending).queryByRole('button',{name:'定位原文'})).toBeNull()
})

it('uses complete original sentences for bilingual method and numeric findings and holds back a partially supported compound claim', async () => {
  const abstract = 'Our Grid-Nav system uses two encoders. We introduce Prioritized Sensor Routing (PSR), which selects reliable sensors. In field trials, PSR reaches 82% accuracy on wet roads. Earlier off-policy approaches discard failures. However, this overlooks recovery signals.'
  const source = evidence('abstract',abstract)
  const reported = (id:string,text:string,quote:string) => ({
    ...claim(id,text,['abstract']),key_quotes:[{evidence_id:'abstract',quote,start_in_quote:abstract.indexOf(quote)}],
  })
  show({
    contributions:[reported('partial','以往 off-policy 方法丢弃失败样本导致恢复信息缺失；同时训练只用点状信号。','However, this overlooks recovery signals.')],
    method_components:[claim('psr','Grid-Nav 采用 Prioritized Sensor Routing（PSR）筛选可靠传感器。',['abstract'])],
    experimental_findings:[reported('numeric','在实地测试中 PSR 在湿滑道路上的准确率达到 82%。','82% accuracy on wet roads.')],
    evidence:[source],
  })
  const core = await screen.findByRole('region',{name:'核心结论'})
  expect(within(core).getAllByRole('article')).toHaveLength(2)
  expect(core.textContent).toContain('In field trials, PSR reaches 82% accuracy on wet roads.')
  expect(core.textContent).toContain('We introduce Prioritized Sensor Routing')
  expect(core.textContent).not.toContain('点状信号')
})

it('requires original-language anchors for a single English sentence in legacy bilingual results', async () => {
  const chinese = '研究使用视觉传感器估计机器人姿态。'
  show({
    contributions:[claim('unrelated','研究发现噪声降低了图像质量。',['en']),claim('zh',chinese,['zh']),
      claim('related','采用 Prioritized Sensor Routing（PSR）筛选传感器。',['psr'])],
    evidence:[evidence('en','The patient recovered after surgery.'),evidence('zh',chinese),evidence('psr','Prioritized Sensor Routing (PSR) selects reliable sensors.')],
  })
  const core = await screen.findByRole('region',{name:'核心结论'})
  expect(within(core).getAllByRole('article')).toHaveLength(2)
  expect(core.textContent).toContain(chinese)
  expect(core.textContent).not.toContain('图像质量')
  expect(screen.getByText(/待核对的发现/).closest('details')?.textContent).toContain('图像质量')
})

it('keeps author-defined truncated inputs distinct from clipped reading material even in a mixed limitation', async () => {
  const author = 'Our study is limited to truncated sensor sequences.'
  const analysis = 'The provided excerpt ends mid-sentence.'
  show({
    author_limitations:[claim('mixed',author+' '+analysis,['a'])],
    evidence:[evidence('a',author)],
  })
  const authors = await screen.findByRole('region',{name:'作者明确说明的局限'})
  expect(authors.textContent).toContain(author)
  expect(authors.textContent).not.toContain(analysis)
  const limits = screen.getByRole('region',{name:'本次分析的限制'})
  expect(limits.textContent).toContain(analysis)
  expect(limits.textContent).not.toContain('truncated sensor sequences')
})

it.each([
  ['Median latency was 27 s.','Median latency was 27 ms.',false],
  ['Median latency was 27 ms.','Median latency was 27 milliseconds.',true],
  ['Minimum temperature was +9 °C.','Minimum temperature was −9 ℃.',false],
  ['最低温度为负9摄氏度。','Minimum temperature was −9 ℃.',true],
  ['误差降低了百分之九点五。','误差降低了百分之九点五。',true],
  ['识别率上升了9个百分点。','识别率上升了9%。',false],
  ['The controller did improve accuracy.','The controller did not improve accuracy.',false],
  ['The controller failed to improve accuracy.','The controller did not improve accuracy.',true],
  ['模型显著提高了准确率。','模型并未显著提高准确率。',false],
] as const)('checks the value, unit and polarity of “%s” against “%s”', async (text,quote,supported) => {
  show({contributions:[{...claim('metric',text,['ref']),key_quotes:[{evidence_id:'ref',quote,start_in_quote:0}]}],evidence:[evidence('ref',quote)]})
  const core = await screen.findByRole('region',{name:'核心结论'})
  expect(within(core).queryAllByRole('article')).toHaveLength(supported ? 1 : 0)
})

it('distinguishes an economical sample requirement from an explicit restriction on the evaluation', async () => {
  const benefit='We only need one sample to estimate the state accurately.'
  const constraint='We only evaluated the tracking method in simulation.'
  show({author_limitations:[claim('a',benefit,['a']),claim('b',constraint,['b'])],evidence:[evidence('a',benefit),evidence('b',constraint)]})
  const authors=await screen.findByRole('region',{name:'作者明确说明的局限'})
  expect(authors.textContent).toContain(constraint)
  expect(authors.textContent).not.toContain(benefit)
})

it('separates frozen cell values from unverifiable image or missing pages in the reading result',async()=>{
  const base={precision:'cell',table_label:'Table 4',caption:'Dataset X',row_label:'A',column_path:['Top-1'],value:'11.8',unit:'%',footnotes:[]}
  show({evidence:[{...evidence('cell','11.8',1),table_locator:base},{...evidence('missing','',2),block_id:null,start_char:null,end_char:null,support_status:'unverified',table_locator:{...base,precision:'page',table_label:'',caption:'',row_label:'',column_path:[],value:'',unit:''}}]})
  const cells=await screen.findByRole('region',{name:'表格结论与原始数值'})
  expect(within(cells).getByText('11.8')).toBeTruthy()
  expect(within(cells).getByRole('button',{name:'查看单元格证据'})).toBeTruthy()
  const skipped=screen.getByRole('region',{name:'未能核对的图片表或缺失页面'})
  expect(within(skipped).getByRole('button',{name:'打开第 3 页证据'})).toBeTruthy()
})

it('keeps verified table-wide caption statements separate from unverified images and single-cell values',async()=>{
  show({evidence:[{...evidence('cap','Scores are averaged over five runs.',2),table_locator:{precision:'caption',table_label:'Table 1',
    caption:'Scores are averaged over five runs.',column_headers:['Method','Score'],row_label:'',column_path:[],value:'',unit:'',footnotes:[]}}]})
  const captions=await screen.findByRole('region',{name:'已核验的表注原文'})
  expect(within(captions).getByText('Scores are averaged over five runs.')).toBeTruthy()
  expect(screen.queryByRole('button',{name:'查看单元格证据'})).toBeNull()
})

it('reopens the frozen source tables of a historical full read without changing its recorded synthesis findings',async()=>{
  const saved={...evidence('cell','2.31',1),table_locator:{precision:'cell',table_label:'Table 5',caption:'DemoSet',row_label:'ToyNet',
    column_path:['Top-5'],value:'2.31',unit:'%',footnotes:[]}}
  const url='/api/v1/runs/run-1/reading-tables'
  const fetcher=vi.fn(async (request:string)=>new Response(JSON.stringify(request===url ?
    {run_id:'run-1',project_id:'project-a',paper_id:'paper-a',document_version_id:'v1',evidence:[saved]} : {})))
  const step={id:'read-1',run_id:'run-1',step_id:'read',attempt:1,skill_id:'paper.deep_read',status:'succeeded',result_ref:'snapshot'}
  const details={...step,result:{paper_id:'paper-a',document_version_id:'v1',summary:'',evidence:[],synthesis_completed:true,
    coverage_details:{reading_mode:'full_document',total_source_chars:10,processed_source_chars:10,total_sections:1,processed_sections:1,source_char_ratio:1,stop_reason:'completed'}}}
  vi.stubGlobal('fetch',async(request:string)=>request.includes('/steps/')?new Response(JSON.stringify(details)):fetcher(request))
  const run={run_id:'run-1',project_id:'project-a',task_type:'deep_read',status:'succeeded',
    accepted_input:{paper_ids:['paper-a'],document_version_id:'v1',scope:{kind:'document'}},output_steps:{read:{status:'ok'}}}
  render(<MemoryRouter><EvidenceProvider><RunResultPanel controller={{run,steps:[step]} as unknown as RunController}/></EvidenceProvider></MemoryRouter>)
  const supplements=await screen.findByRole('region',{name:'固定版本的原表数据'})
  expect(await within(supplements).findByText('2.31')).toBeTruthy()
  expect(within(supplements).getByText('ToyNet')).toBeTruthy()
  expect(screen.getByRole('region',{name:'核心结论'}).querySelector('article')).toBeNull()
})

it('uses frozen full-read excerpts and supplemental cited paragraphs to verify multi-source synthesis, keeping unmatched quantities pending',async()=>{
  const method='We identify residual learning. Fig. 2 describes the shortcut. It preserves the input path.'
  const metric='Validation error was 2.31% on DemoSet.'
  const fact={...claim('ok','残差方法在 DemoSet 上的验证误差为 2.31%。',['m','v']),key_quotes:[{evidence_id:'m',quote:method,start_in_quote:0}]}
  show({synthesis_completed:true,coverage_details:{reading_mode:'full_document',total_source_chars:120,processed_source_chars:120,total_sections:2,
    processed_sections:2,source_char_ratio:1,stop_reason:'completed'},contributions:[fact,{...fact,id:'bad',text:'该实验误差为 9.99%。'}],
    evidence:[evidence('m',method),evidence('v',metric,1)]})
  const core=await screen.findByRole('region',{name:'核心结论'})
  expect(within(core).getByText(fact.text)).toBeTruthy()
  expect(within(core).getByText(metric)).toBeTruthy()
  expect(within(core).queryByText('该实验误差为 9.99%。')).toBeNull()
})
