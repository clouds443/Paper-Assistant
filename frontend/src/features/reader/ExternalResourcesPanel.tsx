import { useEffect, useRef, useState } from 'react'
import { Link } from 'react-router-dom'
import { readResources, type ResourceRecord, type ResourceScope } from '../../api/externalResources'
import { cancelRun } from '../../api/runs'
import { ErrorPanel } from '../../components/ErrorPanel/ErrorPanel'
import { RUN_STATUS } from '../runs/RunViews'
import { ResourceResults, ResourceChecks } from './ResourceResults'
import { ResourceLookupForm } from './ResourceLookupForm'
import './external-resources.css'

const running=(record:ResourceRecord)=>['running','queued','waiting_input'].includes(record.status)

export function ExternalResourcesPanel({scope,selectedRun,onAccepted,onClose}:{
  scope:ResourceScope;selectedRun:string|null;onAccepted:(run:string)=>void;onClose:()=>void
}) {
  const dialog=useRef<HTMLDialogElement>(null)
  useEffect(()=>{
    const el=dialog.current
    const trigger=document.activeElement
    if (el && !el.open) {
      if (typeof el.showModal==='function') el.showModal()
      else el.setAttribute('open','')
    }
    return ()=>{
      if (el?.open && typeof el.close==='function') el.close()
      if (trigger instanceof HTMLElement && trigger.isConnected) trigger.focus({preventScroll:true})
    }
  },[])
  return <dialog ref={dialog} className="resource-drawer" aria-labelledby="resource-heading" onCancel={event=>{event.preventDefault();onClose()}}>
    <header className="resource-drawer__head"><h2 id="resource-heading">代码与复现资料</h2>
      <button type="button" className="button" onClick={onClose} aria-label="关闭资料面板">关闭</button></header>
    <ResourceRecordView key={selectedRun} scope={scope} selectedRun={selectedRun} onAccepted={onAccepted}/>
  </dialog>
}

function ResourceRecordView({scope,selectedRun,onAccepted}:{
  scope:ResourceScope;selectedRun:string|null;onAccepted:(run:string)=>void
}) {
  const {project,paper,version}=scope
  const [record,setRecord]=useState<ResourceRecord|null>(null)
  const [ready,setReady]=useState(false)
  const [form,setForm]=useState(false)
  const [error,setError]=useState<unknown>()
  const [refresh,setRefresh]=useState(0)
  const [cancelled,setCancelled]=useState(false)
  const [cancelError,setCancelError]=useState<unknown>()
  const cancelRequest=useRef<AbortController|null>(null)
  const pinned=useRef(selectedRun)
  useEffect(()=>()=>cancelRequest.current?.abort(),[])
  useEffect(()=>{
    const controller=new AbortController()
    let timer:ReturnType<typeof setTimeout>|undefined
    async function read() {
      try {
        const receipt=await readResources({project,paper,version},pinned.current,controller.signal)
        if (controller.signal.aborted) return
        setRecord(receipt);setReady(true);setError(null)
        if (receipt && running(receipt)) {
          pinned.current=receipt.run_id
          timer=setTimeout(()=>void read(),1200)
        }
      } catch(caught) {if (!controller.signal.aborted) setError(caught)}
    }
    void read()
    return ()=>{controller.abort();clearTimeout(timer)}
  },[project,paper,version,selectedRun,refresh])
  async function cancel() {
    if (!record || !running(record) || cancelled || cancelRequest.current) return
    const controller=new AbortController()
    cancelRequest.current=controller
    setCancelled(true);setCancelError(null)
    try {
      await cancelRun(record.run_id,'User cancelled external resource lookup',controller.signal)
      if (!controller.signal.aborted) setRefresh(n=>n+1)
    } catch(caught) {
      if (!controller.signal.aborted) {setCancelError(caught);setCancelled(false)}
    } finally {cancelRequest.current=null}
  }
  const active=Boolean(record && running(record))
  const cancelling=cancelled || record?.cancel_requested
  return <div className="resource-drawer__body">
      {error!=null && <ErrorPanel title="无法读取本次资料记录" error={error} onRetry={()=>setRefresh(n=>n+1)}/>}
      {!ready && !error && <p role="status">正在读取资料记录…</p>}
      {ready && (!record || form) ? <ResourceLookupForm scope={scope} onAccepted={onAccepted}
        onBack={record ? ()=>setForm(false) : undefined}/> : record && <>
        <div className="resource-run">
          <strong role="status" data-status={record.status}>{RUN_STATUS[record.status]}</strong>
          {active ? <button type="button" className="button" disabled={cancelling} onClick={()=>void cancel()}>{cancelling?'正在取消…':'取消查找'}</button> :
            <button type="button" className="button" onClick={()=>setForm(true)}>重新查找</button>}
        </div>
        {cancelError!=null && <ErrorPanel title="取消请求未成功" error={cancelError}/>}
        {record.status==='partial' && <p>部分来源未完成核查。以下资料来自已返回的来源。</p>}
        {record.status==='failed' && <p>此次查找失败。可以查看任务详情，或重新查找。</p>}
        {record.status==='cancelled' && <p>此次查找已停止，已保存可用的核查记录。</p>}
        {active && !record.progress.length && <p>等待首条来源调用记录…</p>}
        {record.result && <ResourceResults result={record.result} scope={scope}/>}
        <ResourceChecks checks={active ? record.progress : record.result?.calls ?? record.progress} active={active}/>
        <Link className="resource-run-detail" to={'/runs/'+encodeURIComponent(record.run_id)}>查看任务详情</Link>
      </>}
  </div>
}
