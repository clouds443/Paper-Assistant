import { useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react'
import { citationReferences, correctCitationMapping, type CitationReferencePage, type Detail, type MappingCorrection } from '../../api/citations'
import { ErrorPanel } from '../../components/ErrorPanel/ErrorPanel'

type Props={parentSignal?:AbortSignal;projectId:string;source:Detail['source'];link:Detail['links'][number]['link'];onChanged:()=>void;onClose:()=>void}
export function CitationMappingEditor({parentSignal,projectId,source,link,onChanged,onClose}:Props){
 const identity=useMemo(()=>({}),[projectId,source.project_id,source.id,source.paper_id,source.document_version_id,link.id,link.mention_id,link.mapping_revision])
 const scopeRef=useRef<AbortController|null>(null),readLock=useRef(false),mutation=useRef(false)
 const [data,setData]=useState<{identity:object;page:CitationReferencePage}|null>(null),[failure,setFailure]=useState<{identity:object;error:unknown}|null>(null)
 const [selected,setSelected]=useState(''),[reason,setReason]=useState(''),[loading,setLoading]=useState(false),[busy,setBusy]=useState(false)
 const page=data?.identity===identity?data.page:null,error=failure?.identity===identity?failure.error:null
 useLayoutEffect(()=>{const scope=new AbortController();scopeRef.current=scope;const cancel=()=>scope.abort();if(parentSignal?.aborted)cancel();parentSignal?.addEventListener('abort',cancel);return()=>{scope.abort();parentSignal?.removeEventListener('abort',cancel)}},[identity,parentSignal])
 useEffect(()=>{setSelected('');setReason('');setData(null);setFailure(null);setBusy(false);mutation.current=false;readLock.current=false;void load(null)},[identity])
 function current(scope:AbortController){return scopeRef.current===scope&&!scope.signal.aborted}
 function validSource(){if(source.project_id!==projectId)throw new Error('引用来源不属于当前项目')}
 async function load(cursor:string|null){
  const scope=scopeRef.current;if(!scope||scope.signal.aborted||readLock.current)return
  readLock.current=true;setLoading(true)
  try{validSource();const value=await citationReferences(projectId,source.paper_id,source.document_version_id,source.id,scope.signal,cursor)
   if(value.snapshot_id!==source.id||value.items.some(ref=>ref.snapshot_id!==source.id))throw new Error('参考文献与来源快照不匹配')
   if(current(scope))setData(prior=>({identity,page:{...value,items:cursor&&prior?.identity===identity?[...prior.page.items,...value.items.filter(ref=>!prior.page.items.some(old=>old.id===ref.id))]:value.items}}))
  }catch(error){if(current(scope))setFailure({identity,error})}finally{if(current(scope)){readLock.current=false;setLoading(false)}}
 }
 async function save(decision:MappingCorrection['decision']){
  const scope=scopeRef.current;if(!scope||scope.signal.aborted||mutation.current||!reason.trim()||(decision==='confirm'&&!page?.items.some(ref=>ref.id===selected)))return
  mutation.current=true;setBusy(true);setFailure(null)
  try{validSource();const value=await correctCitationMapping(projectId,link.id,{snapshot_id:source.id,reference_entry_id:decision==='confirm'?selected:null,decision,revision:link.mapping_revision??0,reason:reason.trim()})
   if(value.id!==link.id||value.mention_id!==link.mention_id)throw new Error('引用映射结果身份不匹配')
   if(current(scope))onChanged()
  }catch(error){if(current(scope))setFailure({identity,error})}finally{if(current(scope)){mutation.current=false;setBusy(false)}}
 }
 function close(){scopeRef.current?.abort();onClose()}
 return <section className="panel" aria-label="纠正引用映射"><p>人工映射不会重写原文；请选择当前快照中的参考文献条目。</p>
 <button className="button" onClick={close}>关闭映射纠正</button>
 {Boolean(error)&&<ErrorPanel error={error} title="映射纠正未完成"/>}{loading&&<p role="status">正在加载参考文献…</p>}
 <label>引用映射条目<select className="input" aria-label="引用映射条目" value={selected} disabled={busy} onChange={e=>setSelected(e.target.value)}><option value="">请明确选择参考文献</option>{page?.items.map(ref=><option key={ref.id} value={ref.id}>{ref.raw_text}</option>)}</select></label>
 {page?.next_cursor&&<button className="button" disabled={loading||busy} onClick={()=>void load(page.next_cursor??null)}>加载更多参考文献条目</button>}
 {!page&&Boolean(error)&&<button className="button" disabled={loading} onClick={()=>void load(null)}>重新加载参考文献</button>}
 <label>映射纠正说明<input className="input" aria-label="映射纠正说明" value={reason} disabled={busy} onChange={e=>setReason(e.target.value)}/></label>
 <button className="button" disabled={busy||!selected||!reason.trim()} onClick={()=>void save('confirm')}>确认引用映射</button>
 <button className="button" disabled={busy||!reason.trim()} onClick={()=>void save('unresolved')}>标为未解决</button>
 <button className="button" disabled={busy||!reason.trim()} onClick={()=>void save('clear')}>恢复自动映射</button>
 </section>
}


