import { useEffect, useRef, useState } from 'react'
import { Link } from 'react-router-dom'
import { continueReading, readProgress, type FullReadCoverage, type ReadingProgress } from '../../api/readingProgress'
import { toDisplayError } from '../../api/client'
import './full-read.css'

const excludedReasons:Record<string,string>={front_matter:'首页题名与作者信息',publication_metadata:'出版信息',running_header_footer:'重复页眉页脚',
  references:'参考文献',acknowledgments:'致谢',funding:'资助信息',no_extractable_text:'缺少可提取文字'}

function unreadSections(coverage:FullReadCoverage) {
  const sections = new Map<string,Set<number>>()
  const pages = new Set<number>()
  for (const range of [...(coverage.pending_ranges ?? []), ...(coverage.failed_ranges ?? [])]) {
    const section = range.section_path || '未分节正文'
    const current = sections.get(section) ?? new Set<number>()
    current.add(range.page_index + 1)
    pages.add(range.page_index + 1)
    sections.set(section,current)
  }
  return {sections,pages:[...pages].sort((a,b)=>a-b)}
}

function pageNumbers(pages:number[]) {
  const ranges:{first:number; last:number}[] = []
  for (const page of pages) {
    const last = ranges.at(-1)
    if (last && last.last + 1 === page) last.last = page
    else ranges.push({first:page,last:page})
  }
  return ranges.map(({first,last})=>first===last?String(first):first+'–'+last).join('、')
}
export function fullReadPath(paper:string,version:string,run:string,page?:number) {
  const query = new URLSearchParams({version,mode:'reading',fullRead:run})
  if (page != null) {query.set('page',String(page));query.set('surface','pdf')}
  return '/papers/'+encodeURIComponent(paper)+'?'+query
}
export function CoverageSummary({coverage}:{coverage:FullReadCoverage}) {
  const {pages} = unreadSections(coverage)
  // Reserve 100% for complete integer character coverage, including the final character.
  const percent = coverage.total_source_chars > 0
    ? Math.floor(1000 * coverage.processed_source_chars / coverage.total_source_chars) / 10 : 0
  return <div className="full-read__metrics">
    <strong>已核验正文 {percent}%</strong>
    <span>已完整读完 {coverage.processed_sections} / {coverage.total_sections} 节</span>
    <span>{pages.length ? '待核验页 · 第 '+pageNumbers(pages)+' 页' : coverage.processed_source_chars<coverage.total_source_chars ? '待核验页 · 页码未记录' : '待核验页 · 无'}</span>
  </div>
}

