import { useParams } from 'react-router-dom'
import { readReaderTurn, type RecalledTurn } from '../../api/readerTurns'
import { useEffect, useId, useState } from 'react'
import type { EvidenceRef } from '../../api/endpoints'
import type { RunEvent } from '../../api/events'
import type { ResearchDecision } from '../../api/researchDecisions'
import type { RunDetail, RunStepSummary } from '../../api/runs'
import { EvidenceLink } from '../../components/EvidenceLink/EvidenceLink'
import { OperationError } from '../runs/RunViews'
import type { ReaderTurn } from './readerChatSession'
import { buildReaderResearchTrail } from './readerResearchTrail'
import type { useReaderTrailRecords } from './useReaderTrailRecords'

export interface TrailSource {
  active: boolean
  currentRun: RunDetail | null
  currentSteps: RunStepSummary[]
  events: RunEvent[]
  readError: unknown
  refreshRun: () => void
  toggleTrail: () => void
  rememberSummary: (runId: string, summary: string) => void
}

const decisionLabels = {finding:'发现', follow_up:'补查原因', conclusion:'结论', limitation:'证据局限'}

export function ReaderResearchProcess({turn, project, records, source, decisions, decisionError, retryDecisions, onEvidence}: {
  turn: ReaderTurn; project: string; records: ReturnType<typeof useReaderTrailRecords>; source: TrailSource
  decisions: ResearchDecision[] | null; decisionError: unknown; retryDecisions: () => void
  onEvidence?: (ref: EvidenceRef) => void
}) {
  const region = useId()
  const open = turn.trailOpen === true
  const {paperId} = useParams<{paperId:string}>()
  const [memory, setMemory] = useState<{runId:string; recall:RecalledTurn[]; clarification?:string | null} | null>(null)
  const version = (turn.request?.options.research_context as {document_version_id?:string} | undefined)?.document_version_id
  useEffect(() => {
    if (!open || turn.recall !== undefined || !paperId || !version || memory?.runId === turn.runId) return
    const abort = new AbortController()
    void readReaderTurn(project,paperId,version,turn.runId,abort.signal).then(saved => {
      if (!abort.signal.aborted) setMemory({runId:turn.runId, recall:saved.recall ?? [], clarification:saved.clarification})
    }).catch(() => { /* Older servers can still display the durable task decisions. */ })
    return () => abort.abort()
  }, [open,turn.runId,turn.recall,paperId,version,project,memory?.runId])
  const recall = turn.recall ?? (memory?.runId === turn.runId ? memory.recall : [])
  const clarification = turn.clarification ?? (memory?.runId === turn.runId ? memory.clarification : null)
  const trail = buildReaderResearchTrail({runId:turn.runId, run:records.run, status:turn.status,
    steps:records.steps, events:source.events, decisions:decisions ?? []})
  const context = turn.request?.options?.research_context as {selected_text?: string; block_id?: string; source_bbox?: unknown} | undefined
  const selected = context?.selected_text || context?.block_id || context?.source_bbox
  const error = records.error || source.readError || decisionError
  const finalRecord = records.run && ['succeeded','partial','failed','cancelled'].includes(records.run.status)
  const {rememberSummary} = source
  useEffect(() => {
    if (finalRecord && decisions !== null && !error && trail.summary !== turn.trailSummary) {
      rememberSummary(turn.runId, trail.summary)
    }
  }, [finalRecord, decisions, error, trail.summary, turn.runId, turn.trailSummary, rememberSummary])
  let summary = trail.summary
  if (error) summary = '过程记录暂时不可用'
  else if (!source.active && !records.run && !open) {
    summary = turn.trailSummary ?? (turn.status ? trail.summary : '查看本轮记录')
  } else if (records.loading && !trail.steps.length) summary = '正在读取记录'
  return <div className="reader-trail">
    <button type="button" className="reader-trail__toggle" aria-expanded={open} aria-controls={region} onClick={source.toggleTrail}>
      <strong>研究过程</strong><span className="reader-trail__summary">{summary}</span>
      <svg viewBox="0 0 16 16" fill="none" aria-hidden="true"><path d="m4 6 4 4 4-4" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round"/></svg>
    </button>
    {open && <section id={region} className="reader-trail__body" aria-label="研究过程详情">
      <div className="reader-trail__scope">提问范围 · 第 {turn.pageIndex + 1} 页{selected ? ' · 已选区域' : ''}</div>
      {context?.selected_text && <blockquote>{context.selected_text}</blockquote>}
      {recall.length > 0 && <div className="reader-trail__goal"><strong>承接的较早提问</strong>
        {recall.map(item => <div key={item.run_id}><p>{item.question}</p>
          {item.evidence_ids.length ? <TrailEvidence ids={item.evidence_ids} project={project} onEvidence={onEvidence} label="关联原文"/> : <p className="reader-trail__scope">这一轮没有可重新核对的原文证据，请重新查阅原文。</p>}</div>)}
      </div>}
      {clarification && <p className="reader-trail__scope">{clarification}</p>}
      {records.run?.plan?.goal && <div className="reader-trail__goal"><strong>计划目标</strong><span>{records.run.plan.goal}</span></div>}
      {trail.steps.length > 0 && <ol className="reader-trail__steps">{trail.steps.map(step => {
        const extra = step.evidenceIds.filter(id => !step.decisions.some(d => d.evidence_ids.includes(id)))
        const visible = step.decisions.filter(d => !(d.kind === 'finding' && step.decisions.some(other =>
          other.kind === 'conclusion' && other.summary === d.summary && d.evidence_ids.length === other.evidence_ids.length
          && d.evidence_ids.every(id => other.evidence_ids.includes(id)))))
        return <li key={step.key} data-step-status={step.status}>
          <div className="reader-trail__heading"><strong>{step.title}</strong><span>{step.statusLabel}</span>
            {step.attempt != null && step.attempt > 1 && <span>第 {step.attempt} 次尝试</span>}</div>
          {visible.map(d => <div className="reader-trail__decision" key={d.decision_id}>
            <strong>{decisionLabels[d.kind]}</strong><p>{d.summary}</p>
            <TrailEvidence ids={d.evidence_ids} project={project} onEvidence={onEvidence}/>
          </div>)}
          {extra.length > 0 && <details className="reader-trail__sources"><summary>步骤返回的其他原文（{extra.length}）</summary>
            <TrailEvidence ids={extra} project={project} onEvidence={onEvidence} label="相关原文"/>
          </details>}
        </li>
      })}</ol>}
      {!trail.steps.length && !error && <p className="reader-trail__scope">{records.loading || decisions === null ? '正在读取过程记录…' :
        ['succeeded','partial','failed','cancelled'].includes(trail.status ?? '') ? '这次任务没有保存详细过程。' : '等待任务计划。'}</p>}
      {error != null && <div><OperationError label="读取研究过程失败" error={error}/>
        <button type="button" className="reader-chat__text-action" onClick={() => {
          if (decisionError) retryDecisions()
          if (records.error) records.retry()
          if (source.readError) source.refreshRun()
        }}>重试读取过程</button></div>}
    </section>}
  </div>
}

function TrailEvidence({ids, project, onEvidence, label='原文证据'}: {
  ids: string[]; project: string; onEvidence?: (ref: EvidenceRef) => void; label?: string
}) {
  if (!ids.length) return null
  return <div className="reader-chat__citations">{[...new Set(ids)].map((id,i) =>
    <EvidenceLink key={id} projectId={project} evidenceId={id} onOpen={onEvidence} label={`${label} ${i + 1}`}/>)}</div>
}
