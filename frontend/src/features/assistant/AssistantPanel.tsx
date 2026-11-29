import { useEffect, useRef, useState } from 'react'
import { askQuestion, type AnswerView, type EvidenceRef } from '../../api/endpoints'
import { ErrorPanel } from '../../components/ErrorPanel/ErrorPanel'
import { EvidenceLink } from '../../components/EvidenceLink/EvidenceLink'
import { useEvidence } from '../../components/EvidenceLink/EvidenceProvider'
import './assistant.css'

type QuestionRequest = { projectId: string; paperIds: string[]; question: string }
const scopeLabel = (ids: string[]) => ids.length === 1 ? '当前论文' : `已选 ${ids.length} 篇`
const supportLabels: Record<string, string> = { supported: '已关联原文', partial: '部分支持', unsupported: '缺少支持', conflicting: '证据冲突' }

export function AssistantPanel({ projectId, paperIds, onEvidence }: {
  projectId: string; paperIds: string[]; onEvidence: (evidence: EvidenceRef) => void
}) {
  const { seed } = useEvidence()
  const [question, setQuestion] = useState('')
  const [result, setResult] = useState<{ answer: AnswerView; request: QuestionRequest } | null>(null)
  const [busy, setBusy] = useState(false)
  const [failure, setFailure] = useState<{ error: unknown; request: QuestionRequest } | null>(null)
  const pending = useRef<AbortController | null>(null)
  const sequence = useRef(0)
  const composing = useRef(false)
  const scopeKey = JSON.stringify([projectId, [...paperIds].sort()])
  useEffect(() => {
    sequence.current++
    pending.current?.abort(); pending.current = null
    setBusy(false); setResult(null); setFailure(null); setQuestion('')
    return () => { sequence.current++; pending.current?.abort(); pending.current = null }
  }, [scopeKey])

  async function ask(request: QuestionRequest) {
    if (pending.current || !request.question.trim() || !request.projectId || !request.paperIds.length) return
    const controller = new AbortController()
    pending.current = controller
    const ticket = ++sequence.current
    setBusy(true); setFailure(null); setResult(null)
    try {
      const answer = await askQuestion(request.projectId, request.question, request.paperIds, controller.signal)
      if (controller.signal.aborted || ticket !== sequence.current) return
      seed(answer.evidence)
      setResult({ answer, request })
    } catch (error) {
      if (!controller.signal.aborted && ticket === sequence.current) setFailure({ error, request })
    } finally {
      if (ticket === sequence.current) { pending.current = null; setBusy(false) }
    }
  }
  const submit = () => void ask({ projectId, paperIds: [...paperIds], question: question.trim() })
  const answer = result?.answer
  const paragraphs = answer?.paragraphs?.length ? answer.paragraphs.map(paragraph => {
    const claims = answer.claims.filter(claim => paragraph.claim_ids.includes(claim.id))
    return { ...paragraph, evidenceIds: [...new Set(claims.flatMap(claim => claim.evidence_ids ?? []))], limitations: [...new Set(claims.flatMap(claim => claim.limitations ?? []))], statuses: [...new Set([paragraph.support_status, ...claims.map(claim => claim.support_status)])] }
  }) : answer?.claims.map(claim => ({ ...claim, evidenceIds: claim.evidence_ids ?? [], limitations: claim.limitations ?? [], statuses: [claim.support_status] })) ?? []
  const evidenceOrder = [...new Set(paragraphs.flatMap(paragraph => paragraph.evidenceIds))]
  return <section className="panel assistant">
    <h2>证据式问答</h2>
    <p className="hint">范围：{scopeLabel(paperIds)} · 只使用所选论文证据，证据不足会明确说明。</p>
    <textarea className="input input--area" rows={3} value={question} aria-label="问题" placeholder="例如：这篇论文报告的准确率是多少？"
      onChange={event => setQuestion(event.target.value)} onCompositionStart={() => { composing.current = true }} onCompositionEnd={() => { composing.current = false }}
      onKeyDown={event => { if (event.key === 'Enter' && (event.ctrlKey || event.metaKey) && !composing.current && !event.nativeEvent.isComposing && event.keyCode !== 229) { event.preventDefault(); submit() } }} />
    <div className="row"><button type="button" className="button" onClick={submit} disabled={busy || !projectId || !paperIds.length || !question.trim()}>{busy ? '检索并回答…' : '提问'}</button><span className="hint">Ctrl / ⌘ + Enter</span></div>
    {failure ? <ErrorPanel error={failure.error} title="问答失败" onRetry={() => void ask(failure.request)} /> : null}
    {answer && result ? <div className="answer" aria-live="polite">
      <p className="hint">回答范围：{scopeLabel(answer.scope_paper_ids?.length ? answer.scope_paper_ids : result.request.paperIds)}</p>
      {paragraphs.length ? paragraphs.map((paragraph, index) => <div className="answer__paragraph" key={index}>
        <p className="answer__text">{paragraph.text}</p>
        <div className="row">{paragraph.statuses.map(status => <span key={status} className={`badge badge--${status === 'supported' ? 'ok' : 'warn'}`}>{supportLabels[status] ?? status}</span>)}
          {paragraph.evidenceIds.map(evidenceId => <EvidenceLink key={evidenceId} evidenceId={evidenceId} evidence={answer.evidence.find(item => item.evidence_id === evidenceId)} label={`[${evidenceOrder.indexOf(evidenceId) + 1}]`} projectId={result.request.projectId} onOpen={onEvidence} />)}
        </div>
        {paragraph.limitations.length ? <ul className="notes">{paragraph.limitations.map(item => <li key={item}>{item}</li>)}</ul> : null}
      </div>) : <p className="answer__text">{answer.answer}</p>}
      {answer.insufficient ? <p className="hint">证据不足，未生成事实性结论。</p> : null}
      {answer.missing_information.length ? <p className="hint">缺失信息：{answer.missing_information.join('；')}</p> : null}
      {answer.warnings.length ? <ul className="notes">{answer.warnings.map(warning => <li key={warning}>{warning}</li>)}</ul> : null}
      <p className="hint">{answer.usage?.total_tokens != null ? `已知合计 ${answer.usage.total_tokens} tokens` : 'token 用量未知'} · token 不代表计费金额</p>
      <details className="tech-details"><summary>回答技术详情</summary><pre>{JSON.stringify(answer, null, 2)}</pre></details>
    </div> : null}
  </section>
}
