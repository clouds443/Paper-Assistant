import { useEffect, useLayoutEffect, useRef, useState } from 'react'
import { Link, useLocation, useNavigate } from 'react-router-dom'
import { loadTranslationPublication, type TranslationPublication, type TranslationReviewItem } from './translationArtifacts'
import './translation-reviews.css'

export function useSelectedTranslationReview(publication: TranslationPublication, project: string) {
  const query = new URLSearchParams(useLocation().search)
  if (query.get('project') !== project || publication.project_id !== project ||
      query.get('version') !== publication.document_version_id ||
      query.get('translation') !== publication.pdf_artifact_id) return null
  return publication.review_items.find(item => item.id === query.get('review')) ?? null
}

function reviewPath(project: string, pub: TranslationPublication, item: TranslationReviewItem) {
  const params = new URLSearchParams({
    project, version:pub.document_version_id, mode:'compare', translation:pub.pdf_artifact_id, review:item.id,
  })
  if (item.source) params.set('page',String(item.source.page_index+1))
  return `/papers/${encodeURIComponent(pub.paper_id)}?${params}`
}

type ListState = {open:boolean; selected:string|null; top:number; windowY:number}
function restoreList(key: string, selected: string|null): ListState {
  try {
    const saved = JSON.parse(sessionStorage.getItem(key) ?? 'null')
    if (saved?.open === true) return saved
  } catch { /* Storage may be disabled by the browser. */ }
  return {open:false,selected,top:0,windowY:0}
}

export function TranslationReviews(props: {publication:TranslationPublication;project:string}) {
  const location = useLocation()
  const {publication} = props
  const key = JSON.stringify(['translation-reviews', props.project, publication.paper_id, publication.document_version_id,
    publication.pdf_artifact_id, location.pathname, location.search, location.key])
  return <ReviewList key={key} {...props} storageKey={key}/>
}

function ReviewList({publication,project,storageKey}: {
  publication:TranslationPublication;project:string;storageKey:string
}) {
  const location = useLocation()
  const navigate = useNavigate()
  const list = useRef<HTMLOListElement>(null)
  const active = useSelectedTranslationReview(publication,project)
  const [saved] = useState(()=>restoreList(storageKey,active?.id ?? null))
  const [open,setOpen] = useState(saved.open)
  const selected = saved.selected ?? active?.id
  const reviews = publication.review_items
  useLayoutEffect(()=>{
    if (!open || !list.current || !selected) return
    const element = Array.from(list.current.querySelectorAll<HTMLAnchorElement>('a[data-review]'))
      .find(link=>link.dataset.review === selected)
    if (saved.open) {
      list.current.scrollTop = saved.top
      if (saved.windowY !== window.scrollY) window.scrollTo(0,saved.windowY)
    } else {
      element?.scrollIntoView?.({block:'nearest'})
    }
    element?.focus({preventScroll:true})
  },[open,saved,selected])
  function remember(id:string) {
    const state: ListState = {open:true, selected:id, top:list.current?.scrollTop ?? 0, windowY:window.scrollY}
    try { sessionStorage.setItem(storageKey,JSON.stringify(state)) } catch { /* Returning still opens the reader. */ }
  }
  if (!reviews.length) return <span className="hint">{publication.status==='needs_review'
    ? '译本有待复核内容，历史记录缺少定位信息' : '待复核 0 处'}</span>
  return <section className="translation-reviews" aria-label="译本复核">
    <button type="button" className="button" aria-expanded={open} onClick={()=>setOpen(!open)}>待复核 {reviews.length} 处</button>
    {active && !open && <button type="button" className="button" onClick={()=>{
      if (location.state?.translationReviewOrigin) void navigate(-1)
      else setOpen(true)
    }}>返回待复核列表</button>}
    {active && !open && (!active.source?.bbox || !active.targets.some(pos=>pos.bbox)) &&
      <p className="hint">{!active.source?.bbox && '原文缺少精确定位。'}{!active.targets.some(pos=>pos.bbox) && '译文缺少精确定位。'}</p>}
    {open && <ol ref={list} className="translation-reviews__list">{reviews.map(item=>{
      const pages = [...new Set(item.targets.map(pos=>pos.page_index+1))]
      return <li key={item.id} data-selected={item.id===selected ? 'true' : undefined}>
        <strong>{item.reason}</strong>
        <p>{item.source ? `原文第 ${item.source.page_index+1} 页${item.source.bbox?'':'（缺少精确定位）'}` : '原文缺少精确定位'}
          {' · '}{pages.length ? `译文第 ${pages.join('、')} 页${item.targets.some(p=>p.bbox)?'':'（缺少精确定位）'}` : '译文缺少精确定位'}</p>
        <p>{item.excerpt || item.block_id}</p>
        <Link to={reviewPath(project,publication,item)} data-review={item.id}
          aria-current={item.id===selected ? 'true' : undefined}
          state={{translationReviewOrigin:true}} onClick={()=>remember(item.id)}>查看原译文</Link>
      </li>
    })}</ol>}
  </section>
}

export function TranslationReviewEntry({project,paper,version,pinned,alignment}: {
  project:string;paper:string;version:string;pinned?:string|null;alignment?:string|null
}) {
  const identity = JSON.stringify([project,paper,version,pinned,alignment])
  const [receipt,setReceipt] = useState<{identity:string;value:TranslationPublication|null}>()
  const [failure,setFailure] = useState<string|null>(null)
  const [retry,setRetry] = useState(0)
  useEffect(()=>{
    const abort = new AbortController()
    setFailure(null)
    void loadTranslationPublication(project,paper,version,abort.signal,pinned).then(value=>{
      if (abort.signal.aborted) return
      if (value && alignment && alignment!==value.alignment_artifact_id) throw new Error('对齐清单与任务不匹配')
      setReceipt({identity,value})
    }).catch(()=>{ if (!abort.signal.aborted) setFailure(identity) })
    return ()=>abort.abort()
  },[identity,project,paper,version,pinned,alignment,retry])
  if (failure===identity) return <button className="button" type="button" onClick={()=>setRetry(n=>n+1)}>重试读取译本复核清单</button>
  return receipt?.identity===identity && receipt.value
    ? <TranslationReviews publication={receipt.value} project={project}/> : null
}
