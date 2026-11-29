import { useEffect, useState, type FormEvent } from 'react'
import { toDisplayError } from '../../api/client'
import { artifactUrl } from '../../api/plots'
import type { RunStepDetail, RunSummary } from '../../api/runs'
import { EvidenceLink } from '../../components/EvidenceLink/EvidenceLink'
import { RunEventList } from '../../components/RunTimeline/RunTimeline'
import { RunUsage } from '../assistant/RunUsage'
import type { RunController } from './useRunController'

export const RUN_STATUS: Record<RunSummary['status'], string> = {
  queued: '排队中', running: '执行中', waiting_input: '等待补充', succeeded: '已完成',
  partial: '部分完成', failed: '失败', cancelled: '已取消',
}
const final = new Set(['succeeded', 'partial', 'failed', 'cancelled'])
export function OperationError({ error, label }: { error: unknown; label: string }) {
  return error ? <p role="alert">{label}：{toDisplayError(error).message}</p> : null
}
export function ArtifactLinks({ ids, projectId }: { ids: string[] | undefined; projectId: string }) {
  return <ul>{[...new Set(ids ?? [])].map(id => <li key={id}><a href={artifactUrl(projectId, id)} download>下载产物 {id}</a></li>)}</ul>
}
export function RunControls({ controller }: { controller: RunController }) {
  const { run, runVerified, operations, pendingResume } = controller
  const canRetryAnswer = runVerified && pendingResume?.runId === run?.run_id
  const [answer, setAnswer] = useState('')
  // Enter can reach a form while an IME composition is still open; submitting then
  // would resume the durable task with unfinished text and consume the operation.
  const [composing, setComposing] = useState(false)
  const submitAnswer = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault()
    if (composing) return
    const value = answer.trim()
    if (!value) return
    void controller.resume({ answer: value })
    setAnswer('')
  }
  return <>
    <div className="row"><button type="button" className="button" disabled={operations.read.busy} onClick={() => void controller.refresh()}>刷新任务</button>
      {run && !final.has(run.status) && <button type="button" className="button" disabled={!runVerified || operations.cancel.busy || run.cancel_requested} onClick={() => void controller.cancel()}>请求取消</button>}
      {run && <span className="badge">{RUN_STATUS[run.status]}</span>}
      {run?.cancel_requested && run.status !== 'cancelled' && <span role="status">正在取消</span>}
    </div>
    <OperationError error={operations.read.error} label="读取任务失败" />
    <OperationError error={operations.cancel.error} label="取消失败" />
    {operations.cancel.error ? <button type="button" className="button" disabled={!runVerified || operations.cancel.busy} onClick={() => void controller.cancel()}>重试取消</button> : null}
    <OperationError error={operations.resume.error} label="恢复失败" />
    <OperationError error={operations.sse.error} label="事件连接中断" />
    {operations.sse.error ? <button type="button" className="button" onClick={() => void controller.retrySse()}>重连事件</button> : null}
    {controller.storageError ? <OperationError error={controller.storageError} label="无法保存可靠重试记录" /> : null}
    {pendingResume && !canRetryAnswer && <p role="status">原回答记录已保留；核验当前任务归属后可重试。</p>}
    {canRetryAnswer && pendingResume && <div role="status"><p>原回答结果待确认（问题 {pendingResume.interruptId}）；仅重试原问题、原答案与原操作身份。</p>
      <button type="button" className="button" disabled={operations.resume.busy} onClick={() => void controller.retryResume()}>重试原回答</button></div>}
    {runVerified && (canRetryAnswer || controller.resumeStorageBlocked) && <div><p className="hint">明确放弃记录后可为当前问题填写新回答；放弃不代表服务端已接受或撤回原回答。</p>
      <button type="button" className="button" disabled={operations.resume.busy} onClick={controller.discardResume}>明确放弃原回答记录</button></div>}
    {run?.recovery_unavailable_reason && <p role="alert">无法恢复：{run.recovery_unavailable_reason}</p>}
    {run?.pending_input && <form className="resume-form" onSubmit={submitAnswer}>
      <p>任务在等待输入：{run.pending_input.question}</p><p className="hint">步骤 {run.pending_input.step_id} · attempt {run.pending_input.attempt}</p>
      <input className="input" aria-label="补充回答" value={answer} onChange={event => setAnswer(event.target.value)}
        onCompositionStart={() => setComposing(true)} onCompositionEnd={() => setComposing(false)}
        onBlur={() => setComposing(false)} />
      <button type="submit" className="button" disabled={!runVerified || operations.resume.busy || !!pendingResume || !!controller.storageError || !!run.recovery_unavailable_reason || !answer.trim()}>恢复任务</button>
    </form>}
  </>
}
export function RunFacts({ controller, full = false }: { controller: RunController; full?: boolean }) {
  const { run, attempt, steps } = controller
  const [openKey, setOpenKey] = useState<string | null>(null)
  const [cache, setCache] = useState<Record<string, RunStepDetail>>({})
  const current = openKey ? cache[openKey] ?? null : null

  useEffect(() => {
    if (!attempt || !openKey) return
    const key = `${attempt.step_id}:${attempt.attempt}`
    if (key !== openKey) return
    setCache(value => (value[key] ? value : { ...value, [key]: attempt }))
  }, [attempt, openKey])

  if (!run) return null
  const stepIds = [...new Set(steps.map(row => row.step_id))]
  const toggle = (stepId: string, number: number) => {
    const key = `${stepId}:${number}`
    if (openKey === key) {
      setOpenKey(null)
      return
    }
    setOpenKey(key)
    if (!cache[key]) void controller.selectAttempt(stepId, number)
  }
  return <>
    <p className="hint">run {run.run_id} · 项目 {run.project_id}</p>
    {!full && <a href={`#/runs/${encodeURIComponent(run.run_id)}`}>打开任务详情</a>}
    {run.error && <p role="alert">{run.error.code}：{run.error.message}</p>}
    {run.accepted_input && <p>原任务说明：{run.accepted_input.message}</p>}
    <ArtifactLinks ids={run.artifact_ids} projectId={run.project_id} />
    <RunUsage run={run} />
    {full && <section className="panel"><h2>步骤与历史尝试</h2>
      {!steps.length && <p className="hint">暂无持久化步骤。</p>}
      {stepIds.map(id => <section key={id}><h3>步骤 {id}</h3><ul>{steps.filter(row => row.step_id === id).map(row => {
        const key = `${id}:${row.attempt}`
        const open = openKey === key
        return <li key={row.id}>
          <button
            type="button"
            className="button"
            aria-expanded={open}
            aria-controls={`attempt-${key}`}
            onClick={() => toggle(id, row.attempt)}
          >
            {id} · attempt {row.attempt} · {row.status} {open ? '（收起）' : '（展开）'}
          </button>
          {row.error_code && <span role="status"> {row.error_code}</span>}
        </li>
      })}</ul></section>)}
      <OperationError error={controller.operations.attempt.error} label="读取历史步骤失败" />
      {controller.operations.attempt.error && openKey ? (
        <button type="button" className="button" onClick={() => {
          const [stepId, number] = openKey.split(':')
          void controller.selectAttempt(stepId, Number(number))
        }}>重试历史步骤</button>
      ) : null}
      {controller.operations.attempt.busy && !current ? <p role="status">读取历史步骤…</p> : null}
      {openKey && current ? <article
        className="panel attempt-card"
        id={`attempt-${openKey}`}
        onKeyDown={event => {
          if (event.key === 'Escape') {
            event.preventDefault()
            setOpenKey(null)
          }
        }}
      >
        <header className="attempt-card__header">
          <h3>{current.step_id} · attempt {current.attempt}</h3>
          <button type="button" className="button" onClick={() => setOpenKey(null)}>收起</button>
        </header>
        {current.error_message && <p role="alert">{current.error_message}</p>}
        {(current.warnings ?? []).map((warning, index) => <p key={index}>{warning}</p>)}
        <details><summary>原始输入与来源</summary><pre>{JSON.stringify({ input: current.input, input_refs: current.input_refs }, null, 2)}</pre></details>
        <details><summary>此尝试的结果</summary><pre>{JSON.stringify(current.result, null, 2)}</pre></details>
        <ArtifactLinks ids={current.artifact_ids} projectId={run.project_id} />
        <p>此步骤尝试的证据</p>{(current.evidence_ids ?? []).map((id, index) => <EvidenceLink key={id} evidenceId={id} projectId={run.project_id} label={`[${index + 1}] ${id}`} />)}
        <p className="hint">步骤尝试用量 · {current.usage_source ?? 'unavailable'} · {current.usage_scope ?? 'unavailable'}；与任务总量分开显示。</p>
        <pre aria-label="步骤尝试用量">{JSON.stringify(current.usage ?? {}, null, 2)}</pre>
      </article> : null}
    </section>}
    <RunEventList events={controller.events} ended={final.has(run.status)} reconnecting={!!controller.operations.sse.error} />
  </>
}
