import { expect, test } from '@playwright/test'
import { join, resolve } from 'node:path'
import { execFileSync } from 'node:child_process'

// Build a two-page original document using the same standard-library fixture as the backend.
function makeReaderPdf(): Buffer {
  return execFileSync(
    process.env.PAPER_ASSISTANT_TEST_PYTHON || (process.platform === 'win32' ? 'python' : 'python3'),
    ['-B', '-c', 'import sys; from tests.fixtures.pdf_factory import simple_two_page_pdf; sys.stdout.buffer.write(simple_two_page_pdf())'],
    { cwd: resolve('..', 'backend') },
  )
}
const project='reading-study', paper='classifier', version='edition-a'
const question='最开始讨论的准确率是多少？', quote='Accuracy is 91.2 percent.'
const titles=['准确率是多少？','使用了哪些指标？','有哪些实验？','第 1 页介绍了什么？','比较的基线是什么？','作者报告的结果有哪些限制？']
const updated='2026-12-01T08:00:00Z'
const ref={evidence_id:'ev-result',source_id:paper,document_version_id:version,source_level:'full_text',page_index:1,
  block_id:'result-line',bbox:[72,92,197,104],quote,start_char:0,end_char:quote.length,support_status:'supported'}
const paperView={project_id:project,paper_id:paper,title:'Paper Assistant Test Document',authors:[],status:'parsed',versions:[
  {document_version_id:version,paper_id:paper,status:'parsed',page_count:2,created_at:updated}]}

