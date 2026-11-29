import { useEffect, useState } from 'react'
import { Link, useParams } from 'react-router-dom'
import { RunIdentityError } from '../../api/runSnapshot'
import type { RunDetail, RunStepSummary } from '../../api/runs'
import type { EvidenceRef } from '../../api/endpoints'
import { getResearchDecisions, type ResearchDecision } from '../../api/researchDecisions'
import { EvidenceLink } from '../../components/EvidenceLink/EvidenceLink'
import { OperationError, RUN_STATUS } from '../runs/RunViews'
import type { ReaderTurn } from './readerChatSession'
import { ReaderResearchProcess, type TrailSource } from './ReaderResearchProcess'
import { useReaderTrailRecords } from './useReaderTrailRecords'
import { ReaderAnswerFallback } from './ReaderAnswerFallback'
import { useReaderEquations } from './ReaderEquationSources'
import { EquationFigure } from '../../components/EvidenceLink/EquationFigure'

const terminal = new Set(['succeeded','partial','failed','cancelled'])
export const isFinished = (status?: string) => !!status && terminal.has(status)

function replyDecisions(items: ResearchDecision[], run: RunDetail | null, rows: RunStepSummary[], finished: boolean) {
  const terminalItems = items.filter(d => d.kind === 'conclusion' || d.kind === 'limitation')
  const final = terminalItems.find(d => d.decision_id === 'final') ?? terminalItems.at(-1)
  if (!final && !finished) return []
  const candidates = items.filter(d => d.kind === 'finding' && d.evidence_ids.length > 0)
  const onlyStep = new Set(candidates.map(d => d.step_id)).size === 1
  const latest = new Map<string, RunStepSummary>()
  for (const row of rows) {
    if (row.attempt > (latest.get(row.step_id)?.attempt ?? 0)) latest.set(row.step_id, row)
  }
  const skills = new Map(run?.plan?.steps?.map(s => [s.step_id, s.skill_id]))
  for (const row of latest.values()) skills.set(row.step_id, row.skill_id)
  const hasQa = [...skills.values()].includes('paper.grounded_qa')
  const finalEvidence = new Set(final?.evidence_ids)
  const finalRecheck = final && items.some(d => d.kind === 'follow_up' && d.step_id === final.step_id)
  const recheckEvidence = new Set(candidates.filter(d => d.step_id === final?.step_id).flatMap(d => d.evidence_ids))
  const seen = new Set<string>()
  const findings = candidates.filter(d => {
    if (hasQa && skills.get(d.step_id) !== 'paper.grounded_qa') return false
    if (finalRecheck && d.step_id !== final.step_id && recheckEvidence.size) {
      // The reading service labels interpretations and hypotheses when it emits
      // findings. Keep an earlier assessment only if the partial recheck also
      // cited its supporting source in a finding of its own.
      const assessment = d.summary.startsWith('独立评议：') || d.summary.startsWith('假设：')
      if (final.kind !== 'limitation' || !assessment || !d.evidence_ids.some(id => recheckEvidence.has(id))) return false
    }
    if (final?.kind === 'conclusion' && (d.summary === final.summary || !d.evidence_ids.every(id => finalEvidence.has(id)))) return false
    const output = run?.output_steps?.[d.step_id]
    const status = output?.status ?? latest.get(d.step_id)?.status
    if (status && !['ok','succeeded','partial'].includes(status)) return false
    const committed = output?.evidence_ids
    if (committed && !d.evidence_ids.every(id => committed.includes(id))) return false
    // In a historical record without step receipts, only the terminal owner
    // or a single-step answer can be identified without guessing.
    if (!status && d.step_id !== final?.step_id && !onlyStep) return false
    const key = JSON.stringify([d.summary, [...new Set(d.evidence_ids)].sort()])
    if (seen.has(key)) return false
    seen.add(key)
    return true
  })
  if (finalRecheck && final.kind === 'limitation') {
    return [...findings.filter(d => d.step_id === final.step_id), ...findings.filter(d => d.step_id !== final.step_id), final]
  }
  return final ? [final, ...findings] : findings
}

