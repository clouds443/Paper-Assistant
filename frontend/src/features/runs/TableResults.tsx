import { useEffect, useState } from 'react'
import { apiRequest, toDisplayError } from '../../api/client'
import type {EvidenceRef} from '../../api/endpoints'
import {EvidenceLink} from '../../components/EvidenceLink/EvidenceLink'
import {tableLocator} from '../../api/tableLocator'
import type {ReadingAnalysis} from './readingFindings'

type SourceTables = {run_id:string;project_id:string;paper_id:string;document_version_id:string;evidence:EvidenceRef[]}

export function TableResults({analysis,project,identity,run}:{analysis:ReadingAnalysis;project:string;identity:string;run?:string}) {
  const paper=analysis.paper_id, version=analysis.document_version_id
  const full=analysis.coverage_details?.reading_mode==='full_document'
  const [sources,setSources]=useState<EvidenceRef[]>([])
  const [error,setError]=useState<unknown>(null)
  const [retry,setRetry]=useState(0)
  useEffect(()=>{
    if (!run || !full) return
    const abort=new AbortController()
    setSources([]); setError(null)
    void apiRequest<SourceTables>('/api/v1/runs/'+encodeURIComponent(run)+'/reading-tables',{signal:abort.signal}).then(data=>{
      if (abort.signal.aborted) return
      if (data.run_id!==run || data.project_id!==project || data.paper_id!==paper || data.document_version_id!==version ||
        !Array.isArray(data.evidence) || data.evidence.some(e=>e.source_id!==paper || e.document_version_id!==version || !e.table_locator))
        throw new Error('原表清单与本次精读的固定版本不符')
      setSources(data.evidence)
    }).catch(reason=>{if(!abort.signal.aborted)setError(reason)})
    return ()=>abort.abort()
  },[full,run,project,paper,version,retry])
  const tables=(analysis.evidence ?? []).flatMap(evidence=>{
    const locator=tableLocator(evidence)
    return locator && evidence.source_id===paper && evidence.document_version_id===version ? [{evidence,locator}]:[]
  })
  const cells=tables.filter(({locator})=>locator.precision==='cell')
  const captions=tables.filter(({locator})=>locator.precision==='caption')
  const known=new Set(tables.map(t=>t.evidence.evidence_id))
  const sourceGroups=new Map<string,EvidenceRef[]>()
  const unverified=new Map<string,EvidenceRef>()
  for (const ref of [...tables.map(t=>t.evidence),...sources]) {
    const loc=tableLocator(ref)!
    if (loc.precision==='table' || loc.precision==='page') unverified.set(ref.evidence_id,ref)
  }
  for (const ref of sources) {
    const loc=tableLocator(ref)!
    if (known.has(ref.evidence_id) || (loc.precision!=='caption' && loc.precision!=='cell')) continue
    const label=(loc.table_label || '表格')+' · 第 '+((ref.page_index??0)+1)+' 页'
    const group=sourceGroups.get(label) ?? []
    group.push(ref);sourceGroups.set(label,group)
  }
  return <>
    {cells.length>0 && <section className="reading-report__tables" aria-label="表格结论与原始数值">
      <h3>表格结论与原始数值</h3><ul>{cells.map(({evidence,locator})=><li key={evidence.evidence_id}>
        <span>{locator.table_label} · 第 {(evidence.page_index ?? 0)+1} 页</span>
        <div>{locator.row_label} · {locator.column_path?.join(' › ')} · <strong>{locator.value}</strong> {locator.unit}</div>
        <EvidenceLink projectId={project} evidence={evidence} evidenceId={evidence.evidence_id} identity={identity} label="查看单元格证据"/>
      </li>)}</ul>
    </section>}
    {captions.length>0 && <section className="reading-report__tables" aria-label="已核验的表注原文">
      <h3>已核验的表注原文</h3><ul>{captions.map(({evidence,locator})=><li key={evidence.evidence_id}>
        <span>{locator.table_label} · 第 {(evidence.page_index ?? 0)+1} 页</span><p>{evidence.quote}</p>
        <EvidenceLink projectId={project} evidence={evidence} evidenceId={evidence.evidence_id} identity={identity} label="查看表注证据"/>
      </li>)}</ul></section>}
    {sourceGroups.size>0 && <section className="reading-report__tables" aria-label="固定版本的原表数据">
      <h3>固定版本的原表数据</h3><p>以下数值和表注来自本次精读所用 PDF，可逐项查看原文位置。</p>
      {[...sourceGroups].map(([label,items])=><details className="reading-source-table" key={label}><summary>{label}</summary>
        <ul>{items.map(ref=>{
          const loc=tableLocator(ref)!
          return <li key={ref.evidence_id}>{loc.precision==='cell' ? <dl>
            <dt>行名</dt><dd>{loc.row_label}</dd><dt>列头</dt><dd>{loc.column_path?.join(' › ')}</dd>
            <dt>数值</dt><dd><strong>{loc.value}</strong> {loc.unit}</dd>
          </dl>:<p>{ref.quote}</p>}
          <EvidenceLink projectId={project} evidence={ref} evidenceId={ref.evidence_id} identity={identity}
            label={loc.precision==='cell'?'查看单元格证据':'查看表注证据'}/></li>
        })}</ul></details>)}
    </section>}
    {!!error && <p role="alert">无法读取固定版本的原表数据 · {toDisplayError(error).message} <button type="button" onClick={()=>setRetry(n=>n+1)}>重试</button></p>}
    {(unverified.size>0 || full) && <section className="reading-report__tables" aria-label="未能核对的图片表或缺失页面">
      <h3>未能核对的图片表或缺失页面</h3>
      {unverified.size>0 ? <ul>{[...unverified.values()].map(evidence=><li key={evidence.evidence_id}>
        <span>{tableLocator(evidence)?.table_label || '原页'} · {tableLocator(evidence)?.precision==='table'?'仅识别到表格区域':'缺少可核对的表格文字'}</span>
        <EvidenceLink projectId={project} evidence={evidence} evidenceId={evidence.evidence_id} identity={identity}
          label={`打开第 ${(evidence.page_index??0)+1} 页证据`}/>
      </li>)}</ul>:<p>本次清单没有记录未核对的图片表或缺失页面。</p>}
    </section>}
  </>
}