for (const width of [1440,390]) test(`read archived questions, follow up and return from the source at ${width}px`, async ({page},info)=>{
  await page.setViewportSize({width,height:width===390?844:900})
  // This suite also works without a running web server after building the frontend.
  if (process.env.READER_HISTORY_OFFLINE_DIST) {
    const dist=process.env.READER_HISTORY_OFFLINE_DIST
    await page.route('**/*', async route=>{
      const path=new URL(route.request().url()).pathname
      if (path.startsWith('/api/')) return route.fallback()
      if (path === '/' || path.startsWith('/assets/')) {
        const mime=path.endsWith('.mjs') || path.endsWith('.js') ? 'text/javascript'
          : path.endsWith('.css') ? 'text/css' : path==='/' ? 'text/html' : undefined
        return route.fulfill({path:join(dist,path==='/'?'index.html':path.slice(1)),contentType:mime})
      }
      return route.abort()
    })
  }
  const fixturePdf = makeReaderPdf()
  const posts:string[]=[]
  await page.route('**/api/v1/**',async route=>{
    const u=new URL(route.request().url()), path=u.pathname
    const json=(value:unknown)=>route.fulfill({json:value})
    const turns=titles.map((q,i)=>({project_id:project,paper_id:paper,document_version_id:version,run_id:'r'+(i+1),
      mode:'quick',question:q,page_index:1,status:'succeeded',error_code:null,recall:[]}))
    if(path.endsWith('/reader-conversations')) return json({items:[{conversation_id:'chat-a',first_question:titles[0],
      latest_question:titles[5],latest_run_id:'r6',updated_at:updated,branches:[{run_id:'r6',question:titles[5],updated_at:updated}]}]})
    if(path.endsWith('/reader-conversations/chat-a')) {expect(u.searchParams.get('run_id')).toBe('r6');return json({conversation_id:'chat-a',turns})}
    if(path.endsWith('/reader-turns/r7')) return json({...turns[0],run_id:'r7',question,recall:[{run_id:'r1',question:titles[0],evidence_ids:[ref.evidence_id]}]})
    if(path.endsWith('/agent-runs')) {posts.push(route.request().postDataJSON().options.reader_turn.previous_run_id)
      return json({project_id:project,run_id:'r7',task_type:'research.question',status:'succeeded'})}
    const run=path.match(/\/runs\/(r\d+)/)?.[1]
    if(run){
      if(path.endsWith('/steps')) return json([])
      if(path.endsWith('/research-decisions')) return json({items:[{decision_id:'final',step_id:'qa',kind:'conclusion',
        summary:run==='r7'?'第 2 页报告准确率为 91.2%。':'原文记录了实验结果。',evidence_ids:[ref.evidence_id]}]})
      return json({project_id:project,run_id:run,task_type:'research.question',status:'succeeded',last_event_seq:1})
    }
    if(path.endsWith('/'+ref.evidence_id)) return json(ref)
    if(path.endsWith('/file')) return route.fulfill({body:fixturePdf,contentType:'application/pdf'})
    if(path.endsWith('/content')){
      const i=Number(u.searchParams.get('page_index')??0)
      const block={block_id:i===1?ref.block_id:'intro',page_index:i,bbox:ref.bbox,text:i===1?quote:'This is the first page body text.',kind:'paragraph',order:0,section_path:[]}
      return json({paper_id:paper,document_version_id:version,page_index:i,page_count:2,blocks:[block],
        pages:[{page_index:i,width:612,height:792,rotation:0,block_ids:[block.block_id]}],sections:[],quality:{status:'parsed',page_count:2,text_pages:2,notes:[],empty_pages:[]}})
    }
    if(path.endsWith('/papers/'+paper))return json(paperView)
    if(path.endsWith('/citations'))return json({mentions:[],snapshot_status:'ready',diagnostics:[],project_id:project,paper_id:paper,document_version_id:version})
    if(path.endsWith('/projects/'+project))return json({project_id:project,name:'历史对话验收',created_at:updated})
    if(path.endsWith('/projects'))return json({items:[{project_id:project,name:'历史对话验收'}]})
    return json({items:[]})
  })
  await page.goto('/#/papers/'+paper+'?version='+version)
  const draft=page.getByRole('textbox',{name:'向论文提问'})
  await draft.fill(question)
  await page.getByRole('button',{name:'更多对话操作'}).click()
  await page.getByRole('button',{name:'历史对话'}).click()
  const archive=page.getByRole('region',{name:'历史对话'})
  await expect(archive.getByText(titles[0])).toBeVisible()
  await page.screenshot({path:info.outputPath('history.png')})
  await archive.getByRole('button',{name:'打开对话'}).click()
  await expect(page.locator('[data-reader-turn]')).toHaveCount(6)
  await expect(draft).toHaveValue(question)
  expect(posts).toEqual([])
  await page.getByRole('button',{name:'发送问题'}).click()
  const reply=page.locator('[data-reader-turn="r7"]')
  await expect(reply.getByText('第 2 页报告准确率为 91.2%。')).toBeVisible()
  expect(posts).toEqual(['r6'])
  await reply.getByRole('button',{name:/研究过程/}).click()
  await expect(reply.getByText('承接的较早提问')).toBeVisible()
  await page.screenshot({path:info.outputPath('follow-up.png')})
  await reply.locator('.reader-chat__answer').getByRole('button',{name:'原文证据 1',exact:true}).click()
  const drawer=page.getByRole('complementary').or(page.getByRole('dialog')).filter({has:page.getByRole('button',{name:'查看原文'})})
  await expect(drawer.getByText(quote,{exact:true})).toBeVisible()
  await drawer.getByRole('button',{name:'查看原文'}).click()
  await expect(page).toHaveURL(/evidence=ev-result/)
  await expect(page.getByTestId('pdf-highlight')).toBeVisible()
  await page.screenshot({path:info.outputPath('source.png')})
  await page.goBack()
  await expect(reply.getByText('承接的较早提问')).toBeVisible()
  await page.reload()
  await expect(page.locator('[data-reader-turn]')).toHaveCount(7)
  expect(posts).toEqual(['r6'])
  expect(await page.evaluate(()=>document.documentElement.scrollWidth<=window.innerWidth)).toBeTruthy()
})
