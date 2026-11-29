import { useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { artifactUrl } from '../../api/plots'
import { getRunStep, type RunStepDetail, type RunStepSummary } from '../../api/runs'
import { ErrorPanel } from '../../components/ErrorPanel/ErrorPanel'
import {FullReadProgress} from './FullReadProgress'
import { ReadingResult } from './ReadingResult'
import { ScreeningResult, type ScreeningReport } from './ScreeningResult'
import type { ReadingAnalysis } from './readingFindings'
import type { RunController } from './useRunController'
import { TranslationReviewEntry } from '../reader/TranslationReviews'

type TranslationResult = {
  paper_id?: string; document_version_id?: string; target_language?: string
  pdf_artifact_id?: string; alignment_artifact_id?: string; operation_id?: string
  coverage?: Record<string, number|string>
  segments?: {block_id?:string; page_index?:number; original?:string; translated?:string; section_path?:string[]}[]
  glossary?: {source:string; target:string}[]; warnings?:string[]
}
type Scope = {kind:'document'|'pages'|'selection'; start_page_index?:number; end_page_index?:number; block_ids?:string[]}
function pickOutputStep(outputs: Record<string, {status?:string|null}>|undefined, steps:RunStepSummary[]) {
  const entries=Object.entries(outputs??{})
  const preferred=entries.find(([,v])=>['succeeded','partial'].includes(v.status??''))??entries[0]
  return preferred ? steps.filter(s=>s.step_id===preferred[0]).sort((a,b)=>b.attempt-a.attempt)[0] : undefined
}
const statusText:Record<string,string>={succeeded:'✓ 任务完成',partial:'⚠ 任务部分完成',failed:'✕ 任务失败',cancelled:'任务已取消',waiting_input:'任务在等待补充信息',running:'任务执行中',queued:'任务排队中'}
const stopText:Record<string,string>={completed:'请求范围已处理',section_limit:'达到分段处理上限',token_budget:'Token 预算已用尽',call_budget:'模型调用预算已用尽',no_sections:'请求范围没有可读正文',provider_error:'模型服务中断，已保存完成的译文',layout_error:'译文已保存，PDF 排版待重试',layout_unsupported:'该 PDF 的页面旋转/版式暂不支持排版，译文已保存但未发布 PDF',no_translatable_text:'该版本没有可翻译正文（可能整篇为图像或 CID 编码），未发布 PDF',missing_units:'部分单元尚未返回译文，可继续处理',batch_budget:'本次处理上限已到，已保存进度',needs_source_regions:'部分扫描页需要核对图表边界和正文',needs_ocr:'存在需要文字识别的页面',operation_busy:'相同范围正在翻译，请稍后查看',error:'处理过程中发生错误'}
export function RunResultPanel({controller}:{controller:RunController}) {
  const run=controller.run
  const latest=pickOutputStep(run?.output_steps,controller.steps)
  const identity=run&&latest ? `${run.run_id}:${latest.step_id}:${latest.attempt}:${latest.status}:${latest.result_ref}` : ''
  const [loaded,setLoaded]=useState<{identity:string;detail:RunStepDetail}|null>(null)
  const [error,setError]=useState<{identity:string;value:unknown}|null>(null)
  const [retry,setRetry]=useState(0)
  useEffect(()=>{
    if(!run||!latest)return
    const abort=new AbortController()
    setLoaded(null);setError(null)
    void getRunStep(run.run_id,latest.step_id,latest.attempt,abort.signal).then(detail=>{
      if(abort.signal.aborted)return
      if(detail.run_id!==run.run_id||detail.step_id!==latest.step_id||detail.attempt!==latest.attempt||detail.id!==latest.id||detail.skill_id!==latest.skill_id||detail.result_ref!==latest.result_ref) throw new Error('结果与当前任务尝试不匹配')
      setLoaded({identity,detail})
    }).catch(value=>{if(!abort.signal.aborted)setError({identity,value})})
    return ()=>abort.abort()
  },[identity,retry])
  if(!run)return null
  const detail=loaded?.identity===identity?loaded.detail:null
  const failure=error?.identity===identity?error.value:null
  const loading=!!identity&&!detail&&!failure
  const value=detail?.result as TranslationResult|undefined
  const isTranslation=run.task_type.includes('translate')||latest?.skill_id==='paper.translate'
  const isReading=run.task_type.includes('deep_read')||latest?.skill_id==='paper.deep_read'
  const analysis=isReading&&detail?.result ? detail.result as unknown as ReadingAnalysis : null
  const screening=latest?.skill_id==='paper.screen' && detail?.result ? detail.result as unknown as ScreeningReport : null
  const segments=isTranslation?value?.segments??[]:[]
  const pdf=isTranslation&&value?.pdf_artifact_id&&value?.alignment_artifact_id ? value.pdf_artifact_id:null
  const accepted=run.accepted_input as (typeof run.accepted_input & {scope?:Scope;document_version_id?:string;paper_ids?:string[]})|undefined
  const scope=accepted?.scope
  let scopeLabel = '历史范围未记录'
  if (scope?.kind === 'document') scopeLabel = '全文'
  if (scope?.kind === 'selection') scopeLabel = `选区 · ${scope.block_ids?.length ?? 0} 个文本块`
  if (scope?.kind === 'pages' && scope.start_page_index != null && scope.end_page_index != null) {
    const first = scope.start_page_index + 1, last = scope.end_page_index + 1
    scopeLabel = first === last ? `第 ${first} 页` : `第 ${first}–${last} 页`
  }
  const warnings=[...new Set([...(detail?.warnings??[]),...(value?.warnings??[])])]
  const artifacts=[...new Set([...(run.artifact_ids??[]),...(detail?.artifact_ids??[])])]
  const reason=run.error?.message||detail?.error_message
  const retryHref=`/projects/${encodeURIComponent(run.project_id)}/runs/new?task=translate${value?.paper_id?'&paper='+encodeURIComponent(value.paper_id):''}`
  const paperId = value?.paper_id, versionId = value?.document_version_id
  return <section className="panel run-result" aria-label="任务结果">
    <h2>任务结果</h2>
    {!analysis && <p className="result-status">{statusText[run.status]??run.status}</p>}
    {isTranslation && <div className="result-metrics"><p>请求范围：{scopeLabel}</p></div>}
    {reason&&<p role="alert">执行错误：{reason.length>200?reason.slice(0,200)+'…（完整信息见技术详情）':reason}</p>}
    {loading&&<p role="status">读取任务结果…</p>}
    {!!failure&&<ErrorPanel title="读取任务结果失败" error={failure} onRetry={()=>setRetry(n=>n+1)}/>}
    {isTranslation&&detail&&!failure&&<>
      {pdf && paperId && versionId ? <div>
        <p>请求范围译本已发布</p>
        <div className="row">
          <Link className="button button--primary" to={`/papers/${encodeURIComponent(paperId)}?${new URLSearchParams({
            version:versionId, mode:'compare', translation:pdf,
          })}`}>打开中英 PDF 对照</Link>
          <TranslationReviewEntry project={run.project_id} paper={paperId} version={versionId}
            pinned={pdf} alignment={value?.alignment_artifact_id}/>
          <a href={artifactUrl(run.project_id,pdf)} download="translated.pdf">下载中文 PDF</a>
        </div>
      </div> : segments.length ? <p className="hint">{value?.operation_id?'已翻译片段':'历史译文片段'} · {segments.length} 段 · {value?.target_language??'目标语言未知'}；尚无已发布 PDF，不能视为全文翻译完成。</p>:<div className="result-empty" role="status"><p><strong>本次没有产出</strong></p><p>没有返回可展示的译文。请查看处理详情后继续。</p>{['partial','failed'].includes(run.status)&&<Link className="button" to={retryHref}>重新发起翻译</Link>}</div>}
      {value?.coverage&&<div className="result-metrics" role="status">
        <p>已处理译文单元：{value.coverage.translated_units??0} / {value.coverage.total_units??0}</p>
        <p>原文页数：{value.coverage.total_pages??'未知'} · 按规则保留的原文区域：{value.coverage.preserved_regions??0}</p>
        <p>{stopText[String(value.coverage.stop_reason)]??'处理状态详见技术详情'}</p>
        {!pdf && ['needs_source_regions','needs_ocr'].includes(String(value.coverage.stop_reason)) &&
          warnings.length>0 && <ul>{warnings.map(warning=><li key={warning}>{warning}</li>)}</ul>}
      </div>}
      {!!segments.length&&<details><summary>查看译文片段（{segments.length} 段）</summary><ol className="translation-list">{segments.map((s,i)=><li key={s.block_id??i} className="translation-pair"><div><p className="hint">原文 · 第 {(s.page_index??0)+1} 页{s.section_path?.length?' · '+s.section_path.join(' / '):''}</p><p>{s.original}</p></div><div><p className="hint">译文</p><p>{s.translated}</p></div></li>)}</ol></details>}
      {!!value?.glossary?.length&&<details><summary>术语表（{value.glossary.length} 条）</summary><ul>{value.glossary.map((t,i)=><li key={i}>{t.source} → {t.target}</li>)}</ul></details>}
    </>}
    {isReading && scope?.kind==='document' && accepted?.document_version_id && accepted.paper_ids?.length===1 &&
      ((accepted as {reading_mode?:string}).reading_mode==='full_document' || analysis?.coverage_details?.reading_mode==='full_document') &&
      <FullReadProgress key={run.run_id} project={run.project_id} paper={accepted.paper_ids[0]} version={accepted.document_version_id} run={run.run_id} onContinued={()=>void controller.refresh()}/>}
    {analysis && <ReadingResult key={identity} runId={run.run_id} analysis={analysis} projectId={run.project_id} identity={identity}
      version={accepted?.document_version_id} paperIds={accepted?.paper_ids}
      scopeLabel={scopeLabel} status={run.status} />}
    {screening?.summary && (!accepted?.paper_ids?.length || accepted.paper_ids.includes(screening.paper_id)) &&
      <ScreeningResult report={screening} projectId={run.project_id}/>}
    <details className="tech-details"><summary>技术详情与诊断</summary>
      <p>固定版本：{accepted?.document_version_id??value?.document_version_id??'历史版本未记录'}</p>
      {warnings.length>0&&<ul>{warnings.map((w,i)=><li key={i}>{w}</li>)}</ul>}
      {reason&&<p>{reason}</p>}
      {!!detail?.result&&<details><summary>原始结构化结果</summary><pre>{JSON.stringify(detail.result,null,2)}</pre></details>}
      <p>产物：{artifacts.length?'':'本次没有生成可下载产物。'}</p>
      {!!artifacts.length&&<ul>{artifacts.map(id=><li key={id}><a href={artifactUrl(run.project_id,id)} download>下载任务产物 {id}</a></li>)}</ul>}
    </details>
  </section>
}
