import { useEffect, useId, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import type { PaperSummary } from '../../api/endpoints'
import { useRunController } from '../runs/useRunController'
import { OperationError } from '../runs/RunViews'
import './research-question.css'

interface Props {
  project: string
  available?: boolean
  papers?: PaperSummary[]
  morePapers?: () => void
  loadingPapers?: boolean
}

export function ResearchQuestion({project, papers, morePapers, loadingPapers, available = true}: Props) {
  const [question, setQuestion] = useState('')
  const [selected, setSelected] = useState<string[]>([])
  const [choosing, setChoosing] = useState(false)
  const inputId = useId()
  const navigate = useNavigate()
  const controller = useRunController({projectId: project, rehydrate: false, createSlot: 'research.question'})
  const receipt = controller.createReceipt
  useEffect(() => {
    if (receipt) navigate(`/projects/${encodeURIComponent(receipt.projectId)}/runs/${encodeURIComponent(receipt.runId)}`)
  }, [receipt, navigate])
  const pending = controller.pendingCreate
  const eligible = (papers ?? []).filter(p => p.versions?.some(v => ['parsed', 'partial', 'ready'].includes(v.status)))
  const scopedIds = selected.filter(id => eligible.some(p => p.paper_id === id))
  const busy = controller.operations.create.busy
  const disabled = !available || busy || !!pending || !!controller.storageError || !question.trim()
  return <form className="research-question" aria-label="发起研究问题" onSubmit={event => {
    event.preventDefault()
    if (!disabled) void controller.create({
      task_type: 'research.question', message: question.trim(),
      paper_ids: scopedIds, dataset_ids: [], options: {},
    })
  }}>
    <label className="research-question__label" htmlFor={inputId}>你想弄清什么？</label>
    <div className="research-question__composer">
      <textarea className="input" id={inputId} rows={1} maxLength={8000} value={question}
        onChange={event => setQuestion(event.target.value)}
        placeholder="例如，这两篇论文的实验结果能直接比较吗？"/>
      <button type="submit" className="button button--primary" disabled={disabled}>{busy ? '正在提交…' : '开始研究'}</button>
    </div>
    <div className="research-question__scope">
      <span>{scopedIds.length ? `范围：已选 ${scopedIds.length} 篇` : '范围：本项目论文'}</span>
      {(eligible.length > 0 || morePapers) && <button className="button button--tiny" type="button"
        aria-expanded={choosing} aria-controls={inputId + '-scope'} onClick={() => setChoosing(!choosing)}>限定论文</button>}
      {choosing && <fieldset id={inputId + '-scope'} aria-label="研究范围">{eligible.map(p => <label key={p.paper_id}>
          <input type="checkbox" checked={scopedIds.includes(p.paper_id)} onChange={event => setSelected(
            event.target.checked ? [...scopedIds, p.paper_id] : scopedIds.filter(id => id !== p.paper_id)
          )}/>{p.title}
        </label>)}
        {morePapers && <button type="button" className="button button--tiny" disabled={loadingPapers} onClick={morePapers}>查看更多论文</button>}
        </fieldset>}
    </div>
    {pending && !busy && <div role="status">上次提交的「{pending.body.message}」尚待确认。<button type="button" className="button"
      onClick={() => void controller.retryCreate()}>重试原提交</button> <button type="button" className="button"
      onClick={() => { setQuestion(pending.body.message); controller.newTask() }}>重新编辑问题</button></div>}
    <OperationError error={controller.operations.create.error || controller.storageError} label="研究请求提交失败"/>
  </form>
}