export function FullReadProgress({project,paper,version,run,onContinued}:{project:string;paper:string;version:string;run?:string;onContinued?:()=>void}) {
  const [data,setData] = useState<ReadingProgress|null>(null)
  const [error,setError] = useState<unknown>(null)
  const [submitting,setSubmitting] = useState(false)
  const busy = useRef(false)
  const [reload,setReload] = useState(0)
  const [receipt,setReceipt] = useState<string|null>(null)
  const mounted = useRef(true)
  useEffect(()=>{
    mounted.current=true
    const abort = new AbortController()
    let timer:number|undefined
    const refresh = async () => {
      try {
        const result = await readProgress(project,paper,version,run,abort.signal)
        if (abort.signal.aborted) return
        setData(result);setError(null)
        if (result && ['queued','running'].includes(result.status)) timer=window.setTimeout(refresh,4000)
      } catch (reason) { if (!abort.signal.aborted) setError(reason) }
    }
    void refresh()
    return ()=>{mounted.current=false;abort.abort();window.clearTimeout(timer)}
  },[project,paper,version,run,reload])
  async function resume() {
    if (busy.current || !data?.can_continue || !data.continuation_token) return
    busy.current=true;setSubmitting(true);setError(null)
    try {
      const result = await continueReading(data.run_id,data.continuation_token)
      if (!mounted.current) return
      if (result.run_id !== data.run_id) throw new Error('续读回执与原任务不符')
      setReceipt(data.continuation_token)
      setReload(n=>n+1)
      onContinued?.()
    } catch(reason) {if (mounted.current) setError(reason)}
    finally {busy.current=false;if(mounted.current)setSubmitting(false)}
  }
  const coverage = data?.coverage_details
  if (!coverage || !data) {
    if (!coverage && data) return <p role="status">正在准备全文精读覆盖清单。</p>
    if (error && run) return <p role="alert">无法读取全文精读进度 · {toDisplayError(error).message} <button type="button" onClick={()=>setReload(n=>n+1)}>重试</button></p>
    return null
  }
  const {sections}=unreadSections(coverage)
  const done=coverage.total_source_chars>0 && coverage.processed_source_chars===coverage.total_source_chars && coverage.processed_sections===coverage.total_sections && coverage.synthesis_status==='completed'
  const newAllowance = coverage.stop_reason==='call_budget' || (coverage.call_limit!=null && coverage.calls_used!=null && coverage.call_limit-coverage.calls_used<=1)
  const resumed=!!receipt && receipt===data.continuation_token
  return <section className="panel full-read" aria-label="全文精读覆盖" data-reading-run={data.run_id}>
    <header><h2>全文精读覆盖</h2><span>{done?'全文已完成':data.status==='cancelled'?'已取消':data.status==='running'?'精读中':data.status==='queued'?'排队中':'部分完成'}</span></header>
    <CoverageSummary coverage={coverage}/>
    <p>{coverage.processed_source_chars.toLocaleString('en-US')} / {coverage.total_source_chars.toLocaleString('en-US')} 个正文字符
      {coverage.completed_batches!=null && <> · 已完成 {coverage.completed_batches} / {coverage.total_batches} 批</>}
      {coverage.current_round!=null && <> · 第 {coverage.current_round} 轮</>}</p>
    <p>最终综合 · {({completed:'已完成',failed:'失败',pending:'待完成'} as Record<string,string>)[coverage.synthesis_status ?? ''] ?? '待完成'}
      {coverage.calls_used!=null && <> · 模型调用 {coverage.calls_used} / {coverage.call_limit ?? '—'}</>}</p>
    {sections.size>0 && <details className="full-read__sections" open={sections.size<=2 || undefined}><summary>打开未读章节（{sections.size}）</summary>
      <ul>{[...sections].map(([section,pages])=><li key={section}>{[...pages].sort((a,b)=>a-b).map(page=><Link key={page}
        to={fullReadPath(paper,version,data.run_id,page)}>{section} · 第 {page} 页</Link>)}</li>)}</ul></details>}
    {coverage.next_batch && <p>下一批 · {coverage.next_batch.section_path}</p>}
    {(coverage.document_total_chars!=null || !!coverage.uncertain_classification?.length || !!Object.keys(coverage.excluded_counts ?? {}).length) && <details className="full-read__basis">
      <summary>核验范围与排除项</summary>
      {coverage.document_total_chars!=null && <p>可提取字符共 {coverage.document_total_chars.toLocaleString('en-US')} 个，其中 {coverage.total_source_chars.toLocaleString('en-US')} 个计入正文覆盖。</p>}
      <ul>{Object.entries(coverage.excluded_counts ?? {}).map(([reason,count])=><li key={reason}>{excludedReasons[reason] ?? reason} · {count} 处</li>)}
        {coverage.uncertain_classification?.map((reason,i)=><li key={i}>{reason}</li>)}</ul>
    </details>}
    {data.can_continue && <p className="hint">{newAllowance?'续读将开启下一轮，最多再调用模型 80 次。':'续读将沿用本任务剩余的模型调用额度。'}</p>}
    <div className="full-read__actions">
      {data.can_continue && <button type="button" className="button button--primary" disabled={submitting || resumed || !data.continuation_token}
        onClick={()=>void resume()}>{submitting?'正在提交续读…':'从未读处续读'}</button>}
      <Link className="button" to={'/projects/'+encodeURIComponent(project)+'/runs/'+encodeURIComponent(data.run_id)}>查看本轮结果</Link>
    </div>
    {receipt && <p role="status">续读已提交到原任务。</p>}
    {!!error && <p role="alert">{toDisplayError(error).message}</p>}
  </section>
}
