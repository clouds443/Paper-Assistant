import { useEffect, useRef, useState, type FormEvent } from 'react'
import { previewResources, startResourceLookup, type ResourcePreview, type ResourceScope } from '../../api/externalResources'
import { ErrorPanel } from '../../components/ErrorPanel/ErrorPanel'

function publicUrl(value:string) {
  try {
    const url = new URL(value)
    return url.protocol==='https:' && !url.username && !url.password && !url.search && !url.hash
  } catch { return false }
}
export function ResourceLookupForm({scope,onAccepted,onBack}:{scope:ResourceScope;onAccepted:(run:string)=>void;onBack?:()=>void}) {
  const {project,paper,version}=scope
  const [preview,setPreview]=useState<ResourcePreview>()
  const [confirmed,setConfirmed]=useState(false)
  const [url,setUrl]=useState('')
  const [busy,setBusy]=useState(false)
  const [error,setError]=useState<unknown>()
  const [revision,setRevision]=useState(0)
  const pending=useRef<AbortController|null>(null)
  const identity=useRef<{body:string;key:string}|null>(null)
  useEffect(()=>{
    const controller=new AbortController()
    setPreview(undefined)
    setError(null)
    setConfirmed(false)
    void previewResources({project,paper,version},controller.signal).then(next=>{
      if (!controller.signal.aborted) setPreview(next)
    }).catch(caught=>{if (!controller.signal.aborted) setError(caught)})
    return ()=>{controller.abort();pending.current?.abort()}
  },[project,paper,version,revision])
  const submittedUrl=url.trim()
  const ready=Boolean(preview && (!preview.requires_confirmation || (confirmed && preview.title) || submittedUrl) && (!submittedUrl || publicUrl(submittedUrl)))
  async function submit(event:FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (!ready || !preview || pending.current) return
    const controller = new AbortController()
    pending.current=controller
    setBusy(true);setError(null)
    const body={document_version_id:version,preview_token:preview.preview_token,confirm_public_metadata:confirmed,
      ...(submittedUrl && {public_url:submittedUrl})}
    const serialized=JSON.stringify(body)
    if (identity.current?.body!==serialized) identity.current={body:serialized,key:crypto.randomUUID()}
    try {
      const run=await startResourceLookup(scope,body,identity.current.key,controller.signal)
      if (!controller.signal.aborted) onAccepted(run)
    } catch(caught) {if (!controller.signal.aborted) setError(caught)}
    finally {
      if (!controller.signal.aborted) setBusy(false)
      pending.current=null
    }
  }
  return <form onSubmit={submit} className="resource-form">
    <h3>查找前确认</h3>
    <p>将通过公开网页和 GitHub 核查资料。PDF 正文、笔记和问答记录保留在本地。</p>
    {error!=null && <ErrorPanel title="无法准备此次查找" error={error} onRetry={()=>setRevision(n=>n+1)}/>}
    {!preview && !error && <p role="status">正在读取本版论文的公开字段…</p>}
    {preview && <fieldset disabled={busy}>
      <legend>本次可对外使用的信息</legend>
      {preview.doi && <p><strong>DOI</strong> {preview.doi}</p>}
      {preview.arxiv_id && <p><strong>arXiv ID</strong> {preview.arxiv_id}</p>}
      {preview.source_urls.length>0 && <details open={preview.source_urls.length<=3}>
        <summary>论文所列的公开候选链接（{preview.source_urls.length}）</summary>
        <ul>{preview.source_urls.map(link=><li key={link}>{link}</li>)}</ul>
      </details>}
      {preview.requires_confirmation && <>
        <p>本版论文缺少公开标识。可以提供公开链接，也可以确认下列书目信息供检索。</p>
        <label className="resource-form__url">公开论文链接或项目链接
          <input className="input" type="url" placeholder="https://…" value={url} onChange={event=>setUrl(event.target.value)}/>
        </label>
        <small>支持 DOI、arXiv、公开仓库或项目主页的 HTTPS 地址。请移除查询参数或访问凭据。</small>
      </>}
      {!preview.requires_confirmation && <p>默认使用公开标识与论文所列链接。可勾选下方书目信息，帮助查找同一论文的实现。</p>}
      <dl className="resource-fields">
        <dt>标题</dt><dd>{preview.title || '缺少标题'}</dd>
        <dt>作者</dt><dd>{preview.authors.join('、') || '未提供'}</dd>
        <dt>年份</dt><dd>{preview.year ?? '未提供'}</dd>
      </dl>
      <label className="resource-consent"><input type="checkbox" disabled={!preview.title} checked={confirmed} onChange={event=>setConfirmed(event.target.checked)}/>
        确认使用上述公开标题、作者和年份进行外部检索</label>
      <div className="resource-form__actions">
        <button className="button resource-submit" disabled={!ready || busy} type="submit">{busy?'正在提交…':'开始查找'}</button>
        {onBack && <button className="button" type="button" onClick={onBack}>返回已存结果</button>}
      </div>
    </fieldset>}
  </form>
}