export function ReaderChatReply({ turn, project, sequence, verified, onEvidence, canRetry, canReplay, version, regenerated, regenerate, retry: retryTurn, ...source }: TrailSource & {
  turn: ReaderTurn; project: string; sequence: number; verified: boolean; onEvidence?: (ref: EvidenceRef) => void
  canRetry: boolean; canReplay: boolean; retry?: () => void
  version: string; regenerated: boolean; regenerate: () => void
}) {
  const { paperId } = useParams<{paperId: string}>()
  const [items, setItems] = useState<ResearchDecision[] | null>(null)
  const [error, setError] = useState<unknown>(null)
  const [retry, setRetry] = useState(0)
  const records = useReaderTrailRecords({projectId:project, runId:turn.runId, active:source.active,
    open:turn.status === 'failed' || turn.trailOpen === true || !!items?.some(d => d.kind === 'finding'), verified,
    currentRun:source.currentRun, currentSteps:source.currentSteps})
  const identityMismatch = (records.error || source.readError) instanceof RunIdentityError
  const canRead = !identityMismatch && (verified || (!source.active && !!records.run))
    && (turn.status !== 'failed' || !!records.run)
  useEffect(() => {
    if (!canRead) return
    const abort = new AbortController()
    setError(null)
    void getResearchDecisions(turn.runId, abort.signal).then(result => {
      if (!abort.signal.aborted) setItems(result.items)
    }).catch(reason => { if (!abort.signal.aborted) setError(reason) })
    return () => abort.abort()
  }, [turn.runId, sequence, turn.status, canRead, retry])
  const decisions = identityMismatch ? null : items
  const finished = isFinished(records.run?.status ?? turn.status)
  const formatFailure = turn.status === 'failed' && (records.run?.error?.code ?? turn.errorCode) === 'ANSWER_FORMAT_INVALID'
  const verifiedFallback = formatFailure && !!records.run && canRead
  const answers = formatFailure || !canRead ? [] : replyDecisions(decisions ?? [], records.run, records.steps, finished)
  const equations = useReaderEquations(canRead ? [
    ...answers.flatMap(item => item.evidence_ids),
    ...Object.entries(records.run?.output_steps ?? {}).filter(([id]) =>
      records.run?.plan?.steps?.some(step => step.step_id === id && step.skill_id === 'paper.grounded_qa')
      || records.steps.some(step => step.step_id === id && step.skill_id === 'paper.grounded_qa')
    ).flatMap(([,step]) => step.evidence_ids ?? []),
  ] : [], version)
  const ordered = equations?.refs.length && answers.some(item => item.kind === 'finding')
    ? [...answers.filter(item => item.kind === 'finding'), ...answers.filter(item => item.kind !== 'finding')] : answers
  return <article className="reader-chat__turn" data-reader-turn={turn.runId} aria-label={turn.question}>
    <div className="reader-chat__question">{turn.question}</div>
    <ReaderResearchProcess turn={turn} project={project} records={records} source={source} decisions={decisions}
      decisionError={error} retryDecisions={() => setRetry(n => n + 1)} onEvidence={onEvidence}/>
    <div className="reader-chat__answer">
      <div className="reader-chat__meta">
        <span>{turn.mode === 'quick' ? '快速问答' : '研究'}</span>
        <span>第 {turn.pageIndex + 1} 页</span>
        {turn.status && turn.status !== 'succeeded' && <span role="status">{RUN_STATUS[turn.status]}</span>}
        {!formatFailure && records.steps.some(step => step.skill_id === 'paper.grounded_qa'
          && step.warnings?.includes('reader_answer_format_recovered')) && <span>回答格式已自动恢复</span>}
      </div>
      {verifiedFallback && <ReaderAnswerFallback runId={turn.runId} version={version} project={project} onEvidence={onEvidence}>
        <button type="button" className="reader-chat__text-action" disabled={!canRetry || regenerated}
          onClick={regenerate}>{regenerated ? '已重新生成回答' : '重新生成回答'}</button>
      </ReaderAnswerFallback>}
      {equations?.refs.map(ref => <EquationFigure key={ref.evidence_id} evidence={ref}
        onLocate={onEvidence && (() => onEvidence(ref))}/>)}
      {equations?.failed && <p role="status">部分原式暂时无法读取，可从下方证据入口重试。</p>}
      {ordered.map(item => {
        let summary = item.summary
        const candidates = summary.match(/多个候选位置（PDF 第 ([\d、]+) 页）/)
        const sourcePages = candidates ? candidates[1].split('、').map(Number)
          : /未能在所指位置核实.*原式/.test(summary) ? [turn.pageIndex + 1] : []
        for (const ref of equations?.refs ?? []) {
          const formula = ref.equation_locator
          if (formula?.latex) summary = summary.replaceAll(formula.latex, `上方式（${formula.label}）`)
        }
        const links = [...new Set(item.evidence_ids)].map((id, i) =>
          <EvidenceLink key={id} evidenceId={id} projectId={project} identity={JSON.stringify([turn.runId,item.decision_id])}
            onOpen={onEvidence} label={`原文证据 ${i + 1}`}/>)
        return <div className="reader-chat__claim" key={item.decision_id}>
        {item.kind === 'limitation' && <strong className="reader-chat__limitation">证据局限</strong>}
        <p>{summary}</p>
        {paperId && sourcePages.map(page => <Link key={page} className="evidence-trigger"
          to={`/papers/${encodeURIComponent(paperId)}?version=${encodeURIComponent(version)}&page=${page}`}>
          查看第 {page} 页原文</Link>)}
        {links.length > 0 && <div className="reader-chat__citations">
          {item.kind === 'limitation' && links.length > 2 ? <>{links.slice(0,2)}<details>
            <summary>其余 {links.length - 2} 处证据</summary>{links.slice(2)}</details></> : links}
        </div>}
      </div>})}
      {canRead && !formatFailure && turn.error && <p role="alert">{turn.error}</p>}
      {!formatFailure && (error ? <div><OperationError error={error} label="读取回答失败"/>
        <button type="button" className="reader-chat__text-action" onClick={() => setRetry(n => n + 1)}>重试读取回答</button></div>
        : !answers.length && !turn.error && <p className="reader-chat__status" role="status">{identityMismatch ? '此任务记录与当前阅读对话不匹配。' : !canRead || items === null
          ? '正在读取回答…' : finished ? '本次任务没有可展示的研究结论。' : '正在查阅论文…'}</p>)}
      <div className="reader-chat__details">
        {turn.status === 'failed' && canRead && !formatFailure && retryTurn && <button type="button" className="reader-chat__text-action" disabled={!canRetry}
          onClick={retryTurn}>{canReplay ? '重试问题' : '重新编辑问题'}</button>}
        <Link to={`/projects/${encodeURIComponent(project)}/runs/${encodeURIComponent(turn.runId)}`}>查看研究详情</Link>
      </div>
    </div>
  </article>
}
