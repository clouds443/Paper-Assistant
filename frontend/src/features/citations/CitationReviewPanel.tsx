import { CitationMappingReviewCard } from './CitationMappingReviewCard'
import { useEffect, useMemo, useRef, useState } from 'react'
import { citationReferences, readCitationReviews, referenceMatch, resolveCitationReview, searchMatches,
  type Candidate, type CitationReferencePage, type CitationReview, type Detail, type Match, type ReviewResolution } from '../../api/citations'
import { ErrorPanel } from '../../components/ErrorPanel/ErrorPanel'

type Reference = CitationReferencePage['items'][number]
export function CitationReviewPanel({projectId,source,onResolved}:{projectId:string;source:Detail['source'];onResolved:()=>void}) {
  const [reload,setReload]=useState(0)
  const identity=useMemo(()=>({}),[projectId,source.id,source.paper_id,source.document_version_id,reload])
  const [loaded,setLoaded]=useState<{identity:object;items:CitationReview[];references:Reference[];reviewCursor:string|null;referenceCursor:string|null}|null>(null)
  const [failure,setFailure]=useState<{identity:object;error:unknown}|null>(null)
  const [moreBusy,setMoreBusy]=useState(false)
  const lifetime=useRef<AbortController|null>(null)
  const visible=loaded?.identity===identity?loaded:null
  const error=failure?.identity===identity?failure.error:null
  useEffect(()=>{
    const abort=new AbortController();lifetime.current=abort
    setLoaded(null);setFailure(null);setMoreBusy(false)
    void Promise.all([readCitationReviews(projectId,source.id,abort.signal),
      citationReferences(projectId,source.paper_id,source.document_version_id,source.id,abort.signal)]).then(([reviews,refs])=>{
      if(reviews.snapshot_id!==source.id||refs.snapshot_id!==source.id||reviews.items.some(item=>item.snapshot_id!==source.id)||refs.items.some(ref=>ref.snapshot_id!==source.id))throw new Error('复核数据与来源快照不匹配')
      if(!abort.signal.aborted)setLoaded({identity,items:reviews.items,references:refs.items,
        reviewCursor:reviews.next_cursor??null,referenceCursor:refs.next_cursor??null})
    }).catch(error=>{if(!abort.signal.aborted)setFailure({identity,error})})
    return()=>abort.abort()
  },[identity,projectId,source.id,source.paper_id,source.document_version_id])
  async function more(kind:'reviews'|'references') {
    const scope=lifetime.current
    if(!visible||!scope||scope.signal.aborted||moreBusy)return
    setMoreBusy(true)
    try{
      if(kind==='reviews'&&visible.reviewCursor){
        const page=await readCitationReviews(projectId,source.id,scope.signal,visible.reviewCursor)
        if(page.snapshot_id!==source.id||page.items.some(item=>item.snapshot_id!==source.id))throw new Error('复核数据与来源快照不匹配')
        if(!scope.signal.aborted)setLoaded(current=>current?.identity===identity?{...current,items:[...current.items,...page.items],reviewCursor:page.next_cursor??null}:current)
      }else if(kind==='references'&&visible.referenceCursor){
        const page=await citationReferences(projectId,source.paper_id,source.document_version_id,source.id,scope.signal,visible.referenceCursor)
        if(page.snapshot_id!==source.id||page.items.some(item=>item.snapshot_id!==source.id))throw new Error('参考文献与来源快照不匹配')
        if(!scope.signal.aborted)setLoaded(current=>current?.identity===identity?{...current,references:[...current.references,...page.items],referenceCursor:page.next_cursor??null}:current)
      }
    }catch(error){if(!scope.signal.aborted)setFailure({identity,error})}
    finally{if(lifetime.current===scope&&!scope.signal.aborted)setMoreBusy(false)}
  }
  return <section className="panel" aria-label="待复核的人工纠正"><h3>待复核的人工纠正</h3>
    <p>重建后未自动继承的决定需要明确处理；未解决前不会用自动匹配替代原人工决定。</p>
    {error?<><ErrorPanel error={error} title="读取复核记录失败"/><button className="button" onClick={()=>setReload(n=>n+1)}>刷新复核记录</button></>:null}
    {!visible&&!error&&<p role="status">正在读取复核记录…</p>}
    {visible?.items.map(review=>review.correction_kind=== 'mapping'?<CitationMappingReviewCard key={source.id+review.id+review.revision} projectId={projectId} review={review} references={visible.references} onResolved={onResolved}/>:<ReviewCard key={source.id+review.id+review.revision} projectId={projectId}
      review={review} references={visible.references} onResolved={onResolved}/>)}
    {visible?.items.length===0&&<p>没有待复核记录</p>}
    {visible?.reviewCursor&&<button className="button" disabled={moreBusy} onClick={()=>void more('reviews')}>加载更多待复核记录</button>}
    {visible?.referenceCursor&&<button className="button" disabled={moreBusy} onClick={()=>void more('references')}>加载更多参考文献</button>}
  </section>
}

