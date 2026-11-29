import { useEffect, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { getResearchDecisions, type ResearchDecision } from '../../api/researchDecisions'
import type { RunDetail } from '../../api/runs'
import { EvidenceLink } from '../../components/EvidenceLink/EvidenceLink'
import { OperationError } from './RunViews'
import { useRunController } from './useRunController'
import './research-decisions.css'

const labels: Record<ResearchDecision['kind'], string> = {
  finding: '发现', follow_up: '补查', limitation: '证据局限', conclusion: '结论',
}

export function ResearchDecisionTrail({run, sequence, verified}: {
  run: RunDetail; sequence: number; verified: boolean
}) {
  const navigate = useNavigate()
  const create = useRunController({projectId: run.project_id, createSlot: `research.recheck:${run.run_id}`, rehydrate: false})
  const [items, setItems] = useState<ResearchDecision[] | null>(null)
  const [readError, setReadError] = useState<unknown>(null)
  const [retry, setRetry] = useState(0)
  const runId = run.run_id
  const receipt = create.createReceipt
  useEffect(() => {
    const abort = new AbortController()
    setReadError(null)
    void getResearchDecisions(runId, abort.signal)
      .then(page => { if (!abort.signal.aborted) setItems(page.items) })
      .catch(error => { if (!abort.signal.aborted) setReadError(error) })
    return () => abort.abort()
  }, [runId, sequence, run.status, retry])
  useEffect(() => {
    if (receipt) {
      navigate(`/projects/${encodeURIComponent(receipt.projectId)}/runs/${encodeURIComponent(receipt.runId)}`)
    }
  }, [navigate, receipt])

  const pending = create.pendingCreate
  const pendingContext = pending?.body.options.research_context
  const pendingHere = pending?.body.task_type === 'research.question' && pending?.adapterId === 'agent-v1'
    && typeof pendingContext === 'object' && pendingContext !== null
    && 'parent_run_id' in pendingContext && pendingContext.parent_run_id === runId
    && 'decision_id' in pendingContext && typeof pendingContext.decision_id === 'string'
  const review = (decision: ResearchDecision) => {
    if (!verified || pending || create.storageError) return
    void create.create({
      task_type: 'research.question', message: `只核对这个结论：${decision.summary}`,
      paper_ids: [], dataset_ids: [],
      options: { research_context: { parent_run_id: runId, decision_id: decision.decision_id } },
    })
  }
  const active = run.status === 'running' || run.status === 'queued' || run.status === 'waiting_input'
  return <section className="panel research-decisions" aria-label="研究过程">
    <h2>研究过程</h2>
    {run.accepted_input?.message && <p className="research-decisions__question">{run.accepted_input.message}</p>}
    {run.error && <p role="alert">{run.error.message}</p>}
    {readError ? <div>
      <OperationError error={readError} label="读取研究过程失败"/>
      <button type="button" className="button" onClick={() => setRetry(n => n + 1)}>重试读取研究过程</button>
    </div> : items === null ? <p role="status">正在读取研究过程…</p> : null}
    {items?.length === 0 && !readError && <p role="status" className="hint">
      {active ? '等待第一条研究发现。' : '这次任务没有留下研究发现。'}
    </p>}
    {items && items.length > 0 && <ol className="research-decisions__trail">
      {items.map(item => <li key={item.decision_id} data-kind={item.kind}>
        <strong>{labels[item.kind]}</strong>
        <p>{item.summary}</p>
        <div className="research-decisions__actions">
          {[...new Set(item.evidence_ids)].map((id, index) =>
            <EvidenceLink key={id} evidenceId={id} projectId={run.project_id} identity={JSON.stringify([run.run_id,item.decision_id])} label={`原文证据 ${index + 1}`}/>)}
          {(item.kind === 'finding' || item.kind === 'conclusion') && item.evidence_ids.length > 0 &&
            <button type="button" className="button" disabled={!verified || !!pending || !!create.storageError || create.operations.create.busy}
              onClick={() => review(item)}>只核对这个结论</button>}
        </div>
      </li>)}
    </ol>}
    <OperationError error={create.operations.create.error} label="创建核对任务失败"/>
    <OperationError error={create.storageError} label="无法读取核对操作记录"/>
    {(!!pending || !!create.storageError) && !create.operations.create.busy && <div className="row">
      {pendingHere && <><span role="status">本次核对请求待确认。</span>
        <button type="button" className="button" disabled={!verified} onClick={() => void create.retryCreate()}>重试本次核对</button></>}
      <button type="button" className="button" onClick={create.newTask}>放弃本次重试记录</button>
    </div>}
  </section>
}
