import { useEffect, useRef, useState } from 'react'
import { citationMappingCandidates, resolveCitationReview, type CitationReview, type CitationReferencePage, type MappingCandidatePage, type ReviewResolution } from '../../api/citations'
import { ErrorPanel } from '../../components/ErrorPanel/ErrorPanel'

function quotes(value:unknown):string[] {
  return Array.isArray(value)?value.flatMap(span=>span&&typeof span==='object'&&'quote' in span&&typeof span.quote==='string'?[span.quote]:[]):[]
}
export function CitationMappingReviewCard({projectId,review,references,onResolved}:{projectId:string;review:CitationReview;references:CitationReferencePage['items'];onResolved:()=>void}) {
  const [items,setItems]=useState<MappingCandidatePage['items']>([]),[cursor,setCursor]=useState<string|null>(null)
  const [selected,setSelected]=useState(''),[reference,setReference]=useState(''),[reason,setReason]=useState('')
  const [error,setError]=useState<unknown>(null),[loading,setLoading]=useState(true),[busy,setBusy]=useState(false)
  const lifetime=useRef<AbortController|null>(null),mutation=useRef(false),reading=useRef(false)
  useEffect(()=>{
    const scope=new AbortController();lifetime.current=scope;reading.current=true
    setItems([]);setCursor(null);setSelected('');setReference('');setReason('');setError(null);setLoading(true)
    void citationMappingCandidates(projectId,review.snapshot_id,scope.signal).then(page=>{
      if(page.snapshot_id!==review.snapshot_id)throw new Error('引用位置与来源快照不匹配')
      if(!scope.signal.aborted){setItems(page.items);setCursor(page.next_cursor??null)}
    }).catch(error=>{if(!scope.signal.aborted)setError(error)}).finally(()=>{if(!scope.signal.aborted){setLoading(false);reading.current=false}})
    return()=>scope.abort()
  },[projectId,review.snapshot_id,review.id,review.revision])
  async function more(){
    const scope=lifetime.current
    if(!scope||scope.signal.aborted||reading.current||!cursor)return
    reading.current=true;setLoading(true)
    try{
      const page=await citationMappingCandidates(projectId,review.snapshot_id,scope.signal,cursor)
      if(page.snapshot_id!==review.snapshot_id)throw new Error('引用位置与来源快照不匹配')
      if(!scope.signal.aborted){setItems(current=>[...current,...page.items.filter(item=>!current.some(old=>old.link.id===item.link.id))]);setCursor(page.next_cursor??null);setError(null)}
    }catch(error){if(!scope.signal.aborted)setError(error)}
    finally{if(!scope.signal.aborted){reading.current=false;setLoading(false)}}
  }
  const candidate=items.find(item=>item.link.id===selected)
  const currentReference=references.find(item=>item.id===reference&&item.snapshot_id===review.snapshot_id)
  async function resolve(decision:'confirm'|'unresolved'|'clear'|'dismiss'){
    const scope=lifetime.current
    if(!scope||scope.signal.aborted||mutation.current||!reason.trim()||(decision!=='dismiss'&&!candidate)||(decision==='confirm'&&!currentReference))return
    mutation.current=true;setBusy(true);setError(null)
    const request:ReviewResolution['request']=decision==='dismiss'?{kind:'dismiss',reason:reason.trim()}:{kind:'mapping',link_id:candidate!.link.id,decision,mapping_revision:candidate!.link.mapping_revision??0,reason:reason.trim(),...(decision==='confirm'?{reference_entry_id:currentReference!.id}:{})}
    try{
      const value=await resolveCitationReview(projectId,review.id,{snapshot_id:review.snapshot_id,revision:review.revision,request})
      if(value.id!==review.id||value.snapshot_id!==review.snapshot_id||!['resolved','dismissed'].includes(value.status))throw new Error('复核结果身份不匹配')
      if(!scope.signal.aborted)onResolved()
    }catch(error){if(!scope.signal.aborted)setError(error)}
    finally{mutation.current=false;if(!scope.signal.aborted)setBusy(false)}
  }
  return <article className="panel" aria-label="引用映射待复核">
    <p>历史人工引用映射需要复核，请明确选择当前引用位置。</p>
    {typeof review.before.raw_target_token==='string'&&<p>{review.before.raw_target_token}</p>}
    {quotes(review.before.source_spans).map((quote,index)=><blockquote key={index}>{quote}</blockquote>)}
    <label>复核当前引用位置<select className="input" aria-label="复核当前引用位置" value={selected} disabled={busy} onChange={event=>setSelected(event.target.value)}>
      <option value="">请选择当前快照中的引用位置</option>{items.map(item=><option key={item.link.id} value={item.link.id}>{item.marker_text} · {item.link.raw_target_token} · {quotes(item.context_spans).join(' ')||quotes(item.source_spans).join(' ')} · {item.link.id}</option>)}
    </select></label>
    {loading&&<p role="status">正在读取引用位置…</p>}
    {cursor&&<button className="button" disabled={loading||busy} onClick={()=>void more()}>加载更多引用位置</button>}
    <label>映射复核参考文献<select className="input" aria-label="映射复核参考文献" value={reference} disabled={busy} onChange={event=>setReference(event.target.value)}><option value="">请选择当前快照中的条目</option>{references.filter(ref=>ref.snapshot_id===review.snapshot_id).map(ref=><option key={ref.id} value={ref.id}>{ref.raw_text}</option>)}</select></label>
    <label>映射复核说明<input className="input" aria-label="映射复核说明" value={reason} disabled={busy} onChange={event=>setReason(event.target.value)}/></label>
    {error?<ErrorPanel error={error} title="映射复核操作未完成"/>:null}
    <button className="button" disabled={busy||!candidate||!currentReference||!reason.trim()} onClick={()=>void resolve('confirm')}>确认复核映射</button>
    <button className="button" disabled={busy||!candidate||!reason.trim()} onClick={()=>void resolve('unresolved')}>标为未解决</button>
    <button className="button" disabled={busy||!candidate||!reason.trim()} onClick={()=>void resolve('clear')}>恢复自动映射</button>
    <button className="button" disabled={busy||!reason.trim()} onClick={()=>void resolve('dismiss')}>保留当前结果并关闭提示</button>
  </article>
}