function ReviewCard({projectId,review,references,onResolved}:{projectId:string;review:CitationReview;references:Reference[];onResolved:()=>void}) {
  const [selected,setSelected]=useState(references.some(ref=>ref.id===review.reference_entry_id)?review.reference_entry_id!:'')
  const [reason,setReason]=useState(''),[query,setQuery]=useState(''),[match,setMatch]=useState<Match|null>(null)
  const [candidates,setCandidates]=useState<Candidate[]>([]),[error,setError]=useState<unknown>(null),[busy,setBusy]=useState(false)
  const lifetime=useRef(new AbortController()),mutation=useRef(false),search=useRef<AbortController|null>(null)
  useEffect(()=>{const scope=new AbortController();lifetime.current=scope;return()=>{scope.abort();search.current?.abort()}},[])
  useEffect(()=>{
    const abort=new AbortController();setMatch(null);setCandidates([]);setError(null)
    search.current?.abort()
    if(selected)void referenceMatch(projectId,selected,abort.signal).then(value=>{
      if(value.reference_entry_id!==selected||value.project_id!==projectId)throw new Error('匹配记录归属不一致')
      if(!abort.signal.aborted)setMatch(value)
    }).catch(error=>{if(!abort.signal.aborted)setError(error)})
    return()=>abort.abort()
  },[projectId,selected])
  async function find(){
    if(!selected||busy)return
    search.current?.abort();const abort=new AbortController();search.current=abort
    setBusy(true);setError(null)
    try{
      const page=await searchMatches(projectId,selected,query.trim()||null,abort.signal)
      if(page.reference_entry_id!==selected)throw new Error('候选与所选条目不一致')
      if(!abort.signal.aborted&&!lifetime.current.signal.aborted)setCandidates(page.items)
    }catch(error){if(!abort.signal.aborted&&!lifetime.current.signal.aborted)setError(error)}
    finally{if(search.current===abort&&!lifetime.current.signal.aborted)setBusy(false)}
  }
  async function resolve(decision:'confirm'|'reject'|'clear'|'dismiss',target:string|null=null){
    if(mutation.current||!reason.trim()||(decision!=='dismiss'&&!match))return
    mutation.current=true;setBusy(true);setError(null)
    const scope=lifetime.current
    const request:ReviewResolution['request']=decision==='dismiss'?{kind:'dismiss',reason:reason.trim()}:
      {kind:'match',reference_entry_id:selected,target_paper_id:target,decision,match_revision:match!.revision??0,reason:reason.trim()}
    try{
      const value=await resolveCitationReview(projectId,review.id,{snapshot_id:review.snapshot_id,revision:review.revision,request})
      if(value.id!==review.id||value.snapshot_id!==review.snapshot_id||!['resolved','dismissed'].includes(value.status))throw new Error('复核结果身份不匹配')
      if(!scope.signal.aborted)onResolved()
    }catch(error){if(!scope.signal.aborted)setError(error)}
    finally{mutation.current=false;if(!scope.signal.aborted)setBusy(false)}
  }
  return <article className="panel">
    <p>{review.after.reason==='source_identity_changed_or_ambiguous'?'原文或条目身份发生变化，原人工决定需要复核。':'历史人工决定需要复核，尚未自动选择目标。'}</p>
    <label>复核对应参考文献<select className="input" aria-label="复核对应参考文献" value={selected} disabled={busy} onChange={event=>setSelected(event.target.value)}>
      <option value="">请选择当前快照中的条目</option>{references.map(ref=><option key={ref.id} value={ref.id}>{ref.raw_text}</option>)}
    </select></label>
    <label>复核说明<input className="input" aria-label="复核说明" value={reason} disabled={busy} onChange={event=>setReason(event.target.value)}/></label>
    <label>复核检索词<input className="input" aria-label="复核检索词" value={query} disabled={busy} onChange={event=>setQuery(event.target.value)}/></label>
    <button className="button" disabled={busy||!selected||!match} onClick={()=>void find()}>搜索复核候选</button>
    {error?<ErrorPanel error={error} title="复核操作未完成"/>:null}
    {candidates.map(candidate=><div key={candidate.paper_id}><p>{candidate.title} · {(candidate.authors??[]).join(', ')} · {candidate.year??'年份未提取'}</p>
      <button className="button" disabled={busy||!match||!reason.trim()} onClick={()=>void resolve('confirm',candidate.paper_id)}>确认复核匹配 {candidate.title}</button></div>)}
    <button className="button" disabled={busy||!match||!reason.trim()} onClick={()=>void resolve('reject')}>拒绝此文献匹配</button>
    <button className="button" disabled={busy||!match||!reason.trim()} onClick={()=>void resolve('clear')}>清除此文献匹配</button>
    <button className="button" disabled={busy||!reason.trim()} onClick={()=>void resolve('dismiss')}>保留当前结果并关闭提示</button>
  </article>
}

