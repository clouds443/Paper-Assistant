import { useState } from 'react'
import { Link } from 'react-router-dom'
import { artifactUrl } from '../../api/plots'
import type { TaskCenterAction, TaskCenterItem } from '../../api/taskCenter'
import type {FullReadCoverage} from '../../api/readingProgress'
import {CoverageSummary,fullReadPath} from './FullReadProgress'
import { RUN_STATUS } from './RunViews'
import { taskTypeLabel } from './runLabels'

const timeFormat = new Intl.DateTimeFormat('zh-CN', {
  year:'numeric', month:'2-digit', day:'2-digit', hour:'2-digit', minute:'2-digit',
})

function Timestamp({value}:{value:string}) {
  const date = new Date(value)
  return Number.isNaN(date.getTime()) ? <>时间未知</> : <time dateTime={value}>{timeFormat.format(date)}</time>
}

function detailPath(run:string) { return `/runs/${encodeURIComponent(run)}` }

function hasSeparateResult(action:TaskCenterAction) {
  return action.kind === 'reader' || action.kind === 'translation' || action.kind === 'resources'
}

function Action({action, project, primary = false}:{action:TaskCenterAction; project:string; primary?:boolean}) {
  const className = primary ? 'button task-card__primary' : 'task-card__link'
  if (action.kind === 'translation' && action.pdf_artifact_id) {
    return <a className={className} href={artifactUrl(project, action.pdf_artifact_id)} download="translated.pdf">{action.label}</a>
  }
  if ((action.kind === 'reader' || action.kind === 'resources') && action.paper_id && action.document_version_id) {
    const query = new URLSearchParams({version:action.document_version_id, [action.kind === 'resources' ? 'resources' : 'run']:action.run_id})
    return <Link className={className} to={`/papers/${encodeURIComponent(action.paper_id)}?${query}`}>{action.label}</Link>
  }
  return <Link className={className} to={detailPath(action.run_id)}>{action.label}</Link>
}

export function TaskCenterCard({item, project}:{item:TaskCenterItem; project:string}) {
  const [expanded, setExpanded] = useState(false)
  const coverage = (item as TaskCenterItem & {reading_coverage?:FullReadCoverage|null}).reading_coverage
  const full = coverage?.reading_mode === 'full_document'
  return <article className="task-card" aria-label={item.title} data-task-group={item.group_id}>
    <div className="task-card__body">
      <h3>{item.title}</h3>
      <div className="task-card__meta">
        <span>{taskTypeLabel(item.task_type)}</span>
        {item.paper_title && <span>{item.paper_title}</span>}
        <span>更新于 <Timestamp value={item.updated_at}/></span>
      </div>
      <div className="task-card__result">
        <span aria-label="执行状态" className={`task-card__status task-card__status--${item.status}`}>{RUN_STATUS[item.status]}</span>
        <p>{item.summary}</p>
      </div>
      {full && <CoverageSummary coverage={coverage}/>}
    </div>
    <div className="task-card__actions">
      {full && item.action.paper_id && item.action.document_version_id && <Link className="task-card__link" to={fullReadPath(item.action.paper_id,item.action.document_version_id,item.run_id)}>查看覆盖</Link>}
      <Action action={item.action} project={project} primary/>
      {(hasSeparateResult(item.action) || item.action.run_id !== item.run_id) &&
        <Link className="task-card__link" to={detailPath(item.run_id)}>技术详情</Link>}
    </div>
    {item.attempts.length > 1 && <details className="task-card__attempts" data-group={item.group_id}
      onToggle={event=>setExpanded(event.currentTarget.open)}>
      <summary>执行记录（{item.attempts.length} 次）</summary>
      {expanded && <ol>{item.attempts.map(attempt => <li key={attempt.run_id}>
        <strong>{attempt.run_id === item.group_id ? '原始任务' : '关联执行'}{attempt.run_id === item.run_id ? '（最新）' : ''}</strong>
        <span>{RUN_STATUS[attempt.status]}</span>
        <Timestamp value={attempt.created_at}/>
        <Action action={attempt.action} project={project}/>
        {hasSeparateResult(attempt.action) && <Link className="task-card__link" to={detailPath(attempt.run_id)}>技术详情</Link>}
      </li>)}</ol>}
    </details>}
  </article>
}
