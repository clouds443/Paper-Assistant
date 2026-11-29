import { useEffect, useLayoutEffect, useRef, useState, type FormEvent, type MouseEvent } from 'react'
import { Link, useLocation, useParams, useSearchParams } from 'react-router-dom'
import { OperationError, RUN_STATUS } from './RunViews'
import { TASK_TYPE_LABELS } from './runLabels'
import { TaskCenterCard } from './TaskCenterCard'
import { TaskListViewport } from './TaskListViewport'
import { useTaskCenter, type TaskWindow } from './useTaskCenter'
import './task-center.css'

const sections = [
  { key:'attention', title:'需要我处理', empty:'当前没有需要处理的任务' },
  { key:'active', title:'正在执行', empty:'当前没有排队或执行中的任务' },
  { key:'history', title:'历史任务', empty:'暂无历史任务' },
] as const

type ReturnState = {data:TaskWindow; top:number; openGroups:string[]}
// Keep only visited browser entries in tab memory. An unrelated visit to the
// same URL gets a new location key and does not inherit its position or rows.
const returnStates = new Map<string, ReturnState>()
function rememberEntry(key:string, value:ReturnState) {
  returnStates.delete(key)
  returnStates.set(key, value)
  if (returnStates.size > 10) returnStates.delete(returnStates.keys().next().value!)
}

function Filters() {
  const [params, setParams] = useSearchParams()
  const q = params.get('q') ?? ''
  const [draft, setDraft] = useState(q)
  const [composing, setComposing] = useState(false)
  const status = params.get('status') ?? ''
  const type = params.get('task_type') ?? ''
  useEffect(() => { setDraft(q) }, [q])

  function apply(next:URLSearchParams) {
    if (next.toString() !== params.toString()) setParams(next, {replace:true, preventScrollReset:true})
  }
  function update(key:string, value:string) {
    const next = new URLSearchParams(params)
    if (value) next.set(key,value)
    else next.delete(key)
    apply(next)
  }
  useEffect(() => {
    if (composing || draft.trim() === q) return
    const timer = window.setTimeout(() => update('q', draft.trim()), 300)
    return () => window.clearTimeout(timer)
  }, [draft, q, composing, params])
  function submit(event:FormEvent) {
    event.preventDefault()
    if (!composing) update('q', draft.trim())
  }
  return <form role="search" aria-label="筛选项目任务" className="task-filters" onSubmit={submit}>
    <label className="task-filters__query">搜索任务或论文
      <input type="search" value={draft} maxLength={500} placeholder="按问题、交付物或论文名搜索"
        onCompositionStart={()=>setComposing(true)} onCompositionEnd={()=>setComposing(false)}
        onChange={event=>setDraft(event.target.value)}/>
    </label>
    <label>状态<select value={status} onChange={event=>update('status',event.target.value)}>
      <option value="">全部状态</option>
      {Object.entries(RUN_STATUS).map(([value,label])=><option key={value} value={value}>{label}</option>)}
    </select></label>
    <label>任务类型<select value={type} onChange={event=>update('task_type',event.target.value)}>
      <option value="">全部类型</option>
      {type && !(type in TASK_TYPE_LABELS) && <option value={type}>{type}</option>}
      {Object.entries(TASK_TYPE_LABELS).map(([value,label])=><option key={value} value={value}>
        {label}{value.startsWith('paper.') ? '（历史类型）' : ''}
      </option>)}
    </select></label>
    {Boolean(q || draft || type || status) && <button type="button" className="task-filters__clear" onClick={()=>{
      setDraft('')
      const next = new URLSearchParams(params)
      for (const key of ['q','task_type','status']) next.delete(key)
      apply(next)
    }}>清除筛选</button>}
  </form>
}

export function RunListPage() {
  const { projectId = '' } = useParams()
  const {key:entry, search} = useLocation()
  const query = new URLSearchParams(search)
  const filters = new URLSearchParams()
  for (const key of ['q','status','task_type']) {
    const value = query.get(key)?.trim()
    if (value) filters.set(key,value)
  }
  const stateKey = JSON.stringify([entry, projectId, filters.toString()])
  return <div className="task-center">
    <header className="task-center__heading">
      <h1>任务中心</h1>
      <Link className="button button--primary" to={`/projects/${encodeURIComponent(projectId)}/runs/new`}>发起新任务</Link>
    </header>
    <Filters key={projectId}/>
    <TaskSections key={stateKey} stateKey={stateKey} project={projectId} filters={filters.toString()}/>
  </div>
}

function TaskSections({project, filters, stateKey}:{project:string; filters:string; stateKey:string}) {
  const [restored] = useState(()=>returnStates.get(stateKey))
  const {result,busy,error,load} = useTaskCenter(project, filters, restored?.data)
  const list = useRef<HTMLDivElement>(null)
  useLayoutEffect(() => {
    if (!restored || !list.current) return
    for (const group of list.current.querySelectorAll<HTMLDetailsElement>('details[data-group]')) {
      group.open = restored.openGroups.includes(group.dataset.group!)
    }
    // The workspace focuses its main heading on route changes.
    const frame = window.requestAnimationFrame(() => {
      if (window.scrollY !== restored.top) window.scrollTo(0, restored.top)
    })
    return () => window.cancelAnimationFrame(frame)
  }, [restored])
  function remember(event:MouseEvent<HTMLDivElement>) {
    if (!result || !(event.target instanceof Element) || !event.target.closest('a')) return
    const openGroups = Array.from(event.currentTarget.querySelectorAll<HTMLDetailsElement>('details[open][data-group]'),
      element=>element.dataset.group!)
    rememberEntry(stateKey,{data:result, top:window.scrollY, openGroups})
  }
  return <div ref={list} className="task-sections" onClickCapture={remember}>
    <div className="task-center__tools">
      <span role="status">{busy && !result ? '正在读取任务…' : result?.page.active.length ? '执行中的任务每 5 秒更新' : ''}</span>
      <button type="button" className="task-center__refresh" onClick={()=>void load()} disabled={busy}>刷新任务列表</button>
    </div>
    <OperationError error={error} label="读取任务列表失败"/>
    <TaskListViewport result={result}>{result && sections.map(section => {
      const items = result.page[section.key]
      const hasMore = section.key === 'history' && Boolean(result.page.next_cursor)
      return <section key={section.key} className={`task-section task-section--${section.key}`} aria-label={section.title}>
        <header className="task-section__heading">
          <h2>{section.title}</h2>
          <span aria-label={`已显示 ${items.length} 项`}>{items.length}{hasMore ? '+' : ''}</span>
        </header>
        {items.length ? <ul className="task-section__list">{items.map(item=><li key={item.group_id}>
          <TaskCenterCard item={item} project={project}/>
        </li>)}</ul> : <p className="task-section__empty">{filters ? '没有符合筛选条件的任务' : section.empty}</p>}
        {hasMore && <button type="button" className="button task-section__more" disabled={busy} onClick={()=>void load(true)}>加载更多历史任务</button>}
      </section>
    })}</TaskListViewport>
  </div>
}
